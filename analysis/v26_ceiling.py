"""Dated V2.6 operating scenarios. USD millions, shares in millions, rates in decimals.

The upper path is a sensitivity to persistence and margins, not an intrinsic bound.
Prices enter only the inverse problem. No calibration to returns or weekly targets.
"""

from math import fsum, prod
from statistics import mean, median

from analysis.forward_earnings import age, midpoint, numeric, positive
from analysis.v2_model import BALANCES, POLICY, PROFILES

# Structural research assumptions shared by businesses with similar capital needs.
# (sales / incremental capital, one-year growth limit, excess growth retained each year)
# Industry hurdles come from the frozen sector policy. No future forecasts are loaded.
GROUPS = {
    "cloud": (2.0, 0.40, 0.75, ("GOOGL", "MSFT")),
    "fabless": (3.0, 0.65, 0.70, ("NVDA", "AVGO", "MRVL", "ANET")),
    "memory": (1.2, 0.60, 0.40, ("MU", "SNDK")),
    "hardware": (2.0, 0.40, 0.60, ("TSLA", "AAPL", "SMCI", "COHR")),
    "electrical": (2.0, 0.45, 0.65, ("ETN", "VRT", "BE", "FIX")),
    "power": (0.6, 0.16, 0.65, ("DUK", "CEG", "WMB")),
    "exchange": (2.5, 0.40, 0.40, ("COIN",)),
}
SECTORS = {s + ".US": k for k, (_, _, _, symbols) in GROUPS.items() for s in symbols}
# Extended live sector registry for non-V2.6 names (keeps frozen SECTORS=20 intact).
EXTENDED_GROUPS = {
    "foundry": (1.4, 0.45, 0.70, ("TSM.US",)),
    "semi_equip": (1.8, 0.35, 0.70, ("ASML.US",)),
    "commerce": (2.2, 0.25, 0.60, ("BABA.US",)),
    "mining": (1.0, 0.30, 0.40, ("SBSW.US",)),
}
ALL_SECTORS = {
    **SECTORS,
    **{s: k for k, (_, _, _, symbols) in EXTENDED_GROUPS.items() for s in symbols},
}
TAX = POLICY["tax"]
TERMINAL = 0.02
INTEREST = 0.04
YEARS = (3, 5)


def _periods(data, allow_live):
    day, qs, ctx = data["day"], data["qs"], data["context"]
    if ctx.get("pending_8k"):
        raise ValueError("pending_8k")
    if not 1 <= len(qs) <= 4:
        raise ValueError("missing_or_invalid_quarters")
    live = ctx.get("verified_live") is True
    if live and not (
        allow_live is True
        and len(qs) == 4
        and all(
            q.get("filed") is None
            and all(
                numeric(q.get(k)) for k in ("fcf", "prior_revenue", "prior_operating")
            )
            for q in qs
        )
    ):
        raise ValueError("live_snapshot_excluded")
    if any(age(day, d) <= 0 for d in ctx.get("dates", ())):
        raise ValueError("unpublished_evidence")
    if not 0 < age(day, qs[0]["end"]) <= POLICY["max_period_age"]:
        raise ValueError("stale_quarter")
    for i, q in enumerate(qs):
        if not live and not (
            q.get("filed")
            and age(day, q["filed"]) > 0
            and age(q["filed"], q["end"]) > 0
        ):
            raise ValueError("invalid_disclosure_date")
        if i and not 80 <= age(qs[i - 1]["end"], q["end"]) <= 102:
            raise ValueError("nonconsecutive_quarters")
        if not positive(q.get("revenue")) or not numeric(q.get("operating")):
            raise ValueError("missing_sales_or_operating_income")
        if q["operating"] > q["revenue"]:
            raise ValueError("inconsistent_margin")
    if not positive(data.get("shares")):
        raise ValueError("missing_shares")


