"""Point-in-time growth research. All quantities per issuer in the same currency."""

import json
import math
from datetime import date
from pathlib import Path

from analysis.growth_regime import growth_signal, numeric
from analysis.sector_models import PROFILES, research_discount

REF = Path(__file__).resolve().parents[1] / "references"
POLICY = json.loads((REF / "inflection-policy.json").read_bytes())


def _project(revenue, margin, cash_rate, initial, sector, i, *, year5_margin=None):
    """After-tax operating earnings proxy and separately discounted distributable cash."""
    hurdle = sector["return"]
    end_growth = POLICY["terminal_growth"][i]
    retention = (
        POLICY["margin_retention"][i] if year5_margin is None else year5_margin / margin
    )
    near = initial + (i - 1) * POLICY["first_year_move"]
    normal = sector["growth"][i]
    annual = []
    pv = 0.0
    for n in range(1, 11):
        fade = min(1.0, (n - 1) / 4)
        growth = near + (normal - near) * fade
        if n > 5:
            growth += (end_growth - normal) * (n - 5) / 5
        revenue *= 1 + growth
        m = margin * (1 - (1 - retention) * n / 5) if n <= 5 else margin * retention
        earnings = revenue * m * (1 - POLICY["cash_tax"])
        cash = earnings * cash_rate
        pv += cash / (1 + hurdle) ** n
        annual.append((revenue, earnings, cash))
    terminal = cash * (1 + end_growth) / (hurdle - end_growth) / (1 + hurdle) ** 10
    exit_value = annual[4][1] * sector["exit_pe"][i] / (1 + hurdle) ** 5
    return pv + terminal, exit_value, terminal / (pv + terminal)


def sensitivity(row, price):
    """Invert a single assumption without feeding the quote into the valuation."""
    if not row.get("band") or not numeric(price) or price <= 0:
        return None

    def value(m):
        cash, profit, _ = _project(
            row["sales"] / row["shares"],
            row["starting_margin"],
            row["cash_rate"],
            row["first_growth"],
            PROFILES[row["symbol"]],
            1,
            year5_margin=m,
        )
        return math.sqrt(cash * profit)

    lo, hi = 0.0, 1.0
    feasible = price <= value(hi)
    if feasible:
        for _ in range(50):
            mid = (lo + hi) / 2
            if value(mid) < price:
                lo = mid
            else:
                hi = mid
    return {
        "base_margin": row["starting_margin"] * POLICY["margin_retention"][1],
        "implied_margin": hi if feasible else None,
        "above_full_margin": not feasible,
        "normalized": [
            {"margin": m, "value": round(value(m), 2)} for m in (0.10, 0.20, 0.30)
        ],
    }


