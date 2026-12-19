from copy import deepcopy

import pytest

from analysis.valuation_policy import (
    PREVIOUS,
    VERSION,
    earnings_check,
    verified_pricing,
)
from harness.tests.unit.test_cape_risk_policy import generate
from harness.valuation_changes import compare_valuations
from harness.valuation_coverage import _guide, evaluate

DAY = "2026-12-18"
WHEN = "2026-12-19T01:20:00+00:00"
CLOSE = DAY + "T16:00:00-05:00"


def fixture(utility=False):
    symbol = "DUK.US" if utility else "MSFT.US"
    reason = "自由现金流非正" if utility else "模型分歧过大"
    source = "regular_session_close"
    inputs = {
        "statement_currency": "USD",
        "eps_currency": "USD",
        "eps_basis": "four reported quarters",
        "eps": 5,
        "price_source": source,
        "shares_outstanding": 1234,
        "free_cash_flow": -10 if utility else 10,
        "cash": 10,
        "total_debt": 20,
        "net_debt": 10,
    }
    multiple = {
        "pe_current": 20,
        "pe_median": 25,
        "multiple_family": "earnings",
        "no_pe_anchor": False,
        "core_value_method": "pe_history_median",
        "layer1_value": 125,
    }
    row = {
        "symbol": symbol,
        "research_gate": {"as_of": WHEN, "state": "frozen", "gaps": [], "pending": []},
        "valuation_policy": VERSION,
        "models": {"multiple": multiple},
        "inputs": inputs,
        "valuation_review": {
            "issuer_check": {"matched": True},
            "hold_reason": "nonpositive_cash_flow" if utility else None,
        },
        "financial_period": "Q3 2026",
        "data_quality_clean": True,
        "data_quality_warnings": [],
        "continuity": {"state": "tracking"},
        "price_date": DAY,
        "current_price": 100,
        "status": "nonpositive_cash_flow" if utility else "model_disagreement",
        "earnings_check": earnings_check(inputs, multiple, 100),
        "research_evidence": {"corporate_actions": {"status": "available"}},
    }
    op = {
        "as_of": DAY,
        "price": 100,
        "symbol": symbol,
        "period": "Q3 2026",
        "status": "ok",
        "band": [80, 100, 130],
        "observation_frozen": False,
        "warnings": [],
    }
    return {
        "market": "US",
        "mode": "close",
        "issues": [],
        "market_gaps": [],
        "close": CLOSE,
        "session_check": {"market": "US", "close": CLOSE, "verified_at": WHEN},
        "monitor": {
            "as_of": WHEN,
            "symbols": {
                symbol: {
                    "status": "ok",
                    "review_required": False,
                    "gaps": [],
                    "pending": [],
                    "pause_execution": False,
                }
            },
        },
        "quotes": {symbol: {"price_date": DAY, "price_source": source, "last": 100}},
        "valuation": {
            "price_date": DAY,
            "date": DAY,
            "engine_version": VERSION,
            "watchlist_assessments": [row],
            "reviewed_at": WHEN,
            "assessment_date": "2026-12-19T01:00:00+00:00",
        },
        "sector_scenarios": [
            {
                "symbol": symbol,
                "price": 100,
                "price_date": DAY,
                "period": "Q3 2026",
                "earnings_case": [80, 105, 120],
                "cash_base": 3,
                "cash_case": [60, 80, 105],
                "band": [70, 90, 110],
            }
        ],
        "valuation_lab": {
            "rows": [
                {
                    "symbol": symbol,
                    "operating": None if utility else op,
                    "annual": {"new": {"band": [60, 80, 110]}},
                }
            ]
        },
        "changes": {
            "rows": [{"symbol": symbol, "state": "frozen", "review_reasons": [reason]}]
        },
    }


@pytest.mark.parametrize("utility,expected", [(False, [70, 80]), (True, [56, 64])])
def test_independent_research_cannot_unfreeze_a_trade(utility, expected):
    snapshot = fixture(utility)
    before = deepcopy(snapshot)
    r = evaluate(snapshot)["rows"][0]
    assert r["state"] == "conditional" and r["entry"] == expected
    assert not r["execution"] and r["legacy_state"] == "frozen" and snapshot == before


