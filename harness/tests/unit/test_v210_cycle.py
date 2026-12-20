"""Synthetic second-leg, earnings and accounting safeguards for V2.10."""

from copy import deepcopy
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from analysis.v29_recovery import signals
from analysis.v210_cash import CAPEX, CFO, PRODUCTIVE, supplement
from analysis.v210_recovery import calendars
from harness.v210_replay import _facts, _test, assess


def _paths(stop=42):
    dates = [str(date(2021, 12, 1) + timedelta(days=i)) for i in range(43)]
    data = {
        k: {d: (100 + i, 100 + i) for i, d in enumerate(dates)} for k in ["SPY.US", "x"]
    }
    args = (data, dates, 31, stop, ["x"])
    return (*args, signals(*args))


def test_wait_starts_at_first_execution_and_one_order_per_session():
    args = _paths()
    a = calendars(*args)
    assert len(a["first_only"]) == 1
    assert a["original"][1]["entry"] == a["rising"][1]["entry"] == args[1][34]
    second = a["confirmed"][1]
    assert a["wait"][1] == second
    assert second["entry"] == args[1][38] and second["asof"] == args[1][37]
    assert second["held_sessions"] == 5
    changed = deepcopy(args)
    changed[0]["SPY.US"][args[1][38]] = (1, 1)
    assert calendars(*changed)["confirmed"] == a["confirmed"]


def test_wait_does_not_cross_month_end_or_use_execution_closes():
    args = _paths(stop=37)
    assert len(calendars(*args)["confirmed"]) == 1
    with pytest.raises(ValueError):
        calendars(*args[:-1], args[-1][:1])


def test_index_above_average_is_insufficient_if_ma_is_falling():
    tapes, days, first, stop, members, _ = _paths(stop=39)
    for i in range(19):
        tapes["SPY.US"][days[i]] = (165, 165)
    args = (tapes, days, first, stop, members)
    old = signals(*args)
    result = calendars(*args, old)
    assert len(result["wait"]) == 2
    assert len(result["confirmed"]) == 1


def test_liquidation_and_cagr_use_month_count_not_trade_count():
    tapes, days, first, stop, members, old = _paths()
    p = {
        "asof": days[first - 1],
        "entry": days[first],
        "pool": members,
        "risk": {"defensive": True},
        "paths": calendars(tapes, days, first, stop, members, old),
        "weights": {
            s: {"x": 0.9}
            for s in ("v1", "watchlist", "selection_only", "equal_reserve", "new")
        },
    }
    metrics, daily, orders, episodes = _test([p], days[stop], tapes, bp=0)
    v = metrics["models"]["v210"]
    expected = (0.9 / (100 + first) + 0.05 / (100 + 33) + 0.05 / (100 + 38)) * (
        100 + stop
    )
    assert v["final"] == pytest.approx(expected)
    assert v["cagr"] == pytest.approx(expected**12 - 1)
    assert v["orders"] == 3 and v["months"] == 1
    assert episodes[0]["old_second"] != episodes[0]["new_second"]
    assert len([o for o in orders if o["rule"] == "monthly"]) == 1
    assert daily[-1]["watchlist"] == pytest.approx(
        0.1 + 0.9 * (100 + stop) / (100 + first)
    )


def _input(s, acc, end, filed):
    return {
        "day": "2024-01-02",
        "symbol": s,
        "context": {
            "quarter_sources": [
                {"accession": acc, "filed": filed, "sec_filed": filed, "end": end}
            ]
        },
        "qs": [{"end": end, "filed": filed, "fcf": None}],
    }


def test_nvidia_uses_same_year_differences_not_later_comparatives():
    docs = []
    for fp, key, end, filed, value in [
        ("Q1", "0001045810-22-000079", "2022-05-01", "2022-05-27", 1731),
        ("Q2", "0001045810-22-000147", "2022-07-31", "2022-08-31", 3001),
    ]:
        docs.append(
            {
                "cik": 1045810,
                "fp": fp,
                "accession": key,
                "filed": filed,
                "end": end,
                "form": "10-Q",
                "facts": {("2022-01-31", end): {CFO: {value * 1e6}}},
            }
        )
    row = _input("NVDA.US", docs[1]["accession"], docs[1]["end"], docs[1]["filed"])
    h = SimpleNamespace(_issuer=lambda s: (docs,))
    x, e = supplement(h, row)
    assert row["qs"][0]["fcf"] is None
    assert x["qs"][0]["fcf"] == 837 and e[0]["current"]["capex"] == 794
    row["day"] = "2022-08-31"
    assert not supplement(h, row)[1]
    row["day"] = "2022-09-01"
    docs[0]["filed"] = "2022-09-02"
    assert not supplement(h, row)[1]


def test_annual_intangibles_produce_a_bound_not_an_exact_amount():
    docs = []
    for fp, key, end, filed, value, cap, tag in [
        ("Q3", "0001596532-22-000294", "2022-09-30", "2022-11-01", 400, 30, CAPEX),
        ("FY", "0001596532-23-000016", "2022-12-31", "2023-02-14", 455, 45, PRODUCTIVE),
    ]:
        docs.append(
            {
                "cik": 1596532,
                "fp": fp,
                "accession": key,
                "end": end,
                "filed": filed,
                "form": "10-Q" if fp == "Q3" else "10-K",
                "facts": {("2022-01-01", end): {CFO: {value * 1e6}, tag: {cap * 1e6}}},
            }
        )
    row = _input("ANET.US", docs[1]["accession"], docs[1]["end"], docs[1]["filed"])
    row["qs"].extend([{"fcf": 1} for _ in range(3)])
    row["context"]["quarter_sources"].extend([{} for _ in range(3)])
    h = SimpleNamespace(_issuer=lambda s: (docs,))
    x, e = supplement(h, row)
    assert (e[0]["low"], e[0]["high"], e[0]["method"]) == (40, 55, "bounded")
    assert x["qs"][0]["fcf"] == 40
    row["qs"][2]["fcf"] = -10
    assert not supplement(h, row)[1]


def test_pending_announcement_never_counts_stale_items_as_coverage():
    x = {
        "qs": [],
        "shares": 555,
        "context": {"pending_8k": "2022-06-01", "net_debt": 200},
    }
    item = _facts(x, {"status": "pending_8k", "active": False})
    assert not any(item[k] for k in ("shares", "debt", "four", "valued", "fcf"))


def test_full_period_pass_is_not_stability():
    tests = {
        k: {"models": {"v210": {"pass": True}}}
        for k in ("main", "20bp", "no_sndk", "no_leaders")
    }
    s = {
        "rolling": {k: {"win_rate": 0.75} for k in ("12", "24", "36")},
        "full_years": {"win_rate": 0.5},
        "paired": {"p05": 0.001},
    }
    assert assess(tests, s)["main_pass"] and not assess(tests, s)["stable"]
    s["full_years"]["win_rate"] = 0.75
    assert assess(tests, s)["stable"]
    tests["no_sndk"]["models"]["v210"]["pass"] = False
    assert not assess(tests, s)["stable"]
