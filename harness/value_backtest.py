#!/usr/bin/env python3
"""Measure forward returns of dated US equity valuation calls versus SPY."""
import argparse
import calendar
import csv
import math
from statistics import mean
import json
import sys
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.analyze import LongbridgeDataFetcher
from harness.valuation_history import HISTORY, MARKET_TIME, write_json


def add_months(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


@lru_cache(maxsize=1024)
def closes(symbol, start, end):
    output = LongbridgeDataFetcher.run_command([
        'longbridge', 'kline', 'history', symbol, '--period', 'day', '--session', 'intraday',
        '--adjust', 'forward', '--start', start.isoformat(), '--end', end.isoformat(), '--format', 'json',
    ])
    if not output:
        return {}
    rows = json.loads(output)
    return {date.fromisoformat(r['time'][:10]): float(r['close']) for r in rows if float(r['close']) > 0}


def evaluate(reports, as_of, prices=closes, return_basis=None, *, reviewed=False):
    """Keep one observation per price session and NY information day."""
    def signal_time(report):
        stamp = datetime.fromisoformat(report['assessment_date'])
        if reviewed and report.get('reviewed_at'):
            stamp = max(stamp, datetime.fromisoformat(report['reviewed_at']))
        return stamp

    observations = {}
    seen = set()
    for report in sorted(reports, key=signal_time):
        day = signal_time(report).astimezone(MARKET_TIME).date()
        if day > as_of:
            continue
        for row in report['watchlist_assessments']:
            if reviewed:
                gate = row.get('research_gate') or {}
                if (not report.get('reviewed_at') or gate.get('as_of') != report['reviewed_at']
                        or gate.get('state') != 'available' or gate.get('pending') != [] or gate.get('gaps') != []
                        or report.get('price_date') != day.isoformat()):
                    continue
            if row['symbol'].endswith('.US') and row.get('core_value') is not None:
                key = (report.get('engine_version'), report.get('price_date') or day.isoformat(), row['symbol'])
                if key in seen:
                    continue
                seen.add(key)
                observations.setdefault((report.get('engine_version'), day, row['symbol']), row)

    def window(symbol, start):
        return prices(symbol, start, min(as_of, start + timedelta(days=7)))

    outcomes = []
    for (version, day, symbol), row in observations.items():
        for months in (6, 12, 24):
            item = dict(engine_version=version, signal_date=day.isoformat(), symbol=symbol, months=months,
                        signal=row['status'], action=row.get('action'))
            outcomes.append(item)
            start = day + timedelta(days=1)
            if add_months(start, months) > as_of:
                item['status'] = 'pending'
                continue
            entry = min(window('SPY.US', start), default=None)
            if entry is None:
                item['status'] = 'missing_benchmark'
                continue
            target = add_months(entry, months)
            if target > as_of:
                item['status'] = 'pending'
                continue
            benchmark_exit = window('SPY.US', target)
            end = min(benchmark_exit, default=None)
            if end is None:
                item['status'] = 'pending' if as_of < target + timedelta(days=7) else 'missing_benchmark'
                continue
            stock_entry, stock_exit = window(symbol, start).get(entry), window(symbol, target).get(end)
            if not stock_entry or not stock_exit:
                item['status'] = 'missing_stock_prices'
                continue
            stock_return = stock_exit / stock_entry - 1
            benchmark_return = benchmark_exit[end] / window('SPY.US', start)[entry] - 1
            item.update(status='measured', entry=entry.isoformat(), exit=end.isoformat(),
                        stock_return=stock_return, benchmark_return=benchmark_return,
                        excess_return=stock_return - benchmark_return)
    groups = {}
    for item in outcomes:
        if item['status'] == 'measured':
            key = (item['engine_version'], item['months'], item['signal'])
            groups.setdefault(key, []).append(item['excess_return'])
    summaries = [dict(engine_version=k[0], months=k[1], signal=k[2], count=len(v),
                      mean_excess_return=mean(v)) for k, v in groups.items()]
    return dict(as_of=as_of.isoformat(), benchmark='SPY.US', observations=len(observations),
                sample='reviewed_closes' if reviewed else 'raw_valuation',
                by_signal=summaries,
                return_basis=return_basis or 'Longbridge forward-adjusted close to close; dividend reinvestment unverified',
                outcomes=outcomes)


def total_return_reader(path):
    """Read provider total-return indices (including reinvested dividends) on actual session dates."""
    table = {}
    with path.open(newline='') as stream:
        for row in csv.DictReader(stream):
            series = table.setdefault(row['symbol'], {})
            day, value = date.fromisoformat(row['date']), float(row['total_return_index'])
            if day in series or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid or duplicate total-return index for {row['symbol']} on {day}")
            series[day] = value

    def prices(symbol, start, end):
        return {d: v for d, v in table.get(symbol, {}).items() if start <= d <= end}
    return prices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of', type=date.fromisoformat,
                        default=datetime.now(MARKET_TIME).date())
    parser.add_argument('--output', type=Path)
    parser.add_argument('--total-return-csv', type=Path, help='date,symbol,total_return_index (include SPY.US)')
    parser.add_argument('--engine-version', help='Restrict observations to an archived model version')
    parser.add_argument('--reviewed', action='store_true', help='Only same-day research closes passing the review gates')
    args = parser.parse_args()
    # The latest partial session cannot supply a realized closing price.
    now = datetime.now(MARKET_TIME)
    if args.as_of > now.date():
        parser.error('as-of cannot be in the future')
    reader = total_return_reader(args.total_return_csv) if args.total_return_csv else closes

    def completed_prices(symbol, start, end):
        cutoff = now.date() - timedelta(days=1) if now.hour < 16 else now.date()
        return reader(symbol, start, min(end, cutoff)) if start <= cutoff else {}
    reports = (json.loads(p.read_text()) for p in HISTORY.glob('*/*.json'))
    if args.engine_version:
        reports = (r for r in reports if r.get('engine_version') == args.engine_version)
    basis = f'Total-return indices from {args.total_return_csv}' if args.total_return_csv else None
    result = evaluate(reports, args.as_of, completed_prices, basis, reviewed=args.reviewed)
    prefix = 'reviewed' if args.reviewed else 'valuation'
    path = args.output or HISTORY.parent / 'backtests' / f'{prefix}-horizons-{args.as_of}.json'
    write_json(path, result)
    print(f"{result['observations']} dated stock valuations; "
          f"{sum(o['status'] == 'measured' for o in result['outcomes'])} matured returns. {path}")


if __name__ == '__main__':
    main()
