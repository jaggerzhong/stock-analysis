"""Economic paths, evidence gates, repeatability and failure recovery."""

import json
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from analysis.operating_paths import valuation
from harness import investment_workflow as flow
from harness import research_run
from harness.investment_replay import _gaps
from harness.tests.unit.test_v212_valuation import sample


def _input(s="NVDA.US"):
    r = sample(s)
    r["drivers"].update(sales_breadth=1.0, margin_breadth=0.75, demand=False)
    r["assumptions"]["first_growth"] = 0.27
    return r


def test_growth_duration_requires_evidence_and_no_quote():
    r = _input()
    first = valuation(r, 250)
    assert first["years"] == 2 and first == valuation(dict(r, price=9999), 250)
    assert first == valuation(dict(r, price=1, implied_growth=0.10, active=False), 250)
    confirmed = valuation(dict(r, guide_count=2, guide_gap=0.01), 250)
    assert (
        confirmed["years"] == 3
        and confirmed["base"]["sales3"] > first["base"]["sales3"]
    )
    for mode in (
        dict(r, execution_score=0.0),
        dict(r, drivers=dict(r["drivers"], sales_breadth=0.5)),
    ):
        assert valuation(mode, 250)["mode"] == "常态经营"
    r["drivers"]["demand"] = True
    assert valuation(r, 250) == confirmed


def test_hurdle_does_not_change_base_and_cycle_is_separate():
    r = _input("SNDK.US")
    r["reported_margin"] = 0.70
    v = valuation(r, 475)
    assert v["mode"] == "存储周期" and not v["cash_bonus"]
    assert v["base"]["op3"] / v["base"]["sales3"] == pytest.approx(0.2)
    assert v["bear"]["margin5"] == pytest.approx(0.12)
    assert v["bull"]["margin5"] == pytest.approx(0.28)
    g = _input("MSFT.US")
    g["assumptions"]["first_growth"] = 0.15
    a, b = valuation(g, 250), valuation(dict(g, positive_cash=2), 250)
    assert a["base"] == b["base"]
    assert a["entry"][0] == b["entry"][0] < b["entry"][1] < a["entry"][1] < a["band"][1]
    assert valuation(g, None) is None
    assert valuation(g, -10)["cash_bonus"] is False


def test_valuation_spread_is_not_a_zone_width():
    row = {
        "paired": True,
        "active": True,
        "symbol": "test",
        "cash_bonus": True,
        "old_spread": 2.0,
        "spread": 1.2,
        "price": 250,
        "band": [90, 100, 120],
        "quality": True,
        "old_entry": [70, 90],
        "new_entry": [65, 88],
    }
    counts = _gaps([row, dict(row, new_entry=None)])
    assert (
        counts["cash_bonus_count"] == 2
        and counts["higher_ceiling"] == 0
        and counts["wider_width"] == 1
    )
    assert counts["missing_zone_holds"] == 1


def test_failed_run_leaves_no_report_and_retries(tmp_path, monkeypatch):
    out = tmp_path / "report"
    args = ["close", "--us", "US", "--hk", "HK", "--out", str(out)]

    def fail(args, folder):
        (folder / "partial").write_text("incomplete")
        raise ValueError("stop")

    monkeypatch.setattr(flow, "_run", fail)
    with pytest.raises(ValueError, match="stop"):
        flow.main(args)
    assert not out.exists()
    monkeypatch.setattr(
        flow, "_run", lambda args, folder: (folder / "report.html").write_text("ok")
    )
    flow.main(args)
    assert (out / "report.html").read_text() == "ok"
    with pytest.raises(FileExistsError):
        flow.main(args)


def test_refresh_checks_session_after_both_markets(tmp_path, monkeypatch):
    day = "2026-12-18T18:00:00+00:00"

    def capture(market):
        d = {"close": day, "issues": []}
        (tmp_path / (market + ".json")).write_text(json.dumps(d))
        return tmp_path / (market + ".md"), d

    monkeypatch.setattr(research_run, "run", capture)
    monkeypatch.setattr(
        research_run, "latest_close", lambda market: datetime.fromisoformat(day)
    )
    args = SimpleNamespace(mode="refresh")
    flow._refresh(args)
    assert (
        args.mode == "close" and args.hk.name == "HK.json" and args.us.name == "US.json"
    )
    monkeypatch.setattr(
        research_run,
        "latest_close",
        lambda market: datetime.fromisoformat("2026-12-21T18:00:00+00:00"),
    )
    with pytest.raises(ValueError, match="新收盘"):
        flow._refresh(deepcopy(args))
