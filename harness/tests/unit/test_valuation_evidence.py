import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from analysis.analyze import LongbridgeDataFetcher, annual_free_cash_flows, periodic_filing
from analysis.engine import StockData, ValuationMetricsCalculator
from harness import generate_valuation as valuation
from harness.market_environment import index_breadth
from harness.valuation_history import MARKET_TIME, monthly_cape_history


def stock(symbol='TEST.US', flows=(120, 110, 105, 100, 90), **kwargs):
    return StockData(symbol=symbol, prices=[50], free_cash_flow=150, shares_outstanding=10,
                     annual_fcf_history=[dict(value=n, year=2025-i, currency='USD') for i, n in enumerate(flows)],
                     **kwargs)


def test_cash_flow_growth_and_cycle_scenarios():
    analyze = ValuationMetricsCalculator.analyze_stock_valuation
    base = analyze(stock(estimated_growth=0.9))
    assert base['dcf_result']['growth_high_used'] == pytest.approx(1.2 ** (1/3) - 1)
    assert base['dcf_result'] == analyze(stock(estimated_growth=-0.5))['dcf_result']
    assert analyze(stock(flows=(120, -1, 100, 90)))['dcf_result']['growth_high_used'] == 0
    cycle = analyze(stock('SNDK.US', (100, -10, -5, 0, 15)))
    assert cycle['dcf_diagnostics']['base_fcf'] == 20
    assert cycle['dcf_diagnostics']['cycle_sensitive']
    assert cycle['dcf_result']['growth_high_used'] == 0
    assert cycle['valuation_range']['valuation_mid'] is None
    assert not analyze(stock('SNDK.US', (1, 2, 3, 4))).get('dcf_result')


def test_annual_cash_flows_stop_at_unmatched_fiscal_year():
    def account(field, years):
        return dict(field=field, name=field+'(USD)', values=[
            dict(period=f'FY {y}', fp_end=str(y), value=10 if field == 'CapEx' else 8) for y in years])
    accounts = [account('CapEx', [2025, 2024, 2023]), account('NetOperateCashFlow', [2025, 2023])]
    assert annual_free_cash_flows(accounts) == [dict(year=2025, value=-2, currency='USD')]
    accounts[0]['name'] = 'CapEx(CNY)'
    assert not annual_free_cash_flows(accounts)


def test_cape_requires_comparable_earnings_and_observed_multiples():
    analyze = ValuationMetricsCalculator.analyze_stock_valuation
    monthly = {str(i): i+1 for i in range(36)}
    assert not analyze(stock(real_eps_history=[2]*10)).get('shiller_result')
    changed = analyze(stock(real_eps_history=[6]*5 + [1]*5, cape_observations=monthly))
    assert 'regime changed' in changed['cape_diagnostics']['reason']
    assert not changed.get('shiller_result')
    stable = analyze(stock(real_eps_history=[2]*10, cape_observations=monthly))
    assert stable['shiller_result']['multiple_assumptions'] == pytest.approx([9.75, 27.25])


def test_cape_history_deduplicates_month_and_excludes_future(tmp_path):
    for day, price, session in [('2025-01-01', 20, '2025-01-01'), ('2025-01-31', 30, '2025-01-31'),
                                ('2025-02-01', 40, '2025-01-31'), ('2025-03-01', 50, '2025-03-01')]:
        directory = tmp_path / day
        directory.mkdir()
        row = dict(symbol='X.US', current_price=price, price_date=session, inputs={'real_eps_history': [2]*10})
        (directory / 'snapshot.json').write_text(json.dumps({'watchlist_assessments': [row]}))
    assert monthly_cape_history(tmp_path, '2025-03') == {'X.US': {'2025-01': 15}}


def test_breadth_requires_complete_unique_index_membership():
    rows = [dict(symbol=s, last_done=p, prev_close=10) for s, p in [('A', 11), ('B', 9), ('C', 10)]]
    def changes(data):
        return index_breadth(json.dumps({'stocks': data, 'total': 3}))[0]
    assert changes(rows) == pytest.approx([10, -10, 0])
    assert not changes(rows[:2])
    assert not changes(rows[:2]+rows[:1])
    assert not changes([*rows[:2], dict(rows[2], prev_close=None)])


def test_missing_cash_and_filing_lookup():
    financials = dict(ttm_data=dict(eps=1, net_income=10, revenue=100))
    quality = LongbridgeDataFetcher._validate_financial_data(financials)
    assert not quality['is_clean']
    assert all(not quality['checks'][k]['passed'] for k in ('free_cash_flow', 'cash', 'net_debt'))
    url = 'https://www.sec.gov/Archives/sample.htm'
    assert periodic_filing('[]')['status'] == 'no_periodic_filing_in_results'
    assert periodic_filing('')['status'] == 'lookup_unavailable'
    assert periodic_filing(json.dumps([dict(file_name='10-Q - Company (Filer)', file_urls=[url])]))['url'] == url


def test_auxiliary_multiple_cannot_authorize_buy(monkeypatch):
    cape = dict(shiller_intrinsic_mid=100, shiller_intrinsic_lower=70, shiller_intrinsic_upper=130)
    row = dict(symbol='BABA.US', current_price=75, quote_details={'price_date':'2025-01-01'},
               valuation_analysis={'shiller_result': cape, 'valuation_range':
                   ValuationMetricsCalculator.calculate_valuation_range(shiller_result=cape, current_price=75)},
               financial_data={'ttm_data': {'eps': 5}, 'data_quality': {'is_clean': True}})
    pe = {'history': {'metrics': {'pe': {'median': '20'}}}, 'overview': {'metrics': {'pe': {'metric': '15x'}}}}
    fake = SimpleNamespace(analyze_symbol=lambda *a, **k: row, fetcher=SimpleNamespace(fetch_valuation=lambda s: pe))
    monkeypatch.setattr(valuation, 'StockAnalyzer', lambda: fake)
    report = valuation.generate_value_assessment(datetime.now(MARKET_TIME).date().isoformat(), ['BABA.US'])
    actual, = report['watchlist_assessments']
    assert actual['pricing_models'] == ['multiple'] and actual['cross_check_models'] == []
    assert actual['risk_references']['cape'] == cape and 'cape' not in actual['candidate_values']
    assert actual['independent_pricing_families'] == ['earnings'] and actual['action'] == 'HOLD'
