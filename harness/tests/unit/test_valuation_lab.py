"""Exercise the actual dated model with small point-in-time panels."""

from copy import deepcopy

import pytest

from harness.tests.unit.test_operating_forecast import DAY, row
from harness.valuation_changes import _drivers
from harness.valuation_history import monthly_cape_history, write_json
from harness.valuation_lab import describe, evaluate, prepare


def fixture(tmp_path):
    stock = row()
    stamp = stock["research_gate"]["as_of"]
    end = "2026-11-30"
    snap = {
        "market": "US",
        "mode": "close",
        "close": f"{DAY}T16:00:00-05:00",
        "market_gaps": [],
        "monitor": {
            "as_of": stamp,
            "symbols": {
                "MSFT.US": {"gaps": [], "pending": [], "pause_execution": False}
            },
        },
        "valuation": {
            "price_date": DAY,
            "date": DAY,
            "assessment_date": f"{DAY}T20:59:30-05:00",
            "reviewed_at": stamp,
            "watchlist_assessments": [stock],
        },
    }
    annual = [
        {
            "year": y,
            "filed": f"{y}-08-01",
            "end": f"{y}-06-30",
            "shares": 100,
            "eps": 2,
            "revenue": 1500,
            "operating_income": 270,
            "fcf": 200,
            "capex": 125,
            "cfo": 325,
        }
        for y in range(2017, 2027)
    ]
    panel = tmp_path / "p.json"
    cpi = tmp_path / f"CPIAUCNS-{DAY}.json"
    write_json(
        panel,
        {
            "end": "2026-12-17",
            "months": [end],
            "rows": [
                {
                    "symbol": "MSFT.US",
                    "sector": "Technology",
                    "price": 460,
                    "day": end,
                    "years": annual,
                }
            ],
        },
    )
    write_json(cpi, {**{r["end"][:7]: 100 for r in annual}, "2026-11": 100})
    return snap, panel, cpi


def test_frozen_close_research_never_changes_eligibility_or_inputs(tmp_path):
    snap, panel, cpi = fixture(tmp_path)
    original = deepcopy(snap)
    lab = evaluate(snap, panel, cpi)
    item = lab["rows"][0]
    assert item["band"] == [270.30, 320.92, 390.37]
    assert (
        item["gate_state"] == "frozen"
        and not item["execution"]
        and not lab["execution"]
    )
    assert (
        item["paper_discount"] == [224.64, 256.74]
        and not item["legacy_intersection"]["band"]
    )
    assert "主模型冻结" in "\n".join(describe(lab))
    assert snap == original
    snap["issues"] = ["AAPL price missing"]
    assert evaluate(snap, panel, cpi)["rows"][0]["paper_discount"] is None


@pytest.mark.parametrize(
    "issue",
    [
        "postcutoff",
        "pending",
        "market",
        "bad_panel",
        "early",
        "split",
        "hold",
        "negative_price",
        "unreviewed",
    ],
)
def test_invalid_sources_do_not_supply_discounts(tmp_path, issue):
    snap, panel, cpi = fixture(tmp_path)
    report = snap["valuation"]
    stock = report["watchlist_assessments"][0]
    if issue == "postcutoff":
        snap["monitor"]["as_of"] = "2026-12-19T01:50:00Z"
    if issue == "pending":
        snap["monitor"]["symbols"]["MSFT.US"]["pending"] = [{"id": "advance"}]
    if issue == "market":
        snap["market_gaps"] = ["SPY.US"]
    if issue == "early":
        report["assessment_date"] = f"{DAY}T14:00:00-05:00"
    if issue == "negative_price":
        stock["current_price"] = -42
    if issue == "unreviewed":
        stock["financial_period"] = "Q2 2027"
    if issue == "bad_panel":
        panel.write_text(panel.read_text().replace("2026-11-30", "2026-11-17", 1))
    if issue == "hold":
        stock["valuation_review"]["hold_reason"] = "value_trap"
    if issue == "split":
        stock["research_evidence"]["corporate_actions"]["data"]["items"] = [
            {"action": "StockSplit", "date": "20261203"}
        ]
    result = evaluate(snap, panel, cpi)
    item = result["rows"][0]
    assert item.get("paper_discount") is None and item["notes"]
    if issue == "bad_panel":
        assert result["gaps"]
    if issue in ("split", "negative_price", "unreviewed"):
        assert item.get("band") is None
    if issue == "split":
        assert not item.get("cape")


