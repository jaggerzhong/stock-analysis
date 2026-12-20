"""Offline V2.8 comparison. The only prices are in synthetic close archives."""

import json
import sys
from copy import deepcopy
from datetime import date, timedelta

import pytest

from analysis import v27_model, v28_model, v28_risk
from harness import v27_daily, v27_prices, v28_daily
from harness.tests.unit.test_v27_daily import _close


def _study(data, price, guides, *, allow_live):
    assert allow_live is True
    row = v27_model.study(data, price, guides, allow_live=allow_live)
    row.update(version="2.8", drivers={"mode": "anchored"})
    row["base"].update(sales3=60000, op3=18000, sales5=70000, op5=14000, value=75)
    row["upper"]["value"] = 180
    return row


def _budget(rows, tapes, sessions, asof):
    assert asof == sessions[-1] and len(sessions) == 64
    assert set(tapes) == {"SPY.US", "DUK.US", "SNDK.US"}
    assert {r["symbol"]: r["active"] for r in rows} == {
        "SNDK.US": True,
        "DUK.US": False,
    }
    return {"SNDK.US": 0.45, "DUK.US": 0.45}, {
        "gross": 0.9,
        "active_share": 0,
        "tracking_error": 0,
        "defensive": True,
        "max_variance_share": 0.7,
        "groups": [],
        "inherited": ["SNDK.US"],
    }


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("V2.8 must reuse the archived price evidence")

    monkeypatch.setattr(v27_prices, "capture_prices", fail)
    monkeypatch.setattr(v27_prices, "read_command", fail)


def test_research_is_separate_and_markdown_replays_without_models(monkeypatch):
    monkeypatch.setattr(v28_model, "study", _study)
    snap = _close()
    prior = v27_daily.review(snap)
    saved = deepcopy((snap, prior))
    result = v28_daily.review(snap, prior)
    assert (snap, prior) == saved
    assert result["priced"] == result["eligible"] == 1
    assert result["status"] == "research" and result["portfolio"]["status"] == "blocked"
    row, quote = result["rows"]
    assert row["v27"]["base"]["value"] == prior["rows"][0]["base"]["value"]
    assert row["base"]["margin3"] == 0.30 and row["base"]["margin5"] == 0.20
    assert result["anchored"] == 1 and row["drivers"] == {"mode": "anchored"}
    assert quote["reading"] == "只跟踪行情" and not quote["active"]
    assert not result["execution"] and not result["actionable"]
    assert all(
        not r["execution"] and not r["actionable"] and r["entry"] is None
        for r in result["rows"]
    )
    lines = v28_daily.describe(result)
    text = "\n".join(lines)
    assert "V2.7" in text and "V2.8" in text and "只读" in text
    for value in ("60.00", "70.00", "30.0%", "20.0%", "75.00", "180.00"):
        assert "→ " + value in text
    monkeypatch.setitem(sys.modules, "analysis.v28_model", None)
    monkeypatch.setattr(v28_daily, "GUIDES", None)
    copy = json.loads(json.dumps(result, allow_nan=False))
    assert v28_daily.describe(copy) == lines


@pytest.mark.parametrize("reason", ["缺连续可比年报", "同一年度年报与四季合计不符"])
def test_unverified_annual_evidence_shows_retained_model(monkeypatch, reason):
    def evidence(symbol, day, end):
        if reason == "缺连续可比年报":
            return None
        return {"end": end, "sources": [{"operating": 1, "revenue": 2}]}

    monkeypatch.setattr(v28_model, "anchor", evidence)
    snap = _close()
    prior = v27_daily.review(snap)
    comparison = v28_daily.review(snap, prior)
    assert comparison["priced"] == 1 and comparison["anchored"] == 0
    row = comparison["rows"][0]
    assert row["base"]["value"] == prior["rows"][0]["base"]["value"]
    assert reason in row["reading"] and "沿用 V2.7" in row["reading"]


