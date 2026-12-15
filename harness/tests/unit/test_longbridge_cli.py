from datetime import date, datetime, timezone
import json

import pytest

from analysis.analyze import LongbridgeDataFetcher, StockAnalyzer
from analysis.engine import OptionAnalyzer, OptionPosition
from analysis.longbridge_data import merge_statement
from harness import close_session, generate_valuation, research_inputs
from harness.reliability_cockpit import classify_failure


def test_us_session_calendar_holiday_and_early_close():
    calendar = {'trading_days': ['2026-11-25', '2026-11-30'], 'half_trading_days': ['2026-11-27']}
    before = datetime.fromisoformat('2026-11-27T17:59:59+00:00')
    after = datetime.fromisoformat('2026-11-27T18:00:00+00:00')
    assert close_session.completed_session(calendar, before).isoformat() == '2026-11-25T16:00:00-05:00'
    assert close_session.completed_session(calendar, after).isoformat() == '2026-11-27T13:00:00-05:00'


def test_closing_quote_keeps_raw_close_and_comparable_previous(monkeypatch):
    monkeypatch.setattr(close_session, 'calendar', lambda market, day: {date(2026, 11, 19): False})
    def candles(symbol, day, adjust):
        previous = '800' if adjust == 'none' else '100'
        return [{'time': '2026-11-19T05:00:00Z', 'close': previous},
                {'time': '2026-11-20T05:00:00Z', 'close': '105'}]

    monkeypatch.setattr(close_session, 'candles', candles)
    quote = close_session.closing_quote('SNDK.US', date(2026, 11, 20))
    assert quote['last'] == 105
    assert quote['change_percentage'] == pytest.approx(5)
    assert close_session.closing_quote('SNDK.US', date(2026, 11, 21)) is None


def cf_row(quarter, ending, reported, cfo, capex):
    return {'report_txt': quarter, 'fp_end': ending, 'rpt_date': reported,
            'fields': [{'field': 'cash_oper', 'value': cfo}, {'field': 'capex', 'value': capex}]}


def test_statement_fallback_records_source_and_rejects_missing_or_unpublished_quarter():
    rows = [
        cf_row('Q4 2025', '2025-12-31', '2026-02-24', 805, -987),
        cf_row('Q1 2026', '2026-03-31', '2026-05-11', 425, -1275),
        cf_row('Q2 2026', '2026-06-30', '2026-08-06', 1128, -1246),
        cf_row('Q3 2026', '2026-09-30', '2026-11-09', 3426, -940),
    ]
    response = {'report': 'qf', 'currency': 'USD', 'list': rows}
    raw = {}
    source = merge_statement(raw, response, 'CF', 'qf', 'USD', date(2026, 11, 25))
    assert len(source) == 8
    assert source[-1]['reported_on'] == '2026-11-09'
    assert LongbridgeDataFetcher._extract_financial_data(raw)['ttm_data']['free_cash_flow'] == 1336
    raw = {}
    assert not merge_statement(raw, response, 'CF', 'qf', 'HKD', date(2026, 11, 25))
    merge_statement(raw, response, 'CF', 'qf', 'USD', date(2026, 11, 8))
    assert LongbridgeDataFetcher._extract_financial_data(raw)['ttm_data']['free_cash_flow'] is None
    raw = {}
    merge_statement(raw, {**response, 'list': rows[1:]}, 'CF', 'qf', 'USD', date(2026, 11, 25))
    assert LongbridgeDataFetcher._extract_financial_data(raw)['ttm_data']['free_cash_flow'] is None


@pytest.mark.parametrize('desc, expected', [
    ('cheaper than <strong>99.77%</strong> of the time', .23),
    ('more expensive than 7.18% of the time', 7.18),
    ('比近 5 年 99.77% 的时间便宜', .23),
])
def test_provider_percentile_is_language_independent(desc, expected):
    price = {'symbol': 'NVDA.US', 'current_price': 149.3, 'financial_data': {'ttm_data': {'eps': 5}}}
    payload = {'history': {'metrics': {'pe': {'median': '20', 'desc': desc}}},
               'overview': {'metrics': {'pe': {'metric': '15.9x'}}}}
    assert generate_valuation.calculate_core_value(price, payload)['pe_percentile'] == expected


