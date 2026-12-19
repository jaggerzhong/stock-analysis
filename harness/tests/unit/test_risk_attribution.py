"""Drawdown P&L accounting, including rebalance and cash intervals."""

import pytest

from harness.risk_attribution import attribute


def history(closes, amounts):
    dates = [f"2025-01-{i + 1:02d}" for i in range(len(closes))]
    nav = [{"day": d, "reserve": x} for d, x in zip(dates, closes)]
    ledger = [{"day": d, "model": "reserve", "pnl": x} for d, x in zip(dates, amounts)]
    return nav, ledger


def test_peak_close_is_excluded_and_trough_close_included():
    nav, ledger = history(
        [2, 1.6, 1.5, 2.1],
        [
            {"old": 1},
            {"A": -0.3, "B": -0.09, "fees": -0.01},
            {"A": -0.15, "C": 0.06, "fees": -0.01},
            {"recovery": 0.6},
        ],
    )
    ledger.append({"model": "equal", "day": nav[1]["day"], "pnl": {"other": 2}})
    rows = attribute(nav, ledger[::-1], "reserve", "2025-01-01", "2025-01-03")
    assert [r["symbol"] for r in rows] == ["A", "B", "fees", "C"]
    assert [r["contribution"] for r in rows] == pytest.approx(
        [-0.225, -0.045, -0.01, 0.03]
    )


def test_initial_high_and_cash_day_and_no_drawdown():
    nav, ledger = history([0.9, 0.9, 0.8], [{"Z": -0.1}, {}, {"A": -0.1}])
    assert attribute(nav, ledger, "reserve", "initial", "2025-01-03") == [
        {"symbol": "A", "contribution": -0.1},
        {"symbol": "Z", "contribution": -0.1},
    ]
    assert attribute([], [], "reserve", None, None) == []


@pytest.mark.parametrize(
    "peak,trough",
    [
        (None, "2025-01-01"),
        ("initial", None),
        ("2024-12-31", "2025-01-01"),
        ("2025-01-01", "2025-01-01"),
        ("initial", "2025-01-02"),
    ],
)
def test_bad_interval(peak, trough):
    nav, ledger = history([0.9], [{"A": -0.1}])
    with pytest.raises(ValueError):
        attribute(nav, ledger, "reserve", peak, trough)


def test_reconcile_each_day_even_if_total_agrees():
    nav, ledger = history([0.9, 0.8], [{"A": -0.2}, {}])
    with pytest.raises(ValueError, match="Daily P&L mismatch"):
        attribute(nav, ledger, "reserve", "initial", "2025-01-02")


def test_cumulative_error_is_checked_too():
    nav, ledger = history([1.0] * 5, [{"A": -5e-12}] * 5)
    with pytest.raises(ValueError, match="attribution mismatch"):
        attribute(nav, ledger, "reserve", "initial", "2025-01-05")


def test_missing_duplicate_or_extra_ledger_rows():
    nav, ledger = history([0.9, 0.8], [{"A": -0.1}, {"A": -0.1}])
    for invalid in [
        ledger[:1],
        ledger * 2,
        [*ledger, {**ledger[0], "day": "2025-01-03"}],
    ]:
        with pytest.raises(ValueError):
            attribute(nav, invalid, "reserve", "initial", "2025-01-02")


@pytest.mark.parametrize("pnl", [{"A": float("nan")}, {"A": -0.2, "fees": 0.1}])
def test_reject_invalid_amount_or_positive_fees(pnl):
    nav, ledger = history([0.9], [pnl])
    with pytest.raises(ValueError):
        attribute(nav, ledger, "reserve", "initial", "2025-01-01")
