"""Order timing, exclusion, cash, and replay checks for the V2 trial."""

import json

import pytest

from harness.v2_backtest import (
    _holdings,
    decision,
    overlay,
    plans_for_case,
    rank,
    verify_daily,
)

CORE = {"A.US": 0.3, "B.US": 0.2, "C.US": 0.1}


def _signal(**changes):
    return {
        "alert": True,
        "score": 1,
        "price": 100,
        "band": [100, 120, 140],
        "eligible": True,
        "buy": [90, 100],
        **changes,
    }


def test_three_universes_and_tie_breaks():
    rows = {
        "C": _signal(score=2, eligible=False),
        "B": _signal(price=90),
        "A": _signal(price=90),
        "D": _signal(price=80),
        "E": _signal(alert=False),
        "F": _signal(band=None),
        "G": _signal(price=100),
        "H": _signal(band=[90, float("inf"), 130]),
    }
    assert rank(rows, "alert") == ["C", "D", "A", "B", "G"]
    assert rank(rows, "eligible") == ["D", "A", "B", "G"]
    assert rank(rows, "v2") == ["A", "B", "G"]


def test_open_cancels_without_selecting_another_symbol():
    rows = {"A.US": _signal(score=2), "B.US": _signal()}
    d, entry = "2025-01-31", "2025-02-03"
    raw = {"A.US": {entry: (101, 99)}, "B.US": {entry: (97, 80)}}
    w, info = decision("v2", rows, CORE, raw, d, entry)
    assert (
        w == CORE and info["chosen"] == "A.US" and info["status"] == "outside_at_open"
    )
    assert decision("eligible", rows, CORE, raw, d, entry)[1]["status"] == "filled"
    assert (
        decision("v2", rows, CORE, {"A.US": {}}, d, entry)[1]["status"]
        == "missing_open"
    )


def test_split_between_signal_and_fill_does_not_change_buy_band():
    d, entry = "2024-07-12", "2024-07-15"
    w, info = decision(
        "v2", {"AVGO.US": _signal()}, CORE, {"AVGO.US": {entry: (9.5, 99)}}, d, entry
    )
    assert info["status"] == "filled" and info["open_asof"] == 95
    assert w["AVGO.US"] == pytest.approx(0.03)


def test_pro_rata_spend_preserves_cash_and_respects_cap():
    result = overlay(CORE, "D.US")
    assert sum(result.values()) == pytest.approx(sum(CORE.values()))
    assert result["A.US"] / result["B.US"] == pytest.approx(1.5)
    assert overlay({"A": 0.399, "B": 0.3, "C": 0.2}, "A")["A"] == pytest.approx(0.4)
    assert overlay({"A": 0.4, "B": 0.3, "C": 0.2}, "A")["A"] == 0.4
    assert overlay({"A": 0.2}, "B") == {"A": 0.2}
    with pytest.raises(ValueError):
        overlay({"A": 0.5}, "B")


def test_rebuild_excludes_before_ranking_and_ignores_future_return_labels():
    d, entry = "2025-01-31", "2025-02-03"
    data = {d: {s: _signal() for s in CORE}}
    data[d]["SNDK.US"] = _signal(score=99)
    raw = {s: {entry: (100, 100)} for s in CORE}
    row = {
        "asof": d,
        "previous": json.dumps(CORE),
        "watchlist": json.dumps(CORE),
        "previous_return": "malformed",
    }
    plan = plans_for_case([row], data, raw, [d, entry], ["SNDK.US"])[0]
    assert all(x["chosen"] == "A.US" for x in plan["decisions"].values())
    assert all("SNDK.US" not in w for w in plan["weights"].values())
    with pytest.raises(ValueError, match="universes"):
        plans_for_case([row], data, raw, [d, entry], [])


def test_holding_return_ends_at_next_open_then_last_close():
    monthly = [
        {
            "entry": "a",
            "asof": "a0",
            "previous": {},
            "previous_return": 0.01,
            "v2": {"X": 0.03},
            "v2_return": 0.02,
        },
        {
            "entry": "b",
            "asof": "b0",
            "previous": {},
            "previous_return": 0.03,
            "v2": {"X": 0.03},
            "v2_return": 0.04,
        },
    ]
    plans = [
        {"decisions": {"v2": {"chosen": "X", "status": "filled"}}} for _ in monthly
    ]
    tapes = {"X": {"a": (10, 50), "b": (11, 35), "c": (22, 33)}}
    data = list(_holdings(monthly, plans, tapes, "c"))
    assert [r["stock_gross_return"] for r in data] == pytest.approx([0.1, 2])
    assert [r["net_portfolio_minus_v1"] for r in data] == pytest.approx([0.01, 0.01])


def test_daily_reconciliation_includes_watchlist():
    expected = {"day": "2020-01-03", "previous": "1", "watchlist": "1"}
    verify_daily([expected], [{"day": expected["day"], "previous": 1, "watchlist": 1}])
    with pytest.raises(ValueError, match="NAV"):
        verify_daily(
            [expected], [{"day": expected["day"], "previous": 1, "watchlist": 1.1}]
        )
