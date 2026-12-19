"""Cutoff and portfolio regression checks for the pre-cash overlay."""

from copy import deepcopy

import pytest

from analysis.forward_earnings import project
from harness.forward_backtest import choose, resize
from harness.forward_inputs import augment, book, disclosed, enrich, generic, seasonal


def point(s, d):
    qs, shares, x = augment(
        s,
        d,
        [],
        None,
        {"sources": [], "dates": [], "metrics": {}},
        book(s, "inflection"),
        book(s, "forward"),
    )
    return project(s, d, qs, shares, x), qs, x


def test_sndk_disclosures_never_backfill_rpo_or_split():
    first = point("SNDK.US", "2026-10-30")[0]
    next_day = point("SNDK.US", "2026-10-31")[0]
    assert first["raw_metrics"].get("rpo_12m_usdm") is None
    assert next_day["paths"][1]["credited"] == 17780
    assert next_day["first_sales"] > first["first_sales"]
    post = point("SNDK.US", "2026-11-20")[0]
    assert post["shares"] == 8 * next_day["shares"]
    assert post["band"][1] * 8 == pytest.approx(next_day["band"][1], abs=0.05)
    assert next_day["next_op"][1] == pytest.approx(9816.6)


def test_mrvl_update_has_no_effect_before_release():
    a = point("MRVL.US", "2026-12-02")[0]
    b = point("MRVL.US", "2026-12-03")[0]
    assert b["next_op"] == a["next_op"]
    assert b["first_sales"] > a["first_sales"]
    assert a["next_op"][1] == pytest.approx(1050.2)
    assert a["paths"][1]["credited"] == 0
    assert point("MRVL.US", "2024-08-30")[0]["eligible"] is False
    assert point("MRVL.US", "2024-12-04")[0]["next_op"][1] == pytest.approx(190)


def test_audited_product_backlog_is_not_a_framework_or_a_double_count():
    a, qs, ctx = point("BE.US", "2026-12-18")
    assert ctx["backlog"] == 6000
    assert ctx["realized"] == pytest.approx(3052.256)
    assert a["paths"][1]["credited"] == pytest.approx(884.3232)
    assert a["next_sales"] == pytest.approx([1347.744, 1547.744])
    assert "next_gaap_opex_usdm" not in a["raw_metrics"]
    assert a["paths"][1]["capacity_ceiling"] == pytest.approx(a["ttm"] * 1.35)
    assert not seasonal(qs, [4400, 4600], 2025)
    assert not seasonal(qs[:3], [4400, 4600], 2026)
    assert a["next_op"][1] != pytest.approx(995)
    ctx["metrics"].update(capacity_mw=500, target_capacity_mw=100)
    assert project("BE.US", "2026-12-18", qs, 320, ctx)["band"] is None


@pytest.mark.parametrize(
    "field", ["rpo_12m_usdm", "next_gaap_gross_margin_pct", "next_revenue_usdm"]
)
def test_inconsistent_release_is_blocked(field):
    s = "SNDK.US"
    d = "2026-12-18"
    events = disclosed(s, d, "forward")
    events[-1]["metrics"][field] = 11 if field.startswith("rpo") else [15, 30]
    with pytest.raises(ValueError):
        enrich(
            s,
            d,
            disclosed(s, d, "inflection")[::-1],
            {"dates": [], "sources": []},
            events,
        )


def test_expired_and_withdrawn_guides_do_not_reappear():
    g = {
        "symbol": "NVDA.US",
        "day": "2025-02-05",
        "period": "quarter",
        "target": "FY2025Q1",
        "kind": "outlook",
        "unit": "USDm",
        "last_actual": 100,
        "mid": 130,
        "url": "https://example.org",
    }
    qs = [{"end": "2024-12-31", "revenue": 100}]

    def lookup(d, items):
        return generic("NVDA.US", d, qs, {}, items).get("next_sales")

    assert lookup(g["day"], [g]) is None
    assert lookup("2025-03-01", [g]) == [130, 130]
    assert (
        lookup("2025-03-01", [g, {**g, "day": "2025-02-07", "kind": "withdrawn"}])
        is None
    )
    assert lookup("2025-06-01", [g]) is None


def test_tracking_seat_conserves_cash_and_respects_floor():
    equal = {s: 1 / 3 for s in "ABC"}
    out = resize({s: 0.85 / 3 for s in equal}, equal, "SNDK.US")
    assert out["SNDK.US"] == pytest.approx(0.03)
    assert sum(out.values()) == pytest.approx(0.85)
    row = point("SNDK.US", "2025-08-30")[0]
    choices = {"SNDK.US": {"price": row["band"][1] * 2.01, "enriched": deepcopy(row)}}
    assert choose(choices, "enriched") is None
    assert choose(choices, "probe") == "SNDK.US"
    assert choose(choices, "discount") is None
