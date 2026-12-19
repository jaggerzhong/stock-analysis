"""Offline, opt-in stock replacement and lower-price share purchase scenarios.

Use python3 -m analysis.leaps_replacement --help from the skill root.
Snapshot format and assumptions are in references/leaps-replacement.md.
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


def evaluate(plan, valuation=None, later_valuation=None):
    """Pure scenario calculation. No brokerage access, orders or assumed settlement."""
    symbol, code = plan["symbol"], plan["call"]
    units, strike, expiry = contract_terms(plan, symbol, "call")
    if valuation is None and later_valuation is not None:
        raise ValueError("Later valuation requires an entry valuation")
    if plan["exit"] not in ("sell_to_close", "exercise"):
        raise ValueError("Specify whole contracts and an exit policy")
    s, market_limits = with_market_limit(plan["entry"], valuation)
    day = date.fromisoformat(s["price_date"])
    dte = (expiry - day).days
    price = amount(s, "stock_price", positive=True)
    lower = amount(plan, "lower_limit", positive=True)
    trigger = amount(plan, "entry_limit", positive=True)
    ask, bid = (
        amount(s, "call_ask", positive=True),
        amount(s, "call_bid", positive=True),
    )
    delta = amount(s, "delta", positive=True)
    min_delta = amount(plan, "min_delta", positive=True)
    max_spread = amount(plan, "max_spread_fraction", positive=True)
    shares = count(s, "shares")
    free = count(s, "replaceable_shares")
    if (
        bid > ask
        or ask > price
        or ask < price - strike
        or free > shares
        or max(delta, min_delta, max_spread) > 1
        or lower >= trigger
    ):
        raise ValueError("Inconsistent prices, delta, thresholds or share counts")

    fees = amount(s, "costs")
    premium = ask * units
    sale = price * units
    net = sale - premium - fees
    exercise = strike * units
    reserved = exercise if plan["exit"] == "exercise" else ZERO
    spread = (ask - bid) * units
    limits, surplus = capacity(s, shares, fees + spread)
    cash_only = max(ZERO, net - reserved + min(ZERO, surplus))
    _, unreserved = capacity(s, shares, ZERO)
    spare_cash = max(ZERO, unreserved)
    planned = amount(plan, "planned_topup", positive=True)
    reasons = review_snapshot(s, trigger, require_account=valuation is not None)
    if not 330 <= dte <= 400:
        reasons.append("outside_one_year_window")
    if free < units:
        reasons.append("insufficient_unencumbered_noncore_shares")
    if strike >= price or delta < min_delta:
        reasons.append("not_itm_or_delta_too_low")
    if spread > premium * max_spread:
        reasons.append("spread_too_wide")
    if premium + fees > amount(plan, "remaining_premium_budget"):
        reasons.append("premium_budget_exceeded")
    if lower >= price:
        reasons.append("reset_lower_level")
    if cash_only <= 0:
        reasons.append("no_new_cash_after_reserves")
    reasons.extend(k + "_limit" for k, room in limits.items() if room < 0)
    if valuation is not None:
        reasons.extend(valuation_checks(valuation, symbol, s, trigger))
    status = (
        "blocked"
        if reasons
        else ("illustration" if valuation is None else "review_only")
    )
    report = {
        "symbol": symbol,
        "contract": code,
        "status": status,
        "reasons": reasons,
        "as_of": day.isoformat(),
        "days_to_expiry": dte,
        "deliverable_shares": units,
        "cash_above_floor_before": spare_cash,
        "planned_topup": planned,
        "funding_gap_before": max(ZERO, planned - spare_cash),
        "existing_cash_covers_plan": spare_cash >= planned,
        "sale_proceeds_if_filled": sale if free >= units else None,
        "call_premium_at_risk": premium,
        "net_release_if_filled": net if free >= units else None,
        "initial_time_value": (ask - max(ZERO, price - strike)) * units,
        "immediate_bid_ask_loss": spread,
        "exercise_cash_needed": exercise,
        "exercise_reserve": reserved,
        "cash_after_reserves_if_filled": cash_only if not reasons else ZERO,
        "entry_delta_shares": shares - units + delta * units if free >= units else None,
        "full_share_stress": shares
        + (count(s, "pending_shares") if "pending_shares" in s else 0),
        "exposure_room_usd": limits,
        "market_limits": market_limits,
        "call_expiry_break_even_before_costs": strike + ask,
        "expiry_comparison": [],
        "lower_review": None,
    }
    # All comparisons cover only the replaced block. No dividends, interest or exit costs.
    if free >= units:
        for value in plan.get("expiry_prices", []):
            end = amount({"expiry_price": value}, "expiry_price")
            held = units * end
            replacement = net + units * max(ZERO, end - strike)
            report["expiry_comparison"].append(
                {
                    "price": end,
                    "hold_value": held,
                    "replacement_value": replacement,
                    "vs_hold": replacement - held,
                    "vs_sale_before_costs": replacement - sale,
                }
            )

    later = plan.get("lower")
    if later and not reasons:
        report["lower_review"] = review_lower(
            later,
            symbol,
            day,
            expiry,
            lower,
            units,
            reserved,
            net,
            planned,
            later_valuation,
            illustration=valuation is None,
            require_close=market_limits["source"] == "research_close",
        )
        review = report["lower_review"]
        qty = review["max_whole_shares"]
        if qty:
            for scenario in report["expiry_comparison"]:
                extra = qty * scenario["price"] - review["outlay"]
                scenario["vs_hold_if_lower_filled"] = scenario["vs_hold"] + extra
                # If the same lower tranche was bought either way, its P/L cancels.
                if review["outlay"] <= spare_cash:
                    scenario["vs_hold_same_topup_if_feasible"] = scenario["vs_hold"]
    return report


def review_lower(
    s,
    symbol,
    day,
    expiry,
    limit,
    units,
    reserved,
    net,
    planned,
    report,
    illustration,
    *,
    require_close=False,
):
    """Reprice all limits. A newly available dollar is not automatically a risk dollar."""
    s, market_limits = with_market_limit(s, report)
    check_day = date.fromisoformat(s["price_date"])
    if not day < check_day < expiry:
        raise ValueError("Lower snapshot must follow entry and precede expiry")
    reasons = review_snapshot(s, limit, require_account=not illustration)
    if require_close and market_limits["source"] != "research_close":
        reasons.append("fresh_research_close_required")
    if not illustration or report is not None:
        reasons.extend(valuation_checks(report, symbol, s, limit))
    if not illustration and s.get("fills_and_balance_verified") is not True:
        reasons.append("unverified_fills_or_balance")
    remaining = amount(s, "settled_unspent")
    if remaining > net:
        reasons.append("balance_exceeds_net_release")
    shares = count(s, "shares")
    price = amount(s, "stock_price", positive=True)
    delta = amount(s, "delta", positive=True)
    if delta > 1:
        raise ValueError("Invalid lower snapshot delta")
    costs = amount(s, "costs")
    rooms, surplus = capacity(s, shares + units, costs)
    if rooms["market"] < price:
        reasons.append("market_limit")
    funds = (
        min(
            remaining - reserved,
            surplus - reserved,
            planned,
            amount(s, "tranche_budget"),
        )
        - costs
    )
    quantity = int(max(ZERO, min(funds, *rooms.values())) // price)
    if not quantity:
        reasons.append("insufficient_cash_or_exposure_room")
    if reasons:
        quantity = 0
    return {
        "status": "blocked"
        if reasons
        else ("illustration" if illustration else "review_only"),
        "as_of": check_day.isoformat(),
        "reasons": reasons,
        "exposure_room_usd": rooms,
        "market_limits": market_limits,
        "max_whole_shares": quantity,
        "outlay": price * quantity + (costs if quantity else ZERO),
        "remaining_after_if_filled": remaining
        - price * quantity
        - (costs if quantity else ZERO),
        "delta_shares_after": shares + quantity + delta * units,
        "full_share_stress_after": shares
        + quantity
        + units
        + (count(s, "pending_shares") if "pending_shares" in s else 0),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument(
        "--valuation",
        type=Path,
        help="Entry research close JSON or legacy valuation without a market snapshot",
    )
    parser.add_argument(
        "--later-valuation",
        type=Path,
        help="Fresh lower-level evidence. A close at entry requires a fresh close here.",
    )
    args = parser.parse_args()

    try:
        if args.later_valuation and not args.valuation:
            parser.error("--later-valuation requires --valuation")
        report = evaluate(
            read(args.plan), read(args.valuation), read(args.later_valuation)
        )
        print(json.dumps(report, default=float, allow_nan=False, indent=2))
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
