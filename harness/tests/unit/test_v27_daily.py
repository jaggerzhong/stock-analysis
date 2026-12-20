"""Forward research, legacy rollback and replay without any broker connections."""

import json
from copy import deepcopy

import pytest

from analysis.v27_risk import budget
from harness import research_run, v27_daily
from harness.tests.unit.test_research_run import CLOSE, NOW, empty_scan, fresh
from harness.tests.unit.test_v27_inputs import _filing
from harness.tests.unit.test_v27_risk import _scenario


def _close():
    data = _filing()
    data["valuation"].update(
        requested_symbols=["SNDK.US", "QQQ.US"], skipped_symbols=["QQQ.US"]
    )
    return data


def test_evidence_can_support_scenarios_but_cannot_unlock_a_hold():
    close = _close()
    before = deepcopy(close)
    result = v27_daily.review(close, risk_capture=lambda _: pytest.fail("no network"))
    assert close == before
    assert result["priced"] == 1
    first, skip = result["rows"]
    assert first["status"] == "ok" and first["shares"] == 1232
    assert skip["reading"] == "只跟踪行情"
    assert all(
        not x["actionable"] and not x["execution"] and x["entry"] is None
        for x in (first, skip)
    )
    assert result["portfolio"]["status"] == "blocked"
    assert "weights" not in result["portfolio"]
    archived = json.loads(json.dumps(result, allow_nan=False))
    assert v27_daily.describe(archived) == v27_daily.describe(result)


@pytest.mark.parametrize(
    "field,value",
    [("pending", ["new"]), ("pause_execution", True), ("gaps", ["missing"])],
)
def test_no_scenario_with_unreviewed_event(field, value):
    close = _close()
    close["monitor"]["symbols"]["SNDK.US"][field] = value
    result = v27_daily.review(close)
    assert result["priced"] == 0
    assert "base" not in result["rows"][0]


def test_failures_leave_existing_decisions_untouched(monkeypatch):
    close = _close()
    close["market_gaps"] = ["missing"]
    assert v27_daily.review(close)["status"] == "fallback"
    close["market_gaps"] = []
    close["valuation"]["watchlist_assessments"] *= 2
    assert v27_daily.review(close)["status"] == "fallback"
    monkeypatch.setattr(v27_daily, "GUIDES", None)
    assert v27_daily.review(_close())["status"] == "fallback"


def test_bad_returns_disable_only_simulation(monkeypatch):
    rows, _, _, _ = _scenario()
    for r in rows:
        r.update(status="ok")
    monkeypatch.setattr(v27_daily, "_signals", lambda _: rows)
    bad = {"status": "blocked", "issues": ["bad calendar"]}
    result = v27_daily.review(_close(), risk_capture=lambda _: bad)
    assert result["priced"] == 20 and result["status"] == "research"
    assert "weights" not in result["portfolio"]
    assert result["price_evidence"] == bad


def test_exploratory_absolute_price_hurdle_cannot_increase_expensive_names():
    rows, tapes, sessions, day = _scenario()
    for r in rows:
        r.update(price=101, upper={"value": 100})
    w, stats = budget(rows, tapes, sessions, day, guard=True)
    assert stats["active_share"] == 0 and max(w.values()) == 0.05
    rows[0]["price"] = 100
    w, stats = budget(rows, tapes, sessions, day, guard=True)
    assert w[rows[0]["symbol"]] > 0.05
    assert all(w[r["symbol"]] <= 0.05 for r in rows[1:])


def test_default_route_v1_rollback_and_scheduled_slot(monkeypatch, tmp_path):
    monkeypatch.setattr(research_run, "latest_close", lambda *a, **k: CLOSE)
    monkeypatch.setattr(research_run, "load_watchlist", lambda: ["TEST.US"])
    monkeypatch.setattr(research_run, "load_valuation_disabled_symbols", set)

    def invoke(folder, **kwargs):
        return research_run.run(
            "US",
            root=tmp_path / folder,
            history=tmp_path / folder / "history",
            now=NOW,
            scheduled=True,
            collector=lambda *a: fresh(),
            scanner=lambda *a: empty_scan(),
            **kwargs,
        )

    path, current = invoke("default")
    assert "V2.7" in path.read_text()
    assert "V2.8" in path.read_text()
    assert current["v28_research"]["execution"] is False
    stored = path.with_suffix(".json").read_bytes()
    assert invoke("default", research_model="v1")[1] == current
    assert path.with_suffix(".json").read_bytes() == stored
    old_path, old = invoke("rollback", research_model="v1")
    assert "V2.7" not in old_path.read_text()
    prior_path, prior = invoke("prior", research_model="v27")
    assert "V2.8" not in prior_path.read_text()
    assert {k: v for k, v in current.items() if k != "v28_research"} == prior
    assert {k: v for k, v in prior.items() if k != "v27_research"} == old
    assert "v27_research" not in invoke("events", mode="events")[1]
    with pytest.raises(ValueError):
        invoke("unknown", research_model="v3")
