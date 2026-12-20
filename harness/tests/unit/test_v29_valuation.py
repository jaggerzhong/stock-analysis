"""Synthetic monthly formation cohorts without market or account access."""

import json
from copy import deepcopy
from datetime import date, timedelta

import pytest

from harness.v29_valuation import evaluate


@pytest.fixture
def example():
    day = date(2021, 12, 31)
    market = {}
    while day < date(2025, 1, 1):
        if day.weekday() < 5:
            market[day.isoformat()] = (1, 1)
        day += timedelta(days=1)
    tapes = {"SPY.US": market}
    rows = []
    for i, symbol in enumerate("ABCDE"):
        rows.append(
            {
                "day": "2021-12-31",
                "symbol": symbol,
                "version": "2.8",
                "price": 100,
                "base": {"value": 100 + 10 * i},
                "status": "ok" if i < 4 else "missing",
                "active": i < 3,
                "drivers": {"mode": "anchored" if i < 3 else "unavailable"},
            }
        )
        tapes[symbol] = {
            "2021-12-31": (9, 9),
            "2022-01-03": (10, 17),
            "2022-12-30": (42, 10 + i),
            "2023-12-29": (42, 20 - i),
            "2024-12-31": (42, 10),
        }
    return [{"asof": "2021-12-31", "pool": list("ABCDE"), "rows": rows}], tapes


def test_point_in_time_groups_and_adjusted_prices_with_unvalued_control(example):
    plans, tapes = example
    before = deepcopy(plans)
    summary, details = evaluate(plans, tapes, "2024-12-31")
    json.dumps((summary, details), allow_nan=False)
    assert plans == before
    assert len(details) == 15
    first = summary["12"]
    assert (
        first["pool_n"],
        first["valued_n"],
        first["active_n"],
        first["anchored_n"],
    ) == (5, 4, 3, 3)
    assert first["active"]["eligible_months"] == 0
    assert first["active"]["rank_ic"] is None
    assert [r["all_group"] for r in details[:5]] == [
        "expensive",
        "middle",
        "middle",
        "cheap",
        None,
    ]
    assert details[3]["upside"] == pytest.approx(0.30)
    assert (details[0]["entry"], details[0]["exit"]) == ("2022-01-03", "2022-12-30")
    stats = first["all"]
    fee = 0.9995 / 1.0005
    assert stats["rank_ic"] == stats["positive_ic_share"] == 1
    assert stats["spread"] == pytest.approx(0.3 * fee)
    assert stats["equal"] == pytest.approx(1.2 * fee - 1)
    assert stats["cheap_excess"] == pytest.approx(0.1 * fee)
    assert summary["24"]["all"]["rank_ic"] == -1
    assert summary["36"]["all"]["rank_ic"] is None
    assert summary["36"]["all"]["spread"] == 0


def test_incomplete_calendar_and_missing_nonvalued_price_never_shrink_pool(example):
    plans, tapes = example
    del tapes["E"]["2022-12-30"]
    tapes["A"]["2023-12-29"] = (1, -1)  # Must not be read.
    stats, rows = evaluate(plans, tapes, "2023-12-20")
    assert stats["12"]["incomplete"] == stats["12"]["months"] == 1
    assert stats["12"]["all"]["eligible_months"] == 0
    assert stats["24"]["pending"] == stats["36"]["pending"] == 1
    assert all(r["outcome"] == "incomplete" and r["equal"] is None for r in rows[:5])
    assert all(r["outcome"] == "pending" and r["return"] is None for r in rows[5:])


def test_ties_share_groups_and_returns_never_enter_ranking(example):
    plans, tapes = example
    plans[0]["rows"][2]["base"]["value"] = 130
    plans[0]["rows"][3]["active"] = True
    stats, rows = evaluate(plans, tapes, "2022-12-31")
    assert rows[2]["active_group"] == rows[3]["active_group"] == "cheap"
    assert stats["12"]["active"]["rank_ic"] == pytest.approx(0.94868329805)
    tapes["C"]["2022-12-30"] = (10, 4)
    changed, other = evaluate(plans, tapes, "2022-12-31")
    assert [r["all_group"] for r in rows] == [r["all_group"] for r in other]
    assert changed["12"]["active"]["rank_ic"] < stats["12"]["active"]["rank_ic"]


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p["rows"][0].update(day="2022-01-03"),
        lambda p: p["rows"][0].update(version="2.8B"),
        lambda p: p["rows"][0].update(price=float("inf")),
        lambda p: p["rows"][0].update(status="missing"),
        lambda p: p["pool"].reverse(),
        lambda p: p["rows"].pop(),
    ],
)
def test_guard_against_mixed_vintages_or_inconsistent_inputs(example, edit):
    plans, tapes = example
    edit(plans[0])
    with pytest.raises(ValueError):
        evaluate(plans, tapes, "2024-12-31")
