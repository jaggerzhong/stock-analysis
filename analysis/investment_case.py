"""Dated evidence, business economics and price diagnostics. No network or orders."""

import math
from copy import deepcopy
from datetime import date
from urllib.parse import urlparse

from analysis.ai_cash_flow import classify, reconciles
from analysis.investment_value import evaluate_value

STAGES = ("intent", "contract", "delivered", "paid")
FIELDS = {
    "stage",
    "exposure",
    "pricing_power",
    "visibility_quarters",
    "balance",
    "cash",
    "liquidity",
    "options_verified",
    "thesis_intact",
    "bridge",
    "valuation",
    "policy_shock",
    "alternative_return",
    "bom",
    "milestone",
    "target",
}


def day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError(f"Expected YYYY-MM-DD, got {value!r}")
    return value


def number(value, *, low=None, high=None):
    if (
        type(value) not in (float, int)
        or not math.isfinite(value)
        or (low is not None and value < low)
        or (high is not None and value > high)
    ):
        raise ValueError(f"Invalid number: {value!r}")
    return value


def validate_policy(p):
    if not p["version"]:
        raise ValueError("Missing policy version")
    for k in ("theme_revenue_min", "incremental_gross_profit_min", "fcf_margin_bonus"):
        number(p[k], low=0, high=1)
    for k in (
        "net_debt_ebitda_max",
        "visibility_quarters_min",
        "market_cap_usd_min",
        "daily_turnover_usd_min",
    ):
        if number(p[k]) <= 0:
            raise ValueError(k)
    marks = p["price_to_base_marks"]
    if (
        len(marks) != 4
        or any(number(x) <= 0 for x in marks)
        or not marks[0] < marks[1] < 1 < marks[2] < marks[3]
    ):
        raise ValueError("Invalid price marks")


def _check_dates(data, symbol, known):
    if isinstance(data, dict):
        for key, value in data.items():
            if key == "symbol" and value != symbol:
                raise ValueError("Evidence belongs to another security")
            if (
                key
                in {"published_on", "verified_on", "period_end", "price_date", "filed"}
                and day(value) > known
            ):
                raise ValueError("Evidence postdates its availability")
            _check_dates(value, symbol, known)
    elif isinstance(data, list):
        for value in data:
            _check_dates(value, symbol, known)


def evidence(events, as_of, kind, symbol):
    """One atomic group per field. Revisions replace a group, never merge periods."""
    latest = {}
    seen = set()
    for e in events:
        known = day(e["known_on"])
        if known > as_of:
            continue
        if set(e) - {
            "symbol",
            "known_on",
            "valid_through",
            "note",
            "source",
            "facts",
            "published_on",
            "verified_on",
        }:
            raise ValueError("Unknown evidence field")
        _check_dates(e, symbol, known)
        if kind != "illustration":
            if e["symbol"] != symbol or day(e["published_on"]) > known:
                raise ValueError("Check issuer and publication")
            if kind == "paper" and day(e["verified_on"]) < e["published_on"]:
                raise ValueError("Review cannot precede publication")
            for group in ("exposure", "balance", "cash", "valuation"):
                if group in e["facts"]:
                    day(e["facts"][group]["period_end"])
            if "valuation" in e["facts"]:
                day(e["facts"]["valuation"]["price_date"])
        if day(e["valid_through"]) < known or not e["note"].strip():
            raise ValueError("Missing evidence or invalid validity window")
        uri = urlparse(e["source"])
        if not (uri.scheme == "https" and uri.hostname) and not (
            kind == "illustration" and e["source"] == "synthetic"
        ):
            raise ValueError("A dated primary source is required")
        for k, value in e["facts"].items():
            if k not in FIELDS or (known, k) in seen:
                raise ValueError(f"Unknown or conflicting fact {known} {k}")
            seen.add((known, k))
            if k not in latest or known > latest[k]["known_on"]:
                latest[k] = {
                    "published_on": e.get("published_on"),
                    "verified_on": e.get("verified_on"),
                    "known_on": known,
                    "valid_through": e["valid_through"],
                    "note": e["note"],
                    "source": e["source"],
                    "value": value,
                }
    expired = sorted(k for k, v in latest.items() if v["valid_through"] < as_of)
    return (
        {k: v["value"] for k, v in latest.items() if k not in expired},
        latest,
        expired,
    )


def exposure(data, p):
    """Historical mix and a forward, explicitly estimated 24-month GP bridge."""
    ratios = {}
    if data is not None:
        if "revenue" in data:
            total = number(data["revenue"], low=0)
            if total:
                ratios["mix"] = number(data["theme_revenue"], low=0, high=total) / total
        if "delta_gross_profit_24m" in data:
            denominator = number(data["delta_gross_profit_24m"])
            if denominator > 0:
                ratios["incremental"] = (
                    number(data["theme_delta_gross_profit_24m"]) / denominator
                )
    passed = (
        ratios.get("mix", -1) >= p["theme_revenue_min"]
        or ratios.get("incremental", -1) >= p["incremental_gross_profit_min"]
    )
    # Failure of one path cannot disprove an unmeasured second path.
    return ratios, True if passed else False if len(ratios) == 2 else None


