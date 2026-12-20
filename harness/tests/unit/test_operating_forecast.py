"""Regression tests for the first dated FCFF research vintage."""

from copy import deepcopy

import pytest

from analysis import operating_forecast as model
from analysis.operating_forecast import operating_forecast
from harness.valuation_lab import evaluate

DAY = "2026-12-18"
CONSENSUS = "consensus_by_fiscal_period"
# Price, shares, TTM sales, reported period, four actual and up to three forward quarters.
# Billions except price. Cash-flow identities below are synthetic.
DATA = {
    "MSFT.US": (
        452.15,
        7.426194552,
        346.445,
        "Q1 2027",
        [81.273, 82.886, 90.007, 92.279, 96.66539013, 99.29813738, 107.54232999],
    ),
    "GOOGL.US": (
        282.49,
        12.294,
        471.098,
        "Q3 2026",
        [113.828, 109.896, 119.796, 127.577, 142.26791185, 140.11923058, 152.17319234],
    ),
    "AAPL.US": (
        337.932,
        14.532182,
        478.834,
        "Q4 2026",
        [143.756, 111.184, 109.417, 114.477, 156.57622862, 123.9561187, 120.33897842],
    ),
    "NVDA.US": (141.22, 24.1, 361.807, "Q3 2027", [68.127, 81.615, 96.221, 115.844, 130.26525048]),
}


def row(symbol="MSFT.US"):
    price, shares, ttm, period, quarters = DATA[symbol]
    first = 4 * int(period[-4:]) + int(period[1]) - 4
    series = []
    for i, sales in enumerate(quarters):
        year, index = divmod(first + i, 4)
        item = {"key": "revenue", "is_released": i < 4}
        item["actual" if i < 4 else "estimate"] = str(sales * 1e9)
        series.append(
            {
                "period_text": f"Q{index + 1} {year}",
                "fiscal_period": index + 1,
                "fiscal_year": year,
                "details": [item],
            }
        )

    def evidence(data):
        return {"captured_at": "2026-12-19T01:59:00Z", "status": "available", "data": data}

    def flow(sales):
        return {"revenue": sales * 1e9, "cfo": 2e9, "capex": 1e9, "fcf": 1e9}

    return {
        "symbol": symbol,
        "price_date": DAY,
        "financial_period": period,
        "current_price": price,
        "data_quality_clean": True,
        "data_quality_warnings": [],
        "valuation_review": {"issuer_check": {"matched": True}},
        "research_gate": {
            "as_of": "2026-12-19T02:00:46.532252Z",
            "pending": [],
            "gaps": [],
            "state": "frozen",
        },
        "continuity": {"state": "tracking", "split_dates": []},
        "inputs": {
            "eps_basis": "four reported quarters",
            "price_source": "regular_session_close",
            "statement_currency": "USD",
            "eps_currency": "USD",
            "shares_outstanding": shares * 1e9,
            "revenue": ttm * 1e9,
            "cash_windows": {
                "currency": "USD",
                "period": period,
                "current": flow(ttm),
                "quarter": flow(quarters[3]),
            },
        },
        "research_evidence": {
            CONSENSUS: evidence({"currency": "USD", "current_period": "qf", "list": series}),
            "corporate_actions": evidence({"items": []}),
            "stock_splits": [],
        },
    }


@pytest.mark.parametrize(
    "symbol, band, stress, implied",
    [
        ("MSFT.US", [270.30, 320.92, 390.37], [174.86, 320.92, 607.09], 0.21200209),
        ("GOOGL.US", [166.59, 195.25, 233.80], [102.13, 195.25, 381.84], 0.23768606),
        ("AAPL.US", [127.16, 145.96, 171.55], [93.15, 145.96, 244.34], 0.27065442),
        ("NVDA.US", [125.62, 141.26, 161.34], [73.05, 141.26, 290.28], 0.13187589),
    ],
)
def test_reproduce_frozen_research(symbol, band, stress, implied):
    data = row(symbol)
    original = deepcopy(data)
    result = operating_forecast(data, DAY)
    assert original == data and not result["execution"]
    assert result["status"] == "ok" and not result["reasons"]
    assert result["band"] == band and result["stress"] == stress
    assert result["implied_growth"] == pytest.approx(implied)
    assert (result["ev_bn"] + result["bridge_bn"]) / result["diluted_bn"] == pytest.approx(
        band[1], abs=0.005
    )
    assert len(result["years"]) == 10 and len(result["quarters"]) == 4
    assert sum(y["pv"] for y in result["years"]) == pytest.approx(
        result["ev_bn"] * (1 - result["terminal_share"])
    )
    if symbol == "AAPL.US":
        assert result["price_conflict"] and result["price"] == 337.76
        assert result["observation_frozen"]
    if symbol == "NVDA.US":
        assert result["observation_frozen"]
        assert result["quarters"][1]["revenue_bn"] == pytest.approx(130 * 13 / 14 * 1.03)
    if symbol == "GOOGL.US":
        assert result["years"][0]["fcff"] < 0 < result["years"][-1]["fcff"]


