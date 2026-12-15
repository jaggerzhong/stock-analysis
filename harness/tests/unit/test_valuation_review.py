from datetime import date
import json
from pathlib import Path

import pytest

from analysis.analyze import LongbridgeDataFetcher, StockAnalyzer
from analysis.longbridge_data import reconcile_sec_flows
from analysis.sessions import session_day
from harness.valuation_review import apply_review, dcf_price, implied_growth, issuer_check, quarterly_bridge, review


def consensus():
    rows = []
    for year, q in [(2025, 4), (2026, 1), (2026, 2), (2026, 3), (2026, 4)]:
        released = (year, q) != (2026, 4)
        details = [dict(key=k, actual=v, estimate=2*v, is_released=released)
                   for k, v in [('eps', 1), ('normalized_eps', 2), ('revenue', 50)]]
        rows.append(dict(fiscal_year=year, fiscal_period=str(q), details=details))
    return dict(data=dict(currency='USD', current_period='qf', list=rows))


def example():
    return dict(symbol='TEST.US', current_price=120, financial_period='Q3 2026', status='below_range',
                candidate_values={'multiple': 150}, valuation_range={'valuation_mid': 150}, action='BUY',
                inputs=dict(statement_currency='USD', eps=4, eps_basis='four reported quarters',
                            revenue=200, shares_outstanding=10, free_cash_flow=20),
                models={'dcf': None}, model_diagnostics={'dcf': {}})


def test_rolling_window_excludes_oldest_and_reconciles_basis():
    inputs = example()['inputs']
    payload = consensus()
    bridge = quarterly_bridge(payload, 'Q3 2026', inputs, 120)
    assert bridge['rolling_normalized_eps'] == 10
    assert bridge['rolling_revenue'] == 250
    assert bridge['rolling_normalized_pe'] == 12
    assert bridge['pe_sensitivity']['15'] == 150
    inputs['eps'] = 40
    assert 'eps_gap' in quarterly_bridge(payload, 'Q3 2026', inputs, 120)


@pytest.mark.parametrize('issue', ['currency', 'duplicate', 'gap', 'future_actual'])
def test_bad_consensus_never_fills_forward(issue):
    payload = consensus()
    rows = payload['data']['list']
    if issue == 'currency':
        payload['data']['currency'] = 'HKD'
    elif issue == 'duplicate':
        rows.append(rows[0])
    elif issue == 'gap':
        rows.pop(1)
    else:
        for item in rows[-1]['details']:
            item['is_released'] = True
    result = quarterly_bridge(payload, 'Q3 2026', example()['inputs'], 120)
    assert 'rolling_normalized_eps' not in result and 'rolling_revenue' not in result


def test_reverse_dcf_and_unreachable_price():
    assert implied_growth(148723, 24100, 123.62, .11) == pytest.approx(.1312, abs=.0001)
    assert implied_growth(1, 100, 100000, .11) is None
    assert implied_growth(-1, 100, 10, .11) is None
    assert implied_growth(100, 10, dcf_price(100, 10, -.1, .11), .11) == pytest.approx(-.1, abs=.001)


def test_negative_fcf_withholds_headline_preserves_diagnostics():
    row = example()
    row['inputs']['free_cash_flow'] = -12
    apply_review(row, consensus())
    assert not row['valuation_range'] and row['action'] == 'HOLD' and row['core_value'] is None
    assert row['valuation_review']['withheld_range']['valuation_mid'] == 150
    assert row['candidate_values']['multiple'] == 150
    analysis = dict(overall_assessment=dict(recommendation='BUY'))
    StockAnalyzer._apply_data_quality_gate(analysis, dict(data_quality={'is_clean': True}, ttm_data={'free_cash_flow': -12}))
    assert analysis['overall_assessment']['recommendation'] == 'HOLD'


