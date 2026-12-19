from copy import deepcopy
from math import prod

import pytest

from analysis.ab_risk import RULES, allocate, factors
from harness.ab_backtest import annual, walk_forward
from harness.ab_portfolio import replay, signals
from harness.ab_review import review
from harness.risk_attribution import attribute

DAY = "2022-12-30"


def candidate(s, value=80, eligible=False, leading=False):
    return {
        "symbol": s,
        "day": DAY,
        "price": 100,
        "new": value,
        "growth": {
            "eligible": eligible,
            "cash_positive": True,
            "revenue_yoy": 0.3,
            "stage": "sustained",
        },
        "leading": {"day": DAY, "families": ["orders"] if leading else []},
    }


def inputs():
    rows = [
        candidate("A", 140),
        candidate("B", 110),
        candidate("C", 70, leading=True),
        candidate("D", 40, eligible=True),
    ]
    info = {
        s: {"up": True, "momentum": 0.2, "returns": [0.01, -0.02, 0.01]}
        for s in ["SPY.US", "A", "B", "C", "D"]
    }
    return rows, info


def test_quarterly_priority_and_valuation_are_separate():
    rows, info = inputs()
    w = allocate(rows, info)
    assert w["reserve"] == {"A": 0.5, "D": 0.5}
    assert w["supported"]["D"] == pytest.approx(0.3625)
    assert w["priced"] == w["equal"]
    rows[-1]["growth"]["eligible"] = False
    x = allocate(rows, info)
    assert x["reserve"] == {"A": 0.5, "C": 0.5}
    assert x["priced"]["C"] == pytest.approx(0.3625)
    for r in rows:
        r.update(cape=200, ret=90)
    assert x == allocate(rows[::-1], info)
    assert all(not g for g in allocate(rows[:2], info).values())


def test_risk_constraints_and_no_phantom_reinvestment():
    rows, info = inputs()
    for s in ["A", "B", "C", "SPY.US"]:
        info[s]["up"] = False
    a = allocate(rows, info)
    assert sum(a["market"].values()) == pytest.approx(0.5)
    assert a["rotate"] == {"D": 0.4}
    assert a["stock"] == a["both"] == {"D": a["blend"]["D"]}
    assert sum(a["volatility"].values()) < 1
    info["A"]["returns"] = None
    b = allocate(rows, info)
    assert b["volatility"] == b["blend"]
    for w in b.values():
        assert 0 <= sum(w.values()) <= 1 + 1e-12
    for k in (*RULES["exploratory"], *RULES["combined"]):
        assert max(b[k].values()) <= 0.4 + 1e-12


def test_features_ignore_future_and_exclude_before_selection():
    rows, _ = inputs()
    calendar = (
        ["2021-12-31"]
        + [f"2022-{i:02d}-01" for i in range(1, 13)]
        + [DAY, "2023-01-03"]
    )
    tape = {d: (1, 1) for d in calendar}
    tapes = {s: dict(tape) for s in ["SPY.US", "A", "B", "C", "D"]}
    plans = signals([DAY, calendar[-1]], rows, tapes, drop=("D",))
    assert plans[0]["weights"]["reserve"] == {"A": 0.5, "C": 0.5}
    del tapes["D"]
    tapes["C"][calendar[-1]] = (100, 100)
    assert plans == signals([DAY, calendar[-1]], rows, tapes, drop=("D",))
    del tapes["A"]["2022-07-01"]
    assert factors(DAY, ["A"], tapes, calendar)["A"]["up"] is None
    tapes["A"][DAY] = (1, 2)
    assert factors(DAY, ["A"], tapes, calendar)["A"]["momentum"] == 0
    assert factors(DAY, ["A"], tapes, calendar[1:])["A"]["momentum"] is None


def test_monthly_open_accounting_partial_cash_and_gaps():
    a, b, c, d, e = [
        "2022-01-31",
        "2022-02-01",
        "2022-02-28",
        "2022-03-01",
        "2022-03-31",
    ]
    prices = dict(
        zip([a, b, c, d, e], [(1, 1), (100, 95), (90, 100), (120, 140), (140, 150)])
    )
    tapes = {"SPY.US": prices, "A": prices}
    plans = [
        {"asof": day, "pool": ["A"], "weights": {"equal": {"A": 1.0}, "risk": weights}}
        for day, weights in [(a, {"A": 0.5}), (c, {})]
    ]
    stats, m, nav, ledger = replay(plans, e, tapes, fee=0.01)
    assert stats["risk"]["total"] == pytest.approx(
        0.5 + 0.5 * 120 / 100 * 0.99 / 1.01 - 1
    )
    assert nav[1]["risk"] == pytest.approx(0.5 + 0.5 / 1.01)
    assert nav[2]["risk"] == nav[-1]["risk"]
    assert prod(1 + x["equal_return"] for x in m) == pytest.approx(
        1.5 * (0.99 / 1.01) ** 2
    )
    for k in stats:
        attribute(nav, ledger, k, "initial", e)
    assert next(iter(annual(m, "double", ["risk"])))["active"] == 1
    invalid = deepcopy(plans)
    invalid[0]["weights"]["risk"] = {"A": 1.1}
    with pytest.raises(ValueError):
        replay(invalid, e, tapes)


def test_annual_selection_uses_only_decision_close():
    days = ["2022-10-31", "2022-11-01", "2022-11-30", "2022-12-01", DAY, "2023-01-03"]
    rules = {
        **RULES,
        "training_months": 2,
        "training_active": 2,
        "tests": ["test"],
        "exploratory": [],
        "combined": [],
        "fee": 0,
    }
    plans = [
        {
            "asof": x,
            "pool": ["A", "B"],
            "weights": {"equal": {"A": 1}, "test": {"B": 1}},
        }
        for x in days[::2]
    ]
    tapes = {
        "SPY.US": dict.fromkeys(days, (1, 1)),
        "A": dict.fromkeys(days, (1, 1)),
        "B": dict.fromkeys(days, (1, 1)),
    }
    tapes["A"][DAY] = (1, 0.5)
    tapes["B"][DAY] = (1, 1.1)
    del tapes["A"][days[-1]], tapes["B"][days[-1]]
    out, log = walk_forward(plans, tapes, rules)
    assert log[0]["choice"] == "test"
    assert [v["rule"] for v in out] == ["equal", "equal", "test"]


def test_close_no_execution_no_frozen_no_future():
    rows, _ = inputs()
    close = {
        "valuation": {
            "price_date": DAY,
            "watchlist_assessments": [
                {"symbol": r["symbol"], "price_date": DAY, "current_price": 100}
                for r in rows
            ],
        },
        "valuation_lab": {
            "price_date": DAY,
            "rows": [
                {
                    "symbol": r["symbol"],
                    "annual": {"new": {"band": [1, r["new"], 200]}},
                    "growth": r["growth"],
                    "gate_state": "available",
                }
                for r in rows
            ],
        },
        "leading_signals": {
            "as_of": DAY,
            "rows": [{"symbol": r["symbol"], **r["leading"]} for r in rows],
        },
        "changes": {
            "rows": [{"symbol": r["symbol"], "state": "available"} for r in rows]
        },
    }
    original = deepcopy(close)
    chosen = review(close)
    assert chosen["execution"] is False and chosen["priorities"][1]["symbol"] == "D"
    assert original == close
    close["changes"]["rows"][-1]["state"] = "frozen"
    assert review(close)["priorities"][1]["symbol"] == "C"
    close["leading_signals"]["as_of"] = "2023-01-03"
    assert review(close)["priorities"] == []
