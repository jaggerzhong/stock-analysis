"""Synthetic closes and event scans. Keep the actual thesis and decision gates."""

from copy import deepcopy

import pytest

from harness import investment_current as current

DAY = "2026-12-18"
CUTOFF = "2026-12-19T01:30:00Z"
NAME = "MSFT.US"
INDEX = ".SPX.US"
HK = "2513.HK"
DAILY = [60, 70]
MODEL = {
    "band": [80, 110, 135],
    "entry": [90, 100],
    "old_entry": [85, 95],
    "mode": "扩产兑现",
    "quality": True,
}


def _monitor():
    return {
        "status": "ok",
        "gaps": [],
        "pending": [],
        "verified": [],
        "pause_execution": False,
        "review_required": False,
        "earnings_calendar": [],
        "leads": [],
        "reviewed_ids": [],
    }


def _scan(**changes):
    return {
        "since": CUTOFF,
        "as_of": "2026-12-21T03:00:00Z",
        "symbols": {NAME: {**_monitor(), **changes}},
    }


def _event():
    return {
        "id": "test",
        "symbols": [NAME],
        "kind": "customer",
        "summary": "模拟订单延期",
        "impact": "复核交付",
        "published_at": "2026-12-20T01:00:00Z",
        "verified_at": "2026-12-20T02:00:00Z",
        "source": "https://example.org/order",
    }


def _close(market, symbol):
    us = market == "US"
    tickers = [symbol, INDEX] if us else [symbol]
    close = DAY + "T16:00:00" + ("-05:00" if us else "+08:00")
    return {
        "market": market,
        "mode": "close",
        "close": close,
        "issues": [],
        "market_gaps": [],
        "session_check": {"market": market, "close": close, "verified_at": CUTOFF},
        "monitor": {
            "as_of": CUTOFF,
            "since": "2026-12-17T00:00:00Z",
            "symbols": {symbol: _monitor()},
        },
        "quotes": {
            s: {
                "symbol": s,
                "last": 65,
                "price_date": DAY,
                "price_source": "regular_session_close",
            }
            for s in tickers
        },
        "valuation": {
            "price_date": DAY,
            "date": DAY,
            "requested_symbols": tickers,
            "skipped_symbols": [INDEX] if us else [],
            "watchlist_assessments": [
                {"symbol": symbol, "financial_period": "Q3 2026"}
            ],
        },
        "valuation_coverage": {"rows": [{"symbol": symbol, "state": "conditional"}]},
        "valuation_lab": {
            "rows": [
                {
                    "symbol": symbol,
                    "cape_risk": {"flags": ["历史高位"]},
                    "operating": {
                        "status": "ok",
                        "period": "Q3 2026",
                        "available_at": "2026-12-18T22:30:00Z",
                        "review_by": "2027-01-28",
                        "sources": ["https://example.org/earnings"],
                    },
                }
            ]
        },
        "v27_research": {},
        "v28_research": {"rows": [{"symbol": symbol}]},
    }


@pytest.fixture
def inputs(monkeypatch):
    raw = [
        {
            "symbol": s,
            "name": s,
            "price": 65,
            "day": DAY,
            "fcf_ttm": 100,
            "currency": "点" if s == INDEX else "USD" if s == NAME else "HKD",
            "old_state": "tracking" if s == INDEX else "conditional",
            "legacy_state": "available" if s != INDEX else None,
            "legacy_reasons": [],
            "reason": "原复核",
            "old_band": None if s == INDEX else [65, 80, 100],
            "old_entry": None if s == INDEX else DAILY,
        }
        for s in (NAME, INDEX, HK)
    ]
    monkeypatch.setattr(current, "load_watchlist_full", lambda: {"watchlist": raw})
    monkeypatch.setattr(current, "checked_close", lambda us, hk: raw)
    monkeypatch.setattr(current, "_signals", lambda us, prior: [{"symbol": NAME}])
    monkeypatch.setattr(current, "valuation", lambda raw, ttm: MODEL)
    return (_close("US", NAME), _close("HK", HK)), raw