@pytest.mark.parametrize(
    "fault",
    [
        "event",
        "pause",
        "shares",
        "basis",
        "day",
        "identity",
        "issues",
        "gap",
        "missing",
    ],
)
def test_missing_data_events_or_unrelated_comparison_cannot_create_a_scenario(fault):
    snap = _close()
    prior = v27_daily.review(snap)
    event = snap["monitor"]["symbols"]["SNDK.US"]
    if fault == "event":
        event["pending"] = ["8-K"]
    elif fault == "pause":
        event["pause_execution"] = True
    elif fault == "shares":
        prior["rows"][0]["shares"] *= 8
    elif fault == "basis":
        snap["valuation"]["watchlist_assessments"][0]["inputs"][
            "shares_outstanding"
        ] = 1
    elif fault == "day":
        prior["day"] = "2026-12-17"
    elif fault == "identity":
        prior["rows"][0]["symbol"] = "DUK.US"
    elif fault == "issues":
        snap["issues"] = ["not verified"]
    elif fault == "gap":
        snap["market_gaps"] = ["SPY.US"]
    else:
        prior["rows"][0].update(status="missing", reading="缺失")
    result = v28_daily.review(snap, prior)
    assert not result["priced"] and not result["eligible"]
    assert all("base" not in r for r in result["rows"])
    assert result["portfolio"]["status"] == "blocked"


def _archived_prices():
    snap = _close()
    v = snap["valuation"]
    v["requested_symbols"].append("DUK.US")
    v["watchlist_assessments"].append(
        dict(v["watchlist_assessments"][0], symbol="DUK.US")
    )
    end = date.fromisoformat(v["price_date"])
    days = [
        str(end - timedelta(days=i))
        for i in reversed(range(100))
        if (end - timedelta(days=i)).weekday() < 5
    ][-64:]
    q = snap["quotes"]["SNDK.US"]
    q.update(prev_price_date=days[-2], prev_close=90)
    snap["quotes"]["DUK.US"] = dict(q, symbol="DUK.US")
    prior = v27_daily.review(snap)
    prior["price_evidence"] = {
        "status": "ok",
        "issues": [],
        "price_date": days[-1],
        "source": v27_prices.SOURCE,
        "captured_at": snap["monitor"]["as_of"],
        "calendar": {"trading_days": days, "half_trading_days": []},
        "sessions": days,
        "short_history": {},
        "bars": {
            s: [{"time": d, "open": 90, "close": 90} for d in days]
            for s in ("SPY.US", "SNDK.US", "DUK.US")
        },
    }
    return snap, prior


def test_archived_risk_includes_missing_and_excludes_quote_only(monkeypatch):
    monkeypatch.setattr(v28_risk, "budget", _budget)
    snap, prior = _archived_prices()
    saved = deepcopy((snap, prior))
    result = v28_daily.review(snap, prior)
    assert (snap, prior) == saved
    assert result["portfolio"]["status"] == "simulation"
    assert result["portfolio"]["weights"]["DUK.US"] == 0.45
    assert "price_evidence" not in result
    text = "\n".join(v28_daily.describe(result))
    assert "防御" in text and "90.0%" in text and "现金 10.0%" in text


@pytest.mark.parametrize("fault", ["stale", "missing_bar", "gross", "overweight"])
def test_risk_failures_never_discard_valuation_or_refetch(fault, monkeypatch):
    snap, prior = _archived_prices()
    if fault == "stale":
        prior["price_evidence"]["price_date"] = "2026-12-17"
    elif fault == "missing_bar":
        prior["price_evidence"]["bars"]["DUK.US"].pop(2)
    else:

        def invalid(*args):
            weights, info = _budget(*args)
            if fault == "gross":
                info["gross"] = 1
            else:
                weights.update({"SNDK.US": 0.4, "DUK.US": 0.5})
            return weights, info

        monkeypatch.setattr(v28_risk, "budget", invalid)
    result = v28_daily.review(snap, prior)
    assert result["priced"] == 1 and result["status"] == "research"
    assert result["portfolio"]["status"] == "blocked"
    assert "weights" not in result["portfolio"]
