"""V2 research only. Flows, debt and shares in millions, rates in decimals.

No quote, target price, outcome or author observation enters the center.
"""

import json
from statistics import mean

from analysis.forward_earnings import (
    PROFILES,
    REF,
    age,
    coverage,
    guide_bridge,
    midpoint,
    numeric,
    plant_limit,
    positive,
)

POLICY = json.loads((REF / "v2-policy.json").read_bytes())
BALANCES = json.loads((REF / "v2-balances.json").read_bytes())


def _quality(day, qs, shares, ctx):
    if len(qs) != 4 or not positive(shares):
        raise ValueError("缺四季或稀释股数")
    if any(age(day, d) <= 0 for d in ctx.get("dates", [])):
        raise ValueError("证据未在估值日前公开")
    if not 0 < age(day, qs[0]["end"]) <= POLICY["max_period_age"]:
        raise ValueError("财务期末超出有效期")
    for i, q in enumerate(qs):
        filed = q.get("filed")
        if filed is None and ctx.get("verified_live") is True:
            pass
        elif not filed or age(day, filed) <= 0 or age(filed, q["end"]) <= 0:
            raise ValueError("披露时点未通过")
        if i and not 80 <= age(qs[i - 1]["end"], q["end"]) <= 102:
            raise ValueError("季度不连续")
        if not positive(q.get("revenue")) or not numeric(q.get("operating")):
            raise ValueError("缺可比收入或营业利润")


def _cycle(qs, ctx, m):
    q = qs[0]
    recent = q["revenue"]
    prev = q.get("prior_revenue")
    yoy = recent / prev - 1 if positive(prev) else None
    spot = q["operating"] / recent
    prior = qs[1]["operating"] / qs[1]["revenue"]
    guide = midpoint(ctx["next_sales"]) if ctx.get("next_sales") is not None else None
    step = guide / recent - 1 if guide else 0
    bridge = guide_bridge(guide, ctx.get("gross"), m.get("next_gaap_opex_usdm"))
    gm = bridge[1] / guide if bridge else None
    margin_up = (gm - spot if bridge else spot - prior) >= POLICY["margin_step"]
    asp = m.get("asp_qoq_direction", m.get("asp_qoq_pct", 0)) or 0
    both = asp > 0 and (m.get("bit_shipments_qoq_direction") or 0) > 0
    orders = bool(ctx.get("orders"))
    demand = bool(ctx.get("customer") or ctx.get("demand"))
    supply = bool(ctx.get("supply"))
    confirming = both or (orders and demand)
    acceleration = step >= POLICY["guide_step"]
    growing = yoy is not None and yoy >= POLICY["minimum_growth"]
    cash = positive(q.get("fcf"))
    trouble = (
        asp < 0
        or step <= -POLICY["guide_step"]
        or (yoy is not None and yoy < 0 and spot < prior and not acceleration)
    )
    evidence = {
        "同比增长": growing,
        "指引加速": acceleration,
        "利润率改善": margin_up,
        "量价齐升": both,
        "订单": orders,
        "客户需求": demand,
        "供给": supply,
        "正自由现金流": cash,
    }
    if trouble:
        state = "下行"
    elif confirming and supply and margin_up and acceleration and growing:
        state = "供需共振"
    elif growing and spot > 0 and (confirming or (margin_up and cash)):
        state = "增长兑现"
    elif (growing or acceleration) and (margin_up or confirming or demand):
        state = "拐点观察"
    else:
        state = "常态"
    evidence = [k for k, v in evidence.items() if v]
    return {
        "state": state,
        "score": len(evidence),
        "evidence": evidence,
        "yoy": yoy,
        "alert": state in ("供需共振", "增长兑现", "拐点观察"),
        "guide": guide,
        "guide_margin": gm,
        "step": step,
        "spot": spot,
        "backed": cash or (orders and supply),
        "confirmed": confirming,
    }


def _year_one(qs, out, ctx, m):
    ttm = sum(q["revenue"] for q in qs)
    cap = POLICY["growth_cap"]
    guide = out["guide"]
    spot = out["spot"]
    gm = out["guide_margin"]
    sustained = out["state"] == "供需共振"
    margins = [q["operating"] / q["revenue"] for q in qs]
    if guide:
        # The guide itself is Q+1. Only extrapolate decelerating sequential
        # increases for corroborated expansions. Never add orders to sales.
        growth = min(POLICY["quarterly_cap"], out["step"]) if sustained else 0
        quarters = [guide]
        for n in range(3):
            quarters.append(quarters[-1] * (1 + growth / (2**n)))
        sales = sum(quarters)
        floor_q_end = m.get("fy2028_revenue_floor_quarter_end", "2026-10-31")
        if (
            positive(m.get("fy2028_revenue_floor_usdm"))
            and (floor_q_end == "*" or qs[0]["end"] == floor_q_end)
        ):
            sales = max(sales, guide + 0.75 * m["fy2028_revenue_floor_usdm"])
        if ctx.get("year_sales") is not None:
            sales = midpoint(ctx["year_sales"])
    else:
        yoy = out["yoy"] or 0
        sales = ttm * (1 + max(-cap, min(cap, yoy)))
    limit = plant_limit(m, ttm, 1)
    if limit is not None:
        sales = min(sales, limit)
    covered, source = coverage(m, ctx.get("backlog"), sales, ctx.get("realized"), 1)
    if gm is not None:
        margin = gm if sustained else (gm + spot) / 2
    elif out["alert"]:
        margin = mean(margins[:2])
    else:
        margin = mean(margins)
    if out["state"] == "下行":
        margin = min(margin, spot)
    out.update(
        ttm_sales=ttm,
        first_sales=sales,
        first_op=sales * margin,
        margin=margin,
        order_coverage=covered / sales,
        coverage_basis=source,
        plant_ceiling=limit,
    )
    if not positive(margin) or margin > 1:
        raise ValueError("未来四季营业利润率不适用正倍数")