def test_only_reviewed_levels_reach_decisions_and_tracking_stays_inert(inputs):
    closes, _ = inputs
    saved = deepcopy(closes)
    result = current.build(*closes)
    company, index, hk = result["rows"]
    assert company["band"] == MODEL["band"] and company["review_band"] == [65, 80, 100]
    assert (
        company["entry"] == DAILY
        and not {"entry", "old_entry"} & company["estimate"].keys()
    )
    assert company["cape_risk"]["flags"] and company["state"] == "conditional"
    assert index["state"] == "tracking" and index["currency"] == "点"
    assert index["entry"] is index["band"] is index["decision"]["trial"] is None
    assert hk["band"] == hk["review_band"] and hk["estimate"] is None
    assert not result["execution"]
    assert all(
        not r["actionable"] and not r["decision"]["execution"] for r in result["rows"]
    )
    assert current.build(*closes, result) == result
    assert closes == saved


@pytest.mark.parametrize("state", ["review", "scenario", "missing", "conditional"])
def test_candidate_never_clears_a_hold(inputs, state):
    closes, raw = inputs
    raw[0].update(old_state=state, legacy_state="frozen", legacy_reasons=["会计复核"])
    row = current.build(*closes)["rows"][0]
    assert row["legacy_state"] == "frozen" and row["decision"]["trial"] is None
    assert row["entry"] == (DAILY if state == "conditional" else None)
    assert row["decision"]["add"] is None and row["decision"]["trim"] is None


def test_converged_operating_path_resolves_only_deprecated_disagreement(inputs, monkeypatch):
    from harness import investment_report as report

    closes, raw = inputs
    raw[0].update(old_state="conditional", legacy_state="frozen", legacy_reasons=["模型分歧过大"])
    converged = dict(MODEL, spread=1.12, base={"growth1": 0.15, "sales3": 120000, "sales5": 150000, "margin5": 0.42, "rate": 0.10, "terminal_share": 0.55}, check=100.0)
    monkeypatch.setattr(current, "valuation", lambda r, ttm: converged)
    # Also supply rich assessment inputs so z_hybrid_ref populates
    closes[0]["valuation"]["watchlist_assessments"][0]["inputs"] = {
        "eps": 19.16,
        "revenue": 320000000000.0,
        "operating_income": 140000000000.0,
        "free_cash_flow": 75000000000.0,
        "shares_outstanding": 7430000000.0,
        "cash_windows": {"growth_inputs": {"revenue_yoy": 0.19, "margin": 0.44}},
    }
    res = current.build(*closes)
    row = res["rows"][0]
    assert row["legacy_state"] == "available"
    assert row["original_gate"] == "frozen"
    assert row["execution"] is False and row["actionable"] is False
    assert row["z_hybrid_ref"] is not None and row["z_hybrid_ref"]["execution"] is False
    html = report._close(res)
    assert "隐含5年增速" in html and "Z-Prudent参考" in html
    assert "Z-Hybrid 赔率参考" in html



@pytest.mark.parametrize(
    "block",
    [
        {"status": "partial", "gaps": ["filing:unavailable"]},
        {"pause_execution": True},
        {"review_required": True},
        {"pending": ["filing:1"]},
        {"earnings_calendar": [{"status": "reported_unverified", "date": DAY}]},
    ],
)
def test_later_scan_holds_only_affected_company(inputs, block):
    closes, _ = inputs
    result = current.build(*closes, events_us=_scan(**block))
    company, index, hk = result["rows"]
    assert company["state"] == "review" and company["legacy_state"] == "frozen"
    assert company["entry"] is company["decision"]["trial"] is None
    assert index["state"] == "tracking" and hk["entry"] == DAILY


def test_repeated_event_scan_is_not_new_evidence(inputs):
    closes, _ = inputs
    scan = _scan(verified=[_event()], review_required=True, pause_execution=True)
    before = current.build(*closes)
    result = current.build(*closes, before, events_us=scan)
    assert result["markets"]["US"]["events_through"] == scan["as_of"]
    assert result["rows"][0]["entry"] is None
    c = result["thesis"]["companies"][NAME]
    assert not c["close_review"] and c["review_required"] and c["changes"]
    assert "日常条件区变化" in c["changes"]
    assert c["later_events"][0]["source"] == _event()["source"]
    saved = deepcopy(result)
    repeated = current.build(*closes, result, events_us=scan)
    assert result == saved
    assert repeated["rows"] == result["rows"]
    assert not repeated["thesis"]["companies"][NAME]["changes"]
    assert not repeated["thesis"]["industry"]["changed_nodes"]


@pytest.mark.parametrize(
    "key,value",
    [
        ("as_of", "2026-12-19T01:29:59Z"),
        ("since", "2026-12-19T01:30:01Z"),
        ("symbols", {}),
    ],
)
def test_rejects_gaps_between_close_and_scan(inputs, key, value):
    closes, _ = inputs
    with pytest.raises(ValueError):
        current.build(*closes, events_us={**_scan(), key: value})