@pytest.mark.parametrize('premium, underlying, value, pnl', [(None, 150, None, None), (0, 150, 0, -200), (1, None, 100, -100)])
def test_missing_option_inputs_never_become_prices(monkeypatch, premium, underlying, value, pnl):
    monkeypatch.setattr('analysis.analyze.calendar', lambda *args: {})
    analyzer = StockAnalyzer()
    option = OptionPosition.parse_symbol('NVDA261231C150000.US')
    option.cost_price = 2
    option.quantity = 1
    monkeypatch.setattr(analyzer.fetcher, 'fetch_quote', lambda symbol: {'last': underlying})
    def run(command):
        if command[:3] == ['longbridge', 'option', 'quote']:
            if premium is None:
                return None
            return json.dumps([{'symbol': option.symbol, 'last': premium}])
        assert command[:3] == ['longbridge', 'calc-index', option.symbol]
        return json.dumps([{'symbol': option.symbol, 'oi': '0', 'iv': '0.3'}])

    monkeypatch.setattr(analyzer.fetcher, 'run_command', run)
    result = analyzer.analyze_option_position(option)
    assert result['market_value'] == value and result['pnl'] == pnl
    if underlying is None:
        assert result['is_itm'] is None
    assert option.symbol in OptionAnalyzer.generate_option_report(result)
    assert result['market_option_metrics']['open_interest'] == (None if premium is None else 0)


def test_reliability_classifies_structured_provider_errors():
    access = {'error': {'code': 301604, 'message': 'no quote access', 'trace_id': 'test'}}
    rate_limit = {'error': {'code': None, 'message': 'openapi error: code=429002: rate limit'}}
    assert classify_failure(1, json.dumps(access), '', 'option_analysis') == 'quote_access'
    assert classify_failure(1, json.dumps(rate_limit), '', 'watchlist_quotes') == 'provider_unavailable'
    assert classify_failure(0, '', '[]', 'news_NVDA.US_json') is None


def test_research_filters_events_at_both_session_boundaries(monkeypatch):
    events = [{'occur_time': f'2026-11-{day}T{hour}:00:00Z'}
              for day, hour in [('24', '21'), ('25', '20'), ('25', '21'), ('25', '22')]]
    monkeypatch.setattr(research_inputs, 'read_command', lambda *args: events if args[0] == 'facts' else None)
    before = datetime(2026, 11, 24, 21, tzinfo=timezone.utc)
    close = datetime(2026, 11, 25, 21, tzinfo=timezone.utc)
    result = research_inputs.research_snapshot('NVDA.US', (before, close))
    assert result['session_facts']['data'] == events[1:3]
    assert result['forecast_eps']['status'] == 'unavailable'


def test_eps_revision_matches_periods_and_blocks_comparison_across_split():
    from harness.valuation_history import research_revision

    estimate = {'fiscal_year': 2027, 'fiscal_period': '4', 'report_type': 'qf',
                'currency': 'USD', 'basis': 'normalized_eps', 'estimate': 2.7}
    old = {'price_date': '2026-11-19', 'research_evidence': {'forward_eps': [estimate], 'stock_splits': []}}
    new_eps = dict(estimate, estimate=3.0)
    new = {'price_date': '2026-11-23', 'research_evidence': {'forward_eps': [new_eps], 'stock_splits': []}}
    assert research_revision(old, new)['forward_eps'][0]['change'] == .3
    new['research_evidence']['stock_splits'] = [{'date': '20261120', 'description': '8-for-1 Stock Split'}]
    assert research_revision(old, new)['status'] == 'check_split_basis'


def test_archive_skips_valuation_only_runs_when_comparing_forecasts(tmp_path):
    from harness.valuation_history import compare_and_archive

    def report(day, estimate=None):
        row = {'symbol': 'X.US', 'price_date': day}
        if estimate is not None:
            row['research_evidence'] = {
                'forward_eps': [{'fiscal_year': 2027, 'fiscal_period': '4', 'report_type': 'qf',
                                 'currency': 'USD', 'basis': 'normalized_eps', 'estimate': estimate}],
                'stock_splits': [],
            }
        return {'date': day, 'assessment_date': day + 'T17:00:00-05:00', 'watchlist_assessments': [row]}

    compare_and_archive(report('2026-11-23', 2.0), tmp_path)
    compare_and_archive(report('2026-11-24'), tmp_path)
    current = report('2026-11-25', 2.5)
    compare_and_archive(current, tmp_path)
    revision = current['watchlist_assessments'][0]['revision']
    assert revision['previous_price_date'] == '2026-11-24'
    assert revision['forecast_revision']['previous_as_of'].startswith('2026-11-23')
    assert revision['forecast_revision']['forward_eps'][0]['change'] == .5
