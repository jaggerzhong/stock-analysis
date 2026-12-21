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
    # Neither guidance beats alone nor demand alone grants 3 years; both + strong cash required
    assert valuation(dict(r, guide_count=2, guide_gap=0.01), 250)["years"] == 2
    r_demand = _input()
    r_demand["drivers"]["demand"] = True
    assert valuation(r_demand, 250)["years"] == 2
    confirmed = valuation(dict(r_demand, guide_count=2, guide_gap=0.01), 250)
    assert (
        confirmed["years"] == 3
        and confirmed["base"]["sales3"] > first["base"]["sales3"]
    )
    # Negative FCF or low cash conversion (<50%) cannot enter expansion mode
    assert valuation(r_demand, -10)["mode"] == "常态经营"
    assert valuation(r_demand, 50)["mode"] == "常态经营"
    # Mega-scale revenue (>=$100B) is capped at 2 years even with joint corroboration
    mega = dict(r_demand, guide_count=4, guide_gap=0.03, shares=r_demand["shares"] * 200)
    mega["base"] = dict(
        mega["base"],
        sales5=mega["base"]["sales5"] * 200,
        op5=mega["base"]["op5"] * 200,
    )
    assert valuation(mega, 250 * 200)["years"] == 2
    for mode in (
        dict(r, execution_score=0.0),
        dict(r, drivers=dict(r["drivers"], sales_breadth=0.5)),
    ):
        assert valuation(mode, 250)["mode"] == "常态经营"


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


@pytest.fixture
def schedule(tmp_path, monkeypatch):
    from harness.close_session import completed_session

    class Clock(datetime):
        at = "2026-12-18T16:40:00+08:00"

        @classmethod
        def now(cls, tz):
            return datetime.fromisoformat(cls.at).astimezone(tz)

    days = {"trading_days": ["2026-12-17", "2026-12-18"], "half_trading_days": []}
    monkeypatch.setattr(flow, "datetime", Clock)
    monkeypatch.setattr(flow, "ARCHIVE", tmp_path)
    monkeypatch.setattr(
        research_run, "latest_close", lambda t, m: completed_session(days, t, m)
    )
    calls = []
    monkeypatch.setattr(flow, "_refresh", lambda args: calls.append(args.previous))

    def publish(args, folder):
        path = folder / "current.json"
        flow.write_json(path, {"market": args.market, "day": args.day})
        flow.write_json(
            folder / "manifest.json",
            {"mode": "close", "output": {"current.json": flow.sha(path)}},
        )

    monkeypatch.setattr(flow, "_run", publish)
    return Clock, days, calls


def test_close_chain_uses_last_success_across_markets(schedule, tmp_path, capsys):
    clock, _, calls = schedule
    hk, us = tmp_path / "2026-12-18-HK", tmp_path / "2026-12-18-US"
    flow.main(["scheduled", "--market", "HK"])
    assert flow._last_report() == hk
    clock.at = "2026-12-19T09:40:00+08:00"
    flow.main(["scheduled", "--market", "US"])
    assert flow._last_report() == us and calls == [None, hk]
    capsys.readouterr()
    flow.main(["scheduled", "--market", "US"])
    assert "跳过" in capsys.readouterr().out and calls == [None, hk]
    clock.at = "2026-12-20T16:40:00+08:00"
    flow.main(["scheduled", "--market", "HK"])
    assert "没有新的" in capsys.readouterr().out and calls == [None, hk]


def test_half_day_and_corrupt_previous(schedule, tmp_path):
    clock, days, calls = schedule
    days["half_trading_days"] = [days["trading_days"].pop()]
    clock.at = "2026-12-18T12:09:00+08:00"
    flow.main(["scheduled", "--market", "HK"])
    assert not calls
    clock.at = "2026-12-18T12:11:00+08:00"
    flow.main(["scheduled", "--market", "HK"])
    (flow._last_report() / "current.json").write_text("corrupt")
    clock.at = "2026-12-19T09:40:00+08:00"
    with pytest.raises(ValueError, match="上期报告校验失败"):
        flow.main(["scheduled", "--market", "US"])
    assert calls == [None] and not (tmp_path / "2026-12-18-US").exists()


def test_scheduled_failure_retry_and_concurrent_publication(schedule, monkeypatch):
    clock, _, calls = schedule
    flow.main(["scheduled", "--market", "HK"])
    prev = flow._last_report()
    clock.at = "2026-12-19T09:40:00+08:00"
    publish = flow._run

    def fail(args, folder):
        publish(args, folder)
        raise ValueError("partial")

    monkeypatch.setattr(flow, "_run", fail)
    with pytest.raises(ValueError, match="partial"):
        flow.main(["scheduled", "--market", "US"])
    assert flow._last_report() == prev

    def compete(args, folder):
        publish(args, folder)
        args.out.mkdir()
        publish(args, args.out)
        (args.out / "winner").touch()

    monkeypatch.setattr(flow, "_run", compete)
    flow.main(["scheduled", "--market", "US"])
    assert calls == [None, prev, prev]
    assert (flow._last_report() / "winner").exists()
