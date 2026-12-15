"""Research baselines stay separate from automated pricing, signals and old vintages."""
from copy import deepcopy
import json

import pytest

from harness.valuation_continuity import attach_baselines, load_baselines, render_continuity
from harness.valuation_history import compare_and_archive, vintage


def sample(day='2026-12-15', price=123.62):
    row = dict(symbol='NVDA.US', current_price=price, price_date=day, change_pct=-3.07,
               status='model_disagreement', action='HOLD', valuation_range={}, data_quality_clean=True,
               inputs=dict(statement_currency='USD', free_cash_flow=148723000000,
                           cash_components=dict(capex=10140000000)),
               valuation_review=dict(cost_of_equity=.11, issuer_check=dict(matched=True),
                                     earnings_bridge=dict(currency='USD', forecast_period='Q4 2027',
                                                          next_normalized_eps=2.8671)),
               financial_period='Q3 2027')
    return dict(date=day, assessment_date=day+'T17:00:00-05:00', watchlist_assessments=[row])


def run(report, book=None, splits=()):
    attach_baselines(report, lambda *args: dict(items=list(splits)) if splits is not None else None, book)
    return report['watchlist_assessments'][0]['continuity']


def test_initial_and_later_price_only_changes(tmp_path):
    first = sample()
    info = run(first)
    compare_and_archive(first, tmp_path)
    assert info['midpoint'] == 170 and info['discount_levels']['30'] == 119
    assert info['forecast']['change_pct'] == 0
    assert info['historical_forecast']['change_pct'] == pytest.approx(4.4024)
    assert 'midpoint_change_pct' not in info
    assert '首次登记' in render_continuity(first)
    second = sample('2026-12-16', 80)
    second['engine_version'] = 'different-engine'
    row = second['watchlist_assessments'][0]
    row['candidate_values'] = dict(multiple=2000, dcf=9)
    other = run(second)
    compare_and_archive(second, tmp_path)
    assert other['state'] == 'tracking'
    assert other['midpoint_change_pct'] == 0
    assert other['discount_pct'] > info['discount_pct']
    assert other['discount_levels'] == info['discount_levels']
    assert row['action'] == 'HOLD' and row['valuation_range'] == {}
    assert vintage(tmp_path, first['date'], None) == first


def test_new_version_reports_reason_and_replay_keeps_original(tmp_path):
    book = load_baselines()
    versions = book['companies']['NVDA.US']
    versions.append(dict(versions[0], version=2, as_of='2026-12-16', range=[144,162], reason='test revision'))
    first = sample()
    assert run(first, book)['reference']['version'] == 1
    compare_and_archive(first, tmp_path)
    second = sample('2026-12-16')
    info = run(second, book)
    compare_and_archive(second, tmp_path)
    assert info['previous_range'] == [160, 180]
    assert info['midpoint_change_pct'] == -10
    assert 'test revision' in render_continuity(second)
    assert 'test revision' not in render_continuity(vintage(tmp_path, first['date'], None))


def test_reject_silent_rewrite(tmp_path):
    first = sample()
    run(first)
    compare_and_archive(first, tmp_path)
    book = load_baselines()
    book['companies']['NVDA.US'][0]['range'] = [85, 100]
    second = sample('2026-12-16')
    run(second, book)
    with pytest.raises(ValueError, match='edited in place'):
        compare_and_archive(second, tmp_path)
    assert not (tmp_path / '2026-12-16').exists()


@pytest.mark.parametrize('issue', ['quarter','capex','rate','eps','cash','stale','quality','missing','manual'])
def test_review_conditions_freeze_levels(issue):
    report = sample('2027-04-01' if issue == 'stale' else '2026-12-16')
    row = report['watchlist_assessments'][0]
    review = row['valuation_review']
    book = load_baselines()
    if issue == 'quarter':
        row['financial_period'] = 'Q4 2027'
        review['earnings_bridge']['forecast_period'] = 'Q1 2028'
    if issue == 'capex':
        row['inputs']['cash_components']['capex'] *= 1.2
    if issue == 'rate':
        review['cost_of_equity'] += .01
    if issue == 'eps':
        review['earnings_bridge']['next_normalized_eps'] *= .9
    if issue == 'cash':
        row['inputs']['free_cash_flow'] *= .8
    if issue == 'quality':
        row['data_quality_clean'] = False
    if issue == 'missing':
        review['earnings_bridge'] = {}
    if issue == 'manual':
        book['review_events'] = [dict(symbol='NVDA.US', as_of='2026-12-16', reason='test review flag')]
    info = run(report, book)
    assert info['state'] == 'review_due' and info['review_reasons']
    assert 'discount_levels' not in info and info['reference']['range'] == [160, 180]
    if issue in ('quarter', 'missing'):
        assert info['forecast']['change_pct'] is None


@pytest.mark.parametrize('flag', ['split','missing','issuer','currency','bad_date'])
def test_incomparable_prices(flag):
    report = sample('2026-12-17')
    row = report['watchlist_assessments'][0]
    events = []
    if flag == 'issuer':
        row['valuation_review']['issuer_check']['matched'] = False
    if flag == 'currency':
        row['inputs']['statement_currency'] = 'HKD'
    if flag == 'split':
        events = [dict(action='StockSplit', date='20261216')]
    if flag == 'bad_date':
        events = [dict(action='StockSplit', date='unknown')]
    if flag == 'missing':
        events = None
    info = run(report, splits=events)
    assert info['state'] == 'incomparable' and 'discount_pct' not in info
    assert 'discount_levels' not in info and 'forecast' not in info


def test_pre_baseline_split_only_blocks_earlier_eps():
    info = run(sample(), splits=[dict(action='StockSplit', date='2026-11-23')])
    assert info['state'] == 'tracking'
    assert info['historical_forecast']['change_pct'] is None


def test_no_assumption_no_fetch_no_retrofit():
    report = sample('2026-12-14')
    original = deepcopy(report)
    attach_baselines(report, lambda *args: pytest.fail('unexpected network'))
    assert report['watchlist_assessments'][0]['continuity']['state'] == 'unassigned'
    assert '160–180' not in render_continuity(original)


def test_invalid_profile_rejected(tmp_path):
    book = load_baselines()
    book['companies']['NVDA.US'][0]['range'] = [200, 100]
    path = tmp_path/'bad.json'
    path.write_text(json.dumps(book))
    with pytest.raises(ValueError):
        load_baselines(path)


def test_no_current_report_and_future_event():
    assert '本次未比较' in render_continuity({})
    book = load_baselines()
    book['review_events'] = [dict(symbol='NVDA.US', as_of='2026-12-17', reason='test future event')]
    assert run(sample(), book)['state'] == 'tracking'
    assert run(sample('2026-12-17'), book)['state'] == 'review_due'