def test_earlier_close_cannot_import_future_scan(inputs):
    closes, _ = inputs
    previous = current.build(*closes, events_us=_scan())
    with pytest.raises(ValueError):
        current.build(*closes, previous)


@pytest.mark.parametrize("fault", ["scope", "monitor", "session", "issues", "signals"])
def test_invalid_close_is_rejected(inputs, fault):
    closes, _ = inputs
    us, _ = closes
    if fault == "scope":
        del us["monitor"]["symbols"][NAME]
    elif fault == "monitor":
        del us["monitor"]
    elif fault == "session":
        us["session_check"]["verified_at"] = us["close"]
    elif fault == "issues":
        us["issues"].append("行情缺失")
    else:
        us["v28_research"]["rows"] = []
    with pytest.raises(ValueError):
        current.build(*closes)


@pytest.mark.parametrize("expiry", [DAY, "2026-12-20"])
def test_review_expiry_checked_through_scan_time(inputs, expiry):
    closes, _ = inputs
    closes[0]["valuation_lab"]["rows"][0]["operating"]["review_by"] = expiry
    row = current.build(*closes, events_us=_scan())["rows"][0]
    assert row["entry"] is None and row["legacy_state"] == "frozen"


@pytest.mark.parametrize("later", [False, True])
@pytest.mark.parametrize(
    "field",
    [
        "status",
        "review_required",
        "pause_execution",
        "verified",
        "earnings_calendar",
        "gaps",
    ],
)
def test_monitor_requires_explicit_coverage_fields(inputs, field, later):
    closes, _ = inputs
    scan = _scan()
    monitor = scan if later else closes[0]["monitor"]
    del monitor["symbols"][NAME][field]
    with pytest.raises(ValueError):
        current.build(*closes, events_us=scan)


@pytest.mark.parametrize(
    "bad",
    [
        {"source": "order memo"},
        {"verified_at": "2026-12-21T03:00:01Z"},
        {"verified_at": "2026-12-20T02:00:00"},
        {"published_at": "2026-12-20T02:00:01Z"},
        {"symbols": [HK]},
    ],
)
def test_scan_event_requires_timestamped_source_and_correct_issuer(inputs, bad):
    closes, _ = inputs
    scan = _scan(verified=[{**_event(), **bad}], review_required=True)
    with pytest.raises(ValueError):
        current.build(*closes, events_us=scan)


def test_scheduled_release_deadline_uses_exchange_time(inputs):
    closes, _ = inputs
    events = [{"status": "scheduled", "date": "2026-12-21"}]
    for snapshot, symbol in zip(closes, (NAME, HK)):
        snapshot["monitor"]["symbols"][symbol]["earnings_calendar"] = events
    # Dec 21 03:00 UTC is Dec 20 in New York and Dec 21 in Hong Kong.
    us = _scan()
    hk = {**us, "symbols": {HK: _monitor()}}
    rows = current.build(*closes, events_us=us, events_hk=hk)["rows"]
    assert rows[0]["entry"] == DAILY and rows[2]["entry"] is None
    us["as_of"] = "2026-12-21T05:00:00Z"
    assert current.build(*closes, events_us=us)["rows"][0]["entry"] is None


def test_market_gap_cannot_be_cleared_by_clean_scan(inputs):
    closes, _ = inputs
    closes[1]["market_gaps"] = ["市场广度缺失"]
    result = current.build(*closes, events_hk={**_scan(), "symbols": {HK: _monitor()}})
    hk = result["rows"][2]
    assert hk["legacy_state"] == "frozen" and hk["entry"] is None
    assert "市场广度缺失" in hk["legacy_reasons"]
    closes[0]["market_gaps"] = ["市场情况未核实"]
    with pytest.raises(ValueError):
        current.build(*closes)


def test_later_calendar_and_changed_disclosures(inputs):
    closes, _ = inputs
    later = _scan(earnings_calendar=[{"status": "scheduled", "date": "2026-12-20"}])
    assert current.build(*closes, events_us=later)["rows"][0]["entry"] is None
    a = current.build(*closes, events_us=_scan(verified=[_event()]))
    b = current.build(
        *closes, a, events_us=_scan(verified=[dict(_event(), id="replacement")])
    )
    assert "后续披露变化" in b["thesis"]["companies"][NAME]["changes"]
