"""Synthetic return paths only. No external forecasts, quotes or outcome labels."""

import json
from datetime import date, timedelta
from math import fsum

import numpy as np
import pytest

from analysis.v26_risk import RISK_CAP, SECTOR
from analysis.v27_risk import TRACKING_ERROR
from analysis.v28_risk import _selection, budget

NAMES = sorted(SECTOR)


def _row(s, side):
    return {
        "symbol": s,
        "active": True,
        "gap": 0.2 * side,
        "base": {"growth": 0.1 * side},
        "execution_score": 0.8 * side,
        "price": 100,
        "upper": {"value": 100},
    }


def _panel(up, *, spy=0.001, amplitude=0.001, first_multiplier=1.0):
    """Orthogonal innovations. Low-amplitude paths have a known strict trend."""
    days = [str(date(2024, 1, 1) + timedelta(days=i)) for i in range(64)]
    rows, tapes = [], {}
    for i, s in enumerate(NAMES, 1):
        side = 1 if s in up else -1
        rows.append({**_row(s, side), "day": days[-1]})
        noise = amplitude * np.sin(2 * np.pi * i * np.arange(63) / 63)
        moves = side * 0.004 + noise * (first_multiplier if i == 1 else 1)
        prices = np.cumprod(np.r_[100, 1 + moves])
        tapes[s] = {d: (v, v) for d, v in zip(days, prices)}
    tapes["SPY.US"] = {d: (100, 100 * (1 + spy) ** i) for i, d in enumerate(days)}
    return rows, tapes, days, days[-1]


def test_midrank_weights_and_expensive_only_halves_positive_scores():
    items = {s: _row(s, 1) for s in "abcdef"}
    trailing = {s: i for i, s in enumerate("abcde")}
    for s, quality, gap in zip("abcd", (-1, -0.5, 0.5, 1), (-0.3, 0, 0, 0.3)):
        items[s].update(execution_score=quality, gap=gap)
    items["e"] = {"active": False}
    normal = _selection(items, trailing)
    assert normal["d"]["combined"] == pytest.approx(0.8)
    assert normal["d"]["ranks"]["growth"] == 0
    assert normal["b"]["ranks"]["gap"] == normal["c"]["ranks"]["gap"] == 0
    assert normal["c"]["combined"] == pytest.approx((0.30 + 0.15) / 3)
    assert normal["e"] == normal["f"] == {"combined": 0}
    items["a"]["price"] = items["d"]["price"] = 101
    marked = _selection(items, trailing)
    assert marked["d"]["above_upper"] and marked["d"]["combined"] == pytest.approx(0.4)
    assert marked["a"]["combined"] == normal["a"]["combined"]
    items["d"]["base"]["growth"] = 0.25
    assert _selection(items, trailing)["d"]["combined"] == pytest.approx(0.5)
    items["d"]["execution_score"] = 0
    assert _selection(items, trailing)["d"]["combined"] == 0
    items["a"]["active"] = False
    assert all(x["combined"] == 0 for x in _selection(items, trailing).values())


@pytest.mark.parametrize(
    "winners,spy,defensive",
    [
        (7, -0.001, True),
        (8, -0.001, False),
        (7, 0, False),
        (7, 0.001, False),
    ],
)
def test_defensive_requires_both_falling_spy_and_breadth_strictly_below_40pct(
    winners, spy, defensive
):
    weights, risk = budget(*_panel(NAMES[:winners], spy=spy))
    gross = 0.9 if defensive else 1.0
    assert risk["defensive"] is defensive
    assert risk["breadth"] == pytest.approx(winners / 20)
    assert fsum(weights.values()) == pytest.approx(gross)
    assert 0 <= min(weights.values()) <= max(weights.values()) <= gross * 0.1
    assert risk["max_weight"] == max(weights.values())
    assert risk["active_share"] == pytest.approx(
        fsum(abs(w - gross / 20) for w in weights.values()) / 2
    )
    assert risk["tracking_error"] == pytest.approx(gross * risk["annual_equity_te"])
    assert risk["annual_equity_te"] <= TRACKING_ERROR + 1e-10
    assert all(g["weight"] <= max(g["cap"], g["equal"]) + 1e-10 for g in risk["groups"])
    json.dumps(risk, allow_nan=False)


def test_cash_overlay_scales_the_entire_equity_allocation_last():
    normal, full = budget(*_panel(NAMES[:6]))
    defensive, reduced = budget(*_panel(NAMES[:6], spy=-0.001))
    assert full["active_share"] > 0
    assert defensive == pytest.approx({s: v * 0.9 for s, v in normal.items()})
    assert reduced["variance_share"] == full["variance_share"]
    assert reduced["groups"] == full["groups"]
    for k in ("active_share", "tracking_error", "vol", "equal_vol"):
        assert reduced[k] == pytest.approx(0.9 * full[k])


