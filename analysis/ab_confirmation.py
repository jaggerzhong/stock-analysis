"""Confirm indirect demand with issuer economics. No security or date overrides."""

from math import fsum, isfinite

from analysis.ab_risk import RULES, _capped
from analysis.growth_regime import numeric
from analysis.leading_signals import triggered

VERSION = "ab-confirmation-1"
MODELS = ("equal", "reserve", "priced", "confirmed_only", "cash_only", "revised")


def classify(row, *, strict=False):
    """Apply to either of the two A+B nominees before considering a bonus."""
    g = row["growth"]
    evidence = row["leading"]
    ratio = row["new"] / row["price"]
    if not isfinite(ratio) or ratio < RULES["valuation_floor"]:
        return "valuation"
    if g["eligible"]:
        return "growth"
    if not evidence["families"]:
        return "no_signal"
    if not all(
        numeric(g.get(k)) for k in ("revenue_yoy", "margin_change", "acceleration")
    ):
        return "missing"
    if g["acceleration"] < 0 and g["margin_change"] < 0:
        return "conflict"
    signals = set(evidence.get("signals", []))
    if signals & {"raise", "bookings"} or triggered(
        {"evidence": evidence.get("evidence", [])}, "seasonal"
    ):
        return "direct"
    if (
        signals & {"rpo", "backlog", "capex"}
        and g["revenue_yoy"] > 0
        and g["margin_change"] >= 0
        and (not strict or g["acceleration"] >= 0)
    ):
        return "corroborated"
    return "unconfirmed"


def allocate(equal, decisions, unit=RULES["active_share"] / 2):
    if len(decisions) > 2 or not set(decisions) <= set(equal) or not 0 <= unit <= 0.5:
        raise ValueError("Invalid A+B candidates")
    if not equal:
        return {"confirmed_only": {}, "cash_only": {}, "revised": {}}
    if not all(abs(w - 1 / len(equal)) < 1e-12 for w in equal.values()):
        raise ValueError("Equal-weight reference required")
    passed = [
        s
        for s, state in decisions.items()
        if state in {"growth", "direct", "corroborated"}
    ]
    cash = unit * sum(state == "conflict" for state in decisions.values())

    def weights(picks, idle):
        core = 1 - unit * len(picks) - idle
        if idle == 1:
            return {}
        raw = {s: core * w + unit * (s in picks) for s, w in equal.items()}
        result = {
            s: w * (1 - idle)
            for s, w in _capped(raw, RULES["max_weight"] / (1 - idle)).items()
        }
        if abs(fsum(result.values()) + idle - 1) > 1e-10:
            raise ValueError("Portfolio did not balance")
        return result

    return {
        "confirmed_only": weights(passed, 0),
        "cash_only": weights([], cash),
        "revised": weights(passed, cash),
    }
