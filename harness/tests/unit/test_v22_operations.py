"""Operating conversions, date boundaries and cohort guardrails for V2.2."""

from copy import deepcopy

import pytest

from analysis.v22_operations import (
    BOOK,
    LOCKED,
    bloom,
    evaluate,
    marvell,
    memory,
    project_three,
    visible,
)
from harness.tests.unit.test_v2_model import fixture
from harness.v22_replay import summary, timing


def inputs(symbol):
    return {
        "symbol": symbol,
        "day": "2026-12-18",
        "qs": [{"end": "2026-10-31" if symbol == "MRVL.US" else "2026-09-30"}],
    }


def op():
    return {
        "shares": 905,
        "net_debt": 500,
        "guide": 3900,
        "guide_margin": 0.27,
        "step": 0.23,
    }


def test_calendar_delayed_information_and_duplicate_guard():
    assert "contract" not in visible("BE.US", "2026-04-13", BOOK)
    assert visible("BE.US", "2026-04-14", BOOK)["contract"]["firm_mw"] == 1200
    early = visible("MRVL.US", "2026-05-27", BOOK)
    assert early["outlook"]["demand"] == 15000
    assert visible("MRVL.US", "2026-05-28", BOOK)["outlook"]["demand"] == 16500
    assert visible("MRVL.US", "2026-05-28", BOOK)["supply"] == early["supply"]
    assert "standalone_check" not in visible("MRVL.US", "2026-12-17", BOOK)
    with pytest.raises(ValueError):
        visible("MRVL.US", "2026-05-27", [early["supply"]] * 2)


def test_pipeline_not_counted_twice_and_capacity_is_average():
    e = visible("BE.US", "2026-12-18", BOOK)
    initial = bloom(op(), e, 1)
    assert initial["opening"] == max(
        initial["backlog_after_runoff"], initial["oracle_residual"]
    )
    for kind, field in (
        ("buyer", "purchase"),
        ("contract", "framework_mw"),
        ("framework", "headline_mw"),
        ("backlog", "includes_service"),
    ):
        modified = deepcopy(e)
        modified[kind][field] *= 100
        assert bloom(op(), modified, 1) == initial
    assert sum(x["existing"] for x in initial["rows"]) <= initial["opening"]
    assert initial["rows"][0]["average_mw"] == 2375
    for x in initial["rows"]:
        assert x["accepted_mw"] <= x["available_mw"]
        assert x["capacity_mw"] <= 5000
        assert x["product"] == pytest.approx(x["existing"] + x["new_needed"])
        assert x["sales"] == pytest.approx(x["product"] + x["other"])
        assert x["eps"] * x["shares"] == pytest.approx(x["net"])


def test_foundry_payments_are_not_revenue_and_amortization_once():
    e = visible("MRVL.US", "2026-12-18", BOOK)
    baseline = marvell(op(), e, 1)
    altered = deepcopy(e)
    altered["partnership"]["investment"] *= 100
    altered["outlook"]["supplier_prepayment"] *= 100
    altered["standalone_check"]["sales"] = [1, 1, 1]
    assert marvell(op(), altered, 1) == baseline
    altered["supply"]["commitments"] = [0, 0, 0]
    assert [x["sales"] for x in marvell(op(), altered, 1)["rows"]] == [
        x["sales"] for x in baseline["rows"]
    ]
    for x in baseline["rows"]:
        assert x["op"] == pytest.approx(x["sales"] * x["before_amort"] - x["amort"])
        assert x["sales"] == pytest.approx(min(x["request"], x["delivery_proxy"]))
    altered["outlook"]["orders"] = False
    with pytest.raises(ValueError):
        marvell(op(), altered, 1)


@pytest.mark.parametrize("sym", ["BE.US", "MRVL.US"])
def test_stub_discount_and_no_cross_vintage(sym):
    x = inputs(sym)
    events = visible(sym, x["day"], BOOK)
    vals = [project_three(x, {"guided": op()}, events, i, LOCKED) for i in range(3)]
    assert vals[0]["value"] < vals[1]["value"] < vals[2]["value"]
    a = vals[1]
    assert 2 < a["discount_years"] < 2.2
    assert a["value"] == pytest.approx(
        a["pe"] * a["rows"][2]["eps"] / (1 + a["rate"]) ** a["discount_years"]
    )
    x["qs"][0]["end"] = "2026-01-31"
    with pytest.raises(ValueError):
        project_three(x, {"guided": op()}, events, 1, LOCKED)


def test_price_free_memory_and_bounds():
    obs = fixture()
    model = evaluate(obs)
    obs["context"].update(z_mid=2000, price=0.01)
    assert evaluate(obs) == model
    assert not model["execution"] and not model["eligible"]
    v = {"guide_margin": 0.7, "guide": 8000}
    est = {"eps": 25, "pe": 20}
    loose = memory(v, est, {})
    strong = memory(v, est, {"agreements": {"count": 3}})
    assert 0 < loose["center"] < strong["center"] <= 500
    assert strong["contract_coverage"] == 0
    obs["qs"] = []
    assert evaluate(obs)["band"] is None


def test_matched_samples_and_no_gap_changes():
    a = {
        "symbol": "BE.US",
        "published": "2026-03-01",
        "topic": "123",
        "z": 100,
        "z_band": [90, 110],
        "v20": None,
        "v21": 20,
        "v22": 40,
        "close": 80,
        "v21_band": [15, 20, 25],
        "v22_band": [36, 40, 44],
        "fiscal": "2025-12-31",
    }
    b = {**a, "published": "2026-03-15", "topic": "124", "v22": 100, "z": 200}
    assert timing([a, b], "v22")["pairs"] == 0
    m = summary([a, b])
    assert m["scores"]["common"]["n"] == 2 and m["scores"]["all_three"]["n"] == 0