def bill_of_materials(groups):
    """One denominator for each dated physical unit. Never add across levels."""
    totals = {}
    if not isinstance(groups, list) or not groups:
        raise ValueError("Supply itemized costs for at least one physical unit")
    for group in groups:
        basis = group["basis"].strip()
        total = number(group["total_cost"], low=0)
        currency = group["currency"].strip()
        if not basis or not total or not currency or basis in totals:
            raise ValueError("Missing or duplicate BOM denominator")
        items = {}
        for row in group["items"]:
            key = row["component"].strip()
            if (
                not key
                or key in items
                or row.get("basis", basis) != basis
                or row.get("currency", currency) != currency
            ):
                raise ValueError("Mixed units, currencies or repeated component")
            cost = number(row["quantity"], low=0) * number(row["unit_cost"], low=0)
            items[key] = {"cost": cost, "fraction": cost / total}
        known = math.fsum(x["cost"] for x in items.values())
        if not items or (
            known > total and not math.isclose(known, total, rel_tol=1e-10)
        ):
            raise ValueError("Empty or overallocated bill of materials")
        totals[basis] = {
            "currency": currency,
            "total": total,
            "items": items,
            "unallocated": max(0, total - known),
        }
    return totals


def unit_bridge(b):
    """Incremental sales and gross profit for one product, on one explicit unit basis."""
    if not b["basis"].strip() or not b["currency"].strip():
        raise ValueError("Identify units and currency")
    if b["method"] == "market":
        volume = (
            number(b["incremental_systems"], low=0)
            * number(b["units_per_system"], low=0)
            * number(b["share"], low=0, high=1)
        )
        if "assigned_units" in b:
            raise ValueError("Cannot combine assigned orders and market share")
    elif b["method"] == "assigned":
        if any(k in b for k in ("share", "incremental_systems", "units_per_system")):
            raise ValueError("Do not weight an assigned order by market share again")
        volume = number(b["assigned_units"], low=0)
    else:
        raise ValueError("Unknown volume method")
    sales = volume * number(b["price"], low=0)
    return {
        "units": volume,
        "revenue": sales,
        "gross_profit": sales - volume * number(b["unit_cost"], low=0),
        "currency": b["currency"],
        "basis": b["basis"],
    }


def balance_check(b, p):
    if b is None:
        return None, None
    if type(b["audit_clear"]) is not bool:
        raise ValueError("audit_clear must be boolean")
    if not b["audit_clear"]:
        return False, None
    if b.get("method") == "regulated":
        if type(b.get("financing_reviewed")) is not bool:
            return None, None
        return b["financing_reviewed"], None
    if b.get("method") != "operating":
        raise ValueError("Unknown leverage basis")
    earnings = number(b["ebitda"])
    if earnings <= 0:
        return False, None
    leverage = number(b["net_debt"]) / earnings
    return leverage < p["net_debt_ebitda_max"], leverage


def quality(data, p):
    if data is None:
        return {"state": "missing", "bonus": None}
    for key in ("current", "prior", "quarter", "prior_quarter"):
        obs = data.get(key)
        if obs is not None:
            for field in ("revenue", "cfo", "capex", "fcf"):
                number(obs[field])
            if not reconciles(obs):
                raise ValueError(f"Cash amounts do not reconcile: {key}")
    q = classify(
        data.get("current"),
        data.get("prior"),
        margin=p["fcf_margin_bonus"],
        quarter=data.get("quarter"),
        prior_quarter=data.get("prior_quarter"),
    )
    if not data.get("quarter") or not data.get("prior_quarter"):
        q["bonus"] = None
    return q


def opportunity_cost(plan, price):
    """Compare terminal owner wealth with the same money invested elsewhere."""
    years = plan["years"]
    rate = number(plan["annual_rate"])
    if (
        type(years) is not int
        or not 1 <= years <= 30
        or rate <= -1
        or not plan["name"].strip()
    ):
        raise ValueError("Check holding horizon, alternative and return")
    outcomes = plan["net_terminal_wealth"]
    cases = ("bear", "base", "bull")
    if set(outcomes) != set(cases):
        raise ValueError("Need three explicit net liquidation outcomes")
    proceeds = [number(outcomes[k], low=0) for k in cases]
    if proceeds != sorted(proceeds):
        raise ValueError("Unordered terminal outcomes")
    required = price * (1 + rate) ** years
    return {
        "name": plan["name"],
        "years": years,
        "required_wealth": required,
        "annualized": {k: (outcomes[k] / price) ** (1 / years) - 1 for k in cases},
        "excess_wealth": {k: outcomes[k] - required for k in cases},
        "base_parity_price": outcomes["base"] / (1 + rate) ** years,
    }


