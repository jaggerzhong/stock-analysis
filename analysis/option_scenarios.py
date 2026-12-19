"""Common evidence and exposure checks for offline US option scenarios."""

import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from analysis.engine import OptionPosition
from analysis.valuation_policy import uses_current_policy, verified_pricing
from harness.strategy_rules import BUY_ACTIONS
from harness.valuation_history import MARKET_TIME

D = Decimal
ZERO = D(0)


def amount(obj, key, *, positive=False):
    try:
        value = D(str(obj[key]))
    except (InvalidOperation, KeyError, TypeError) as exc:
        raise ValueError(f"Missing or invalid {key}") from exc
    if not value.is_finite() or value < 0 or (positive and not value):
        raise ValueError(f"Invalid {key}")
    return value


def count(obj, key):
    value = amount(obj, key)
    if value != int(value):
        raise ValueError(f"Expected whole units for {key}")
    return int(value)


def _timestamp(value):
    # Python 3.9 needs an explicit UTC offset for ISO timestamps ending in Z.
    stamp = datetime.fromisoformat(
        value[:-1] + "+00:00" if value.endswith("Z") else value
    )
    if not stamp.tzinfo:
        raise ValueError("A timezone is required")
    return stamp


def valuation_available(report, snapshot):
    """A matching closing price can occur in a report assembled much later."""
    try:
        captured = _timestamp(report["assessment_date"])
        decision = _timestamp(snapshot["decision_at"])
        day = captured.astimezone(MARKET_TIME).date()
        return (
            date.fromisoformat(report["date"]) == day
            and date.fromisoformat(snapshot["price_date"]) == day
            and decision.astimezone(MARKET_TIME).date() == day
            and report.get("price_date") in (None, snapshot["price_date"])
            and captured <= decision
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def _close_cap(report, snapshot):
    """A missing or unusable close limit must never fall back to the plan."""
    try:
        env = report["environment"]
        cap = env["assessment"]["position_cap"]
        if (
            report["market"] != "US"
            or report["issues"] != []
            or report["market_gaps"] != []
            or env["price_date"] != snapshot["price_date"]
            or type(cap) not in (float, int, D)
        ):
            return None
        if "generated_at" in env and _timestamp(env["generated_at"]) > _timestamp(
            snapshot["decision_at"]
        ):
            return None
        value = amount(env["assessment"], "position_cap")
        return value if value <= 1 else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def with_market_limit(snapshot, report):
    """Return a bounded copy for all capacity checks and explain the limit used."""
    requested = amount(snapshot, "market_limit")
    if requested > 1:
        raise ValueError("Inconsistent market limit")
    effective = min(requested, D(".95"))
    cap = None
    source = "illustration" if report is None else "valuation_only"
    if report is not None and report.get("mode") == "close":
        source = "research_close"
        cap = _close_cap(report, snapshot)
        effective = min(effective, cap) if cap is not None else ZERO
    limits = {
        "source": source,
        "plan_limit": requested,
        "research_limit": cap,
        "effective_limit": effective,
    }
    if source == "valuation_only":
        limits["limitation"] = "仅有原始估值，未核验完整收盘研究的市场上限和事件覆盖。"
    return {**snapshot, "market_limit": effective}, limits


def valuation_checks(report, symbol, snapshot, limit, *, below_range=True):
    """Apply the existing valuation decision without turning a research discount into a buy."""
    if report is None:
        return ["no_valuation_snapshot"]
    close = report.get("mode") == "close"
    if close:
        if report.get("issues") != [] or not isinstance(report.get("valuation"), dict):
            return ["incomplete_research_snapshot"]
        if _close_cap(report, snapshot) is None:
            return ["research_market_limit_unavailable"]
        report = report["valuation"]
    if not isinstance(report.get("watchlist_assessments"), list) or not all(
        isinstance(row, dict) for row in report["watchlist_assessments"]
    ):
        return ["incomplete_research_snapshot"]
    rows = [r for r in report["watchlist_assessments"] if r.get("symbol") == symbol]
    if len(rows) != 1 or rows[0].get("price_date") != snapshot["price_date"]:
        return ["valuation_symbol_or_date_mismatch"]
    if not valuation_available(report, snapshot):
        return ["valuation_unavailable_at_decision"]
    row = rows[0]
    if close or "research_gate" in row:
        gate = row.get("research_gate")
        try:
            checked = _timestamp(gate["as_of"])
            captured = _timestamp(report["assessment_date"])
            decision = _timestamp(snapshot["decision_at"])
            if (
                gate["state"] != "available"
                or gate["pending"] != []
                or gate["gaps"] != []
                or not captured <= checked <= decision
            ):
                return ["research_review_required"]
        except (ValueError, TypeError, KeyError, AttributeError):
            return ["research_review_required"]
    review = row.get("valuation_review") or {}
    inputs = row.get("inputs") or {}
    reasons = []
    if (
        row.get("data_quality_clean") is not True
        or row.get("data_quality_warnings")
        or (review.get("issuer_check") or {}).get("matched") is not True
        or review.get("hold_reason")
        or inputs.get("price_warning")
        or inputs.get("statement_currency") != "USD"
        or (row.get("continuity") or {}).get("state") not in ("tracking", "unassigned")
    ):
        reasons.append("issuer_data_or_thesis_review")
    band = row.get("valuation_range") or {}
    boundary = "valuation_lower" if below_range else "valuation_mid"
    allowed = (
        {"below_range"}
        if below_range
        else {"below_range", "near_lower_bound", "undervalued"}
    )
    families = row.get("independent_pricing_families")
    if uses_current_policy(report, row):
        # A new report must include the reviewed close, not a raw valuation or
        # unverified family labels. Both the close and option quote must qualify.
        confirmed = (
            close
            and verified_pricing(row, report.get("engine_version"))
            and max(amount(row, "current_price"), amount(snapshot, "stock_price"))
            < amount(row["earnings_check"], "value", positive=True)
        )
    else:
        confirmed = isinstance(families, list) and all(
            family in families for family in ("cash_flow", "earnings")
        )
    if (
        row.get("action") not in BUY_ACTIONS
        or row.get("status") not in allowed
        or not confirmed
        or not band.get(boundary)
        or amount(row, "current_price", positive=True) > limit
        or max(amount(row, "current_price"), amount(snapshot, "stock_price"))
        >= amount(band, boundary, positive=True)
    ):
        reasons.append("valuation_not_confirmed")
    return reasons


def capacity(snapshot, full_shares, costs):
    """USD remaining under each limit, counting a call at its full share deliverable."""
    nav = amount(snapshot, "nav", positive=True) - costs
    price = amount(snapshot, "stock_price", positive=True)
    cash = amount(snapshot, "free_cash")
    sector = amount(snapshot, "other_in_sector")
    other = amount(snapshot, "other_exposure")
    cap = amount(snapshot, "market_limit")
    if nav <= 0 or cap > 1 or sector > other or cash > nav + costs:
        raise ValueError("Inconsistent account values or market limit")
    # All outstanding assignments and open buy orders must already be funded
    # outside free_cash. Their additional shares still consume risk capacity.
    pending = count(snapshot, "pending_shares") if "pending_shares" in snapshot else 0
    gross = (full_shares + pending) * price
    limits = {
        "issuer": nav * D(".15") - gross,
        "sector": nav * D(".30") - sector - gross,
        "market": nav * min(cap, D(".95")) - other - gross,
    }
    floor = max(amount(snapshot, "cash_floor"), nav * D(".05"))
    reserved = (
        amount(snapshot, "other_cash_reserve")
        if "other_cash_reserve" in snapshot
        else ZERO
    )
    return limits, cash - floor - reserved


def review_snapshot(snapshot, limit, *, require_account=True):
    reasons = []
    for field in ("quality_confirmed", "quotes_verified", "risk_review_passed"):
        if snapshot.get(field) is not True:
            reasons.append(field + "_required")
    # Legacy LEAPS illustrations can omit the account checks. A dated review
    # requires explicit zeroes so a missing position cannot silently free room.
    if (require_account or "cash_and_positions_verified" in snapshot) and (
        snapshot.get("cash_and_positions_verified") is not True
        or "pending_shares" not in snapshot
        or "other_cash_reserve" not in snapshot
    ):
        reasons.append("unverified_cash_or_positions")
    if amount(snapshot, "stock_price", positive=True) > limit:
        reasons.append("price_above_trigger")
    return reasons


def contract_terms(position, symbol, kind):
    """Match a verified, unadjusted US equity contract to the requested issuer."""
    code = position[kind]
    option = OptionPosition.parse_symbol(code)
    if (
        not option
        or option.option_type != kind
        or not code.endswith(".US")
        or ".US" in code[:-3]
        or option.underlying + ".US" != symbol
        or option.strike <= 0
        or count(position, "multiplier") != 100
    ):
        raise ValueError(f"Expected a matching standard US equity {kind}, 100 shares")
    units = count(position, "contracts") * 100
    if not units:
        raise ValueError("Expected at least one contract")
    return units, D(str(option.strike)), date.fromisoformat(option.expiry)


def read(path: Path):
    if path is None:
        return None
    data = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    if not isinstance(data, dict):
        raise TypeError(f"Expected a JSON object in {path}")
    return data
