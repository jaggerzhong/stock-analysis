"""Normalize Longbridge CLI values and alternate financial statement responses."""

import json
import math
import re
from datetime import date, datetime, timezone

MARKET_CURRENCIES = {'US': 'USD', 'HK': 'HKD', 'SH': 'CNY', 'SZ': 'CNY', 'SG': 'SGD'}
STATEMENT_FIELDS = {
    'CF': {'cash_oper': 'NetOperateCashFlow', 'capex': 'CapEx'},
    'IS': {'total_rev': 'OperatingRevenue', 'ni_company': 'NetProfit', 'oper_inc': 'OperatingIncome'},
    'BS': {'total_assets': 'TotalAssets', 'total_liab': 'TotalLiability', 'cash_st_invest': 'CashSTInvest'},
}


def number(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (ValueError, TypeError, OverflowError):
        return None


def parse_cli_json(output):
    """Parse JSON from Longbridge CLI stdout even if an update notice is appended."""
    text = (output or '').strip()
    if not text:
        raise ValueError('Empty CLI output')
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for index, ch in enumerate(text):
        if ch in ('[', '{'):
            try:
                value, _ = decoder.raw_decode(text, index)
                return value
            except ValueError:
                continue
    raise ValueError('No valid JSON payload in CLI output')


def cli_error(output):
    for line in reversed((output or '').splitlines()):
        if not line.lstrip().startswith('{'):
            continue
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        error = payload.get('error') if isinstance(payload, dict) else None
        if isinstance(error, dict):
            return error
    return {}


def error_code(output):
    error = cli_error(output)
    if error.get('code') is not None:
        return str(error['code'])
    match = re.search(r'\bcode\s*[=( ]\s*(\d+)\b', error.get('message') or output or '')
    return match[1] if match else None


def merge_statement(raw, payload, kind, report, currency, as_of):
    """Fill missing comparable fields. Absent quarters remain absent."""
    source = payload.get('list')
    if not currency or payload.get('currency') != currency or payload.get('report') != report or not isinstance(source, list):
        return []
    mapping = STATEMENT_FIELDS[kind]
    pattern = r'Q[1-4] \d{4}' if report == 'qf' else r'FY \d{4}'
    observations = {}
    seen = set()
    for row in source:
        period = row.get('report_txt', '')
        if not re.fullmatch(pattern, period):
            continue
        try:
            ending = date.fromisoformat(row['fp_end'])
            disclosed = date.fromisoformat(row['rpt_date'])
        except (TypeError, ValueError, KeyError):
            continue
        if not ending <= disclosed <= as_of:
            continue
        if period in seen:
            return []
        seen.add(period)
        for item in row.get('fields', []):
            field, amount = mapping.get(item.get('field')), number(item.get('value'))
            if field and amount is not None:
                observations.setdefault(field, {})[period] = (ending, disclosed, amount)
    if not observations:
        return []

    statements = raw.setdefault('list', {})
    statement = statements.get(kind) or {'indicators': []}
    accounts = {a['field']: a for group in statement['indicators'] for a in group.get('accounts', [])}
    additions = []
    provenance = []
    for field, by_period in observations.items():
        account = accounts.get(field)
        if account:
            raw_currency = re.search(r'\(([A-Z]{3})\)', account.get('name', ''))
            if not raw_currency or raw_currency[1] != currency:
                continue
        existing = {v.get('period'): v for v in account.get('values', [])} if account else {}

        def conflicts(period, ending, amount):
            row = existing.get(period, {})
            value = number(row.get('value'))
            if value is not None and not math.isclose(value, amount, rel_tol=1e-6, abs_tol=1):
                return True
            if row.get('fp_end'):
                primary_end = datetime.fromtimestamp(int(row['fp_end']), timezone.utc).date()
                return abs((primary_end - ending).days) > 1
            return False

        try:
            if any(conflicts(p, end, value) for p, (end, _, value) in by_period.items()):
                continue
        except (ValueError, TypeError, OSError, OverflowError):
            continue
        if not account:
            account = {'field': field, 'name': f'{field}({currency})'}
            additions.append(account)
        for period, (ending, disclosed, value) in by_period.items():
            if period in existing and number(existing[period].get('value')) is not None:
                continue
            existing[period] = {'period': period, 'year': int(period[-4:]), 'value': value,
                                'fp_end': str(int(datetime.combine(ending, datetime.min.time(), timezone.utc).timestamp()))}
            provenance.append({'source': 'financial-statement', 'statement': kind, 'field': field,
                               'period': period, 'currency': currency, 'period_end': ending.isoformat(),
                               'reported_on': disclosed.isoformat()})
        account['values'] = sorted(existing.values(), key=lambda row: (row['period'][-4:], row['period'][:2]), reverse=True)
    if additions:
        statement['indicators'].append({'accounts': additions})
        statements[kind] = statement
    return provenance


def reconcile_sec_flows(result, symbol, as_of, records):
    """Bridge FY + current YTD - prior YTD on the same consolidated SEC basis."""
    if not symbol.endswith('.US') or result.get('statement_currency') != 'USD':
        return
    matches = [r for r in records if r['symbol'] == symbol and r['period'] == result['latest_period']
               and date.fromisoformat(r['verified_on']) <= as_of]
    if not matches:
        return
    record = max(matches, key=lambda r: r['verified_on'])
    if not all(record[k].startswith('https://www.sec.gov/Archives/') for k in ('annual_source', 'interim_source')):
        return
    def bridge(values):
        annual, current, prior = values
        return (annual + current - prior) * 1_000_000
    operating = bridge(record['operating_usd_millions'])
    capex = bridge(record['capex_usd_millions'])
    if capex < 0 or not math.isfinite(operating - capex):
        return
    existing = result['ttm_data']['free_cash_flow']
    result['sec_reconciliation'] = dict(record, provider_fcf=existing, sec_fcf=operating-capex)
    if existing is not None and not math.isclose(existing, operating-capex, abs_tol=2e6, rel_tol=.005):
        result['currency_warnings'].append('SEC and provider FCF differ. Review cash expenditure definitions.')
        return
    result['cash_components'] = dict(operating=operating, capex=capex, source='SEC FY + YTD - prior YTD')
    result['ttm_data']['free_cash_flow'] = operating - capex