def test_cpi_late_or_invalid_cannot_veto_operating_forecast(tmp_path):
    snap, panel, cpi = fixture(tmp_path)
    first = evaluate(snap, panel, cpi)["rows"][0]
    future = cpi.rename(tmp_path / "CPIAUCNS-2026-12-20.json")
    cpi.write_text("[]")
    for path in (cpi, future):
        out = evaluate(snap, panel, path)
        item = out["rows"][0]
        assert out["gaps"] and item["cape"]["cape"] is None
        assert item["band"] == first["band"]
        assert item["paper_discount"] == first["paper_discount"] == [224.64, 256.74]


def test_cape_conflict_never_changes_price_or_paper_discount(tmp_path, monkeypatch):
    from harness import valuation_lab

    snap, panel, cpi = fixture(tmp_path)

    def divergent(*args):
        return {
            "stable": True,
            "hist_n": 60,
            "good_n": 60,
            "band": [900, 1000, 1100],
            "rank": 99,
            "raw_band": [900, 1000, 1100],
        }

    monkeypatch.setattr(valuation_lab, "cape_at", divergent)
    result = evaluate(snap, panel, cpi)["rows"][0]
    assert result["cape_risk"]["role"] == "risk_only" and result["cape_risk"]["flags"]
    assert result["paper_discount"] == [224.64, 256.74]
    assert not result["execution"]


def test_missed_month_prevents_using_old_price_units(tmp_path):
    _, panel, cpi = fixture(tmp_path)
    with pytest.raises(ValueError, match="完整月份"):
        prepare(panel, "2027-01-20", cpi)


def test_cpi_failure_not_interpreted_as_change_in_real_earnings():
    good = {"inputs": {"real_eps_history": [1] * 10}}
    gap = {"inputs": {"real_eps_history": [], "cape_input_gap": "CPI inaccessible"}}
    assert _drivers(good, gap, True) == ["CAPE 输入缺失，暂停实际盈利比较"]
    assert _drivers(gap, good, True) == ["CAPE 输入恢复"]


def test_prior_stability_and_cache_invalidation(tmp_path):
    folder = tmp_path / "2026-11-30"
    stock = {
        "price_date": "2026-11-30",
        "current_price": 20,
        "symbol": "X.US",
        "inputs": {},
    }
    for eps, expected in (
        ([1] * 5 + [3] * 5, {}),
        ([1] * 10, {"X.US": {"2026-11": 20}}),
        ([None] * 10, {}),
    ):
        stock["inputs"]["real_eps_history"] = eps
        write_json(folder / "snapshot.json", {"watchlist_assessments": [stock]})
        assert monthly_cape_history(tmp_path, "2026-12") == expected


def test_reconciled_apple_price():
    from analysis.operating_forecast import operating_forecast

    sample = row("AAPL.US")
    sample["current_price"] = 337.76
    assert not operating_forecast(sample, DAY)["price_conflict"]


def test_new_close_prevents_conflicting_sector_discounts(tmp_path, monkeypatch):
    from harness import research_run
    from harness.tests.unit.test_research_run import empty_scan, fresh

    data = fresh()
    annual = {"symbol": "TEST.US", "band": [8, 9, 10], "zone": [6, 7], "reasons": []}
    monkeypatch.setattr(research_run, "sector_live", lambda row: annual.copy())
    forecast = {
        "symbol": "TEST.US",
        "operating": {"status": "blocked"},
        "gate_state": "frozen",
    }
    monkeypatch.setattr(research_run, "evaluate_lab", lambda snap: {"rows": [forecast]})
    result = research_run.assemble("close", "US", empty_scan(), data, tmp_path)
    assert result["sector_scenarios"][0]["zone"] is None
    assert result["sector_scenarios"][0]["band"] == [8, 9, 10]
    assert result["changes"]["summary"]["available"] == 1
