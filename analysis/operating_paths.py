"""One price-independent operating model for daily research and frozen replays."""

from math import isfinite

from analysis.v2_model import PROFILES
from analysis.v26_ceiling import SECTORS
from analysis.v212_valuation import MAX_RATIO, _project, estimate, ratio


# Hyperscaler Capex ceiling: above $100B annual sales base, cap sustained
# high-growth duration to 2 years and cap first-year growth at 35%.
MEGA_SCALE_SALES_USDM = 100_000.0


def _duration(r, bridge):
    """An expansion needs audited anchor, cash conversion, and joint corroboration."""
    if SECTORS[r["symbol"]] == "memory":
        return "存储周期", 1
    evidence = r.get("drivers") or {}
    cash_ok = bridge["fcf_ttm"] > 0 and bridge["conversion"] >= 0.50
    if not (
        evidence.get("mode") == "anchored"
        and r["assumptions"]["first_growth"] >= 0.20
        and evidence["sales_breadth"] >= 0.75
        and evidence["margin_breadth"] >= 0.50
        and r["execution_score"] > 0
        and cash_ok
    ):
        return "常态经营", 1
    mega_scale = bridge["sales"] >= MEGA_SCALE_SALES_USDM
    joint_backed = (
        bool(evidence.get("demand"))
        and r.get("guide_count", 0) >= 2
        and (r.get("guide_gap") or 0) > 0
        and bridge["conversion"] >= 0.70
        and not mega_scale
    )
    return "扩产兑现", 3 if joint_backed else 2


def _path(r, bridge, mode, years, shift):
    """Sales growth converges by year five. No extrapolated extra orders."""
    if mode == "常态经营":
        return {}
    target = PROFILES[r["symbol"]]["growth"][1]
    first = r["assumptions"]["first_growth"]
    if mode == "存储周期":
        # Only half of first-year positive growth carries into the cycle.
        # Vary the unwind separately from the secular growth rate.
        g = min(0.20, first * 0.5) if first > 0 else first
        steps = [
            g + 0.05 * shift,
            target - 0.5 * max(0, g - target) + 0.05 * shift,
            target,
            target,
            target,
        ]
        margin = min(0.20, bridge["base"]["margin5"]) + 0.08 * shift
    else:
        cap = 0.35 if bridge["sales"] >= MEGA_SCALE_SALES_USDM else 0.50
        g = min(cap, first) + 0.05 * shift
        steps = [
            g if i <= years else g + (target - g) * (i - years) / (5 - years)
            for i in range(1, 6)
        ]
        margin = bridge["base"]["margin5"] + 0.02 * shift
    return {"steps": steps, "margin5": margin}


def valuation(r, fcf_ttm):
    """Return comparable estimates in original shares, or None if evidence is inadequate."""
    bridge = estimate(r, fcf_ttm)
    if not bridge:
        return None
    mode, years = _duration(r, bridge)

    def project(shift, extra=0.0):
        args = _path(r, bridge, mode, years, shift)
        return _project(
            r, bridge["sales"], bridge["cash_gap"], shift, hurdle=extra, **args
        )

    bear, base, bull = [project(i) for i in (-1, 0, 1)]
    values = [max(0.0, v["value"]) for v in (bear, base, bull)]
    band = [round(v, 2) for v in values]
    if not all(isfinite(v) for v in values) or not band[0] < band[1] < band[2]:
        return None
    spread = ratio(base["value"], bridge["check"])
    quality = r["execution_score"] > 0
    # Treat strong cash conversion as a bonus. Don't capitalize a cycle peak.
    cash_bonus = (
        mode != "存储周期"
        and quality
        and r["positive_cash"] >= 3
        and bridge["conversion"] >= 0.70
        and (r.get("drivers") or {}).get("mode") == "anchored"
        and spread <= 1.5
    )
    hurdle = 0.01 if cash_bonus else 0.02
    levels = [round(project(0, x)["value"], 2) for x in (0.03, hurdle)]
    entry = (
        levels if spread <= MAX_RATIO and 0 < levels[0] < levels[1] <= band[1] else None
    )
    return {
        "mode": mode,
        "years": years,
        "quality": quality,
        "cash_bonus": cash_bonus,
        "hurdle": hurdle,
        "band": band,
        "entry": entry,
        "base": base,
        "bear": bear,
        "bull": bull,
        "spread": spread,
        "execution": False,
        **{
            k: bridge[k]
            for k in (
                "sales",
                "old_mid",
                "old_entry",
                "check",
                "old_spread",
                "conversion",
                "cash_gap",
            )
        },
    }