def assess(symbol, day, quarters, shares):
    """Most recent quarter first. No price, technical, analyst or outcome inputs."""
    out = {
        "symbol": symbol,
        "day": day,
        "version": POLICY["version"],
        "execution": False,
        "alert": False,
        "growth": False,
        "confirmed": False,
        "qualified": False,
        "band": None,
        "old_growth": False,
        "discount": None,
        "reason": None,
    }

    def stop(reason):
        return {**out, "reason": reason}

    if len(quarters) < 2:
        return stop("缺两个可比季度")
    cutoff = date.fromisoformat(day)
    qs = quarters[:4]
    for j, q in enumerate(qs):
        end = date.fromisoformat(q["end"])
        filed = date.fromisoformat(q["filed"])
        if not end < filed < cutoff:
            raise ValueError("Non-public or inverted financial period")
        if not j and (cutoff - end).days > POLICY["max_age_days"]:
            return stop("季度过期")
        if j and not 80 <= (date.fromisoformat(qs[j - 1]["end"]) - end).days <= 102:
            return stop("季度不连续")
        if (
            not all(numeric(q.get(k)) for k in ("revenue", "operating"))
            or q["revenue"] <= 0
        ):
            return stop("季度损益不全")
    cur, prev = qs[:2]
    if (
        not all(
            numeric(q.get(k))
            for q in (cur, prev)
            for k in ("prior_revenue", "prior_operating")
        )
        or min(cur["prior_revenue"], prev["prior_revenue"]) <= 0
    ):
        return stop("缺同期比较列")
    yoy = cur["revenue"] / cur["prior_revenue"] - 1
    prior = prev["revenue"] / prev["prior_revenue"] - 1
    margin = cur["operating"] / cur["revenue"]
    last = prev["operating"] / prev["revenue"]
    seq = cur["revenue"] / prev["revenue"] - 1
    shift = yoy - prior
    old = growth_signal(
        {
            "ok": True,
            "end": cur["end"],
            "filed": cur["filed"],
            "revenue_yoy": yoy,
            "prev_revenue_yoy": prior,
            "margin": margin,
            "prior_margin": cur["prior_operating"] / cur["prior_revenue"],
            "fcf": cur.get("fcf"),
        },
        day,
    )
    early = (
        yoy > POLICY["recovery_yoy"]
        and seq + 1e-10 >= POLICY["recovery_sequential"]
        and shift + 1e-10 >= POLICY["recovery_acceleration"]
    )
    confirmed = old["eligible"] or (
        early
        and yoy + 1e-10 >= POLICY["growth_yoy"]
        and margin > 0
        and margin - last + 1e-10 >= POLICY["margin_step"]
    )
    out.update(
        end=cur["end"],
        filed=cur["filed"],
        alert=early or old["eligible"],
        confirmed=confirmed,
        growth=early,
        old_growth=old["eligible"],
        cash_positive=numeric(cur.get("fcf")) and cur["fcf"] > 0,
        yoy=yoy,
        seq=seq,
        acceleration=shift,
        margin=margin,
        margin_change=margin - cur["prior_operating"] / cur["prior_revenue"],
        seq_margin=margin - last,
    )
    profile = PROFILES.get(symbol)
    if (
        not profile
        or profile["basis"] not in POLICY["quarter_models"]
        or profile["name"] in POLICY["exclude_sector"]
    ):
        return stop("行业不适用")
    if len(qs) != 4 or not all(numeric(q.get("fcf")) for q in qs):
        return stop("缺四个连续季度现金流")
    if not numeric(shares) or shares <= 0:
        return stop("稀释股数不可核")
    ttm = sum(q["revenue"] for q in qs)
    ebit = sum(q["operating"] for q in qs)
    cash = sum(q["fcf"] for q in qs)
    recent = (cur["operating"] + prev["operating"]) / (cur["revenue"] + prev["revenue"])
    pivot = (ebit / ttm + recent) / 2
    out.update(
        sales=ttm, operating=ebit, fcf=cash, shares=shares, starting_margin=pivot
    )
    if min(ebit, margin, pivot, cash) <= 0:
        return stop("四季营业利润、现金或当前利润率未转正")
    # Do not extrapolate an unusually large working-capital release indefinitely.
    rate = min(1.0, cash / (ebit * (1 - POLICY["cash_tax"])))
    initial = min(
        POLICY["first_year_cap"],
        max(0.0, (yoy + prior) / 2 * POLICY["first_year_participation"]),
    )
    paths = [_project(ttm / shares, pivot, rate, initial, profile, i) for i in range(3)]
    flows, profits, terminal = map(list, zip(*paths))
    out.update(
        cash_rate=rate,
        first_growth=initial,
        cash_band=flows,
        earnings_band=profits,
        terminal_fraction=terminal[1],
        first_sales=ttm * (1 + initial),
    )
    if min(flows[1], profits[1]) / max(flows[1], profits[1]) < POLICY["min_mid_ratio"]:
        return stop("现金折现与盈利退出中枢分歧")
    band = [round(math.sqrt(a * b), 2) for a, b in zip(flows, profits)]
    if not 0 < band[0] < band[1] < band[2]:
        return stop("估值排序或单位异常")
    out["band"] = band
    if not confirmed:
        return stop("仅作情景，未达增长确认")
    out.update(qualified=True, discount=research_discount(band[1], profile["margin"]))
    return out
