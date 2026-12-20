"""Dated scenarios, reinvestment and separate market inversion."""

import json
from copy import deepcopy
from datetime import date, timedelta

import pytest

from analysis.v26_ceiling import SECTORS, ceiling


def sample(symbol="NVDA.US", count=4):
    dates = ["2024-12-31", "2024-09-30", "2024-06-30", "2024-03-31"]
    qs = [
        {
            "end": end,
            "filed": str(date.fromisoformat(end) + timedelta(days=30)),
            "revenue": 125.0,
            "prior_revenue": 100.0,
            "operating": 37.5,
            "fcf": 24.0,
        }
        for end in dates[:count]
    ]
    return {
        "symbol": symbol,
        "day": "2025-02-28",
        "shares": 10.0,
        "qs": qs,
        "context": {"net_debt": 0.0, "dates": ["2025-01-30"]},
    }


def test_price_only_changes_inverse_and_no_mutation():
    data = sample()
    copy = deepcopy(data)
    unpriced = ceiling(data, None)
    assert unpriced["status"] == "ok" and unpriced["quality"] == "full"
    for n, p in unpriced["horizons"].items():
        assert p["implied_growth"] is None
        priced = ceiling(data, p["base_value"])["horizons"][n]
        assert priced["implied_growth"] == pytest.approx(p["base_growth"])
        raised = ceiling(data, p["base_value"] * 1.3)["horizons"][n]
        assert raised["implied_growth"] > priced["implied_growth"]
        for k, v in p.items():
            if not k.startswith("implied_"):
                assert priced[k] == raised[k] == v
        assert p["upper_value"] >= p["base_value"] > 0
        assert p["upper_eps"] >= p["base_eps"] > 0
        assert p["base_sales"] == pytest.approx(500 * (1 + p["base_growth"]) ** int(n))
    assert (
        unpriced["horizons"]["3"]["upper_steps"]
        == unpriced["horizons"]["5"]["upper_steps"][:3]
    )
    assert data == copy


def test_all_industry_routes_and_implied_status():
    assert len(SECTORS) == 20
    for s in SECTORS:
        v = ceiling(sample(s), 1e8)
        assert v["status"] == "ok"
        assert v["horizons"]["3"]["implied_status"] == "outside_search_range"
        assert v["horizons"]["5"]["implied_growth"] is None
        json.dumps(v, allow_nan=False)
    assert ceiling(sample("UNK.US"), 10)["status"] == "unmapped_sector"


@pytest.mark.parametrize("count", [1, 2, 3])
def test_early_history_flags_and_never_fills_missing_yoy(count):
    data = sample(count=count)
    for q in data["qs"]:
        q.pop("prior_revenue")
    res = ceiling(data, 100)
    assert res["quality"] == "partial" and res["quarter_count"] == count
    assert res["ttm_fcf"] is None and res["yoy"] is None
    assert "flat_sales_no_comparable" in res["flags"]
    assert res["annual_sales"] == 500
    assert res["horizons"]["5"]["base_growth"] == pytest.approx(0.0)
    # Constant sales and zero reinvestment reduce to a perpetuity.
    assert res["horizons"]["5"]["base_value"] == pytest.approx(
        500 * 0.30 * 0.80 / 0.11 / 10
    )


@pytest.mark.parametrize(
    "field,bad",
    [
        ("shares", None),
        ("shares", 0),
        ("shares", True),
        ("shares", float("inf")),
        ("day", "2025-01-30"),
        ("day", "2025-10-01"),
        ("qs", []),
    ],
)
def test_invalid_inputs_fail_closed(field, bad):
    res = ceiling({**sample(), field: bad}, 10)
    assert res["status"] != "ok" and not res["horizons"]
    json.dumps(res, allow_nan=False)


def test_dated_disclosures_and_earnings_gate():
    data = sample()
    data["context"]["dates"] = [data["day"]]
    assert ceiling(data, None)["status"] == "unpublished_evidence"
    data = sample()
    data["qs"][0]["filed"] = data["day"]
    assert ceiling(data, None)["status"] == "invalid_disclosure_date"
    data = sample()
    data["qs"].pop(1)
    assert ceiling(data, None)["status"] == "nonconsecutive_quarters"
    data = sample()
    data["context"]["pending_8k"] = "2025-02-25"
    assert ceiling(data, None)["status"] == "pending_8k"


