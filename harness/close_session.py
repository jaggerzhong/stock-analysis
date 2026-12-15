"""Select a completed US regular session and fetch its closing prices."""

import argparse
import json
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis.analyze import LongbridgeDataFetcher
from analysis.sessions import calendar
from analysis.longbridge_data import number
from harness.valuation_history import MARKET_TIME, write_json


def read_command(*args):
    output = LongbridgeDataFetcher.run_command(['longbridge', *args, '--format', 'json'])
    try:
        return json.loads(output or 'null')
    except ValueError:
        return None


def completed_session(calendar, now):
    regular = {date.fromisoformat(day): time(16) for day in calendar['trading_days']}
    early = {date.fromisoformat(day): time(13) for day in calendar['half_trading_days']}
    eastern_now = now.astimezone(MARKET_TIME)
    closes = [datetime.combine(day, at, MARKET_TIME) for day, at in {**regular, **early}.items()]
    return max((close for close in closes if close <= eastern_now), default=None)


def latest_close(now=None):
    now = now or datetime.now(MARKET_TIME)
    today = now.astimezone(MARKET_TIME).date()
    calendar = read_command('trading', 'days', 'US', '--start', str(today - timedelta(days=10)), '--end', str(today))
    if not isinstance(calendar, dict) or not {'trading_days', 'half_trading_days'} <= calendar.keys():
        raise ValueError('US exchange calendar is unavailable')
    try:
        close = completed_session(calendar, now)
    except (ValueError, TypeError) as exc:
        raise ValueError('US exchange calendar contains invalid dates') from exc
    if close is None:
        raise ValueError('US exchange calendar contains no completed session')
    return close


def candles(symbol, day, adjust):
    return read_command('kline', 'history', symbol, '--period', 'day', '--session', 'intraday',
                        '--adjust', adjust, '--start', str(day - timedelta(days=10)), '--end', str(day))


def closing_quote(symbol, day):
    raw = candles(symbol, day, 'none')
    adjusted = candles(symbol, day, 'forward')
    if not isinstance(raw, list):
        return None
    if not isinstance(adjusted, list):
        adjusted = []
    rows = {r['time'][:10]: r for r in raw}
    comparable = {r['time'][:10]: r for r in adjusted}
    session = str(day)
    current = rows.get(session, {})
    previous_day = max((d for d in calendar('US', day) if d < day), default=None)
    earlier = str(previous_day)
    last = number(current.get('close'))
    current_adjusted = number(comparable.get(session, {}).get('close'))
    prior_adjusted = number(comparable.get(earlier, {}).get('close'))
    if last is None or last <= 0:
        return None
    if earlier not in rows or not all(value is not None and value > 0 for value in (current_adjusted, prior_adjusted)):
        return {**current, 'symbol': symbol, 'last': last, 'prev_close': None,
                'change_value': None, 'change_percentage': None, 'price_date': session,
                'price_source': 'regular_session_close', 'warning': 'Missing comparable previous session'}
    previous = prior_adjusted * (last / current_adjusted)
    return {**current, 'symbol': symbol, 'last': last, 'prev_close': previous, 'prev_price_date': earlier,
            'change_value': last - previous, 'change_percentage': (last / previous - 1) * 100,
            'price_date': session, 'price_source': 'regular_session_close'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--price-date', type=date.fromisoformat)
    parser.add_argument('symbols', nargs='*')
    args = parser.parse_args()
    try:
        close = latest_close()
        if not args.output:
            print(close.isoformat())
            return
        day = args.price_date or close.date()
        if day != close.date():
            raise ValueError(f'Requested session {day} differs from latest completed session {close.date()}')
        rows = [row for symbol in dict.fromkeys(args.symbols) if (row := closing_quote(symbol, day))]
        write_json(args.output, rows)
        if len(rows) != len(set(args.symbols)):
            missing = sorted(set(args.symbols) - {row['symbol'] for row in rows})
            parser.exit(1, f'Missing {close.date()} regular-session close: {", ".join(missing)}\n')
    except ValueError as exc:
        parser.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
