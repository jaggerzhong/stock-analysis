"""Fixed-date price paths, eligibility and sample integrity."""

import json
from datetime import date, timedelta

import pytest

from harness.industry_returns import (
    CUTOFFS,
    END,
    matched,
    measure,
    outcome,
    prices,
    windows,
)


def calendar():
    day = min(CUTOFFS)
    result = {}
    while day <= END:
        if day.weekday() < 5 and day != date(2021, 1, 1):
            result[day] = (10, 11)
        day += timedelta(days=1)
    return result


@pytest.mark.parametrize(
    ("cutoff", "entry", "exit36"),
    [
        (date(2020, 12, 31), date(2021, 1, 4), date(2024, 1, 4)),
        (date(2022, 11, 29), date(2022, 11, 30), date(2025, 11, 28)),
    ],
)
def test_spy_trading_days_align_holidays_and_weekends(cutoff, entry, exit36):
    periods = windows(calendar(), cutoff)
    assert all(days[0] == entry for days in periods.values())
    assert periods["36m"][-1] == exit36
    assert periods["2025"][-1] == END


def test_measure_first_open_and_running_close_peaks():
    days = [date(2022, 11, n) for n in range(1, 5)]
    bars = dict(zip(days, [(100, 80), (50, 120), (75, 90), (70, 110)]))
    assert measure(bars, days[:1])["max_drawdown_pct"] == -20
    result = measure(bars, days)
    assert result["max_drawdown_pct"] == -25
    assert result["return_pct"] == 10


def run(bars, since=None, enabled=True):
    spy = calendar()
    cutoff = CUTOFFS[0]
    periods = windows(spy, cutoff)
    benchmark = {k: measure(spy, v) for k, v in periods.items()}
    return outcome(
        {"symbol": "DEMO.US", "name": "demo"},
        cutoff,
        bars,
        periods,
        benchmark,
        enabled,
        since,
    )


def test_missing_bar_does_not_shift_entry_or_bridge_drawdown():
    bars = calendar()
    del bars[date(2024, 10, 4)]
    bars[date(2022, 11, 30)] = (20, 10)
    result = run(bars)
    assert result["status"] == "partial"
    assert list(result["periods"]) == ["12m"]
    assert result["periods"]["12m"]["excess_pp"] == -55
    del bars[date(2022, 11, 30)]
    assert run(bars)["status"] == "missing"
    assert not run(bars)["periods"]


def test_prelisting_quotes_and_disabled_entries_are_excluded():
    assert run(calendar(), since="2022-11-30")["status"] == "not_listed"
    assert run(calendar(), enabled=False)["status"] == "reference"
    assert run({})["status"] == "missing"


def test_matched_uses_same_names_across_cutoffs():
    now = run(calendar())
    earlier = dict(now, cutoff=str(CUTOFFS[1]))
    both = matched([now, earlier, dict(now, symbol="NEW.US")])
    assert both["symbols"] == ["DEMO.US"]
    assert both["cutoffs"][now["cutoff"]]["36m"]["outperformers"] == 0


def test_incomplete_benchmark_fails_closed():
    bars = calendar()
    del bars[END]
    with pytest.raises(ValueError, match="SPY"):
        windows(bars, CUTOFFS[0])


def test_adjusted_only_conflicting_cache_and_exchange_day(tmp_path):
    data = [{"time": "2022-11-29T16:00:00Z", "open": "3", "close": "4"}]
    (tmp_path / "2513.HK_none_A.json").write_text(json.dumps(data))
    assert prices(tmp_path, "2513.HK", {}) == {}
    (tmp_path / "2513.HK_forward_A.json").write_text(json.dumps(data))
    assert prices(tmp_path, "2513.HK", {}) == {date(2022, 11, 30): (3.0, 4.0)}
    data[0]["open"] = "2"
    (tmp_path / "2513.HK_forward_B.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="冲突"):
        prices(tmp_path, "2513.HK", {})