@pytest.mark.parametrize(
    "problem",
    [
        "issuer",
        "quality",
        "no_eps",
        "revision",
        "disagreement",
        "stale",
        "event",
        "close",
        "legacy",
        "conflict",
        "warning",
        "pending",
        "expired",
        "unverified",
        "invalid_consensus",
    ],
)
def test_holds_and_invalid_evidence_never_default_to_an_entry(problem):
    snapshot = fixture()
    row = snapshot["valuation"]["watchlist_assessments"][0]
    op = snapshot["valuation_lab"]["rows"][0]["operating"]
    if problem == "issuer":
        row["valuation_review"]["issuer_check"]["matched"] = False
    elif problem == "quality":
        row["data_quality_warnings"] = ["missing cash"]
    elif problem == "no_eps":
        row["inputs"]["eps"] = None
    elif problem == "revision":
        op["observation_frozen"] = True
    elif problem == "disagreement":
        snapshot["sector_scenarios"][0]["earnings_case"] = [10, 20, 30]
    elif problem == "stale":
        snapshot["session_check"]["close"] = "invalid"
    elif problem == "event":
        snapshot["monitor"]["symbols"][row["symbol"]]["pause_execution"] = True
    elif problem == "close":
        snapshot["quotes"][row["symbol"]]["last"] = 110
    elif problem == "legacy":
        snapshot["valuation"]["engine_version"] = PREVIOUS
    elif problem == "conflict":
        op["price_conflict"] = True
    elif problem == "warning":
        op["warnings"] = ["内控重大缺陷"]
    elif problem == "pending":
        row["research_gate"]["pending"] = ["new filing"]
    elif problem == "expired":
        op["status"] = "blocked"
    elif problem == "unverified":
        snapshot["changes"]["rows"][0]["review_reasons"].append("拆股待核")
    else:
        row["models"]["multiple"]["pe_median"] = 45
    assert evaluate(snapshot)["rows"][0]["entry"] is None


@pytest.mark.parametrize("problem", ["dividend", "debt", "annual"])
def test_utility_needs_independent_checks(problem):
    snap = fixture(True)
    if problem == "dividend":
        snap["sector_scenarios"][0]["cash_base"] = 5
    if problem == "debt":
        snap["valuation"]["watchlist_assessments"][0]["inputs"]["net_debt"] = 5
    if problem == "annual":
        snap["valuation_lab"]["rows"][0]["annual"] = None
    assert evaluate(snap)["rows"][0]["entry"] is None


def test_premium_is_not_a_second_earnings_observation(monkeypatch):
    report = generate(monkeypatch)
    r = report["watchlist_assessments"][0]
    r["models"]["multiple"]["core_value"] = r["candidate_values"]["multiple"] = 900
    assert verified_pricing(r, VERSION)
    assert compare_valuations(report)["summary"]["available"] == 1
    report["engine_version"] = r["valuation_policy"] = PREVIOUS
    assert not verified_pricing(r, PREVIOUS)
    assert compare_valuations(report)["summary"]["available"] == 0


def test_guide_requires_current_period_and_strict_publication_cutoff():
    row = fixture()["valuation"]["watchlist_assessments"][0]
    row["symbol"] = "CEG.US"
    assert _guide(row)["band"] == [93.14, 156.61, 244.57]
    for bad in [
        {"financial_period": "Q4 2026"},
        {"price_date": "2026-11-09"},
        {"price_date": "2027-01-01"},
        {"data_quality_warnings": ["missing"]},
    ]:
        assert _guide({**row, **bad}) is None


def test_rounding_half_cent_and_invalid_margins():
    from harness.valuation_coverage import _discount

    assert _discount(195.25, 0.20) == [136.68, 156.2]
    assert _discount(195.25, None) is None
    assert _discount(195.25, 1.0) is None
