#!/usr/bin/env python3
"""
Comprehensive Stock Analysis Script
Integrates with Longbridge CLI to fetch real-time data and perform complete analysis.
"""

import sys
import os
import json
import subprocess
from contextlib import nullcontext, redirect_stdout
import argparse
import time
import hashlib
import tempfile
import math
import csv
import re
from functools import lru_cache
from urllib.request import urlopen
from datetime import timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Any, Union

sys.path.insert(0, str(Path(__file__).parent.parent))
from harness.valuation_history import HISTORY, MARKET_TIME, monthly_cape_history
from analysis.sessions import calendar, quote_warning, session_day
from analysis.portfolio import check_collateral, constrain_targets, equity_risk, stock_values, summarize
from analysis.portfolio_risk import (
    compute_risk_decomposition,
    fetch_broker_account_state,
    reconcile_account_balance,
)
from analysis.ai_cash_flow import optional_reported_quarters, quarterly_windows
from analysis.cape_history import cpi_reference
from analysis.longbridge_data import MARKET_CURRENCIES, cli_error, error_code, merge_statement, number, parse_cli_json, reconcile_sec_flows
from watchlist_utils import load_watchlist, load_watchlist_full

from analysis.engine import (
    StockData,
    StockAnalysisEngine,
    RiskMetricsCalculator,
    ValuationMetricsCalculator,
    TechnicalIndicatorsCalculator,
    MultiFactorCalculator,
    OptionPosition,
    OptionAnalyzer,
    MarketEnvironmentAnalyzer, comprehensive_score_to_position,
)


@lru_cache(maxsize=1)
def watchlist_sectors():
    return {r['symbol']: r['sector'] for r in load_watchlist_full()['watchlist'] if r.get('sector')}


def us_monthly_cpi():
    """Unadjusted US CPI-U, as published when the current analysis is run."""
    return _read_daily_cpi(datetime.now(MARKET_TIME).date().isoformat())


def _valid_cpi_dict(values):
    return (
        isinstance(values, dict)
        and len(values) >= 120
        and all(
            re.fullmatch(r'\d{4}-(?:0[1-9]|1[0-2])', month) and (number(v) or 0) > 0
            for month, v in values.items()
        )
    )


def _fallback_cached_cpi(cache_dir: Path, fetch_date: str, max_age_days: int = 35):
    """Fall back to the newest valid monthly CPI cache vintage within max_age_days."""
    if not cache_dir.exists():
        return {}
    try:
        target = datetime.fromisoformat(fetch_date).date()
    except ValueError:
        return {}
    candidates = []
    for path in cache_dir.glob('CPIAUCNS-*.json'):
        match = re.fullmatch(r'CPIAUCNS-(\d{4}-\d{2}-\d{2})\.json', path.name)
        if not match:
            continue
        try:
            vintage = datetime.fromisoformat(match.group(1)).date()
        except ValueError:
            continue
        age_days = (target - vintage).days
        if 0 < age_days <= max_age_days:
            candidates.append((vintage, path))
    for vintage, path in sorted(candidates, reverse=True):
        try:
            values = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if _valid_cpi_dict(values):
            print(f'FRED CPI fallback to cached vintage: {vintage.isoformat()}', file=sys.stderr)
            return values
    return {}


@lru_cache(maxsize=1)
def _read_daily_cpi(fetch_date):
    """Key the process cache by the same day as the immutable input vintage."""
    cache = Path(__file__).resolve().parents[1] / 'data' / 'cpi' / f'CPIAUCNS-{fetch_date}.json'
    if cache.exists():
        try:
            values = json.loads(cache.read_text())
            if _valid_cpi_dict(values):
                return values
        except (OSError, ValueError):
            pass
        print(f'FRED CPI cache unavailable: {fetch_date}', file=sys.stderr)
        return {}
    for attempt in range(3):
        try:
            with urlopen('https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCNS', timeout=12) as response:
                rows = csv.DictReader(response.read().decode().splitlines())
                values = {row['observation_date'][:7]: float(row['CPIAUCNS']) for row in rows
                          if row['CPIAUCNS'] not in ('', '.')}
            if len(values) < 120 or not all(math.isfinite(v) and v > 0 for v in values.values()):
                raise ValueError('Incomplete CPI history')
        except (KeyError, OSError, ValueError) as exc:
            if attempt < 2:
                time.sleep(attempt + 1)
                continue
            fallback = _fallback_cached_cpi(cache.parent, fetch_date)
            if fallback:
                return fallback
            print(f'FRED CPI unavailable: {exc}', file=sys.stderr)
            return {}
        cache.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', dir=cache.parent, delete=False) as tmp:
            json.dump(values, tmp)
        os.replace(tmp.name, cache)
        return values


def real_annual_eps(observations, cpi):
    """Ten consecutive annual USD EPS observations, in latest CPI dollars."""
    observations = observations[:10]
    if len(observations) != 10 or not cpi:
        return []
    adjusted = []
    latest_cpi = number(cpi[max(cpi)])
    if not latest_cpi or latest_cpi <= 0:
        return []
    for index, row in enumerate(observations):
        try:
            if int(row['year']) != int(observations[0]['year']) - index:
                return []
            month = datetime.fromtimestamp(int(row['fp_end']), timezone.utc).strftime('%Y-%m')
            base = number(cpi[month])
            if not base or base <= 0:
                return []
            value = float(row['value']) * latest_cpi / base
            if not math.isfinite(value):
                return []
            adjusted.append(value)
        except (KeyError, ValueError, TypeError, OverflowError):
            return []
    return adjusted


def annual_free_cash_flows(accounts):
    """Pair audited operating cash flow and capex for consecutive fiscal years, newest first."""
    fields = {a['field']: a for a in accounts if a.get('field') in ('NetOperateCashFlow', 'CapEx')}
    if len(fields) != 2:
        return []
    operating, capital = fields['NetOperateCashFlow'], fields['CapEx']
    currencies = [re.search(r'[(]([A-Z]{3})[)]', a.get('name', '')) for a in (operating, capital)]
    if not all(currencies) or currencies[0][1] != currencies[1][1]:
        return []
    series = [{r.get('period'): r for r in account.get('values', [])}
              for account in (operating, capital)]
    years = [int(p[3:]) for rows in series for p in rows if p and re.fullmatch(r'FY [0-9]{4}', p)]
    if not years:
        return []
    latest = max(years)
    result = []
    for year in range(latest, latest - 5, -1):
        try:
            cfo, capex = [rows[f'FY {year}'] for rows in series]
            if not cfo.get('fp_end') or not capex.get('fp_end') or abs(int(cfo['fp_end']) - int(capex['fp_end'])) > 86400:
                break
            amount = float(cfo['value']) - abs(float(capex['value']))
            if not math.isfinite(amount):
                break
        except (ValueError, KeyError, TypeError):
            break
        result.append(dict(year=year, value=amount, currency=currencies[0][1]))
    return result


def periodic_filing(output):
    try:
        rows = parse_cli_json(output or '')
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        return {'status': 'lookup_unavailable'}
    for row in sorted(rows, key=lambda item: item.get('publish_at', ''), reverse=True):
        name = row.get('file_name', '')
        forms = ('10-Q', '10-K', '20-F', '40-F')
        if '(Filer)' in name and any(name.startswith(form + ' - ') or name.endswith(' - ' + form) for form in forms):
            urls = [u for u in row.get('file_urls', []) if u.startswith('https://www.sec.gov/Archives/')]
            if urls:
                return dict(status='filing_found_statements_unparsed', title=name, published=row.get('publish_at'), url=urls[0])
    return {'status': 'no_periodic_filing_in_results'}


class DataCache:
    """TTL-based cache for longbridge CLI results to avoid redundant fetches."""

    def __init__(self, ttl_seconds: int = 300, cache_dir: Optional[str] = None):
        self.ttl = ttl_seconds
        if cache_dir is None:
            cache_dir = str(Path.home() / '.cache' / 'stock-analysis')
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: Dict[str, tuple] = {}

    def _key(self, prefix: str, args: str) -> str:
        raw = f"{prefix}:{args}"
        return hashlib.md5(raw.encode()).hexdigest()

    def _file_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.json"

    def get(self, prefix: str, args: str) -> Optional[str]:
        key = self._key(prefix, args)

        if key in self._memory_cache:
            data, ts = self._memory_cache[key]
            if time.time() - ts < self.ttl:
                return data
            del self._memory_cache[key]

        fp = self._file_path(key)
        if fp.exists():
            try:
                with open(fp, 'r') as f:
                    cached = json.load(f)
                if time.time() - cached.get('ts', 0) < self.ttl:
                    self._memory_cache[key] = (cached['data'], cached['ts'])
                    return cached['data']
            except (json.JSONDecodeError, KeyError):
                pass

        return None

    def set(self, prefix: str, args: str, data: str):
        key = self._key(prefix, args)
        ts = time.time()
        self._memory_cache[key] = (data, ts)

        fp = self._file_path(key)
        try:
            with open(fp, 'w') as f:
                json.dump({'data': data, 'ts': ts}, f)
        except OSError:
            pass

    def clear(self):
        self._memory_cache.clear()
        if self.cache_dir.exists():
            for f in self.cache_dir.glob('*.json'):
                try:
                    f.unlink()
                except OSError:
                    pass