def price_scenarios(data, shock, p):
    """Keep the original and counterfactual separate. Do not stack a risk twice."""
    base = evaluate_value(data)
    mid = base["scenarios"]["base"]["value_per_share"]
    marks = p["price_to_base_marks"]
    if mid > 0:
        ratio = data["price"] / mid
        base["price_to_base"] = ratio
        base["review_marks"] = [round(mid * x, 4) for x in marks]
        base["diagnostic"] = [
            "极低需排雷",
            "折价待复核",
            "常规跟踪",
            "溢价复核",
            "极高溢价",
        ][sum(ratio > x for x in marks)]
    else:
        base["diagnostic"] = "权益价值不可用"
    if shock is not None:
        # One driver with a signed decimal shock. Source and rationale live with the event.
        driver = shock["driver"]
        if driver not in ("growth", "target_margin", "wacc"):
            raise ValueError("Choose one economic driver for a policy sensitivity")
        shifted = deepcopy(data)
        shifted["scenarios"]["base"][driver] += number(shock["delta"])
        new = evaluate_value(shifted)["scenarios"]["base"]["value_per_share"]
        base["policy_test"] = {
            "driver": driver,
            "changed_base": new,
            "change_per_share": new - mid,
        }
    return base


def milestone(f, history):
    target, observed = f.get("target"), f.get("milestone")
    if not target:
        return None
    limit = number(target["limit"])
    if target["direction"] not in ("at_most", "at_least"):
        raise ValueError("Unknown target direction")
    result = {**target, "met": None}
    if observed is None:
        return result
    if history["target"]["known_on"] >= history["milestone"]["known_on"]:
        raise ValueError("A target must predate its outcome")
    if any(target[k] != observed[k] for k in ("metric", "unit")):
        raise ValueError("Milestone and target must share metric and unit")
    value = number(observed["value"])
    result.update(
        actual=value,
        met=value <= limit if target["direction"] == "at_most" else value >= limit,
    )
    return result


def assess(case, as_of, p, kind):
    f, history, expired = evidence(case["events"], as_of, kind, case["symbol"])
    progress = milestone(f, history)
    for field in ("pricing_power", "thesis_intact", "options_verified"):
        if field in f and type(f[field]) is not bool:
            raise ValueError(field + " must be boolean")
    if "stage" in f and f["stage"] not in STAGES:
        raise ValueError("Unknown commercial stage")
    ratios, material = exposure(f.get("exposure"), p)
    balance, leverage = balance_check(f.get("balance"), p)
    quality_view = quality(f.get("cash"), p)
    liquidity = f.get("liquidity")
    tradable = None
    if liquidity is not None:
        tradable = (
            number(liquidity["market_cap_usd"], low=0) >= p["market_cap_usd_min"]
            and number(liquidity["daily_turnover_usd"], low=0)
            >= p["daily_turnover_usd_min"]
        )
    gates = {
        "commercial": f["stage"] != "intent" if "stage" in f else None,
        "material": material,
        "pricing_power": f.get("pricing_power"),
        "visibility": number(f["visibility_quarters"], low=0)
        >= p["visibility_quarters_min"]
        if "visibility_quarters" in f
        else None,
        "financing": balance,
        "thesis_intact": f.get("thesis_intact"),
    }
    if "cash" in f and f["cash"].get("current"):
        gates["operating_cash_positive"] = f["cash"]["current"]["cfo"] > 0
    else:
        gates["operating_cash_positive"] = None
    missing = [k for k, v in gates.items() if v is None]
    failed = [k for k, v in gates.items() if v is False]
    # An expired invalidation never silently revives a thesis.
    if history.get("thesis_intact", {}).get("value") is False:
        status = "invalidated"
    elif (
        progress
        and progress["met"] is False
        or "financing" in failed
        or "operating_cash_positive" in failed
    ):
        status = "risk_review"
    elif failed:
        status = "below_screen"
    elif missing:
        status = "incomplete"
    else:
        status = "research_candidate"
    if day(case["review_by"]) <= as_of and status == "research_candidate":
        status = "review_due"
    result = {
        k: case[k]
        for k in (
            "symbol",
            "node",
            "buyer",
            "mechanism",
            "alternative",
            "invalid_if",
            "review_by",
            "next_check",
        )
    }
    result.update(
        status=status,
        stage=f.get("stage"),
        milestone=progress,
        evidence=history,
        expired=expired,
        review_due=case["review_by"] <= as_of,
        gates=gates,
        missing=missing,
        failed=failed,
        exposure=ratios,
        net_debt_ebitda=leverage,
        cash_quality=quality_view,
        liquidity_ok=tradable,
        options_verified=f.get("options_verified"),
        execution=False,
    )
    can_project = status not in ("invalidated", "risk_review")
    if not can_project:
        result["exposure"].pop("incremental", None)
    if "bridge" in f and can_project:
        result["unit_economics"] = unit_bridge(f["bridge"])
    if "bom" in f:
        result["bom"] = bill_of_materials(f["bom"])
    if "valuation" in f and can_project:
        result["value"] = price_scenarios(f["valuation"], f.get("policy_shock"), p)
        if "alternative_return" in f:
            result["alternative_return"] = opportunity_cost(
                f["alternative_return"], f["valuation"]["price"]
            )
    return result