def test_sndk_balance_needs_same_quarter_and_strictly_earlier_release():
    data = sample("SNDK.US", 1)
    data["context"]["net_debt"] = None
    data["qs"][0].update(end="2025-10-03", filed="2025-11-01")
    data["day"] = "2025-11-06"
    assert ceiling(data, None)["status"] == "missing_net_debt"
    data["day"] = "2025-11-07"
    res = ceiling(data, None)
    assert res["balance_filed"] == "2025-11-06" and res["net_debt"] == -91
    data["qs"][0]["end"] = "2025-10-02"
    assert ceiling(data, None)["status"] == "missing_net_debt"


def test_no_debt_invention_no_double_count_and_dilution():
    data = sample()
    data["context"]["net_debt"] = None
    assert ceiling(data, 100)["status"] == "missing_net_debt"
    data = sample()
    base = ceiling(data, 100)["horizons"]["3"]
    data["context"]["net_debt"] = -100.0
    other = ceiling(data, 100)["horizons"]["3"]
    assert other["base_value"] == pytest.approx(base["base_value"] + 10)
    assert other["base_eps"] == base["base_eps"]
    data = sample()
    data["context"]["annual_dilution"] = 0.04
    diluted = ceiling(data, 100)["horizons"]["3"]
    assert diluted["base_eps"] == pytest.approx(base["base_eps"] / 1.04**3)
    assert diluted["base_value"] < base["base_value"]


def test_zero_fcf_neutral_cash_bonus_capacity_and_roic():
    data = sample("BE.US")
    full = ceiling(data, 100)
    for q in data["qs"]:
        q["fcf"] = -5.0
    weak = ceiling(data, 100)
    assert weak["status"] == "ok" and weak["first_growth"] < full["first_growth"]
    data["context"].update(orders=True, customer=True, supply=True)
    assert ceiling(data, 100)["first_growth"] > weak["first_growth"]
    data["context"]["metrics"] = {"capacity_mw": 500, "target_capacity_mw": 525}
    limited = ceiling(data, 100)
    assert limited["upper_first_growth"] == pytest.approx(0.05)
    data["context"]["invested_capital_usdm"] = 500
    actual = ceiling(data, 100)
    assert actual["roic_proxy"] == pytest.approx(0.24)
    assert "sector_turnover_proxy" not in actual["flags"]


def test_fading_growth_and_cash_reinvestment():
    data = sample("MU.US")
    mid = ceiling(data, None)
    h = mid["horizons"]["3"]
    assert h["base_margin"] == pytest.approx(0.20)
    assert h["upper_margin"] == pytest.approx(0.30)
    assert mid["horizons"]["5"]["base_growth"] < h["base_growth"]
    assert h["base_steps"][0] > h["base_steps"][1] > h["base_steps"][2]
    # Independently rebuild year-end cash, discount and stable growth.
    pv, sales = 0, 500
    for t, g in enumerate(h["base_steps"], 1):
        old = sales
        sales *= 1 + g
        pv += (sales * 0.20 * 0.8 - (sales - old) / 1.2) / 1.12**t
    pv += sales * (1.02 * 0.20 * 0.8 - 0.02 / 1.2) / (0.12 - 0.02) / 1.12**3
    assert h["base_value"] == pytest.approx(pv / 10.0)


def test_guide_is_not_added_to_revenue_and_low_returns_skip_inverse():
    data = sample()
    data["context"]["next_sales"] = [148, 152]
    res = ceiling(data, None)
    assert res["guide_yoy"] == pytest.approx(0.20)
    assert res["annual_sales"] == 500
    data = sample("WMB.US")
    for q in data["qs"]:
        q.update(operating=10.0, prior_revenue=125.0)
    assert (
        ceiling(data, 1.0)["horizons"]["3"]["implied_status"]
        == "low_incremental_return"
    )


def test_reconciled_live_rows_require_both_flags_and_all_comparables():
    data = sample()
    for q in data["qs"]:
        q.update(filed=None, prior_operating=25.0)
    assert ceiling(data, None, allow_live=True)["status"] == "invalid_disclosure_date"
    data["context"]["verified_live"] = True
    assert ceiling(data, None)["status"] == "live_snapshot_excluded"
    res = ceiling(data, None, allow_live=True)
    assert res["status"] == "ok" and "postclose_snapshot_only" in res["flags"]
    data["qs"].pop()
    assert ceiling(data, None, allow_live=True)["status"] == "live_snapshot_excluded"