class LongbridgeDataFetcher:
    """Fetch stock data from Longbridge CLI with caching."""

    def __init__(self, cache_ttl: int = 300):
        self.cache = DataCache(ttl_seconds=cache_ttl)

    @staticmethod
    def run_command(cmd: List[str]) -> Optional[str]:
        """Run a shell command and return output"""
        try:
            for attempt in range(4):
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
                code = error_code(result.stderr) or error_code(result.stdout)
                if result.returncode == 0 or not (code or '').startswith('429') or attempt == 3:
                    break
                time.sleep(1.25 * (attempt + 1))
            if result.returncode == 0:
                return result.stdout
            else:
                print(f"Command failed: {' '.join(cmd)}", file=sys.stderr)
                print(result.stderr.strip() or result.stdout.strip(), file=sys.stderr)
                return None
        except subprocess.TimeoutExpired:
            print(f"Command timed out: {' '.join(cmd)}", file=sys.stderr)
            return None
        except Exception as e:
            print(f"Exception running command: {e}", file=sys.stderr)
            return None

    @staticmethod
    def parse_quote(quote_output: str) -> Union[Dict, List[Dict]]:
        """Parse quote output from longbridge CLI.

        Returns:
            - Dict for single-symbol queries (backward compatible)
            - List[Dict] for batch queries (all symbols preserved)
        """
        data = {}

        if not quote_output or not quote_output.strip():
            return data

        try:
            parsed = parse_cli_json(quote_output)

            if isinstance(parsed, list):
                return parsed  # Return full list for batch queries
            elif isinstance(parsed, dict):
                return parsed

        except ValueError as e:
            print(f"Error parsing quote JSON: {e}")
            print(f"Output preview: {quote_output[:200]}")
        except Exception as e:
            print(f"Error parsing quote: {e}")

        return data

    @staticmethod
    def parse_batch_quotes(quote_output: str) -> List[Dict]:
        """Parse quote output, always returning a list of quote dicts."""
        result = LongbridgeDataFetcher.parse_quote(quote_output)
        if isinstance(result, list):
            return result
        elif isinstance(result, dict):
            return [result] if result else []
        return []

    @staticmethod
    def fetch_quote(symbol: str, cache: Optional[DataCache] = None) -> Dict:
        """Fetch current quote for a single symbol. Always returns a Dict."""
        cache_key = f"quote_{symbol}"
        if cache:
            cached = cache.get('quote', symbol)
            if cached:
                parsed = LongbridgeDataFetcher.parse_quote(cached)
                if isinstance(parsed, list) and len(parsed) > 0:
                    return parsed[0]
                elif isinstance(parsed, dict):
                    return parsed

        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'quote', symbol, '--format', 'json'
        ])

        if cache and output:
            cache.set('quote', symbol, output)

        parsed = LongbridgeDataFetcher.parse_quote(output or '')
        if isinstance(parsed, list) and len(parsed) > 0:
            return parsed[0]
        elif isinstance(parsed, dict):
            return parsed
        return {}

    @staticmethod
    def _quotes_list_to_map(quotes_list: List[Dict]) -> Dict[str, Dict]:
        """Normalize a list of quote dicts into {symbol: quote_dict}."""
        result: Dict[str, Dict] = {}
        for q in quotes_list:
            if not isinstance(q, dict):
                continue
            sym = q.get('symbol', '')
            if sym:
                result[sym] = q
        return result

    @staticmethod
    def fetch_batch_quotes(symbols: List[str], cache: Optional[DataCache] = None) -> Dict[str, Dict]:
        """Fetch quotes for multiple symbols in one call. Returns {symbol: quote_dict}."""
        if not symbols:
            return {}

        cache_key = "batch_" + "_".join(sorted(symbols))
        if cache:
            cached = cache.get('batch_quote', cache_key)
            if cached:
                try:
                    parsed = json.loads(cached)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict):
                    # Accept only symbol->quote maps; reject accidental raw list dumps.
                    if all(isinstance(v, dict) for v in parsed.values()):
                        return parsed
                elif isinstance(parsed, list):
                    return LongbridgeDataFetcher._quotes_list_to_map(parsed)

        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'quote'] + symbols + ['--format', 'json'
        ])

        if cache and output:
            cache.set('batch_quote', cache_key, output)

        quotes_list = LongbridgeDataFetcher.parse_batch_quotes(output or '')
        return LongbridgeDataFetcher._quotes_list_to_map(quotes_list)

    @staticmethod
    def fetch_kline(symbol: str, days: int = 200, period: str = 'day', cache: Optional[DataCache] = None) -> List[Dict]:
        """Fetch historical K-line data"""
        cache_key = f"{symbol}_{days}_{period}_forward"
        if cache:
            cached = cache.get('kline', cache_key)
            if cached:
                try:
                    return parse_cli_json(cached)
                except ValueError:
                    pass

        start_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
        end_date = datetime.now().strftime('%Y-%m-%d')

        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'kline', 'history', symbol,
            '--start', start_date,
            '--end', end_date,
            '--period', period, '--adjust', 'forward', '--session', 'intraday',
            '--format', 'json'
        ])

        if not output or not output.strip():
            print(f"Warning: Empty response for kline {symbol}")
            return []

        if cache and output:
            cache.set('kline', cache_key, output)

        try:
            data = parse_cli_json(output)
            return data if isinstance(data, list) else []
        except ValueError as e:
            print(f"JSON decode error for kline {symbol}: {e}")
            print(f"Response preview: {output[:200] if output else 'None'}")
            return []

    @staticmethod
    def fetch_calc_index(symbol: str, cache: Optional[DataCache] = None) -> Dict:
        """Fetch calculated indexes (PE, PB, market cap, etc.)"""
        if cache:
            cached = cache.get('calc_index_v2', symbol)
            if cached:
                try:
                    parsed = parse_cli_json(cached)
                    return parsed[0] if isinstance(parsed, list) and parsed else parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    pass

        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'calc-index', symbol, '--fields', 'last_done,pe,pb,dps_rate,turnover_rate,mktcap', '--format', 'json'
        ])

        if not output or not output.strip():
            return {}

        if cache and output:
            cache.set('calc_index_v2', symbol, output)

        try:
            data = parse_cli_json(output)
            if isinstance(data, list) and len(data) > 0:
                return data[0]
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    @staticmethod
    def fetch_valuation(symbol: str, cache: Optional[DataCache] = None) -> Dict:
        """Fetch valuation data (PE percentile, historical range)"""
        if cache:
            cached = cache.get('valuation', symbol)
            if cached:
                try:
                    return parse_cli_json(cached)
                except ValueError:
                    pass

        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'valuation', symbol, '--format', 'json'
        ])

        if not output or not output.strip():
            return {}

        try:
            parsed = parse_cli_json(output)
        except ValueError:
            return {}
        if not isinstance(parsed, dict) or cli_error(output):
            return {}
        if cache:
            cache.set('valuation', symbol, output)
        return parsed

    @staticmethod
    def fetch_financials(symbol: str, cache: Optional[DataCache] = None) -> Dict:
        """Fetch financial statements (IS, BS, CF) from longbridge financial-report.

        Fetches both quarterly (qf) and annual (af) data:
        - qf: used for balance sheet snapshots, quarterly growth rates
        - af: used for the annual EPS series

        Returns:
            {
                'is_data': {'revenue': ..., 'net_income': ..., 'eps': ..., 'operating_income': ...},
                'bs_data': {'total_assets': ..., 'total_liabilities': ..., 'cash': ..., 'net_debt': ...},
                'cf_data': {'operating_cf': ..., 'free_cash_flow': ..., 'capex': ...},
                'growth': {'revenue_growth': ..., 'eps_growth': ...},
                'ttm_data': {'revenue': ..., 'net_income': ..., 'eps': ..., 'free_cash_flow': ...},
                'latest_period': 'Q1 2026',
            }
        """
        if cache:
            cached = cache.get('financials_v10', symbol)
            if cached:
                try:
                    return json.loads(cached)
                except json.JSONDecodeError:
                    pass

        def _fetch_raw(report_type: str) -> Dict:
            output = LongbridgeDataFetcher.run_command([
                'longbridge', 'financial-report', symbol,
                '--kind', 'ALL', '--report', report_type, '--format', 'json'
            ])
            if not output or not output.strip():
                return {}
            try:
                payload = parse_cli_json(output)
                tables = payload.get('list') if isinstance(payload, dict) else None
                if isinstance(tables, dict) and all(isinstance(table, dict) for table in tables.values()):
                    return payload
            except ValueError:
                pass
            return {}

        raw_qf = _fetch_raw('qf')
        raw_af = _fetch_raw('af')
        currency = MARKET_CURRENCIES.get(symbol.rsplit('.', 1)[-1])
        result = LongbridgeDataFetcher._extract_financial_data(raw_qf, raw_af, currency)
        ttm, bs = result['ttm_data'], result['bs_data']
        gaps = {
            'IS': any(ttm[field] is None for field in ('revenue', 'net_income', 'eps')),
            'CF': ttm['free_cash_flow'] is None,
            'BS': any(bs[field] is None for field in ('cash', 'total_assets', 'total_liabilities')),
        }
        as_of = datetime.now(MARKET_TIME).date()
        provenance = []
        if currency:
            for report, primary, needed in [('qf', raw_qf, gaps),
                                             ('af', raw_af, {'CF': not result['annual_fcf']})]:
                for kind, missing in needed.items():
                    if not missing:
                        continue
                    output = LongbridgeDataFetcher.run_command(
                        ['longbridge', 'financial-statement', symbol, '--kind', kind,
                         '--report', report, '--format', 'json'])
                    try:
                        fallback = parse_cli_json(output or '{}')
                    except ValueError:
                        continue
                    if isinstance(fallback, dict):
                        provenance.extend(merge_statement(primary, fallback, kind, report, currency, as_of))
        if provenance:
            result = LongbridgeDataFetcher._extract_financial_data(raw_qf, raw_af, currency)
            result['statement_fallback'] = provenance

        if symbol.endswith('.US') and all(v is None for v in result['ttm_data'].values()):
            result['filing_check'] = periodic_filing(LongbridgeDataFetcher.run_command(
                ['longbridge', 'filing', symbol, '--count', '100', '--format', 'json']))

        records = Path(__file__).resolve().parents[1] / 'references' / 'sec-cash-flows.json'
        reconcile_sec_flows(result, symbol, as_of, json.loads(records.read_text()))
        # Run data quality validation before returning
        result['data_quality'] = LongbridgeDataFetcher._validate_financial_data(
            result, raw_qf, raw_af
        )

        if cache and result:
            cache.set('financials_v10', symbol, json.dumps(result))

        return result

    @staticmethod
    def _get_latest_value(accounts: List[Dict], field: str, period_offset: int = 0) -> Optional[float]:
        """Extract the latest value for a given field from accounts list.

        Args:
            accounts: List of account dicts with 'field' and 'values' keys
            field: The field name to extract
            period_offset: 0 = latest period, 1 = 1 period back, etc.

        Returns:
            Float value or None if not found
        """
        for acct in accounts:
            if acct.get('field') == field:
                values = acct.get('values', [])
                if values and period_offset < len(values):
                    val = values[period_offset].get('value', '')
                    if val is not None and str(val).strip() not in ('', 'None'):
                        try:
                            return number(val)
                        except (ValueError, TypeError):
                            pass
        return None

    @staticmethod
    def _get_yoy_growth(accounts: List[Dict], field: str) -> Optional[float]:
        """Calculate year-over-year growth for a field.
        Assumes quarterly data where period_offset=0 is latest quarter
        and period_offset=4 is same quarter last year (4 quarters back).

        Returns growth as decimal (0.15 = 15% growth), or None if not computable.
        """
        rows = next((a.get('values', []) for a in accounts if a.get('field') == field), [])
        if not rows:
            return None
        period = re.fullmatch(r'Q([1-4]) (\d{4})', rows[0].get('period', ''))
        if not period:
            return None
        prior_period = f"Q{period[1]} {int(period[2]) - 1}"
        prior = next((r for r in rows if r.get('period') == prior_period), {})
        try:
            latest, prior_value = float(rows[0]['value']), float(prior['value'])
            return (latest - prior_value) / prior_value if prior_value > 0 else None
        except (TypeError, ValueError, KeyError):
            return None

    @staticmethod
    def _get_ttm_sum(accounts: List[Dict], field: str, latest_period: str = '') -> Optional[float]:
        """Sum last 4 quarters of a field to get trailing twelve months (TTM).

        For balance sheet fields (snapshots at period end), use the latest single value.
        For income/cash flow fields, sum the last 4 quarterly values.
        """
        rows = next((a.get('values', [])[:4] for a in accounts if a.get('field') == field), [])
        if len(rows) != 4 or (latest_period and rows[0].get('period') != latest_period):
            return None
        quarters = []
        for row in rows:
            period = re.fullmatch(r'Q([1-4]) (\d{4})', row.get('period', ''))
            if not period:
                return None
            quarters.append(int(period[2]) * 4 + int(period[1]))
        if quarters != list(range(quarters[0], quarters[0] - 4, -1)):
            return None
        try:
            values = [number(row['value']) for row in rows]
            return sum(values) if None not in values else None
        except (ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def _extract_financial_data(raw_qf: Optional[Dict], raw_af: Optional[Dict] = None, currency=None) -> Dict:
        """Parse financial-report JSON into structured financial data.

        Args:
            raw_qf: Quarterly financial data (for BS snapshots, quarterly metrics, growth)
            raw_af: Annual financial data (for the historical EPS series)
        """
        currency_warnings = []
        def _get_accounts(raw: Dict, stype: str) -> List[Dict]:
            items = raw.get('list', {}).get(stype, {})
            accts = []
            for ind in items.get('indicators', []):
                accts.extend(ind.get('accounts', []))
            if not currency:
                return accts
            monetary = {'OperatingRevenue', 'NetProfit', 'EPS', 'OperatingIncome', 'NetOperateCashFlow',
                        'CapEx', 'NetFreeCashFlow', 'CashSTInvest', 'TotalAssets', 'TotalLiability', 'BPS', 'NetDebt'}
            checked = []
            for acct in accts:
                field = acct.get('field')
                if field in monetary and f'({currency})' not in (acct.get('name') or ''):
                    currency_warnings.append(f'Unverified {currency} basis for {field}')
                    continue
                checked.append(acct)
            return checked

        # TTM flows use the quarterly feed. Annual EPS supports CAPE.
        raw_main = raw_qf or raw_af or {}

        # --- Income Statement (quarterly snapshot and TTM) ---
        is_accounts_qf = _get_accounts(raw_main, 'IS') if raw_qf else []
        is_accounts_af = _get_accounts(raw_af, 'IS') if raw_af else []

        latest_period = ''
        if is_accounts_qf:
            revenue_account = next((a for a in is_accounts_qf if a.get('field') == 'OperatingRevenue'), is_accounts_qf[0])
            first_vals = revenue_account.get('values', [])
            if first_vals:
                latest_period = first_vals[0].get('period', '')

        revenue = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'OperatingRevenue')
        net_income = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'NetProfit')
        eps = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'EPS')
        operating_income = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'OperatingIncome')
        gross_margin = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'GrossMgn')
        net_margin = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'NetProfitMargin')
        roe = LongbridgeDataFetcher._get_latest_value(is_accounts_qf, 'ROE')

        is_data = {
            'revenue': revenue,
            'net_income': net_income,
            'eps': eps,
            'operating_income': operating_income,
            'gross_margin': gross_margin,
            'net_margin': net_margin,
            'roe': roe,
        }

        # --- Balance Sheet (qf — point-in-time snapshot) ---
        bs_accounts = _get_accounts(raw_main, 'BS') if raw_qf else _get_accounts(raw_af or {}, 'BS')

        total_assets = LongbridgeDataFetcher._get_latest_value(bs_accounts, 'TotalAssets')
        total_liabilities = LongbridgeDataFetcher._get_latest_value(bs_accounts, 'TotalLiability')
        cash_st_invest = LongbridgeDataFetcher._get_latest_value(bs_accounts, 'CashSTInvest')
        net_debt = LongbridgeDataFetcher._get_latest_value(bs_accounts, 'NetDebt')
        bps = LongbridgeDataFetcher._get_latest_value(bs_accounts, 'BPS')

        shareholders_equity = None
        if total_assets is not None and total_liabilities is not None:
            shareholders_equity = total_assets - total_liabilities

        bs_data = {
            'total_assets': total_assets,
            'total_liabilities': total_liabilities,
            'shareholders_equity': shareholders_equity,
            'cash': cash_st_invest,
            'net_debt': net_debt,
            'book_value_per_share': bps,
        }

        # --- Cash Flow (quarterly snapshot and TTM) ---
        cf_accounts_qf = _get_accounts(raw_main, 'CF') if raw_qf else []

        cf_units = [re.search(r'[(]([A-Z]{3})[)]', a.get('name') or '') for a in cf_accounts_qf
                    if a.get('field') in ('NetOperateCashFlow', 'CapEx')]
        cash_rows = {a['field']: a.get('values', [])[:4] for a in cf_accounts_qf
                     if a.get('field') in ('NetOperateCashFlow', 'CapEx')}
        # The alternate statement dates are UTC midnight. The US primary feed
        # uses exchange midnight (04:00 or 05:00 UTC) for the same fiscal date.
        def fiscal_day(row):
            end = row.get('fp_end')
            if currency == 'USD' and number(end) is not None:
                return int(end) // 86400
            return end
        cash_periods = [[(r.get('period'), fiscal_day(r)) for r in rows] for rows in cash_rows.values()]
        if len(cash_periods) == 2 and cash_periods[0] != cash_periods[1]:
            currency_warnings.append('Quarterly cash-flow period mismatch')
            cf_accounts_qf = []
        if len(cf_units) != 2 or not all(cf_units) or cf_units[0][1] != cf_units[1][1]:
            currency_warnings.append('Quarterly cash-flow currency missing or mismatched')
            cf_accounts_qf = []
        operating_cf = LongbridgeDataFetcher._get_latest_value(cf_accounts_qf, 'NetOperateCashFlow')
        free_cash_flow = LongbridgeDataFetcher._get_latest_value(cf_accounts_qf, 'NetFreeCashFlow')
        capex = LongbridgeDataFetcher._get_latest_value(cf_accounts_qf, 'CapEx')

        if free_cash_flow is None and operating_cf is not None and capex is not None:
            free_cash_flow = operating_cf - abs(capex)

        cf_data = {
            'operating_cash_flow': operating_cf,
            'free_cash_flow': free_cash_flow,
            'capex': capex,
        }

        # --- Growth (YoY from qf) ---
        revenue_growth = LongbridgeDataFetcher._get_yoy_growth(is_accounts_qf, 'OperatingRevenue')
        eps_growth = LongbridgeDataFetcher._get_yoy_growth(is_accounts_qf, 'EPS')

        growth = {
            'revenue_growth': revenue_growth,
            'eps_growth': eps_growth,
        }

        # --- Trailing Twelve Months (TTM) ---
        ttm_revenue = LongbridgeDataFetcher._get_ttm_sum(is_accounts_qf, 'OperatingRevenue', latest_period)
        ttm_net_income = LongbridgeDataFetcher._get_ttm_sum(is_accounts_qf, 'NetProfit', latest_period)
        ttm_eps = LongbridgeDataFetcher._get_ttm_sum(is_accounts_qf, 'EPS', latest_period)
        ttm_ocf = LongbridgeDataFetcher._get_ttm_sum(cf_accounts_qf, 'NetOperateCashFlow', latest_period)
        ttm_capex = LongbridgeDataFetcher._get_ttm_sum(cf_accounts_qf, 'CapEx', latest_period)
        ttm_fcf = ttm_ocf - abs(ttm_capex) if ttm_ocf is not None and ttm_capex is not None else None
        annual_eps = next((a for a in is_accounts_af if a.get('field') == 'EPS'), {})
        eps_currency = re.search(r'\(([A-Z]{3})\)', annual_eps.get('name', ''))
        annual_rows = annual_eps.get('values', [])
        ttm_data = {
            'revenue': ttm_revenue,
            'net_income': ttm_net_income,
            'operating_income': LongbridgeDataFetcher._get_ttm_sum(is_accounts_qf, 'OperatingIncome', latest_period),
            'eps': ttm_eps,
            'free_cash_flow': ttm_fcf,
        }

        return {
            'is_data': is_data,
            'bs_data': bs_data,
            'cf_data': cf_data,
            'growth': growth,
            'ttm_data': ttm_data,
            'cash_windows': quarterly_windows(is_accounts_qf, cf_accounts_qf, latest_period, currency),
            'v2_quarters': optional_reported_quarters(is_accounts_qf, cf_accounts_qf, latest_period, currency),
            'cash_components': dict(operating=ttm_ocf, capex=abs(ttm_capex) if ttm_capex is not None else None,
                                    source='Longbridge quarterly'),
            'latest_period': latest_period,
            'annual_eps': annual_rows,
            'annual_fcf': annual_free_cash_flows(_get_accounts(raw_af or {}, 'CF')),
            'eps_currency': eps_currency[1] if eps_currency else None,
            'statement_currency': currency, 'currency_warnings': sorted(set(currency_warnings)),
        }

    @staticmethod
    def _validate_financial_data(result: Dict, raw_qf: Optional[Dict] = None, raw_af: Optional[Dict] = None) -> Dict:
        """Check TTM and EPS coverage and flag jumps in reported quarterly figures."""
        warnings = list(result.get("currency_warnings", []))
        checks = {}
        has_error = False
        ttm = result.get('ttm_data', {})

        # --- ERROR: TTM completeness ---
        ttm_fields_with_data = sum(1 for f in ('revenue', 'net_income', 'eps', 'free_cash_flow')
                                   if ttm.get(f) is not None)
        checks['ttm_fields_populated'] = {
            'passed': ttm_fields_with_data >= 3,
            'severity': 'error',
            'detail': f'{ttm_fields_with_data}/4 TTM fields have values',
        }
        if ttm_fields_with_data < 3:
            has_error = True
            warnings.append(f'Low data quality: only {ttm_fields_with_data}/4 TTM fields available')

        # --- ERROR: EPS availability ---
        eps = ttm.get('eps')
        checks['eps_available'] = {
            'passed': eps is not None,
            'severity': 'error',
            'detail': f'EPS={"not available" if eps is None else f"available ({eps:.2f})"}',
        }
        if eps is None:
            has_error = True
            warnings.append('EPS not available from financial statements')

        # This feed supplies assets and liabilities. Equity is their residual.
        checks['balance_sheet'] = {
            'passed': None,
            'severity': 'info',
            'detail': 'Equity derived from assets less liabilities; no independent reconciliation',
        }

        # --- WARN: Anomalous QoQ swings ---
        if raw_qf:
            is_qf = []
            for ind in raw_qf.get('list', {}).get('IS', {}).get('indicators', []):
                is_qf.extend(ind.get('accounts', []))
            for field_name in ('OperatingRevenue', 'NetProfit', 'EPS'):
                v0 = LongbridgeDataFetcher._get_latest_value(is_qf, field_name, 0)
                v1 = LongbridgeDataFetcher._get_latest_value(is_qf, field_name, 1)
                if v0 and v1 and v1 != 0:
                    swing = abs((v0 - v1) / v1) * 100
                    if swing > 500:
                        checks[f'{field_name}_qoq'] = {
                            'passed': False,
                            'severity': 'warn',
                            'detail': f'{field_name} QoQ swing {swing:.0f}% (${v1:.2f}→${v0:.2f})',
                        }
                        warnings.append(f'{field_name} QoQ {swing:.0f}% swing — verify')

        # --- WARN: Revenue sign sanity ---
        rev = ttm.get('revenue')
        net_income = ttm.get('net_income')
        if rev and net_income:
            if rev < 0 and net_income > 0:
                checks['rev_sign'] = {
                    'passed': False,
                    'severity': 'warn',
                    'detail': 'Negative revenue but positive net income',
                }
                warnings.append('Revenue is negative — data may be corrupted')

        for field, source in [('free_cash_flow', ttm), ('cash', result.get('bs_data', {})),
                              ('net_debt', result.get('bs_data', {}))]:
            present = source.get(field) is not None
            checks[field] = {'passed': present, 'severity': 'warn', 'detail': field}
            if not present:
                warnings.append(f'Missing statement input: {field}')
        is_clean = not has_error and not warnings
        return {'is_clean': is_clean, 'warnings': warnings, 'checks': checks}

    @staticmethod
    def fetch_market_sentiment(cache: Optional[DataCache] = None, market: str = 'US') -> Dict:
        output = LongbridgeDataFetcher.run_command(['longbridge', 'market-temp', market, '--format', 'json'])
        try:
            rows = parse_cli_json(output or '[]')
            return {r['field'].lower(): float(r['value']) for r in rows
                    if r['field'].lower() in ('temperature', 'sentiment', 'valuation')}
        except (ValueError, TypeError, KeyError):
            return {}

    @staticmethod
    def fetch_positions() -> List[Dict]:
        """Fetch current positions"""
        output = LongbridgeDataFetcher.run_command([
            'longbridge', 'positions', '--format', 'json'
        ])

        if not output:
            raise ValueError('Unable to retrieve positions. Check Longbridge access.')
        data = parse_cli_json(output)
        if not isinstance(data, list):
            raise ValueError('Invalid positions response')
        return data