def _present_value(out, p, debt, shares):
    sales, prev = out["first_sales"], out["ttm_sales"]
    margin = out["margin"]
    g, tax = POLICY["terminal_growth"], POLICY["tax"]
    rate = p["return"]
    reinvest = POLICY["sales_to_capital"]
    duration = 1
    if out["state"] in ("供需共振", "增长兑现") and out["confirmed"]:
        duration = 3 if out["order_coverage"] >= 0.5 else 2
    normal = p["growth"][1]
    hot = min(POLICY["growth_cap"], max(normal, sales / prev - 1))
    sustainable = (
        min(margin, POLICY["cycle_margin"]) if p["basis"] == "cycle" else margin
    )
    pv = 0
    path = []
    for year in range(1, 11):
        if year > 1:
            if year <= 5:
                growth = (
                    normal
                    + (hot - normal) * max(0, 5 - max(duration, year)) / (5 - duration)
                    if duration > 1
                    else normal
                )
            else:
                growth = normal + (g - normal) * (year - 5) / 5
            sales *= 1 + growth
        opm = margin + (sustainable - margin) * max(0, year - duration) / (
            10 - duration
        )
        cash = sales * opm * (1 - tax) - max(0, sales - prev) / reinvest
        pv += cash / (1 + rate) ** year
        path.append([sales, opm, cash])
        prev = sales
    terminal = (sales * (1 + g) * sustainable * (1 - tax) - sales * g / reinvest) / (
        rate - g
    )
    dcf = (pv + terminal / (1 + rate) ** 10 - debt) / shares
    multiple = p["exit_pe"][1]
    if duration > 1:
        multiple = max(multiple, min(POLICY["multiple_cap"], 100 * hot))
    earnings = (out["first_op"] * (1 - tax) * multiple - debt) / shares
    w = POLICY["earnings_weight"][out["state"]]
    out.update(
        duration=duration,
        multiple=multiple,
        earnings_weight=w,
        path=path,
        dcf=dcf,
        earnings=earnings,
        discount=rate,
        net_debt=debt,
        shares=shares,
    )
    if not positive(dcf) or not positive(earnings):
        raise ValueError("股权锚存在非正值")
    out["spread"] = max(dcf, earnings) / min(dcf, earnings)
    return (1 - w) * dcf + w * earnings


def zones(center):
    if not positive(center):
        raise ValueError("无有效中枢")
    ratios = POLICY["ratios"]
    return {
        key: [round(center * x / ratios["denominator"], 2) for x in ratios[key]]
        for key in ("band", "buy", "sell")
    }


def evaluate(symbol, day, qs, shares, context):
    """Fail closed on missing inputs. Eligibility only permits a simulated trial."""
    out = {
        "symbol": symbol,
        "day": day,
        "alert": False,
        "eligible": False,
        "band": None,
        "buy": None,
        "sell": None,
        "state": "待复核",
        "reasons": [],
        "score": 0,
        "execution": False,
    }
    p = PROFILES.get(symbol)
    if not p or p["basis"] in ("segments", "utility"):
        out["reasons"].append("保留原分部或公用事业专用路径")
        return out
    try:
        _quality(day, qs, shares, context)
        m = context.get("metrics") or {}
        out.update(_cycle(qs, context, m))
        _year_one(qs, out, context, m)
        annual = context.get("annual_eps") or []
        out["nominal_eps5"] = (
            mean(annual[:5])
            if len(annual) >= 5 and all(map(numeric, annual[:5]))
            else None
        )
        debt = context.get("net_debt")
        entry = BALANCES.get(symbol, {}).get(qs[0]["end"])
        if debt is None and entry and entry[0] < day:
            released, cash, short, long, url = entry
            debt = short + long - cash
            out.update(balance_url=url, balance_filed=released)
        if not numeric(debt):
            raise ValueError("缺同季净债务")
        center = _present_value(out, p, debt, shares)
        prices = zones(center)
        if not all(positive(x) for v in prices.values() for x in v):
            raise ValueError("区间小于价格精度")
        out.update(prices)
        if out["state"] not in ("供需共振", "增长兑现"):
            out["reasons"].append("未确认持续增长")
        if not out["backed"]:
            out["reasons"].append("缺现金流或订单与供给验证")
        if out["spot"] <= 0:
            out["reasons"].append("本期营业亏损")
        if out["spread"] > 3:
            out["reasons"].append("两锚差异超三倍")
        out["eligible"] = not out["reasons"]
    except (TypeError, KeyError, ValueError, ArithmeticError, AttributeError) as exc:
        out["reasons"].append(str(exc) or "输入无效")
    return out