def test_price_is_only_a_reverse_input():
    data = row()
    base = operating_forecast(data, DAY)
    data["current_price"] = base["band"][1]
    alt = operating_forecast(data, DAY)
    assert alt["band"] == base["band"] and alt["stress"] == base["stress"]
    assert alt["implied_growth"] == pytest.approx(base["base_growth"], abs=1e-5)
    data["current_price"] = 1e6
    far = operating_forecast(data, DAY)
    assert far["band"] == base["band"] and far["implied_growth"] is None
    assert far["warnings"] and far["observation_frozen"]


def test_vintages_never_backfilled_or_reused_after_expiry():
    assert operating_forecast(row(), "2026-12-17") is None
    assert operating_forecast({"symbol": "OTHER.US"}, DAY) is None
    result = operating_forecast(row(), "2027-01-28")
    assert result["status"] == "blocked" and "到期" in result["reasons"][0]


@pytest.mark.parametrize(
    "key, value",
    [("wacc", 0.04), ("roic_infinity", 0.02), ("liquid", 1.1e11), ("diluted_bn", 0)],
)
def test_invalid_terminal_or_equity_bridge_never_prices(monkeypatch, key, value):
    read_vintage = model._vintage

    def override(symbol, today):
        book = read_vintage(symbol, today)
        book["companies"][symbol][key] = value
        return book

    monkeypatch.setattr(model, "_vintage", override)
    result = operating_forecast(row(), DAY)
    assert result["status"] == "blocked" and result["band"] is None


def test_new_consensus_flags_a_review_without_repricing():
    data = row()
    baseline = operating_forecast(data, DAY)
    assert not baseline["observation_frozen"]
    data["research_evidence"][CONSENSUS]["data"]["list"][5]["details"][0]["estimate"] = 105e9
    revision = operating_forecast(data, DAY)
    assert revision["band"] == baseline["band"]
    assert revision["consensus_revisions"]["Q3 2027"] == pytest.approx(105 / 99.29813738 - 1)
    assert revision["observation_frozen"]


def test_next_day_capture_keeps_research_only():
    data = row()
    data["research_gate"]["as_of"] = "2026-12-19T05:05:00Z"
    for key in ("corporate_actions", CONSENSUS):
        data["research_evidence"][key]["captured_at"] = "2026-12-19T05:01:00Z"
    result = operating_forecast(data, "2026-12-19")
    assert result["status"] == "ok" and result["observation_frozen"]
    assert any("跨纽约日期" in w for w in result["warnings"])


def _weekend_scan(tmp_path):
    from harness.tests.unit.test_valuation_lab import fixture

    snap, panel, cpi = fixture(tmp_path)
    scan = "2026-12-19T05:05:00Z"
    report = snap["valuation"]
    report.update(
        market="US", date="2026-12-19", assessment_date="2026-12-19T05:04:00Z", reviewed_at=scan
    )
    snap["issues"] = []
    snap["monitor"].update(since="2026-12-18T21:00:00Z", as_of=scan)
    snap["monitor"]["symbols"]["MSFT.US"].update(status="ok", review_required=False)
    stock = report["watchlist_assessments"][0]
    stock["research_gate"]["as_of"] = scan
    for key in ("corporate_actions", CONSENSUS):
        stock["research_evidence"][key]["captured_at"] = "2026-12-19T05:01:00Z"
    snap["session_check"] = {"market": "US", "close": snap["close"], "verified_at": scan}
    return snap, panel, cpi


def test_weekend_verified_latest_session_preserves_close_and_review_dates(tmp_path):
    snap, panel, cpi = _weekend_scan(tmp_path)
    original = deepcopy(snap)
    lab = evaluate(snap, panel, cpi)
    result = lab["rows"][0]
    assert snap == original and lab["price_date"] == DAY
    assert result["operating"]["as_of"] == "2026-12-19"
    assert result["operating"]["verified_close"] == snap["close"]
    assert result["paper_discount"] == [224.64, 256.74]
    assert result["gate_state"] == "frozen" and not result["execution"]

    # The session check must not clear unrelated warnings or authorize trading.
    stock = snap["valuation"]["watchlist_assessments"][0]
    stock["research_evidence"][CONSENSUS]["data"]["list"][5]["details"][0]["estimate"] = 105e9
    revised = evaluate(snap, panel, cpi)["rows"][0]
    assert revised["operating"]["observation_frozen"]
    assert revised["operating"]["consensus_revisions"]
    assert revised["paper_discount"] is None