def test_funded_tilt_and_euler_backoff_on_known_volatility_ratios():
    favorite = NAMES[0]
    weights, info = budget(*_panel([favorite]))
    assert weights[favorite] == pytest.approx(1.45 / 20)
    assert info["scale"] == 1
    # 1.2x name volatility raises full-tilt variance share above 12.5%.
    reduced, risk = budget(*_panel([favorite], first_multiplier=1.2))
    assert risk["scale"] == pytest.approx(0.5)
    assert reduced[favorite] == pytest.approx(1.225 / 20)
    assert risk["max_variance_share"] <= RISK_CAP
    inherited, log = budget(*_panel([favorite], first_multiplier=3))
    assert log["inherited"] == [favorite]
    assert inherited == pytest.approx(dict.fromkeys(NAMES, 0.05))


def test_ten_names_already_saturate_the_single_name_cap():
    rows, tapes, days, day = _panel([NAMES[0]])
    weights, log = budget(rows[:10], tapes, days, day)
    assert log["scale"] == 0.0
    assert weights == pytest.approx(dict.fromkeys(NAMES[:10], 0.1))


def test_sector_cluster_and_tracking_error_limits_bind():
    fuel = {s for s in NAMES if SECTOR[s] == "power_fuel"}
    weights, risk = budget(*_panel(fuel))
    assert 0 < risk["scale"] < 1
    assert fsum(weights[s] for s in fuel) == pytest.approx(0.25)
    cohort = ("NVDA.US", "MSFT.US", "MU.US", "ETN.US", "FIX.US")
    rows, tapes, days, day = _panel(cohort)
    for s in cohort:
        tapes[s] = tapes[cohort[0]]
    weights, risk = budget(rows, tapes, days, day)
    assert any(
        g["group"] == "correlated" and g["symbols"] == sorted(cohort)
        for g in risk["groups"]
    )
    assert fsum(weights[s] for s in cohort) == pytest.approx(0.25)
    _, volatile = budget(*_panel(NAMES[:8], amplitude=0.2))
    assert volatile["annual_equity_te"] == pytest.approx(TRACKING_ERROR)


def test_exactly_half_mature_accepted_short_and_inactive_names_stay_equal():
    rows, tapes, days, day = _panel(NAMES[:5])
    for s in NAMES[10:]:
        tapes[s] = {day: tapes[s][day]}
    rows[0] = {"symbol": NAMES[0], "day": day, "active": False}
    weights, risk = budget(rows, tapes, days, day)
    assert risk["short"] == NAMES[10:]
    assert risk["eligible"] == 9
    assert risk["breadth"] == pytest.approx(0.5)
    for s in [NAMES[0], *NAMES[10:]]:
        assert weights[s] == pytest.approx(0.05)
        assert risk["signals"][s] == {"combined": 0}
    tapes[NAMES[9]].pop(days[1])
    with pytest.raises(ValueError):
        budget(rows, tapes, days, day)


def test_ignores_opens_future_labels_and_prices_beyond_the_decision_window():
    rows, tapes, days, day = _panel(NAMES[:7], spy=-0.001)
    expected = budget(rows, tapes, days, day)
    for tape in tapes.values():
        tape["2023-12-31"] = (0, float("nan"))
        tape[day] = (float("nan"), tape[day][1])
        tape["2024-04-01"] = (0, -1)
    for row in rows:
        row["future_return"] = float("inf")
    assert (
        budget(rows[::-1], tapes, ["2023-12-31", *days, "2024-04-01"], day) == expected
    )


@pytest.mark.parametrize("symbol", ["SPY.US", "BE.US"])
def test_missing_tapes_and_invalid_decision_quotes_fail_closed(symbol):
    rows, tapes, days, day = _panel(NAMES[:7])
    tapes[symbol][day] = (100, float("nan"))
    with pytest.raises(ValueError):
        budget(rows, tapes, days, day)
    tapes.pop(symbol)
    with pytest.raises(ValueError):
        budget(rows, tapes, days, day)


def test_invalid_pool_session_or_signal_cannot_trigger_allocation():
    rows, tapes, days, day = _panel(NAMES[:7])
    for patch in (
        {"day": days[-2]},
        {"symbol": "UNKNOWN.US"},
        {"price": 0},
        {"upper": {"value": float("inf")}},
        {"execution_score": 2},
        {"gap": float("nan")},
        {"base": {"growth": None}},
    ):
        with pytest.raises(ValueError):
            budget([{**rows[0], **patch}, *rows[1:]], tapes, days, day)
    for subset in (rows[:9], [*rows, rows[0]]):
        with pytest.raises(ValueError):
            budget(subset, tapes, days, day)
    for sessions in (days[1:], [*days, day], days[:-1]):
        with pytest.raises(ValueError):
            budget(rows, tapes, sessions, day)
    tapes["SPY.US"].pop(days[12])
    with pytest.raises(ValueError):
        budget(rows, tapes, days, day)