def _inputs(data, out, allow_live):
    _periods(data, allow_live)
    ctx, qs, s = data["context"], data["qs"], data["symbol"]
    flags = out["flags"]
    if ctx.get("verified_live") is True:
        flags.append("postclose_snapshot_only")
    sector = out["sector"]
    turns, limit, fade, _ = GROUPS[sector]
    metrics = ctx.get("metrics") or {}
    rate = PROFILES[s]["return"]
    debt = ctx.get("net_debt")
    archived = BALANCES.get(s, {}).get(qs[0]["end"])
    if debt is None and archived and archived[0] < data["day"]:
        filed, cash, short, long, url = archived
        debt = short + long - cash
        out.update(balance_filed=filed, balance_url=url)
    if not numeric(debt):
        raise ValueError("missing_net_debt")
    annual_sales = 4 * mean(q["revenue"] for q in qs)
    comparable = [q for q in qs if positive(q.get("prior_revenue"))]
    if len(qs) < 4:
        flags.append("partial_annualization")
    if len(comparable) != len(qs):
        flags.append("incomplete_yoy")
    if ctx.get("share_basis") == "annual_proxy":
        flags.append("annual_share_proxy")
    yoy = None
    if comparable:
        yoy = (
            fsum(q["revenue"] for q in comparable)
            / fsum(q["prior_revenue"] for q in comparable)
            - 1
        )
    # The oldest of four consecutive quarters is the year-ago base for Q+1.
    guide = None
    if len(qs) == 4 and ctx.get("next_sales") is not None:
        guide = midpoint(ctx["next_sales"]) / qs[-1]["revenue"] - 1
    if yoy is None:
        signal = guide if guide is not None else 0.0
        if guide is None:
            flags.append("flat_sales_no_comparable")
    else:
        signal = yoy if guide is None else 0.75 * yoy + 0.25 * guide
    # Short histories have weaker seasonal and cycle evidence.
    confidence = (len(comparable) if comparable else len(qs)) / 4
    if signal > 0:
        signal = min(limit, signal) * confidence
    else:
        signal = max(-0.45, signal)
    margins = [q["operating"] / q["revenue"] for q in qs]
    reported = fsum(q["operating"] for q in qs) / fsum(q["revenue"] for q in qs)
    normal = median(margins)
    recent = mean(margins[:2])
    # Use the median alongside reported margin to damp single-quarter write-offs.
    base_margin = 0.5 * normal + 0.25 * reported + 0.25 * recent
    high_margin = max(
        base_margin,
        min(base_margin + 0.10 * confidence, max(recent, normal, margins[0])),
    )
    if sector in ("memory", "exchange"):
        base_margin = min(base_margin, POLICY["cycle_margin"])
        high_margin = min(high_margin, 0.30)
        flags.append("cycle_normalization")
    cash = (
        fsum(q["fcf"] for q in qs)
        if len(qs) == 4 and all(numeric(q.get("fcf")) for q in qs)
        else None
    )
    if cash is None:
        flags.append("missing_ttm_fcf")
    elif cash <= 0:
        flags.append("cash_not_positive")
    # Capital and dilution are explicitly scenario assumptions when absent.
    capital = ctx.get("invested_capital_usdm")
    if capital is not None and not positive(capital):
        raise ValueError("invalid_invested_capital")
    if positive(capital):
        turns = annual_sales / capital
    else:
        flags.append("sector_turnover_proxy")
    dilution = ctx.get("annual_dilution")
    if dilution is None:
        # Current denominator already reflects dated share guidance and splits.
        dilution = 0.0
        flags.append("constant_diluted_shares")
    if not numeric(dilution) or not 0 <= dilution < 1:
        raise ValueError("invalid_dilution")
    backing = bool(
        ctx.get("orders")
        and (ctx.get("customer") or ctx.get("demand"))
        and ctx.get("supply")
    )
    # These bonuses relax the first-year growth budget. Orders never become extra sales.
    cash_ok = positive(cash)
    leverage = max(0.0, debt) / annual_sales
    strength = (0.65 + 0.10 * cash_ok + 0.10 * backing) / (1 + 0.25 * leverage)
    base_growth = signal * strength if signal >= 0 else signal
    high_growth = signal if signal >= 0 else signal * 0.75
    # Limit incremental expansion to operating returns plus an explicit financing
    # allowance. Apply only with profitable economics. Preserve negative cash years.
    if base_margin > 0:
        support = 0.10 + 0.05 * cash_ok + 0.05 * backing
        base_growth = min(base_growth, base_margin * (1 - TAX) * turns + support)
        high_growth = min(high_growth, high_margin * (1 - TAX) * turns + support)
    current, target = metrics.get("capacity_mw"), metrics.get("target_capacity_mw")
    if positive(current) and positive(target):
        # Only first-year sales constrained, at constant realised sales per MW.
        cap = target / current - 1
        base_growth = min(base_growth, cap)
        high_growth = min(high_growth, cap)
        flags.append("capacity_proxy")
    out.update(
        quarter_count=len(qs),
        fiscal_end=qs[0]["end"],
        annual_sales=annual_sales,
        yoy=yoy,
        guide_yoy=guide,
        reported_margin=reported,
        ttm_fcf=cash,
        shares=data["shares"],
        net_debt=debt,
        discount=rate,
        dilution=dilution,
        sales_to_capital=turns,
        confirmed_demand=backing,
        first_growth=base_growth,
        upper_first_growth=high_growth,
        fade=fade,
        roic_proxy=reported * (1 - TAX) * turns if reported > 0 else None,
    )
    if base_margin <= 0:
        raise ValueError("nonpositive_normalized_margin")
    return base_margin, high_margin


