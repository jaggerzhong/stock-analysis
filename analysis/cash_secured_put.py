"""Compare a fully cash-secured US put with buying shares or retaining cash.

Use python3 -m analysis.cash_secured_put PLAN.json [--valuation FILE].
This is an offline scenario review, with no broker access or order placement.
"""

import argparse
import json
from datetime import date
from pathlib import Path

from analysis.option_scenarios import (
    ZERO,
    amount,
    capacity,
    contract_terms,
    count,
    read,
    review_snapshot,
    valuation_checks,
    with_market_limit,
)


def existing_call(position, symbol, put_expiry):
    """Only count an already filled call. Never synthesize stock-sale proceeds."""
    if position is None:
        return 0, ZERO
    units, strike, expiry = contract_terms(position, symbol, "call")
    if expiry <= put_expiry or position["exit"] not in ("sell_to_close", "exercise"):
        raise ValueError(
            "Review earlier or concurrent call expiry and settlement separately"
        )
    return units, units * strike if position["exit"] == "exercise" else ZERO


def expiry_comparison(prices, spot, strike, units, credit, assignment_costs):
    """Incremental expiry P/L. An exact strike close does not determine assignment."""
    results = []
    for raw in prices:
        end = amount({"expiry_price": raw}, "expiry_price")
        assigned = credit + (end - strike) * units - assignment_costs
        results.append(
            {
                "price": end,
                "put_pnl_if_assigned": assigned,
                "put_pnl_if_unassigned": credit,
                "put_pnl_standard_expiry": None
                if end == strike
                else assigned
                if end < strike
                else credit,
                "buy_same_shares_pnl_before_costs": (end - spot) * units,
            }
        )
    return results


def evaluate(plan, valuation=None):
    """Test cash, intended position size and post-assignment exposure independently."""
    symbol = plan["symbol"]
    units, strike, expiry = contract_terms(plan, symbol, "put")
    s, market_limits = with_market_limit(plan["entry"], valuation)
    day = date.fromisoformat(s["price_date"])
    spot = amount(s, "stock_price", positive=True)
    trigger = amount(plan, "entry_limit", positive=True)
    strike_limit = amount(plan, "strike_limit", positive=True)
    budget = amount(plan, "assignment_budget")
    max_shares = count(plan, "max_new_shares")
    bid = amount(s, "put_bid", positive=True)
    ask = amount(s, "put_ask", positive=True)
    opening = amount(s, "costs")
    assignment = amount(plan, "assignment_costs")
    max_spread = amount(plan, "max_spread_fraction", positive=True)
    if ask < bid or bid >= strike or max_spread > 1:
        raise ValueError("Invalid put quotes or spread threshold")

    reasons = review_snapshot(s, trigger)
    if valuation is not None:
        reasons.extend(
            valuation_checks(valuation, symbol, s, trigger, below_range=False)
        )
    if plan.get("accept_assignment") is not True:
        reasons.append("assignment_not_accepted")
    if expiry <= day:
        reasons.append("expiry_not_after_decision")
    if strike > min(spot, trigger, strike_limit):
        reasons.append("strike_above_acceptable_price")
    if ask - bid > ask * max_spread:
        reasons.append("spread_too_wide")

    credit = bid * units - opening
    if credit <= 0:
        reasons.append("no_net_credit")
    principal = strike * units
    # Premium is excluded from both collateral and subsequent purchase budgets.
    funding = principal + opening + assignment
    if funding > budget:
        reasons.append("assignment_budget_exceeded")
    if units > max_shares:
        reasons.append("too_many_shares_if_assigned")

    shares = count(s, "shares")
    pending = count(s, "pending_shares")
    call_shares, exercise = existing_call(s["existing_leaps"], symbol, expiry)
    if "other_cash_reserve" not in s:
        raise ValueError("Specify cash reserved for unrelated future tranches")
    spread = (ask - bid) * units
    # Stress the full deliverable at spot, never offset a long call against a short put.
    rooms, _ = capacity(s, shares + call_shares + units, spread + opening + assignment)
    reasons.extend(k + "_limit" for k, room in rooms.items() if room < 0)
    _, free = capacity(s, shares + call_shares, ZERO)
    # Keep a pre-existing deficit in the total shortfall even though spendable
    # cash is floored at zero for display.
    balance = free - exercise
    usable = max(ZERO, balance)
    if balance < funding:
        reasons.append("insufficient_settled_cash")

    loss = principal + assignment - credit
    return {
        "symbol": symbol,
        "contract": plan["put"],
        "as_of": day.isoformat(),
        "status": "blocked"
        if reasons
        else "illustration"
        if valuation is None
        else "review_only",
        "reasons": reasons,
        "days_to_expiry": (expiry - day).days,
        "strike": strike,
        "shares_if_assigned": units,
        "stock_shares_after_assignment": shares + units,
        "full_share_stress": shares + pending + call_shares + units,
        "market_limits": market_limits,
        "exposure_room_usd": rooms,
        "leaps_exercise_reserve": exercise,
        "available_before_put": usable,
        "cash_collateral_required": principal,
        "total_funding_required": funding,
        "existing_reserve_deficit": max(ZERO, -balance),
        "cash_shortfall": max(ZERO, funding - balance),
        "uncommitted_if_filled": usable - funding if not reasons else None,
        "net_premium_if_filled": credit,
        "immediate_bid_ask_loss": spread,
        "basis_per_share_if_assigned": loss / units,
        "max_profit_unassigned": credit,
        "max_loss_at_zero": loss,
        "expiry_comparison": expiry_comparison(
            plan.get("expiry_prices", []), spot, strike, units, credit, assignment
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument(
        "--valuation",
        type=Path,
        help="Research close JSON or legacy valuation without a market snapshot",
    )
    args = parser.parse_args()
    try:
        result = evaluate(read(args.plan), read(args.valuation))
        print(json.dumps(result, default=float, allow_nan=False, indent=2))
    except (
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        ArithmeticError,
        OSError,
    ) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
