"""Token premiums must not substitute for cash, permission or post-assignment capacity."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from analysis.cash_secured_put import evaluate
from analysis.leaps_replacement import evaluate as replace_shares

REF = Path(__file__).resolve().parents[3] / "references"


@pytest.fixture
def plan():
    return json.loads((REF / "put-example.json").read_text())


@pytest.fixture
def report(plan):
    s = plan["entry"]
    return {
        "date": s["price_date"],
        "assessment_date": s["decision_at"],
        "watchlist_assessments": [
            {
                "symbol": plan["symbol"],
                "price_date": s["price_date"],
                "inputs": {"statement_currency": "USD"},
                "current_price": 35,
                "action": "BUY_SMALL",
                "status": "undervalued",
                "valuation_range": {"valuation_lower": 33, "valuation_mid": 40},
                "valuation_review": {"issuer_check": {"matched": True}},
                "independent_pricing_families": ["cash_flow", "earnings"],
                "data_quality_clean": True,
                "continuity": {"state": "tracking"},
            }
        ],
    }


def test_put_expiry_and_cash_reserve(plan, report):
    r = evaluate(plan)
    assert r["status"] == "illustration"
    assert r["days_to_expiry"] == 42
    assert r["available_before_put"] == 6600
    assert r["cash_collateral_required"] == 3000
    assert r["net_premium_if_filled"] == 100
    assert r["uncommitted_if_filled"] == 3600
    assert r["basis_per_share_if_assigned"] == 29
    assert r["max_loss_at_zero"] == 2900
    assert r["max_profit_unassigned"] == 100
    outcomes = {i["price"]: i for i in r["expiry_comparison"]}
    assert outcomes[0]["put_pnl_standard_expiry"] == -2900
    assert outcomes[20]["put_pnl_standard_expiry"] == -900
    assert outcomes[29]["put_pnl_standard_expiry"] == 0
    assert outcomes[30]["put_pnl_standard_expiry"] is None
    assert outcomes[40]["put_pnl_standard_expiry"] == 100
    assert outcomes[40]["buy_same_shares_pnl_before_costs"] == 500
    assert evaluate(plan, report)["status"] == "review_only"


def test_collateral_excludes_premium_and_protects_unrelated_tranche(plan):
    plan["entry"].update(free_cash=9599)
    r = evaluate(plan)
    assert r["cash_shortfall"] == 1
    assert "insufficient_settled_cash" in r["reasons"]
    assert r["uncommitted_if_filled"] is None
    plan["entry"]["free_cash"] += 1
    assert evaluate(plan)["uncommitted_if_filled"] == 0


def test_fees_scale_with_their_actual_events(plan):
    plan.update(assignment_costs=4.6, assignment_budget=3010)
    plan["entry"].update(costs=0.4)
    r = evaluate(plan)
    assert r["total_funding_required"] == 3005
    assert r["max_profit_unassigned"] == Decimal("99.6")
    assert r["max_loss_at_zero"] == 2905
    assert r["basis_per_share_if_assigned"] == Decimal("29.05")
    assert r["expiry_comparison"][-1]["put_pnl_standard_expiry"] == Decimal("99.6")


def test_original_leaps_example_does_not_have_room_for_another_100(plan):
    p = json.loads((REF / "leaps-example.json").read_text())
    r = replace_shares(p)
    plan.update(assignment_budget=600, max_new_shares=20)
    plan["entry"].update(
        shares=20,
        nav=29980,
        free_cash=9000 + int(r["net_release_if_filled"]),
        other_cash_reserve=0,
        existing_leaps={
            key: p[key] for key in ("call", "contracts", "multiplier", "exit")
        },
    )
    result = evaluate(plan)
    assert result["cash_shortfall"] == 0
    assert result["stock_shares_after_assignment"] == 120
    assert result["full_share_stress"] == 220
    assert {
        "too_many_shares_if_assigned",
        "assignment_budget_exceeded",
        "issuer_limit",
        "market_limit",
    } <= set(result["reasons"])
    assert result["status"] == "blocked"


def test_keep_call_exercise_cash_and_put_cash_separate(plan):
    plan["entry"].update(
        free_cash=11300,
        other_cash_reserve=0,
        existing_leaps={
            "call": "DEMO271217C25000.US",
            "contracts": 1,
            "multiplier": 100,
            "exit": "exercise",
        },
    )
    r = evaluate(plan)
    assert r["leaps_exercise_reserve"] == 2500
    assert r["cash_shortfall"] == 200
    assert "insufficient_settled_cash" in r["reasons"]


def test_pending_obligations_also_reduce_leaps_topup_capacity():
    p = json.loads((REF / "leaps-example.json").read_text())
    p["lower"].update(pending_shares=100)
    assert replace_shares(p)["lower_review"]["max_whole_shares"] == 0
    p["lower"].update(pending_shares=0, other_cash_reserve=5200)
    assert replace_shares(p)["lower_review"]["max_whole_shares"] == 3


@pytest.mark.parametrize(
    "change,entry,reason",
    [
        ({"accept_assignment": False}, {}, "assignment_not_accepted"),
        ({"strike_limit": 29.99}, {}, "strike_above_acceptable_price"),
        ({"entry_limit": 34.99}, {}, "price_above_trigger"),
        ({"put": "DEMO261218P30000.US"}, {}, "expiry_not_after_decision"),
        ({"assignment_budget": 2999}, {}, "assignment_budget_exceeded"),
        ({"max_new_shares": 99}, {}, "too_many_shares_if_assigned"),
        ({}, {"pending_shares": 30}, "issuer_limit"),
        ({}, {"shares": 30}, "issuer_limit"),
        ({}, {"other_in_sector": 5600}, "sector_limit"),
        ({}, {"market_limit": 0.65}, "market_limit"),
        ({}, {"put_ask": 1.25}, "spread_too_wide"),
        ({}, {"quality_confirmed": False}, "quality_confirmed_required"),
        ({}, {"cash_and_positions_verified": False}, "unverified_cash_or_positions"),
        ({}, {"quotes_verified": False}, "quotes_verified_required"),
        ({}, {"risk_review_passed": False}, "risk_review_passed_required"),
        ({}, {"costs": 100}, "no_net_credit"),
    ],
)
def test_rejection_reasons(plan, change, entry, reason):
    plan.update(change)
    plan["entry"].update(entry)
    result = evaluate(plan)
    assert result["status"] == "blocked"
    assert reason in result["reasons"]


@pytest.mark.parametrize(
    "bad",
    [
        {"status": "model_disagreement"},
        {"current_price": 36},
        {"action": "HOLD"},
        {"independent_pricing_families": ["cash_flow"]},
        {"data_quality_clean": False},
        {"valuation_range": {"valuation_mid": 35}},
        {"continuity": {"state": "review_due"}},
        {"valuation_review": {}},
        {"price_date": "2026-12-17"},
    ],
)
def test_bad_valuation_cannot_be_overridden_by_premium(plan, report, bad):
    report["watchlist_assessments"][0].update(bad)
    assert evaluate(plan, report)["status"] == "blocked"


def test_future_report(plan, report):
    report["assessment_date"] = "2026-12-18T15:45:01-05:00"
    assert "valuation_unavailable_at_decision" in evaluate(plan, report)["reasons"]


@pytest.mark.parametrize(
    "bad",
    [
        {"put": "DEMO270129C30000.US"},
        {"put": "OTHER270129P30000.US"},
        {"multiplier": 10},
        {"contracts": 0.5},
        {"contracts": 0},
        {"assignment_budget": "NaN"},
    ],
)
def test_malformed_contract_or_funding(plan, bad):
    plan.update(bad)
    with pytest.raises(ValueError):
        evaluate(plan)


def test_shortfall_includes_existing_reserve_deficit(plan):
    plan["entry"].update(
        free_cash=7500,
        existing_leaps={
            "call": "DEMO271217C25000.US",
            "contracts": 1,
            "multiplier": 100,
            "exit": "exercise",
        },
    )
    r = evaluate(plan)
    assert r["available_before_put"] == 0
    assert r["existing_reserve_deficit"] == 1600
    assert r["cash_shortfall"] == 4600
    assert r["status"] == "blocked"


def test_budget_for_one_lot_cannot_cover_two(plan):
    plan.update(contracts=2)
    r = evaluate(plan)
    assert r["cash_collateral_required"] == 6000
    assert r["net_premium_if_filled"] == 200
    assert r["max_loss_at_zero"] == 5800
    assert r["full_share_stress"] == 200
    assert r["status"] == "blocked"
