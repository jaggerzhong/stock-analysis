"""Regression cases for period alignment, independent anchors and archived model validation."""
from datetime import date, datetime, timezone

import pytest

from analysis.analyze import LongbridgeDataFetcher as Fetch, real_annual_eps
from analysis.engine import ValuationMetricsCalculator as Model, material_valuation_disagreement
from harness.generate_valuation import calculate_core_value
from harness.valuation_history import compare_and_archive, scenario_values, vintage
from harness.value_backtest import evaluate, total_return_reader


def account(periods, values):
    return [{'field': 'EPS', 'values': [dict(period=p, value=v) for p, v in zip(periods, values)]}]


def test_ttm_uses_four_consecutive_quarters_and_preserves_zero():
    periods = ['Q1 2027', 'Q4 2026', 'Q3 2026', 'Q2 2026']
    assert Fetch._get_ttm_sum(account(periods, [1, 0, -1, 2]), 'EPS') == 2
    assert Fetch._get_ttm_sum(account(periods, [1, 2, 3]), 'EPS') is None
    assert Fetch._get_ttm_sum(account(periods, [1, None, 2, 3]), 'EPS') is None
    assert Fetch._get_ttm_sum(account(periods[:3] + ['Q3 2026'], [1]*4), 'EPS') is None
    assert Fetch._get_yoy_growth(account(['Q2 2026', 'Q2 2025'], [0, 3]), 'EPS') == -1


def test_cape_requires_ten_consecutive_years_and_cpi():
    rows = [dict(year=y, value=2, fp_end=datetime(y, 12, 31, tzinfo=timezone.utc).timestamp())
            for y in range(2025, 2015, -1)]
    cpi = {f'{r["year"]}-12': 100 for r in rows}
    cpi['2026-01'] = 200
    assert real_annual_eps(rows, cpi) == [4]*10
    assert real_annual_eps(rows[1:], cpi) == []
    del cpi['2020-12']
    assert real_annual_eps(rows, cpi) == []
    assert Model.calculate_shiller_pe_intrinsic_value(2, [], 30) is None


def test_dcf_transition_and_discount_guard():
    def dcf(g, r=0.1):
        return Model.calculate_dcf_intrinsic_value(100, 10, growth_rate_transition=g, wacc=r)
    assert dcf(.08)['dcf_value'] > dcf(.02)['dcf_value']
    assert dcf(.05, .026) is None


def test_historical_pe_uses_reported_eps_and_correct_percentile_direction():
    analysis = dict(symbol='TEST.US', current_price=70, financial_data={'ttm_data': {'eps': 5}})
    val = {'history': {'metrics': {'pe': {'median': '20', 'desc': '比近 5 年 99.92% 的时间便宜'}}},
           'overview': {'metrics': {'pe': {'metric': '10x'}}}}
    result = calculate_core_value(analysis, val)
    assert result['layer1_value'] == 100
    assert result['pe_percentile'] == .08
    assert calculate_core_value(analysis)['core_value'] is None


@pytest.mark.parametrize('values', [[10, 100], [100, 10]])
def test_conflict_symmetric(values):
    assert material_valuation_disagreement(values)
    dcf = dict(dcf_value=values[0], dcf_lower=5, dcf_upper=110)
    cape = dict(shiller_intrinsic_mid=values[1], shiller_intrinsic_lower=5, shiller_intrinsic_upper=110)
    assert Model.calculate_valuation_range(dcf, cape, legacy_cape=True)['valuation_mid'] is None
    assert Model.calculate_valuation_range(dcf, cape)['valuation_mid'] == values[0]


def snapshot(day, hour, price):
    return dict(date=day, assessment_date=f'{day}T{hour}:00:00-05:00', skipped_symbols=['ETF.US'],
                requested_symbols=['X.US', 'ETF.US'], engine_version='v1',
                watchlist_assessments=[dict(symbol='X.US', core_value=price, status='below_range',
                                            inputs={'eps': price}, valuation_range={'valuation_lower': price})])


