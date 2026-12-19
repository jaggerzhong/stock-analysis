"""5.5 live prices, eligibility and scoring are independent of CAPE."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from analysis.engine import StockData, ValuationMetricsCalculator
from analysis.option_scenarios import valuation_checks
from analysis.valuation_policy import VERSION, verified_pricing
from harness import generate_valuation as valuation
from harness.valuation_changes import compare_valuations
from harness.valuation_history import MARKET_TIME

DAY = "2026-12-15"
SYMBOL = "TEST.US"


def business(history=None, eps=None):
    return ValuationMetricsCalculator.analyze_stock_valuation(
        StockData(
            SYMBOL,
            [50.0],
            free_cash_flow=100,
            shares_outstanding=10,
            eps=5,
            real_eps_history=eps if eps is not None else [5] * 10,
            cape_observations=history,
        )
    )


@pytest.mark.parametrize(
    "obs,eps,risk",
    [
        ({str(i): 2 for i in range(50)}, [5] * 10, "above_q3"),
        ({str(i): 200 for i in range(40)}, [5] * 10, "below_q1"),
        ({str(i): 10 for i in range(60)}, [5] * 10, "interquartile"),
        ({str(i): 5 for i in range(35)}, [5] * 10, "unavailable"),
        ({"bad": "abc"}, [None] * 10, "unavailable"),
        (None, [1] * 5 + [5] * 5, "regime_change"),
        (None, [-1] * 10, "unavailable"),
    ],
)
def test_cape_changes_risk_only(obs, eps, risk):
    actual = business(obs, eps)
    base = business()
    assert actual["cape_diagnostics"]["role"] == "risk_only"
    assert actual["cape_diagnostics"]["risk"] == risk
    for key in ("valuation_range", "valuation_score", "valuation_breakdown"):
        assert actual[key] == base[key]
    assert actual["valuation_range"]["weights"] == {"dcf": 1.0}
    assert "shiller" not in actual["valuation_breakdown"]


def generate(monkeypatch, cape=None, median=22, warnings=None, trap=0):
    inputs = {
        "eps": 5,
        "eps_currency": "USD",
        "eps_basis": "four reported quarters",
        "price_source": "regular_session_close",
        "statement_currency": "USD",
        "free_cash_flow": 100,
        "shares_outstanding": 10,
    }
    data = business(cape)
    result = {
        "symbol": SYMBOL,
        "current_price": 50,
        "quote_details": {"price_date": DAY},
        "valuation_inputs": inputs,
        "valuation_analysis": data,
        "value_trap_analysis": {"trap_score": trap},
        "financial_data": {
            "latest_period": "Q3 2026",
            "ttm_data": {"eps": 5},
            "data_quality": {"is_clean": not warnings, "warnings": warnings or []},
        },
    }
    pe = {
        "history": {"metrics": {"pe": {"median": median}}},
        "overview": {"metrics": {"pe": {"metric": "10x"}}},
    }
    fake = SimpleNamespace(
        analyze_symbol=lambda *a, **kw: result,
        fetcher=SimpleNamespace(fetch_valuation=lambda s: pe),
    )
    monkeypatch.setattr(valuation, "StockAnalyzer", lambda: fake)
    monkeypatch.setattr(
        valuation,
        "load_watchlist_full",
        lambda: {"watchlist": [{"symbol": SYMBOL, "name": "Test"}]},
    )
    monkeypatch.setattr(
        valuation,
        "read_command",
        lambda *a: [{"symbol": SYMBOL, "name": "Test"}] if a[0] == "static" else {},
    )
    today = datetime.now(MARKET_TIME).date().isoformat()
    report = valuation.generate_value_assessment(today, [SYMBOL], price_date=DAY)
    report.update(date=DAY, assessment_date=DAY + "T17:00:00-05:00")
    return report


def test_cape_conflict_and_absence_change_neither_confirmation_nor_price(monkeypatch):
    base = generate(monkeypatch)
    conflicted = generate(monkeypatch, {str(i): 1 for i in range(40)})
    for report in (base, conflicted):
        (row,) = report["watchlist_assessments"]
        assert report["engine_version"] == VERSION
        assert row["valuation_policy"] == VERSION
        assert row["pricing_models"] == ["dcf"] and row["cross_check_models"] == [
            "multiple"
        ]
        assert row["independent_pricing_families"] == ["cash_flow"]
        assert row["earnings_check"]["value"] == 110
        assert row["core_value"] == row["models"]["dcf"]["dcf_value"]
        assert verified_pricing(row, VERSION) and row["action"] == "GET_ON_BOARD"
        assert compare_valuations(report)["summary"]["available"] == 1
    assert row["risk_references"]["cape"]["shiller_intrinsic_mid"] == 5
    assert (
        row["candidate_values"] == base["watchlist_assessments"][0]["candidate_values"]
    )
    row["candidate_values"]["cape"] = 0.01
    assert compare_valuations(conflicted)["summary"]["available"] == 1
    assert (
        compare_valuations(conflicted, review_symbols=[SYMBOL])["summary"]["frozen"]
        == 1
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"median": None},
        {"median": 90},
        {"warnings": ["failed quality"]},
        {"trap": 99},
    ],
)
def test_paid_price_still_needs_independent_earnings_and_other_checks(
    monkeypatch, patch
):
    report = generate(monkeypatch, {str(i): 25 for i in range(50)}, **patch)
    (row,) = report["watchlist_assessments"]
    assert row["action"] in ("HOLD", "AVOID")
    assert compare_valuations(report)["summary"]["frozen"] == 1
    if patch.get("median", "other") is None:
        assert row["valuation_range"]["valuation_mid"] > 0
        assert not row["earnings_check"]["verified"]


@pytest.mark.parametrize(
    "change",
    [
        "pe",
        "basis",
        "currency",
        "cycle",
        "band",
        "labels",
        "version",
        "ps",
        "price",
        "fcf",
        "quote",
    ],
)
def test_mismatched_evidence_cannot_unlock_options(monkeypatch, change):
    report = generate(monkeypatch)
    (row,) = report["watchlist_assessments"]
    snap = {
        "price_date": DAY,
        "decision_at": DAY + "T19:00:00-05:00",
        "stock_price": 50,
    }
    limit = Decimal(90)
    assert valuation_checks(report, SYMBOL, snap, limit)
    row["research_gate"] = {
        "state": "available",
        "as_of": DAY + "T18:00:00-05:00",
        "pending": [],
        "gaps": [],
    }
    close = {
        "mode": "close",
        "market": "US",
        "market_gaps": [],
        "issues": [],
        "valuation": report,
        "environment": {"price_date": DAY, "assessment": {"position_cap": 0.7}},
    }
    original = deepcopy(close)
    assert not valuation_checks(close, SYMBOL, snap, limit)
    assert close == original
    if change == "pe":
        row["models"]["multiple"]["pe_median"] += 1
    if change == "basis":
        row["inputs"]["eps_basis"] = "quote-implied or unavailable"
    if change == "currency":
        row["inputs"]["eps_currency"] = "HKD"
    if change == "cycle":
        row["model_diagnostics"]["dcf"]["cycle_sensitive"] = True
    if change == "band":
        row["valuation_range"]["valuation_lower"] += 1
    if change == "labels":
        row["independent_pricing_families"] = ["cash_flow", "earnings"]
    if change == "version":
        report["engine_version"] = "5.4-valuation-continuity"
    if change == "ps":
        row["models"]["multiple"]["multiple_family"] = "sales"
    if change == "price":
        row["models"]["multiple"]["pe_current"] = 75
    if change == "fcf":
        row["inputs"]["free_cash_flow"] *= 2
    if change == "quote":
        row["inputs"]["price_source"] = "intraday"
    assert compare_valuations(report)["summary"]["frozen"] == 1
    assert valuation_checks(close, SYMBOL, snap, limit) == ["valuation_not_confirmed"]
