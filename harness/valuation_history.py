"""Immutable research vintages. Dates are information dates in New York."""
import math
import statistics
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from harness.valuation_continuity import compare_previous


MARKET_TIME = ZoneInfo('America/New_York')
HISTORY = Path(__file__).parent / 'data' / 'valuation-history'


def write_json(path, data, immutable=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
        try:
            json.dump(data, tmp, indent=2, ensure_ascii=False, allow_nan=False)
            tmp.flush()
            if immutable:
                os.link(tmp.name, path)
            else:
                os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def monthly_cape_history(root, before_month):
    """Latest eligible point-in-time CAPE per prior month and symbol (five-year window)."""
    cutoff = datetime.strptime(before_month, '%Y-%m')
    earliest = cutoff.replace(year=cutoff.year - 5).strftime('%Y-%m')
    result = {}
    for path in sorted(root.glob('*/*.json'), reverse=True):
        month = path.parent.name[:7]
        if not earliest <= month < before_month:
            continue
        report = json.loads(path.read_text())
        for row in report.get('watchlist_assessments', []):
            inputs = row.get('inputs') or {}
            eps = inputs.get('real_eps_history') or []
            price = row.get('current_price')
            if (str(row.get('price_date'))[:7] != month or inputs.get('cape_input_gap')
                    or not isinstance(eps, list) or len(eps) != 10
                    or not all(type(v) in (int, float) and math.isfinite(v) for v in [price, *eps])
                    or price <= 0):
                continue
            halves = statistics.mean(eps[:5]), statistics.mean(eps[5:])
            if min(halves) <= 0 or max(halves) > 2 * min(halves):
                continue
            ratio = price / statistics.mean(eps)
            if ratio > 0 and math.isfinite(ratio):
                result.setdefault(row['symbol'], {}).setdefault(month, ratio)
    return result


def vintage(root, date, symbols):
    """Return a single complete vintage. Never mix rows captured at different times."""
    if datetime.strptime(date, '%Y-%m-%d').date().isoformat() != date:
        raise ValueError('Expected YYYY-MM-DD')
    for path in sorted((root / date).glob('*.json'), reverse=True):
        report = json.loads(path.read_text())
        rows = {row['symbol']: row for row in report['watchlist_assessments']}
        if symbols is None:
            return report
        skipped = set(report.get('skipped_symbols', []))
        if set(symbols) <= rows.keys() | skipped:
            return dict(report, requested_symbols=symbols, skipped_symbols=[s for s in symbols if s in skipped],
                        watchlist_assessments=[rows[s] for s in symbols if s in rows])
    raise ValueError(f'No archived point-in-time valuation for {date} covering {symbols}')


def research_revision(old, new):
    """Compare matching forward EPS periods when split evidence permits it."""
    before, after = (row.get('research_evidence') or {} for row in (old, new))
    if not before.get('forward_eps') or not after.get('forward_eps'):
        return None
    if 'stock_splits' not in before or 'stock_splits' not in after:
        return {'status': 'split_history_unavailable'}
    prior_day = (old.get('price_date') or '').replace('-', '')
    current_day = (new.get('price_date') or '').replace('-', '')
    if not prior_day or not current_day:
        return {'status': 'price_date_unavailable'}
    splits = [event for event in after['stock_splits'] if prior_day < str(event.get('date')) <= current_day]
    if splits:
        return {'status': 'check_split_basis', 'splits': splits}

    def key(row):
        return tuple(row.get(field) for field in ('fiscal_year', 'fiscal_period', 'report_type', 'currency', 'basis'))

    baselines = {key(row): row['estimate'] for row in before['forward_eps']}
    comparisons = [dict(row, previous=baselines[key(row)], change=round(row['estimate'] - baselines[key(row)], 8))
                   for row in after['forward_eps'] if all(key(row)) and key(row) in baselines]
    return {'status': 'matched_periods' if comparisons else 'no_matching_period', 'forward_eps': comparisons}


def compare_and_archive(report, root=HISTORY):
    annotate_revisions(report, root)
    instant = datetime.fromisoformat(report['assessment_date']).astimezone(MARKET_TIME)
    write_json(root / report['date'] / (instant.strftime('%H%M%S-%f') + '.json'), report, immutable=True)


def annotate_revisions(report, root=HISTORY):
    """Check version continuity before selecting the one immutable report to publish."""
    instant = datetime.fromisoformat(report['assessment_date']).astimezone(MARKET_TIME)
    date = instant.date().isoformat()
    if report['date'] != date:
        raise ValueError('Capture crossed the information-date boundary. Retry the live run.')
    remaining = {r['symbol']: r for r in report['watchlist_assessments']}
    baseline_pending = {s: r['continuity'] for s, r in remaining.items()
                        if (r.get('continuity') or {}).get('reference')}
    research_pending = {symbol: row for symbol, row in remaining.items()
                        if (row.get('research_evidence') or {}).get('forward_eps')}
    for path in sorted(root.glob('*/*.json'), reverse=True):
        if not remaining and not research_pending and not baseline_pending:
            break
        prior = json.loads(path.read_text())
        if datetime.fromisoformat(prior['assessment_date']) >= instant:
            continue
        for old in prior['watchlist_assessments']:
            if (old.get('continuity') or {}).get('reference'):
                current = baseline_pending.pop(old['symbol'], None)
                if current is not None:
                    compare_previous(current, old['continuity'], prior['assessment_date'])
            row = remaining.pop(old['symbol'], None)
            if row is not None:
                before, after = old.get('inputs', {}), row.get('inputs', {})
                old_multiple = (old.get('models') or {}).get('multiple') or {}
                new_multiple = (row.get('models') or {}).get('multiple') or {}
                row['revision'] = {
                    'changed_multiple_assumptions': {
                        k: [old_multiple.get(k), new_multiple.get(k)]
                        for k in ('pe_median', 'pe_current', 'core_value_method', 'effective_growth_premium',
                                  'effective_moat_premium') if old_multiple.get(k) != new_multiple.get(k)},
                    'previous_financial_period': old.get('financial_period'),
                    'previous_price_date': old.get('price_date'),
                    'previous_as_of': prior['assessment_date'],
                    'previous_source': old.get('core_value_source'),
                    'previous_range': old.get('valuation_range', {}),
                    'changed_inputs': {k: [before.get(k), after.get(k)] for k in before.keys() | after.keys()
                                       if before.get(k) != after.get(k)},
                    'previous_models': old.get('candidate_values'),
                    'previous_engine_version': prior.get('engine_version'),
                    'previous_research_scenarios': old.get('research_scenarios', []),
                }
            target = research_pending.get(old['symbol'])
            if target is not None:
                change = research_revision(old, target)
                if change is not None:
                    target['revision']['forecast_revision'] = dict(change, previous_as_of=prior['assessment_date'])
                    research_pending.pop(old['symbol'])


def scenario_values(entries, symbol, date):
    result = []
    for entry in entries:
        if entry['symbol'] != symbol or not entry['as_of'] <= date <= entry['valid_until']:
            continue
        if not all(entry.get(k) for k in ('name', 'source', 'fiscal_period', 'eps_basis', 'currency', 'author')):
            raise ValueError(f'Incomplete research scenario for {symbol}')
        eps, pe = entry['eps'], entry['multiple']
        if len(eps) != 2 or len(pe) != 2 or not 0 < eps[0] <= eps[1] or not 0 < pe[0] <= pe[1]:
            raise ValueError(f'Invalid EPS or multiple interval for {symbol}')
        result.append(dict(entry, lower=round(eps[0]*pe[0], 2), upper=round(eps[1]*pe[1], 2)))
    return result
