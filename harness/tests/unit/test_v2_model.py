"""Point-in-time transitions, unit invariants and risk checks for the challenger."""

from copy import deepcopy

import pytest

from analysis.v2_model import evaluate, zones
from harness.v2_asof import DEBT_FIELDS, pending, reconciled, supplement
from harness.v2_timing import decision


def fixture():
    periods = (
        ("2026-01-02", "2026-01-29"),
        ("2025-10-03", "2025-11-06"),
        ("2025-06-27", "2025-08-14"),
        ("2025-03-28", "2025-05-07"),
    )
    quarters = [
        {
            "end": end,
            "filed": filed,
            "revenue": sales,
            "operating": profit,
            "prior_revenue": 1876,
            "prior_operating": 195,
            "fcf": 980,
        }
        for (end, filed), sales, profit in zip(
            periods, [3025, 2308, 1901, 1695], [1065, 176, 18, -1881]
        )
    ]
    return {
        "symbol": "SNDK.US",
        "day": "2026-01-30",
        "qs": quarters,
        "shares": 157,
        "context": {
            "supply": True,
            "demand": True,
            "dates": ["2026-01-29"],
            "next_sales": [4400, 4800],
            "gross": [0.649, 0.669],
            "metrics": {
                "next_gaap_opex_usdm": [496, 532],
                "asp_qoq_direction": 1,
                "bit_shipments_qoq_direction": 1,
            },
        },
    }


def test_center_independent_of_price_and_cape_and_reference():
    data = fixture()
    frozen = deepcopy(data)
    row = evaluate(**data)
    assert data == frozen
    assert row["alert"] and not row["eligible"] and not row["execution"]
    assert row["net_debt"] == -936 and row["state"] == "供需共振"
    assert row["spread"] > 3 and row["multiple"] == 25
    assert row["guide_margin"] == pytest.approx((4600 * 0.659 - 514) / 4600)
    assert row["first_sales"] == pytest.approx(
        4600 * (1 + 1.15 + 1.15 * 1.075 + 1.15 * 1.075 * 1.0375)
    )
    assert row["path"][-1][1] == pytest.approx(0.20)
    data["context"].update(price=50, cape=999, z_mid=9999)
    assert evaluate(**data) == row
    data["shares"] *= 8
    adjusted = evaluate(**data)
    for key in ("dcf", "earnings"):
        assert adjusted[key] * 8 == pytest.approx(row[key])


def test_fixed_shape_and_cash_accounted_once():
    assert zones(700) == {
        "band": [600, 700, 800],
        "buy": [300, 400],
        "sell": [840, 1120],
    }
    d = fixture()
    r = evaluate(**d)
    d["context"]["net_debt"] = -936 + 157
    updated = evaluate(**d)
    assert r["band"][1] - updated["band"][1] == pytest.approx(1)


@pytest.mark.parametrize(
    "corrupt",
    [
        "late",
        "end",
        "old",
        "gap",
        "debt",
        "shares",
        "gross",
        "event",
        "nan",
        "uncovered",
    ],
)
def test_no_prices_for_bad_snapshots(corrupt):
    d = fixture()
    q = d["qs"]
    ctx = d["context"]
    if corrupt == "late":
        q[0]["filed"] = d["day"]
    if corrupt == "end":
        q[0]["end"] = q[0]["filed"]
    if corrupt == "old":
        d["day"] = "2026-07-01"
    if corrupt == "gap":
        q[2]["end"] = "2025-06-01"
    if corrupt == "debt":
        d["symbol"] = "MU.US"
    if corrupt == "shares":
        d["shares"] = True
    if corrupt == "gross":
        ctx["gross"] = [64.9, 66.9]
    if corrupt == "event":
        ctx["dates"] = [d["day"]]
    if corrupt == "nan":
        q[2]["operating"] = float("nan")
    if corrupt == "uncovered":
        d["symbol"] = "DUK.US"
    r = evaluate(**d)
    assert (
        not r["eligible"]
        and r["reasons"]
        and r["band"] is r["buy"] is r["sell"] is None
    )


def test_price_decline_or_negative_cash_needs_other_evidence():
    d = fixture()
    d["context"]["metrics"]["asp_qoq_direction"] = -1
    row = evaluate(**d)
    assert row["state"] == "下行" and not row["alert"] and not row["eligible"]
    assert row["margin"] <= row["spot"]
    d = fixture()
    d["qs"][0]["fcf"] = -10
    assert not evaluate(**d)["backed"]
    d["context"]["orders"] = True
    assert evaluate(**d)["backed"]


def test_new_8k_pauses_stale_filing_but_only_after_publication():
    source = {"filed": "2022-07-01"}
    assert pending("MU.US", "2022-09-29", source) is None
    assert pending("MU.US", "2022-09-30", source) == "2022-09-29"
    assert pending("MU.US", "2022-10-10", {"filed": "2022-10-07"}) is None
    with pytest.raises(ValueError):
        pending("MU.US", "2027-01-01", source)
    stale = {
        "symbol": "MU.US",
        "day": "2022-09-30",
        "context": {"quarter_sources": [source]},
        "qs": [source],
    }
    assert supplement(stale, {})["qs"] == []


def test_no_cross_document_debt_mix():
    values = {k: {x * 1e6} for k, x in zip(DEBT_FIELDS, [10142, 585, 9557, 13908])}
    assert reconciled({"a": values}) == {"a": -3766}
    values[DEBT_FIELDS[2]] = {90}
    assert reconciled({"a": values}) == {}
    values[DEBT_FIELDS[2]] = {90, 9557e6}
    assert reconciled({"a": values}) == {}


def test_reconstructed_first_quarter_keeps_v1_unchanged():
    raw = fixture()
    raw["day"] = "2025-08-15"
    raw["qs"] = raw["qs"][2:] + [
        {"end": "2024-12-27", "filed": "2025-03-07", "revenue": 1876, "operating": 195}
    ]
    raw["context"] = {"quarter_sources": [dict(q) for q in raw["qs"]]}
    repaired = supplement(deepcopy(raw), {})
    assert len(raw["qs"]) == 3 and len(repaired["qs"]) == 4
    assert repaired["qs"][-1]["operating"] == 291
    assert repaired["context"]["net_debt"] == 368


def test_buy_band_does_not_override_spread_gate():
    raw = {"2026-01-30": (590, 576.25), "2026-02-02": (588.81, 590)}
    r = decision("SNDK.US", "2026-01-30", "2026-02-02", raw, fixture(), fixture())
    assert r["v2_both_inside"] and not r["v2_qualifies"]
