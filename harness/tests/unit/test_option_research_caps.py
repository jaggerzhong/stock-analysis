"""Close evidence bounds the whole-share stress, including later tranches."""

import json
from copy import deepcopy
from decimal import Decimal
from pathlib import Path

import pytest

from analysis.cash_secured_put import evaluate as put
from analysis.leaps_replacement import evaluate as replace

REF = Path(__file__).resolve().parents[3] / "references"


def example(kind):
    plan = json.loads((REF / f"{kind}-example.json").read_text())
    for stage in ("entry", "lower"):
        if stage in plan:
            s = plan[stage]
            s["decision_at"] = s["price_date"] + "T18:00:00-05:00"
    if "lower" in plan:
        plan["lower"]["fills_and_balance_verified"] = True
    return plan


def close(s, cap):
    day = s["price_date"]
    return {
        "mode": "close",
        "market": "US",
        "issues": [],
        "market_gaps": [],
        "environment": {
            "price_date": day,
            "generated_at": day + "T16:25:00-05:00",
            "assessment": {"position_cap": cap},
        },
        "valuation": {
            "date": day,
            "price_date": day,
            "assessment_date": day + "T17:00:00-05:00",
            "watchlist_assessments": [
                {
                    "symbol": "DEMO.US",
                    "price_date": day,
                    "current_price": s["stock_price"],
                    "action": "BUY",
                    "status": "below_range",
                    "inputs": {"statement_currency": "USD"},
                    "valuation_review": {"issuer_check": {"matched": True}},
                    "independent_pricing_families": ["cash_flow", "earnings"],
                    "data_quality_clean": True,
                    "valuation_range": {"valuation_lower": 40, "valuation_mid": 45},
                    "continuity": {"state": "tracking"},
                    "research_gate": {
                        "as_of": day + "T17:30:00-05:00",
                        "state": "available",
                        "pending": [],
                        "gaps": [],
                    },
                }
            ],
        },
    }


@pytest.mark.parametrize("manual,research", [(0.80, 0.65), (0.65, 0.80)])
def test_assignment_stress_uses_tighter_limit_without_mutating_plan(manual, research):
    plan = example("put")
    plan["entry"]["market_limit"] = manual
    before = deepcopy(plan)
    result = put(plan, close(plan["entry"], research))
    # (30,000 NAV - $5 spread) * 65% - 16,800 other - 100 x 35
    assert result["exposure_room_usd"]["market"] == Decimal("-803.25")
    assert result["market_limits"]["effective_limit"] == Decimal(".65")
    assert result["status"] == "blocked"
    assert "market_limit" in result["reasons"]
    assert result["uncommitted_if_filled"] is None
    assert plan == before


def test_valid_close_and_legacy_snapshot_have_distinct_limits_disclosures():
    plan = example("put")
    evidence = close(plan["entry"], Decimal(".85"))
    result = put(plan, evidence)
    assert result["status"] == "review_only"
    assert result["market_limits"] == {
        "source": "research_close",
        "plan_limit": Decimal(".8"),
        "research_limit": Decimal(".85"),
        "effective_limit": Decimal(".8"),
    }
    raw = evidence["valuation"]
    del raw["watchlist_assessments"][0]["research_gate"]
    legacy = put(plan, raw)
    assert legacy["status"] == "review_only"
    assert legacy["market_limits"]["source"] == "valuation_only"
    assert legacy["market_limits"]["limitation"]
    assert legacy["market_limits"]["research_limit"] is None


@pytest.mark.parametrize(
    "invalid", [None, True, "0.8", 1.05, -0.01, float("nan"), float("inf")]
)
def test_invalid_market_cap_never_uses_the_manual_limit(invalid):
    plan = example("put")
    result = put(plan, close(plan["entry"], invalid))
    assert result["status"] == "blocked"
    assert "research_market_limit_unavailable" in result["reasons"]
    assert result["market_limits"]["effective_limit"] == 0


@pytest.mark.parametrize(
    "missing", ["environment", "assessment", "position_cap", "research_gate"]
)
def test_missing_evidence_blocks_close(missing):
    plan = example("put")
    evidence = close(plan["entry"], 0.8)
    location = {
        "environment": evidence,
        "assessment": evidence["environment"],
        "position_cap": evidence["environment"]["assessment"],
        "research_gate": evidence["valuation"]["watchlist_assessments"][0],
    }
    del location[missing][missing]
    result = put(plan, evidence)
    assert result["status"] == "blocked"
    assert result["uncommitted_if_filled"] is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("price_date", "2026-12-17"),
        ("generated_at", "2026-12-18T18:00:01-05:00"),
        ("generated_at", "2026-12-18T16:00:00"),
    ],
)
def test_close_limit_must_be_from_the_same_session_and_known_at_decision(field, value):
    plan = example("put")
    evidence = close(plan["entry"], 0.8)
    evidence["environment"][field] = value
    assert put(plan, evidence)["status"] == "blocked"


def test_blocked_entry_never_funds_replacement():
    plan = example("leaps")
    result = replace(plan, close(plan["entry"], 0.65), close(plan["lower"], 0.90))
    assert "market_limit" in result["reasons"]
    assert result["exposure_room_usd"]["market"] == -1513
    assert result["cash_after_reserves_if_filled"] == 0
    assert result["lower_review"] is None


@pytest.mark.parametrize(
    "manual,research,quantity",
    [
        (0.80, 0.65, 0),
        (0.80, 0.70, 8),
        (0.70, 0.80, 8),
        (0.80, 0.85, 20),
    ],
)
def test_lower_snapshot_reprices_the_limit(manual, research, quantity):
    plan = example("leaps")
    plan["lower"]["market_limit"] = manual
    result = replace(plan, close(plan["entry"], 0.90), close(plan["lower"], research))
    assert result["status"] == "review_only"
    lower = result["lower_review"]
    assert lower["max_whole_shares"] == quantity
    assert lower["market_limits"]["effective_limit"] == Decimal(
        str(min(manual, research))
    )
    if quantity == 8:
        assert lower["exposure_room_usd"]["market"] == 250
        assert lower["outlay"] == 240


@pytest.mark.parametrize("fault", ["raw", "gate", "gaps", "cap"])
def test_lower_review_cannot_bypass_research_evidence(fault):
    plan = example("leaps")
    later = close(plan["lower"], 0.8)
    if fault == "raw":
        later = later["valuation"]
    elif fault == "gate":
        del later["valuation"]["watchlist_assessments"][0]["research_gate"]
    elif fault == "gaps":
        later["market_gaps"] = ["breadth unavailable"]
    else:
        del later["environment"]["assessment"]["position_cap"]
    lower = replace(plan, close(plan["entry"], 0.8), later)["lower_review"]
    assert lower["status"] == "blocked"
    assert lower["max_whole_shares"] == 0
    assert lower["outlay"] == 0