def test_vintage_replay_and_revision(tmp_path):
    first, second = snapshot('2026-01-05', '15', 10), snapshot('2026-01-06', '15', 11)
    compare_and_archive(first, tmp_path)
    compare_and_archive(second, tmp_path)
    assert vintage(tmp_path, first['date'], ['X.US'])['watchlist_assessments'][0]['core_value'] == 10
    assert vintage(tmp_path, first['date'], ['ETF.US'])['watchlist_assessments'] == []
    assert second['watchlist_assessments'][0]['revision']['changed_inputs'] == {'eps': [10, 11]}
    with pytest.raises(ValueError):
        vintage(tmp_path, '2025-01-05', ['X.US'])


def test_scenarios_are_named_expiring_assumptions():
    base = dict(as_of='2026-11-20', valid_until='2026-11-23', name='base', source='research',
                symbol='NVDA.US', eps=[9.65,9.65], multiple=[15,20], currency='USD', author='analyst',
                fiscal_period='forward', eps_basis='normalized')
    rows = scenario_values([base, dict(base, name='stress', multiple=[12,16])], 'NVDA.US', '2026-11-23')
    assert [(r['lower'],r['upper']) for r in rows] == [(144.75,193), (115.8,154.4)]
    assert not scenario_values([base], 'NVDA.US', '2026-11-24')


def test_horizon_entry_and_benchmark_use_identical_trading_days(tmp_path):
    csv = tmp_path / 'total.csv'
    csv.write_text('date,symbol,total_return_index\n2026-01-06,SPY.US,100\n2026-07-06,SPY.US,105\n'
                   '2026-01-06,X.US,20\n2026-07-06,X.US,24\n')
    report = snapshot('2026-01-05','16',10)
    result = evaluate([report,report], date(2026,7,6), total_return_reader(csv))
    assert result['observations'] == 1
    six, twelve, twenty_four = result['outcomes']
    assert six['excess_return'] == pytest.approx(.15)
    assert six['entry'] == '2026-01-06' and six['exit'] == '2026-07-06'
    assert twelve['status'] == twenty_four['status'] == 'pending'


def test_financial_statement_zeroes_and_net_cash_reach_analysis():
    from analysis.analyze import StockAnalyzer

    data = StockAnalyzer().prepare_stock_data(
        'TEST.US', {'last': 10, 'cash': 999, 'shareholders_equity': 999},
        [{'close': 10}], {'total_market_value': 100},
        {'bs_data': {'cash': 20, 'net_debt': -18, 'shareholders_equity': 0},
         'ttm_data': {'eps': 0, 'free_cash_flow': 0}, 'growth': {'revenue_growth': 0}})
    assert (data.net_debt, data.total_debt, data.cash) == (-18, 2, 20)
    assert (data.shareholders_equity, data.eps, data.estimated_growth, data.free_cash_flow) == (0, 0, 0, 0)


def test_out_of_date_quarters_do_not_enter_latest_period_ttm():
    rows = account(['Q4 2025','Q3 2025','Q2 2025','Q1 2025'], [5]*4)
    assert Fetch._get_ttm_sum(rows, 'EPS', 'Q1 2026') is None


def test_valuation_cli_replay_cannot_fetch_present_day_data(monkeypatch, tmp_path):
    from harness import generate_valuation as valuation

    monkeypatch.setattr(valuation, 'HISTORY', tmp_path)
    monkeypatch.setattr(valuation, 'StockAnalyzer', lambda: pytest.fail('live fetch during historical replay'))
    compare_and_archive(snapshot('2020-01-02','16',90), tmp_path)
    assert valuation.generate_value_assessment('2020-01-02', ['X.US'])['watchlist_assessments'][0]['core_value'] == 90
    with pytest.raises(ValueError):
        valuation.generate_value_assessment('2020-01-03', ['X.US'])