@pytest.mark.parametrize(
    "path,value",
    [
        (("session_check",), None),
        (("session_check", "market"), "HK"),
        (("session_check", "close"), "2026-12-17T16:00:00-05:00"),
        (("session_check", "verified_at"), "2026-12-19T05:03:00Z"),
        (("monitor", "since"), "2026-12-18T21:00:01Z"),
        (("monitor", "since"), None),
        (("monitor", "symbols", "MSFT.US", "review_required"), True),
        (("monitor", "symbols", "MSFT.US", "pending"), [{"id": "earnings"}]),
        (("monitor", "symbols", "MSFT.US", "gaps"), ["calendar"]),
        (("monitor", "symbols", "MSFT.US", "pause_execution"), True),
        (("issues",), ["incomplete quotes"]),
        (("valuation", "market"), "HK"),
        (("valuation", "reviewed_at"), "2026-12-19T05:06:00Z"),
    ],
)
def test_weekend_unverified_or_incomplete_scan_keeps_discount_frozen(tmp_path, path, value):
    snap, panel, cpi = _weekend_scan(tmp_path)
    node = snap
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    result = evaluate(snap, panel, cpi)["rows"][0]
    assert result.get("paper_discount") is None and result["notes"]
    assert not result["execution"]


@pytest.mark.parametrize(
    "path, value",
    [
        (("price_date",), "2026-12-19"),
        (("financial_period",), "Q2 2027"),
        (("valuation_review", "issuer_check", "matched"), False),
        (("research_gate", "gaps"), ["report"]),
        (("research_gate", "pending"), None),
        (("research_gate", "as_of"), "2026-12-19T02:00:00Z"),
        (("research_gate", "as_of"), "2026-12-19T05:01:00Z"),
        (("research_evidence", CONSENSUS, "captured_at"), "2026-12-19T02:01:00Z"),
        (("research_evidence", CONSENSUS, "data", "currency"), "CNY"),
        (("research_evidence", CONSENSUS, "data", "list", 4, "details", 0, "is_released"), True),
        (("research_evidence", CONSENSUS, "data", "list", 5, "details", 0, "estimate"), 99),
        (("research_evidence", CONSENSUS, "data", "list", 6, "details"), []),
        (
            ("research_evidence", "corporate_actions", "data", "items"),
            [{"action": "StockSplit", "date": "20261215"}],
        ),
        (("research_evidence", "stock_splits"), [{"date": "2026-12-14"}]),
        (("continuity", "split_dates"), ["2026-12-14"]),
        (("inputs", "shares_outstanding"), 7.42),
        (("inputs", "statement_currency"), "EUR"),
        (("inputs", "cash_windows", "current", "fcf"), 4e9),
        (("inputs", "cash_windows", "quarter", "revenue"), 92),
    ],
)
def test_unverified_inputs_block(path, value):
    data = row()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    result = operating_forecast(data, DAY)
    assert result["status"] == "blocked" and result["reasons"]
    assert result["band"] is result["stress"] is result["implied_growth"] is None
    assert result["observation_frozen"] and not result["execution"]


def test_patch_keeps_unmodified_issuers_without_backdating_new_ones():
    before = model.date.fromisoformat(DAY)
    after = model.date(2026, 12, 19)
    assert model._vintage("TSM.US", before) is None
    assert model._vintage("TSM.US", after)["as_of"] == after.isoformat()
    assert model._vintage("MSFT.US", after) == model._vintage("MSFT.US", before)
    assert model._vintage("UNASSIGNED.US", after) is None


def test_new_weekend_vintage_requires_session_proof_and_timely_publication(tmp_path, monkeypatch):
    from harness.forecast_monitor import _forecast, _stamp

    snap, panel, cpi = _weekend_scan(tmp_path)
    stock = snap["valuation"]["watchlist_assessments"][0]
    book = model._vintage(stock["symbol"], model.date.fromisoformat(DAY))
    book.update(as_of="2026-12-19", available_at="2026-12-19T05:03:00Z")
    monkeypatch.setattr(model, "_vintage", lambda *_: book)
    result = evaluate(snap, panel, cpi)["rows"][0]["operating"]
    assert result["verified_close"] == snap["close"]
    scan, close = _stamp(snap["monitor"]["as_of"]), _stamp(snap["close"])
    assert _forecast(result, stock, scan, close)["effective"] == book["as_of"]
    with pytest.raises(ValueError):
        _forecast({**result, "verified_close": None}, stock, scan, close)
    assert operating_forecast(stock, book["as_of"])["status"] == "blocked"
    book["available_at"] = "2026-12-19T05:06:00Z"
    assert evaluate(snap, panel, cpi)["rows"][0]["operating"]["status"] == "blocked"


def test_minority_interest_deducted_once_and_insolvent_stress_is_frozen(monkeypatch):
    data = row()
    book = model._vintage(data["symbol"], model.date.fromisoformat(DAY))
    monkeypatch.setattr(model, "_vintage", lambda *_: book)
    a = book["companies"][data["symbol"]]
    baseline = operating_forecast(data, DAY)
    a["noncontrolling"] = 7.0
    assert operating_forecast(data, DAY)["bridge_bn"] == pytest.approx(baseline["bridge_bn"] - 7)
    a["noncontrolling"] = 180 * a["diluted_bn"]
    study = operating_forecast(data, DAY)
    assert study["stress_equity_before_floor"] < 0
    assert study["stress"][0] == 0 and study["observation_frozen"]
    assert study["band"][0] > 0 and not study["execution"]
    a["noncontrolling"] = -1
    assert operating_forecast(data, DAY)["status"] == "blocked"
