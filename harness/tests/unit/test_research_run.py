"""Local close orchestration, event holds and time-correct downstream evidence."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal

import pytest

from analysis.option_scenarios import valuation_checks
from harness import research_run as workflow
from harness.research_monitor import monitor
from harness.tests.unit.test_valuation_changes import assessment, report
from harness.value_backtest import evaluate

CLOSE = datetime.fromisoformat("2026-12-15T16:00:00-05:00")
NOW = datetime.fromisoformat("2026-12-16T09:40:00+08:00")
CUTOFF = "2026-12-15T23:00:00+00:00"


def empty_scan():
    scan = monitor(
        ["TEST.US"],
        as_of=CUTOFF,
        reader=lambda *args: {"list": []} if args[0] == "finance-calendar" else [],
    )
    item = scan["symbols"]["TEST.US"]
    item["gaps"] = []
    item["pending"] = []
    return scan


def fresh():
    value = report(price=85)
    value.update(requested_symbols=["TEST.US"], skipped_symbols=[])
    assessment(value).update(action="BUY", status="below_range", core_value=100)
    quotes = {
        s: {"last": 20, "price_date": value["date"]}
        for s in ("SPY.US", "QQQ.US", ".VIX.US")
    }
    env = {
        "price_date": value["date"],
        "market_quotes": quotes,
        "inputs": {
            "breadth_source": {"complete": True},
            "trend_data": {
                f"{name}_above_{n}": False for name in ("spy", "qqq") for n in (50, 200)
            },
        },
        "assessment": {"position_cap": 0.65},
        "market_temp": {"temperature": 34, "sentiment": 45, "valuation": 24},
    }
    return {
        "valuation": value,
        "quotes": {},
        "close": CLOSE.isoformat(),
        "environment": env,
        "issues": [],
    }


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setattr(workflow, "load_watchlist", lambda: ["TEST.US", "2513.HK"])
    monkeypatch.setattr(workflow, "load_valuation_disabled_symbols", set)
    monkeypatch.setattr(workflow, "latest_close", lambda *a, **k: CLOSE)
    monkeypatch.setattr(workflow, "capture", lambda *a: fresh())
    monkeypatch.setattr(workflow, "monitor", lambda *a: empty_scan())

    def invoke(now=NOW, scheduled=True, mode="close"):
        return workflow.run(
            "US", mode, scheduled, root=tmp_path, history=tmp_path / "history", now=now
        )

    return invoke


def test_skip_holiday_without_work(local, tmp_path, monkeypatch):
    monkeypatch.setattr(
        workflow, "capture", lambda *a: pytest.fail("unexpected capture")
    )
    assert local(now=NOW.replace(day=17)) is None
    assert not list(tmp_path.iterdir())


def test_once_and_repair_after_interruption(local, tmp_path, monkeypatch):
    path, first = local()
    assert first["changes"]["summary"]["available"] == 1
    assert "复核买入条件" in path.read_text()
    path.unlink()
    archive = next((tmp_path / "history").glob("*/*.json"))
    archive.unlink()
    monkeypatch.setattr(
        workflow, "capture", lambda *a: pytest.fail("duplicate capture")
    )
    assert local() == (path, first)
    assert path.is_file() and archive.is_file()


def test_one_canonical_concurrent_result(local, tmp_path):
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: local(), range(3)))
    assert all(r == results[0] for r in results)
    assert len(list(tmp_path.rglob("completed.json"))) == 1


def test_partial_can_retry_and_never_overwrite(local, monkeypatch):
    bad = fresh()
    bad["environment"] = {}
    monkeypatch.setattr(workflow, "capture", lambda *a: bad)
    path, result = local()
    assert result["issues"] and path.stem.startswith("partial-")
    assert "暂停引用" in path.read_text()
    monkeypatch.setattr(workflow, "capture", lambda *a: fresh())
    fixed, saved = local()
    assert fixed.stem == "completed" and not saved["issues"] and path.exists()


def test_events_then_close_then_review(local, monkeypatch):
    scan = empty_scan()
    item = scan["symbols"]["TEST.US"]
    item["leads"] = [
        {
            "id": "filing:5",
            "periodic_filing": True,
            "title": "10-Q",
            "published_at": "2026-12-15T17:05:00-05:00",
        }
    ]
    monkeypatch.setattr(workflow, "monitor", lambda *a: scan)
    path, event = local(mode="events")
    assert "10-Q" in path.read_text() and "valuation" not in event
    scan = empty_scan()
    path, result = local()
    assert result["changes"]["rows"][0]["state"] == "frozen"
    assert "复核买入条件" not in path.read_text()
    scan["symbols"]["TEST.US"]["reviewed_ids"] = ["filing:5"]
    workflow.remember_pending(path.parents[2], scan)
    assert not scan["symbols"]["TEST.US"]["pending"]


def test_news_identity_changes_and_weekly_no_market(local, monkeypatch):
    monkeypatch.setattr(
        workflow,
        "latest_close",
        lambda *a, **k: pytest.fail("weekly needs no calendar"),
    )
    path, result = local(mode="weekly")
    scan = empty_scan()
    scan["as_of"] = "2026-12-22T23:00:00+00:00"
    scan["symbols"]["TEST.US"]["leads"] = [{"id": "news:123"}]
    workflow.mark_changes(path.parents[1], scan)
    assert scan["previous_scan"] == result["monitor"]["as_of"]
    assert scan["symbols"]["TEST.US"]["new_ids"] == ["news:123"]


def test_missing_calendar_freezes(tmp_path):
    scan = empty_scan()
    scan["symbols"]["TEST.US"]["gaps"] = ["calendar:unavailable"]
    saved = workflow.assemble("close", "US", scan, fresh(), tmp_path)
    assert saved["issues"] and saved["changes"]["rows"][0]["band"] is None


def test_gate_applies_only_once_known(local):
    _, saved = local()
    symbol = "TEST.US"
    snapshot = {
        "price_date": "2026-12-15",
        "stock_price": 85,
        "decision_at": "2026-12-15T17:15:00-05:00",
    }
    assert valuation_checks(saved, symbol, snapshot, Decimal(90)) == [
        "research_review_required"
    ]
    snapshot["decision_at"] = "2026-12-15T18:15:00-05:00"
    assert not valuation_checks(saved, symbol, snapshot, Decimal(90))
    assessment(saved["valuation"])["research_gate"]["pending"] = ["filing:5"]
    assert valuation_checks(saved, symbol, snapshot, Decimal(90)) == [
        "research_review_required"
    ]


def test_scheduled_session_not_counted_twice(local):
    _, saved = local()
    first = saved["valuation"]
    delayed = deepcopy(first)
    delayed["assessment_date"] = "2026-12-16T09:15:00-05:00"
    cutoff = date(2026, 12, 16)
    assert evaluate([first, delayed], cutoff)["observations"] == 1
    assert evaluate([first, delayed], cutoff, reviewed=True)["observations"] == 1
    assessment(first)["research_gate"]["state"] = "frozen"
    assert evaluate([first, delayed], cutoff, reviewed=True)["observations"] == 0


def test_replay_reads_only_archive(local, monkeypatch, capsys):
    path, _ = local()
    monkeypatch.setattr(
        workflow, "run", lambda *a: pytest.fail("network during replay")
    )
    monkeypatch.setattr(
        workflow.sys, "argv", ["program", "--replay", str(path.with_suffix(".json"))]
    )
    assert workflow.main() == 0
    assert path.read_text().strip() == capsys.readouterr().out.strip()


def test_earnings_period_changes_even_if_calendar_missed(tmp_path):
    previous = report()
    current = report()
    assessment(current)["financial_period"] = "Q4 2026"
    scan = empty_scan()
    workflow.detect_period_changes(scan, current, previous)
    workflow.remember_pending(tmp_path, scan)
    item = scan["symbols"]["TEST.US"]
    assert item["pause_execution"]
    event_id = item["pending"][0]["id"]
    assert event_id == "period:TEST.US:Q4-2026"
    later = empty_scan()
    later["symbols"]["TEST.US"]["reviewed_ids"] = [event_id]
    workflow.detect_period_changes(later, current, previous)
    workflow.remember_pending(tmp_path, later)
    assert not later["symbols"]["TEST.US"]["pause_execution"]


def test_new_watchlist_member_does_not_erase_comparable_history(local, tmp_path):
    local()
    value = report(day="2026-12-16")
    value.update(
        market="US", requested_symbols=["TEST.US", "NEW.US"], skipped_symbols=[]
    )
    assert (
        workflow.previous_report(tmp_path / "history", value)["price_date"]
        == "2026-12-15"
    )


def test_previously_missing_close_cannot_be_backdated(local, monkeypatch):
    monkeypatch.setattr(workflow, "latest_close", lambda *a, **k: CLOSE.replace(day=16))
    with pytest.raises(ValueError, match="不匹配"):
        local(scheduled=False)