def _path(model, n, margin, upper):
    """Fade from evidenced growth to a steady state. Keep 3/5-year prefixes equal."""
    first = model["upper_first_growth" if upper else "first_growth"]
    fade = model["fade"]
    if upper:
        fade = (1 + fade) / 2
    # Growth in perpetuity requires positive incremental economic profit.
    ret = margin * (1 - TAX) * model["sales_to_capital"]
    steady = min(TERMINAL, max(0.0, first)) if ret > model["discount"] else 0.0
    if first < 0:
        fade = model["fade"]
    growth = [steady + (first - steady) * fade**i for i in range(n)]
    factor = prod(1 + g for g in growth)
    sales = model["annual_sales"] * factor
    ebit = sales * margin
    pre_tax = ebit - max(0.0, model["net_debt"]) * INTEREST
    shares = model["shares"] * (1 + model["dilution"]) ** n
    return {
        "sales": sales,
        "margin": margin,
        "eps": (pre_tax - max(pre_tax, 0) * TAX) / shares,
        "growth": factor ** (1 / n) - 1,
        "steps": growth,
        "terminal_growth": steady,
        "incremental_roic": ret,
        "shares": shares,
    }


def _cash_value(model, path, scale=1.0):
    """Unlevered FCFF, no release of reinvestment on contraction, debt deducted once."""
    sales = model["annual_sales"]
    turn = model["sales_to_capital"]
    rate = model["discount"]
    margin = path["margin"] * (1 - TAX)
    discount = (1 + rate) * (1 + model["dilution"])
    pv = 0.0
    for year, g in enumerate(path["steps"], 1):
        previous = sales
        sales *= scale * (1 + g)
        cash = sales * margin - max(0.0, sales - previous) / turn
        pv += cash / discount**year
    # Dilution ends after the explicit period. The stock of net debt is today's.
    t = path["terminal_growth"]
    terminal = sales * ((1 + t) * margin - t / turn) / (rate - t)
    return (pv + terminal / discount**year - model["net_debt"]) / model["shares"]


def _implied(model, base, price):
    """Scale annual sales factors together, keeping margins and terminal case fixed."""
    if not positive(price):
        return None, "missing_price"
    # Growth is not a reliable positive value driver below the capital hurdle.
    if base["incremental_roic"] <= model["discount"]:
        return None, "low_incremental_return"
    anchor = 1 + base["growth"]
    left, right = 0.1 / anchor, 3.0 / anchor
    if not _cash_value(model, base, left) <= price <= _cash_value(model, base, right):
        return None, "outside_search_range"
    for _ in range(45):
        center = (left + right) / 2
        if _cash_value(model, base, center) < price:
            left = center
        else:
            right = center
    return anchor * (left + right) / 2 - 1, "ok"


def ceiling(data, price, *, allow_live=False):
    """Only a separately reconciled post-close snapshot may opt into allow_live."""
    s = data.get("symbol")
    out = {
        "symbol": s,
        "day": data.get("day"),
        "sector": SECTORS.get(s),
        "quality": "missing",
        "flags": [],
        "horizons": {},
        "execution": False,
    }
    try:
        if not out["sector"]:
            raise ValueError("unmapped_sector")
        mid, high = _inputs(data, out, allow_live)
        for n in YEARS:
            base = _path(out, n, mid, False)
            upper = _path(out, n, high, True)
            for case in (base, upper):
                case["value"] = _cash_value(out, case)
                if not all(
                    numeric(x) for x in (case["eps"], case["value"], case["growth"])
                ):
                    raise ValueError("invalid_projection")
                if case["value"] <= 0:
                    raise ValueError("nonpositive_equity_value")
            if upper["value"] < base["value"] - 1e-8:
                raise ValueError("expansion_destroys_value")
            implied, status = _implied(out, base, price)
            out["horizons"][str(n)] = {
                **{"base_" + k: v for k, v in base.items()},
                **{"upper_" + k: v for k, v in upper.items()},
                "implied_growth": implied,
                "implied_status": status,
            }
        weak = {
            "missing_ttm_fcf",
            "partial_annualization",
            "incomplete_yoy",
            "annual_share_proxy",
        }
        out.update(
            status="ok",
            quality="partial" if weak.intersection(out["flags"]) else "full",
        )
    except (ValueError, TypeError, KeyError, ArithmeticError, AttributeError) as exc:
        out.update(status=str(exc) or "invalid_inputs", horizons={})
    return out