def test_identity_and_exchange_day():
    config = {'issuer_aliases': ['Z.AI']}
    assert issuer_check(config, {'name': 'Z AI'})['matched']
    for value in ({}, {'name': 'IMOTIONTECH'}):
        row = example()
        apply_review(row, consensus(), issuer_check(config, value))
        assert row['status'] == 'issuer_unverified' and row['valuation_range'] == {}
    assert session_day('2513.HK', {'time': '2026-12-13T16:00:00Z'}) == '2026-12-14'


def test_turnaround_and_cycle_cases_are_not_headline_votes():
    row = example()
    row['inputs'].update(annual_fcf_history=[{'value': x} for x in (100, -1, -5, 2, 4)],
                         cash_components=dict(operating=80, capex=60))
    row['models']['dcf'] = dict(cost_of_equity=.11, terminal_growth_used=.025, dcf_value=21)
    diag = dict(base_fcf=20, base_basis='trailing four quarters', growth_basis='flat growth assumption')
    row['model_diagnostics']['dcf'] = diag
    result = review(row, consensus())
    assert result['hold_reason'] == 'unstable_growth_base'
    assert result['margin_sensitivity'][4]['value'] == dcf_price(250*.15/1.2, 10, .2, .11)
    assert result['capex_sensitivity'][1]['fcf'] == 35
    diag.update(base_basis='mean of five consecutive fiscal years including losses')
    result = review(row, consensus())
    assert result['cycle']['median_fcf'] == 2 and 'margin_sensitivity' not in result


def test_cash_flow_dates_allow_timezone_only():
    def raw(offset):
        fields = []
        for field, value, shift in [('CapEx', -2, 0), ('NetOperateCashFlow', 5, offset)]:
            fields.append(dict(field=field, name=field+'(USD)', values=[
                dict(period=f'Q{q} 2025', value=value, fp_end=str(q*90*86400+shift)) for q in (4,3,2,1)]))
        return {'list': {'CF': {'indicators': [{'accounts': fields}]}}}
    extract = LongbridgeDataFetcher._extract_financial_data
    assert extract(raw(18000), {}, 'USD')['ttm_data']['free_cash_flow'] == 12
    assert extract(raw(86400), {}, 'USD')['ttm_data']['free_cash_flow'] is None


@pytest.mark.parametrize('symbol,expected', [('CEG.US', 1337), ('DUK.US', -5162), ('SPCX.US', -39198)])
def test_sec_bridge_is_period_and_vintage_bound(symbol, expected):
    records = json.loads((Path(__file__).resolve().parents[3] / 'references/sec-cash-flows.json').read_text())
    result = dict(statement_currency='USD', latest_period='Q3 2026', ttm_data={'free_cash_flow': None}, currency_warnings=[])
    reconcile_sec_flows(result, symbol, date(2026, 12, 14), records)
    assert result['ttm_data']['free_cash_flow'] is None
    result['latest_period'] = 'Q4 2026'
    reconcile_sec_flows(result, symbol, date(2026, 12, 15), records)
    assert result['ttm_data']['free_cash_flow'] is None
    result['latest_period'] = 'Q3 2026'
    reconcile_sec_flows(result, symbol, date(2026, 12, 15), records)
    assert result['ttm_data']['free_cash_flow'] == expected * 1e6
    result['ttm_data']['free_cash_flow'] = 123
    reconcile_sec_flows(result, symbol, date(2026, 12, 15), records)
    assert result['currency_warnings'] and result['ttm_data']['free_cash_flow'] == 123


def test_hong_kong_random_auction_and_issuer_names():
    from harness.close_session import completed_session
    from datetime import datetime
    cal = {'trading_days': ['2026-12-14', '2026-12-15'], 'half_trading_days': []}
    during = datetime.fromisoformat('2026-12-15T16:09:00+08:00')
    after = datetime.fromisoformat('2026-12-15T16:10:00+08:00')
    assert completed_session(cal, during, 'HK').date() == date(2026, 12, 14)
    assert completed_session(cal, after, 'HK').date() == date(2026, 12, 15)
    assert issuer_check({'name_en': 'Alphabet'}, {'name': 'Alphabet'})['matched']