class StockAnalyzer:
    """Main stock analyzer integrating all components"""

    def __init__(self, cache_ttl: int = 300):
        self.engine = StockAnalysisEngine()
        self.cache = DataCache(ttl_seconds=cache_ttl)
        self.fetcher = LongbridgeDataFetcher(cache_ttl=cache_ttl)
        self.fetcher.cache = self.cache
        self.environments = {}
        self.benchmarks = {}

    def market_snapshot(self, market):
        if market not in self.environments:
            temp = self.fetcher.fetch_market_sentiment(market=market)
            if market == 'US' and temp:
                from harness.market_environment import generate_environment
                try:
                    env = generate_environment(market_temp=temp)['assessment']
                except (ValueError, TypeError, OSError, KeyError, subprocess.TimeoutExpired):
                    env = MarketEnvironmentAnalyzer.assess_market_environment()
                    env['warnings'].append('Market environment unavailable')
                    temp = {}
            else:
                env = MarketEnvironmentAnalyzer.assess_market_environment(
                    market_sentiment=temp.get('sentiment'), market_valuation=temp.get('valuation'))
                env['warnings'].append('Full US breadth and trend model not available for this market')
            score = number(temp.get('temperature'))
            target = comprehensive_score_to_position(score) / 100 if score is not None else None
            env['target_exposure'] = min(.95, target, env['position_cap']) if target is not None else None
            env['market'] = market
            self.environments[market] = (temp, env)
        return self.environments[market]

    def benchmark_returns(self, symbol, bars):
        market = symbol.rsplit('.', 1)[-1]
        if market != 'US' or len(bars) < 3:
            return None
        if market not in self.benchmarks:
            rows = self.fetcher.fetch_kline('SPY.US', days=365)
            self.benchmarks[market] = {row['time'][:10]: number(row['close']) for row in rows if row.get('time')}
        levels = [self.benchmarks[market].get(b.get('time', '')[:10]) for b in bars]
        if not all(v and v > 0 for v in levels):
            return None
        return [b / a - 1 for a,b in zip(levels, levels[1:])]


    def prepare_stock_data(self, symbol: str, quote: Dict, kline_data: List[Dict],
                           calc_index: Optional[Dict] = None,
                           financial_data: Optional[Dict] = None) -> StockData:
        """Prepare StockData object from fetched data.

        Args:
            symbol: Stock symbol
            quote: Quote data from longbridge quote
            kline_data: Historical K-line data
            calc_index: Calculated indices (PE, PB, market cap)
            financial_data: Parsed financial statement data from fetch_financials()
        """

        # Extract prices from K-line data
        prices = []
        highs = []
        lows = []
        volumes = []

        for candle in kline_data:
            prices.append(float(candle.get('close', 0)))
            highs.append(float(candle.get('high', 0)))
            lows.append(float(candle.get('low', 0)))
            volumes.append(float(candle.get('volume', 0)))

        # Get current price from quote (prefer live price over stale kline close)
        live_price = number(quote.get('last')) or number(quote.get('last_done'))
        if live_price and live_price > 0:
            current_price = float(live_price)
            price_source = quote.get('price_source', 'live_quote')
        elif prices:
            current_price = prices[-1]
            price_source = 'kline_close_stale'
            print(f"  WARNING: Live quote unavailable for {symbol}, using last kline close (may be stale)")
        else:
            current_price = 0
            price_source = 'unavailable'

        # Extract market cap from calc_index if available
        market_cap = None
        pe_ratio = None
        pb_ratio = None

        if calc_index:
            market_cap_raw = calc_index.get('total_market_value') or calc_index.get('mktcap')
            if market_cap_raw:
                market_cap = float(market_cap_raw)
            if calc_index.get('pe'):
                pe_ratio = float(calc_index['pe'])
            if calc_index.get('pb'):
                pb_ratio = float(calc_index['pb'])

        # Fallback to quote data
        if not market_cap and quote.get('market_cap'):
            market_cap = float(quote['market_cap'])

        # Calculate EPS from PE ratio if we have it (fallback, replaced by financial_data if available)
        eps = None
        reference_price = number((calc_index or {}).get('last_done'))
        if price_source != 'regular_session_close':
            reference_price = reference_price or current_price
        if pe_ratio and pe_ratio > 0 and reference_price and reference_price > 0:
            eps = reference_price / pe_ratio

        # Use real EPS from financial statements if available (more accurate than PE-derived)
        bs_data = financial_data.get('bs_data', {}) if financial_data else {}
        growth_data = financial_data.get('growth', {}) if financial_data else {}
        ttm_data = financial_data.get('ttm_data', {}) if financial_data else {}

        # TTM EPS takes priority for valuation (annualized across 4 quarters)
        ttm_eps = ttm_data.get('eps')
        if ttm_eps is not None:
            eps = ttm_eps

        # Calculate book value per share from PB ratio
        book_value_per_share = None
        if pb_ratio and pb_ratio > 0 and reference_price and reference_price > 0:
            book_value_per_share = reference_price / pb_ratio
        # Real BPS from balance sheet takes priority
        real_bps = bs_data.get('book_value_per_share')
        if real_bps is not None:
            book_value_per_share = real_bps

        real_rev_growth = growth_data.get('revenue_growth')

        def financial_value(source, field, quote_field):
            value = source.get(field)
            if value is None:
                value = quote.get(quote_field)
            return float(value) if value not in (None, '') else None

        annual_rows = (financial_data or {}).get('annual_eps') or []
        adjusted_eps = []
        cape_input_gap = None
        cpi_month = None
        if symbol.endswith('.US') and (financial_data or {}).get('eps_currency') == 'USD' and len(annual_rows) >= 10:
            try:
                cpi = us_monthly_cpi()
            except (OSError, ValueError, TypeError, ArithmeticError):
                cpi = {}
            today = datetime.now(MARKET_TIME).date()
            if not cpi:
                cape_input_gap = 'FRED CPI unavailable for otherwise eligible annual EPS'
            elif not cpi_reference(today) <= max(cpi) < today.strftime('%Y-%m'):
                cape_input_gap = 'FRED CPI reference month stale or invalid'
            else:
                adjusted_eps = real_annual_eps(annual_rows, cpi)
                if adjusted_eps:
                    cpi_month = max(cpi)
                else:
                    cape_input_gap = 'Missing or invalid annual EPS or fiscal CPI'
        try:
            cape_history = monthly_cape_history(HISTORY, datetime.now(MARKET_TIME).strftime('%Y-%m')).get(symbol, {})
        except (OSError, ValueError, AttributeError, KeyError, TypeError, ArithmeticError):
            cape_history = {}
            cape_input_gap = cape_input_gap or 'Historical CAPE observations unavailable'
        cash = financial_value(bs_data, 'cash', 'cash')
        net_debt = bs_data.get('net_debt')
        gross_debt = financial_value(bs_data, 'total_debt', 'total_debt')
        if gross_debt is None and cash is not None and net_debt is not None:
            gross_debt = max(0.0, net_debt + cash)
        # Match market cap to the price returned in the same snapshot.
        shares_outstanding = None
        if market_cap and reference_price and reference_price > 0:
            shares_outstanding = market_cap / reference_price

        # Extract financial metrics — prefer real data from financial statements
        stock_data = StockData(
            symbol=symbol,
            prices=prices,
            volumes=volumes,
            highs=highs,
            lows=lows,
            current_price=current_price,
            market_cap=market_cap,
            sector=quote.get('sector') or watchlist_sectors().get(symbol, 'Unknown'),
            eps=eps,
            revenue=ttm_data.get('revenue'),
            ebitda=None,  # Not directly available from financial-report
            net_income=ttm_data.get('net_income'),
            shareholders_equity=financial_value(bs_data, 'shareholders_equity', 'shareholders_equity'),
            total_debt=gross_debt,
            cash=cash,
            free_cash_flow=ttm_data.get('free_cash_flow'),
            dividend_per_share=float(quote.get('dividend_per_share', 0)) if quote.get('dividend_per_share') else None,
            revenue_growth=financial_value(growth_data, 'revenue_growth', 'revenue_growth'),
            eps_growth=financial_value(growth_data, 'eps_growth', 'eps_growth'),
            estimated_growth=real_rev_growth,
            net_debt=net_debt,
            real_eps_history=adjusted_eps,
            cape_observations=cape_history,
            annual_fcf_history=(financial_data or {}).get('annual_fcf', []),
            book_value_per_share=book_value_per_share,
            shares_outstanding=shares_outstanding
        )

        # Store financial data provenance for downstream use
        stock_data._financial_period = financial_data.get('latest_period', '') if financial_data else ''
        stock_data._price_source = price_source
        stock_data._cape_input_gap = cape_input_gap
        stock_data._cpi_month = cpi_month

        return stock_data

    def analyze_symbol(self, symbol: str, include_market: bool = True,
                       prefetched_quote: Optional[Dict] = None) -> Dict:
        """Analyze a single stock symbol"""
        print(f"\n{'='*60}")
        print(f"Analyzing: {symbol}")
        print(f"{'='*60}\n")

        # Fetch data
        if prefetched_quote is not None:
            print("Using prefetched quote data...")
            quote = prefetched_quote
        else:
            print("Fetching quote data...")
            quote = self.fetcher.fetch_quote(symbol)

        print("Fetching historical data...")
        kline_data = self.fetcher.fetch_kline(symbol, days=365)

        price_date = quote.get('price_date')
        if price_date:
            kline_data = [row for row in kline_data if session_day(symbol, row) <= price_date]
            if not kline_data or session_day(symbol, kline_data[-1]) != price_date:
                return {'symbol': symbol, 'error': f'Missing closing chart for {price_date}'}

        print("Fetching valuation metrics...")
        calc_index = self.fetcher.fetch_calc_index(symbol)

        print("Fetching financial statements...")
        financial_data = self.fetcher.fetch_financials(symbol)

        if not kline_data or any((number(r.get('close')) or 0) <= 0 for r in kline_data):
            print(f"Warning: No historical data available for {symbol}")
            return {"error": "No data available", "symbol": symbol}

        price_issue = quote_warning(symbol, quote, kline_data)
        financial_data = dict(financial_data or {})
        quality = dict(financial_data.get('data_quality') or {})
        if price_issue:
            quality.update(is_clean=False, warnings=[*quality.get('warnings', []), price_issue])
        quality['price_warning'] = price_issue
        financial_data['data_quality'] = quality
        # Prepare stock data
        print("Preparing stock data...")
        stock_data = self.prepare_stock_data(symbol, quote, kline_data, calc_index, financial_data)

        market_context, environment = {}, None
        market_returns = None
        if include_market:
            market_context, environment = self.market_snapshot(symbol.rsplit('.', 1)[-1])
            if environment['target_exposure'] is None:
                quality.update(is_clean=False, warnings=[*quality.get('warnings', []), 'Market context unavailable'])
            market_returns = self.benchmark_returns(symbol, kline_data)
        analysis = self.engine.analyze_stock(stock_data, market_returns=market_returns,
                                             market_environment=environment)

        # Data quality should cap recommendation strength before reports are rendered.
        self._apply_data_quality_gate(analysis, financial_data)

        # Add market context
        analysis['market_context'] = market_context
        analysis['valuation_inputs'] = {k: getattr(stock_data, k) for k in (
            'eps', 'revenue', 'free_cash_flow', 'total_debt', 'net_debt', 'cash', 'shares_outstanding',
            'estimated_growth', 'annual_fcf_history', 'real_eps_history', 'cape_observations', 'sector', 'market_cap')}
        analysis['valuation_inputs'].update(
            operating_income=(financial_data.get('ttm_data') or {}).get('operating_income'),
            sector_annual_eps=(financial_data.get('annual_eps') or [])[:5],
            eps_currency=(financial_data or {}).get('eps_currency'),
            eps_basis='four reported quarters' if (financial_data or {}).get('ttm_data', {}).get('eps') is not None else 'quote-implied or unavailable',
            cash_windows=financial_data.get('cash_windows'),
            v2_quarters=financial_data.get('v2_quarters'),
            cash_components=financial_data.get('cash_components'),
            sec_reconciliation=financial_data.get('sec_reconciliation'),
            fcf_basis='operating cash flow less capex, ' + (financial_data.get('cash_components') or {}).get('source', 'unavailable'),
            cpi_series='FRED CPIAUCNS' if stock_data.real_eps_history else None,
            cpi_month=stock_data._cpi_month,
            # A failed CPI fetch invalidates real EPS, not the issuer's nominal filings.
            annual_eps_observations=(financial_data.get('annual_eps') or [])[:10],
            price_source=stock_data._price_source, price_warning=price_issue,
            statement_currency=financial_data.get('statement_currency'),
            cape_input_gap=stock_data._cape_input_gap,
        )

        # Add quote details
        analysis['quote_details'] = {
            'symbol': symbol,
            'current_price': stock_data.current_price if not price_issue else None,
            'change': quote.get('change_value', quote.get('change_val')),
            'change_rate': quote.get('change_percentage', quote.get('change_rate')),
            'price_warning': price_issue,
            'price_date': session_day(symbol, kline_data[-1]),
            'volume': quote.get('volume'),
            'turnover': quote.get('turnover'),
            'high': quote.get('high'),
            'low': quote.get('low'),
            'open': quote.get('open'),
            'previous_close': quote.get('prev_close'),
            '52_week_high': quote.get('week_52_high') or quote.get('high_52_week'),
            '52_week_low': quote.get('week_52_low') or quote.get('low_52_week'),
            'calc_index': calc_index  # PE, PB, market cap from calc-index
        }

        # Add financial statement data
        if financial_data:
            analysis['financial_data'] = {
                'latest_period': financial_data.get('latest_period', ''),
                'is_data': financial_data.get('is_data', {}),
                'bs_data': financial_data.get('bs_data', {}),
                'cf_data': financial_data.get('cf_data', {}),
                'growth': financial_data.get('growth', {}),
                'ttm_data': financial_data.get('ttm_data', {}),
                'filing_check': financial_data.get('filing_check'),
                'statement_fallback': financial_data.get('statement_fallback', []),
                'data_quality': financial_data.get('data_quality', {}),
            }

        # Ensure current_price uses live quote, not stale kline close
        live_price = number(quote.get('last')) or number(quote.get('last_done'))
        if live_price and live_price > 0:
            analysis['current_price'] = float(live_price)

        return analysis

    @staticmethod
    def _decision_label(recommendation: str) -> str:
        """Map model recommendation to conservative decision-support wording."""
        rec = (recommendation or '').upper()
        if 'STRONG BUY' in rec:
            return '小仓位试探 / 等待确认'
        if rec == 'BUY' or ' BUY' in rec:
            return '观察买点 / 分批小仓位'
        if 'HOLD' in rec:
            return '持有观察'
        if 'SELL' in rec:
            return '减仓 / 避免新增'
        return '避免新增'

    @classmethod
    def _apply_data_quality_gate(cls, analysis: Dict, financial_data: Optional[Dict]) -> None:
        """Downgrade aggressive actions when fundamental data is incomplete."""
        quality = (financial_data or {}).get('data_quality') or {}
        warnings = quality.get('warnings') or []
        is_clean = quality.get('is_clean', False)
        fcf = (financial_data or {}).get('ttm_data', {}).get('free_cash_flow')
        if fcf is not None and fcf <= 0:
            is_clean = False
            warnings = [*warnings, 'Nonpositive trailing FCF requires cash conversion review']

        overall = analysis.get('overall_assessment', {})
        original = overall.get('recommendation', 'HOLD')

        gate = {
            'is_clean': is_clean,
            'warnings': warnings,
            'applied': False,
            'original_recommendation': original,
        }

        if not is_clean and 'BUY' in str(original).upper():
            overall['model_signal'] = original
            overall['recommendation'] = 'HOLD'
            overall['recommendation_note'] = (
                'HOLD (data quality gate: fundamentals incomplete, no aggressive entry)'
            )
            overall['confidence'] = 'LOW'
            gate['applied'] = True
        else:
            overall['model_signal'] = original

        if quality.get('price_warning'):
            overall.update(recommendation='UNAVAILABLE', recommendation_note=quality['price_warning'])
            gate['applied'] = True
        if not is_clean:
            sizing = overall.get('position_sizing', {})
            sizing['recommended_position_size'] = 0
            overall['confidence'] = 'LOW'
        overall['decision_label'] = ('行情待核验' if quality.get('price_warning') else
                                     cls._decision_label(overall.get('recommendation', original)))
        overall['data_quality_gate'] = gate

    def analyze_option_position(self, option):
        underlying = self.fetcher.fetch_quote(f'{option.underlying}.US')
        underlying_price = number(underlying.get('last', underlying.get('last_done')))
        output = self.fetcher.run_command(['longbridge', 'option', 'quote', option.symbol, '--format', 'json'])
        rows = self.fetcher.parse_batch_quotes(output or '')
        contract = next((row for row in rows if row.get('symbol') == option.symbol), {})
        mark = number(contract.get('last', contract.get('last_done')))
        option.current_price = mark if mark is not None and mark >= 0 else None
        multiplier = number(contract.get('multiplier') or contract.get('contract_multiplier'))
        if multiplier is not None and multiplier > 0:
            option.multiplier = multiplier
        market_metrics = {
            'delta': number(contract.get('delta')),
            'iv': number(contract.get('implied_volatility')),
            'open_interest': number(contract.get('open_interest')),
        }
        if contract and any(value is None for value in market_metrics.values()):
            supplemental = self.fetcher.run_command(
                ['longbridge', 'calc-index', option.symbol, '--fields', 'delta,iv,oi,exp,strike', '--format', 'json'])
            rows = self.fetcher.parse_batch_quotes(supplemental or '')
            indexes = next((row for row in rows if row.get('symbol') == option.symbol), {})
            for field, provider_field in [('delta', 'delta'), ('iv', 'iv'), ('open_interest', 'oi')]:
                if market_metrics[field] is None:
                    market_metrics[field] = number(indexes.get(provider_field))
        if market_metrics['iv'] is not None and market_metrics['iv'] > 0:
            option.implied_volatility = market_metrics['iv']
        expiry_day = datetime.fromisoformat(option.expiry).date()
        if option.expiry_at is None and abs((expiry_day - datetime.now(MARKET_TIME).date()).days) <= 21:
            if calendar('US', expiry_day).get(expiry_day):
                option.expiry_at = datetime.combine(expiry_day, datetime.min.time(), MARKET_TIME).replace(hour=13)
        result = OptionAnalyzer.analyze_option(option, underlying_price)
        result['expiry_basis'] = option.expiry_at.isoformat() if option.expiry_at else 'assumed 16:00 New York'
        result['market_option_metrics'] = market_metrics
        return result

    def analyze_portfolio(self) -> Dict:
        """Analyze entire portfolio including stocks, options, cash, and covariance risk."""
        print("\n" + "="*60)
        print("PORTFOLIO ANALYSIS")
        print("="*60 + "\n")

        print("Fetching portfolio positions and account balances...")
        try:
            positions = self.fetcher.fetch_positions()
        except (ValueError, OSError) as exc:
            return {'error': str(exc)}
        live_broker = 'fetch_positions' not in self.fetcher.__dict__
        custom_quote = 'fetch_quote' in self.fetcher.__dict__
        portfolio_payload, assets_payload = (
            fetch_broker_account_state(self.fetcher) if live_broker else (None, None)
        )
        options = OptionAnalyzer.parse_positions(positions)
        contracts = {o.symbol for o in options}
        equity_positions = [
            p for p in positions if p.get('symbol') and p.get('symbol') not in contracts
        ]
        equity_symbols = [p['symbol'] for p in equity_positions]
        batch_quotes = (
            self.fetcher.fetch_batch_quotes(equity_symbols, self.cache)
            if (equity_symbols and live_broker and not custom_quote)
            else {}
        )

        # Prefetch SPY benchmark once so concurrent symbol workers share it
        if live_broker and any(s.endswith('.US') for s in equity_symbols) and 'US' not in self.benchmarks:
            spy_rows = self.fetcher.fetch_kline('SPY.US', days=365, cache=self.cache)
            self.benchmarks['US'] = {
                r['time'][:10]: number(r['close']) for r in spy_rows if r.get('time')
            }

        def _analyze_one(position: Dict) -> Dict:
            symbol = position['symbol']
            if custom_quote:
                quote = self.fetcher.fetch_quote(symbol)
            else:
                quote = batch_quotes.get(symbol) or self.fetcher.fetch_quote(symbol, self.cache)
            try:
                row = self.analyze_symbol(symbol, prefetched_quote=quote)
            except (ValueError, KeyError, TypeError, OSError) as exc:
                row = {'error': str(exc)}
            row['symbol'] = symbol
            invalid = row.get('quote_details', {}).get('price_warning')
            row['position_details'] = stock_values(position, {} if invalid else quote)
            return row

        stocks: List[Dict] = []
        if equity_positions:
            max_workers = min(4, len(equity_positions))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_map = {executor.submit(_analyze_one, p): idx for idx, p in enumerate(equity_positions)}
                indexed = []
                for future in as_completed(future_map):
                    indexed.append((future_map[future], future.result()))
                stocks = [row for _, row in sorted(indexed, key=lambda x: x[0])]

        option_rows = [self.analyze_option_position(o) for o in options]
        check_collateral(positions, options, option_rows)
        summary = summarize(stocks, option_rows, self.fetcher)
        account_balance = reconcile_account_balance(
            portfolio_payload, assets_payload, stocks, option_rows
        )

        # Compute multi-window covariance, Euler risk contribution, VaR/CVaR, and stress tests
        holdings_usd = {
            s['symbol']: float(
                (s.get('position_details') or {}).get('market_value_usd')
                or (s.get('position_details') or {}).get('market_value')
                or 0.0
            )
            for s in stocks
            if ((s.get('position_details') or {}).get('market_value_usd')
                or (s.get('position_details') or {}).get('market_value')
                or 0.0) > 0
        }
        nav_usd = account_balance.get('net_assets_usd') or summary.get('priced_market_value') or 0.0
        kline_map: Dict[str, List[Dict]] = {}
        kline_syms = (list(holdings_usd) + (['SPY.US'] if holdings_usd else [])) if live_broker else []
        if kline_syms:
            with ThreadPoolExecutor(max_workers=min(4, len(kline_syms))) as executor:
                futs = {
                    executor.submit(self.fetcher.fetch_kline, sym, 365, 'day', self.cache): sym
                    for sym in kline_syms
                }
                for fut in as_completed(futs):
                    kline_map[futs[fut]] = fut.result() or []
        risk_decomposition = compute_risk_decomposition(
            holdings_usd,
            nav_usd,
            kline_map,
            benchmark_symbol='SPY.US',
            cash_usd=account_balance.get('total_cash_usd'),
        )
        return dict(
            analysis_date=datetime.now().isoformat(),
            positions=stocks,
            option_positions=option_rows,
            account_balance=account_balance,
            summary=summary,
            portfolio_risk=equity_risk(stocks),
            risk_decomposition=risk_decomposition,
            allocation=constrain_targets(stocks),
        )

    @staticmethod
    def format_portfolio_markdown(analysis: Dict) -> str:
        """Render a concise decision-grade Markdown summary for --portfolio."""
        if analysis.get('error'):
            return f"# Portfolio Analysis Error\n\n{analysis['error']}\n"
        bal = analysis.get('account_balance') or {}
        rd = analysis.get('risk_decomposition') or {}
        lines = [
            f"# 📊 Portfolio Risk & Holdings Review ({str(analysis.get('analysis_date', ''))[:16]})",
            "",
            "## Account Overview",
            f"- **Net Assets:** USD {bal['net_assets_usd']:,.2f}" if bal.get('net_assets_usd') is not None else "- **Net Assets:** N/A",
            f"- **Cash:** USD {bal['total_cash_usd']:,.2f} ({bal['cash_weight']*100:.1f}%)" if bal.get('total_cash_usd') is not None and bal.get('cash_weight') is not None else "- **Cash:** N/A",
            f"- **Risk Level / Margin Call:** {bal.get('risk_level', 'N/A')} / {bal.get('margin_call', 0)}",
            "",
            "## Equity Holdings",
            "| Symbol | Qty | Cost | Price | Market Value (USD) | P/L (%) | Capital Wt | 1Y Risk Contrib |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        w_primary = (rd.get('windows') or {}).get('252d') or (rd.get('windows') or {}).get('60d') or {}
        cap_w = w_primary.get('capital_weights') or {}
        rc_w = w_primary.get('risk_contribution') or {}
        for s in analysis.get('positions', []):
            sym = s.get('symbol', 'N/A')
            pd = s.get('position_details') or {}
            mv = pd.get('market_value_usd') or pd.get('market_value')
            pnl_pct = pd.get('pnl_percent')
            lines.append(
                f"| `{sym}` | {pd.get('quantity', '—')} | {pd.get('cost_price', '—')} | {pd.get('current_price', '—')} | "
                f"{f'{mv:,.2f}' if mv is not None else '—'} | {f'{pnl_pct:+.1f}%' if pnl_pct is not None else '—'} | "
                f"{f'{cap_w[sym]*100:.1f}%' if sym in cap_w else '—'} | {f'{rc_w[sym]*100:.1f}%' if sym in rc_w else '—'} |"
            )
        if analysis.get('option_positions'):
            lines.extend(["", "## Option Positions"])
            for o in analysis['option_positions']:
                mv = o.get('market_value') if o.get('market_value') is not None else o.get('inferred_market_value_usd')
                basis = o.get('valuation_basis', 'opra_quote')
                lines.append(f"- `{o.get('symbol')}`: est MV USD {mv:,.2f} ({basis})" if mv is not None else f"- `{o.get('symbol')}`: unpriced")
        if w_primary:
            lines.extend([
                "",
                f"## Quantitative Risk Decomposition ({w_primary['trading_days']}d: {w_primary['start_date']} .. {w_primary['end_date']})",
                f"- **Portfolio Annualized Vol:** {w_primary['portfolio_annualized_vol']*100:.1f}% (Benchmark {rd.get('benchmark')}: {w_primary['benchmark_annualized_vol']*100:.1f}%)" if w_primary.get('benchmark_annualized_vol') is not None else f"- **Portfolio Annualized Vol:** {w_primary['portfolio_annualized_vol']*100:.1f}%",
                f"- **Portfolio Beta:** {w_primary.get('portfolio_beta')}",
                f"- **Daily 95% VaR / CVaR:** {w_primary['daily_var_95_pct']*100:.2f}% (USD {w_primary['daily_var_95_usd']:+,.0f}) / {w_primary['daily_cvar_95_pct']*100:.2f}% (USD {w_primary['daily_cvar_95_usd']:+,.0f})",
                f"- **Static Window MDD:** {w_primary['static_window_mdd']*100:.1f}%",
            ])
        if rd.get('warnings'):
            lines.extend(["", "## Risk Warnings"])
            lines.extend(f"- {w}" for w in rd['warnings'])
        if rd.get('stress_tests'):
            lines.extend([
                "",
                "## Scenario Stress Tests",
                "| Scenario | Projected NAV (USD) | P/L (USD) | P/L (%) |",
                "|---|---:|---:|---:|",
            ])
            for st in rd['stress_tests']:
                lines.append(
                    f"| {st['scenario']} | {st['projected_nav_usd']:,.2f} | {st['pnl_usd']:+,.2f} | {st['pnl_pct']:+.1f}% |"
                )
        return "\n".join(lines) + "\n"

    _calculate_portfolio_risk = staticmethod(equity_risk)

    def generate_watchlist_report(self, symbols: List[str], format: str = 'markdown') -> str:
        """Generate watchlist analysis report"""
        print("\n" + "="*60)
        print("WATCHLIST ANALYSIS")
        print("="*60 + "\n")

        # Fetch market sentiment
        markets = [s.rsplit('.', 1)[-1] for s in symbols]
        market = max(dict.fromkeys(markets), key=markets.count) if markets else 'US'
        for exchange in set(markets):
            self.market_snapshot(exchange)
        if 'US' in markets and 'US' not in self.benchmarks:
            rows = self.fetcher.fetch_kline('SPY.US', days=365)
            self.benchmarks['US'] = {r['time'][:10]: number(r['close']) for r in rows if r.get('time')}
        market_sentiment = dict(self.market_snapshot(market)[0], market=market)

        # Batch quote fetch keeps the watchlist path responsive and still lets
        # each symbol run full k-line, financial, valuation, and scoring logic.
        batch_quotes = self.fetcher.fetch_batch_quotes(symbols, self.cache)

        # Analyze each symbol
        analyses = []
        max_workers = min(2, max(1, len(symbols)))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(
                    self.analyze_symbol,
                    symbol,
                    True,
                    batch_quotes.get(symbol),
                ): symbol
                for symbol in symbols
            }
            for future in as_completed(futures):
                symbol = futures[future]
                try:
                    analysis = future.result()
                    analyses.append(analysis)
                except Exception as e:
                    analyses.append({'symbol': symbol, 'error': str(e)})
                    print(f"Error analyzing {symbol}: {e}")

        order = {symbol: idx for idx, symbol in enumerate(symbols)}
        analyses.sort(key=lambda a: order.get(a.get('symbol', ''), len(symbols)))

        allocation = constrain_targets(analyses)
        self.all_failed = bool(analyses) and all('error' in r for r in analyses)
        if format == 'json':
            return json.dumps({'market': market_sentiment, 'analyses': analyses, 'allocation': allocation}, indent=2, default=str, allow_nan=False)
        report = self._format_watchlist_report(analyses, market_sentiment)
        report += f"\n模型分配合计 {allocation['proposed_exposure']:.1%}，尚未核对账户现金和已有持仓。\n"

        return report

    def _format_watchlist_report(self, analyses: List[Dict], market_sentiment: Dict) -> str:
        """Format watchlist analysis as markdown report"""
        report_date = datetime.now().strftime('%Y-%m-%d')

        md = f"""# 📊 Stock Analysis Watchlist Report
Date: {report_date}

## Market Overview ({market_sentiment.get('market', 'N/A')})
- **Market Sentiment:** {market_sentiment.get('sentiment', 'N/A')}
- **Market Temperature:** {market_sentiment.get('temperature', 'N/A')}
- **Market Valuation:** {market_sentiment.get('valuation', 'N/A')}

## Watchlist Summary

| Symbol | Price | Change | Score | Recommendation | Risk Level |
|--------|-------|--------|-------|----------------|------------|
"""

        for analysis in analyses:
            symbol = analysis.get('symbol', 'N/A')
            if analysis.get('error'):
                md += f"| {symbol} | N/A | N/A | N/A | 数据不可用 | N/A |\n"
                continue
            quote = analysis.get('quote_details', {})
            overall = analysis.get('overall_assessment', {})
            risk = analysis.get('risk_analysis', {})

            price = quote.get('current_price', 'N/A')
            # Handle None or string values for change_rate
            change_raw = quote.get('change_rate')
            try:
                change = f"{float(change_raw):+.2f}%"
            except (ValueError, TypeError):
                change = "N/A"

            score = overall.get('overall_score', 50)
            recommendation = overall.get('decision_label') or self._decision_label(overall.get('recommendation', 'HOLD'))
            risk_level = risk.get('risk_score', 50)

            risk_label = 'Low' if risk_level < 40 else 'Medium' if risk_level < 60 else 'High'

            # Format price
            if price == 'N/A' or price is None:
                price_str = 'N/A'
            else:
                try:
                    price_str = f"{float(price):.2f}"
                except (ValueError, TypeError):
                    price_str = str(price)

            currency = MARKET_CURRENCIES.get(symbol.rsplit('.', 1)[-1], '')
            md += f"| {symbol} | {currency} {price_str} | {change} | {score:.1f}/100 | {recommendation} | {risk_label} |\n"

        md += "\n---\n\n## Detailed Analysis\n\n"

        for analysis in analyses:
            symbol = analysis.get('symbol', 'N/A')
            md += f"### {symbol}\n\n"

            if analysis.get('error'):
                md += f"数据不可用 · {analysis['error']}\n\n"
                continue
            # Overall assessment
            overall = analysis.get('overall_assessment', {})
            md += f"**Action:** {overall.get('decision_label') or self._decision_label(overall.get('recommendation', 'N/A'))} "
            md += f"({overall.get('confidence', 'N/A')} confidence)\n\n"
            md += f"**Model Signal:** {overall.get('model_signal') or overall.get('recommendation', 'N/A')}\n\n"

            gate = overall.get('data_quality_gate', {})
            if gate and not gate.get('is_clean', True):
                md += "**Data Quality:** Incomplete fundamentals; aggressive entries are capped.\n"
                for warning in gate.get('warnings', [])[:2]:
                    md += f"- {warning}\n"
                md += "\n"
            md += f"**Overall Score:** {overall.get('overall_score', 50):.1f}/100\n\n"

            # Score breakdown
            breakdown = overall.get('score_breakdown', {})
            md += "**Score Breakdown:**\n"
            md += f"- Risk: {breakdown.get('risk_score', 50):.1f}/100\n"
            md += f"- Valuation: {breakdown.get('valuation_score', 50):.1f}/100\n"
            md += f"- Technical: {breakdown.get('technical_score', 50):.1f}/100\n"
            md += f"- Factor: {breakdown.get('factor_score', 50):.1f}/100\n\n"

            # Risk analysis
            risk = analysis.get('risk_analysis', {})
            md += "**Risk Metrics:**\n"

            # Helper function to format numeric values
            def format_value(value, format_spec=':.2f', default='N/A'):
                if value is None or value == 'N/A':
                    return default
                try:
                    spec = format_spec.lstrip(':')
                    suffix = next((x for x in ('/100', 'x') if spec.endswith(x)), '')
                    return format(float(value), spec.removesuffix(suffix)) + suffix
                except (ValueError, TypeError):
                    return default

            sharpe = risk.get('sharpe_ratio')
            md += f"- Sharpe Ratio: {format_value(sharpe, ':.2f')}\n"

            max_dd = risk.get('max_drawdown')
            md += f"- Max Drawdown: {format_value(max_dd, ':.2%')}\n"

            vol = risk.get('historical_volatility')
            md += f"- Historical Volatility: {format_value(vol, ':.2%')}\n"

            risk_score = risk.get('risk_score', 50)
            md += f"- Risk Score: {format_value(risk_score, ':.1f/100', '50.0/100')}\n\n"

            # Valuation analysis
            valuation = analysis.get('valuation_analysis', {})
            md += "**Valuation:**\n"

            pe = valuation.get('pe_ratio')
            md += f"- P/E Ratio: {format_value(pe, ':.2fx', 'N/A')}\n"

            val_score = valuation.get('valuation_score', 50)
            md += f"- Valuation Score: {format_value(val_score, ':.1f/100', '50.0/100')}\n"
            md += f"- Attractiveness: {valuation.get('valuation_attractiveness', 'N/A')}\n\n"

            # Technical signals
            tech = analysis.get('technical_analysis', {})
            md += "**Technical Signals:**\n"
            if tech.get('rsi'):
                latest_rsi = tech['rsi'][-1] if tech['rsi'] else None
                if latest_rsi:
                    md += f"- RSI: {latest_rsi:.1f}\n"
            if tech.get('technical_score'):
                md += f"- Technical Score: {tech['technical_score']:.1f}/100\n"
            md += "\n"

            # Factor analysis
            factor = analysis.get('factor_analysis', {})
            md += "**Factor Scores:**\n"
            for factor_name, factor_data in factor.get('factor_scores', {}).items():
                score = factor_data.get('score', 50)
                md += f"- {factor_name.title()}: {score:.1f}/100\n"
            md += f"- Composite: {factor.get('composite_score', 50):.1f}/100\n\n"

            md += "---\n\n"

        # Add recommendations
        md += "## Top Recommendations\n\n"

        # Sort by overall score
        sorted_analyses = sorted(analyses, key=lambda x: x.get('overall_assessment', {}).get('overall_score', 0), reverse=True)

        # Top buy candidates
        buy_candidates = [a for a in sorted_analyses if 'BUY' in a.get('overall_assessment', {}).get('recommendation', '')]

        if buy_candidates:
            md += "### 📈 Strong Buy Candidates\n\n"
            for i, analysis in enumerate(buy_candidates[:3], 1):
                symbol = analysis.get('symbol', 'N/A')
                score = analysis.get('overall_assessment', {}).get('overall_score', 0)
                valuation = analysis.get('valuation_analysis', {}).get('valuation_attractiveness', 'N/A')
                md += f"{i}. **{symbol}** (Score: {score:.1f}/100)\n"
                md += f"   - Valuation: {valuation}\n"
                md += f"   - Risk: {analysis.get('risk_analysis', {}).get('risk_score', 50):.1f}/100\n\n"

        # Risk warnings
        high_risk = [a for a in sorted_analyses if a.get('risk_analysis', {}).get('risk_score', 0) > 60]
        if high_risk:
            md += "### ⚠️ High Risk Positions\n\n"
            for analysis in high_risk:
                symbol = analysis.get('symbol', 'N/A')
                risk_score = analysis.get('risk_analysis', {}).get('risk_score', 0)
                max_dd = analysis.get('risk_analysis', {}).get('max_drawdown', 0)
                md += f"- **{symbol}** (Risk Score: {risk_score:.1f}/100, Max DD: {max_dd:.2%})\n"
            md += "\n"

        md += """---

**Disclaimer:** This report is generated automatically for informational purposes only.
Always conduct your own research and consult with a financial advisor before making investment decisions.
"""

        return md

    def save_report(self, report: str, output_path: str):
        """Save report to file"""
        output_file = Path(output_path)
        output_file.parent.mkdir(parents=True, exist_ok=True)

        with open(output_file, 'w', encoding='utf-8') as f:
            f.write(report)

        print(f"\nReport saved to: {output_file}")


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(description='Comprehensive Stock Analysis Tool')
    parser.add_argument('symbols', nargs='*', help='Stock symbols to analyze (e.g., AAPL.US NVDA.US)')
    parser.add_argument('--portfolio', action='store_true', help='Analyze portfolio positions')
    parser.add_argument('--watchlist', action='store_true', help='Analyze default watchlist')
    parser.add_argument('--output', '-o', help='Output file path for report')
    parser.add_argument('--format', choices=['markdown', 'json'], default='markdown', help='Output format')

    args = parser.parse_args()

    analysis = {}
    with redirect_stdout(sys.stderr) if args.format == 'json' else nullcontext():
        analyzer = StockAnalyzer()

        if args.portfolio:
            # Analyze portfolio
            analysis = analyzer.analyze_portfolio()
            if args.format == 'json':
                report = json.dumps(analysis, indent=2, default=str, allow_nan=False)
            else:
                report = analyzer.format_portfolio_markdown(analysis)

        elif args.watchlist:
            # Analyze default watchlist from references/watchlist.json
            watchlist = load_watchlist()
            report = analyzer.generate_watchlist_report(watchlist, args.format)

        elif args.symbols:
            # Analyze specified symbols
            if len(args.symbols) == 1:
                analysis = analyzer.analyze_symbol(args.symbols[0])
                report = analyzer.engine.generate_report(analysis, format=args.format)
            else:
                report = analyzer.generate_watchlist_report(args.symbols, args.format)

        else:
            # Default: show help
            parser.print_help()
            return

    # Output report
    if args.output:
        analyzer.save_report(report, args.output)
    elif args.format == "json":
        print(report)
    else:
        print("\n" + "="*60)
        print("ANALYSIS REPORT")
        print("="*60 + "\n")
        print(report)
    if analysis.get('error') or getattr(analyzer, 'all_failed', False):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
