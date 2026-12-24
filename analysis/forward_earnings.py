"""Pre-cash earnings research. Amounts and share counts are in millions."""

import json
from datetime import date
from pathlib import Path
from statistics import mean

from analysis.growth_regime import numeric
from analysis.sector_models import PROFILES, research_discount

REF = Path(__file__).resolve().parents[1] / "references"
POLICY = json.loads((REF / "forward-policy.json").read_bytes())
ROUTES = {s: k for k, v in POLICY["routes"].items() for s in v}


def age(day, observed):
    return (date.fromisoformat(day) - date.fromisoformat(observed)).days


def positive(x):
    return numeric(x) and x > 0


def interval(x):
    if positive(x):
        return [x, x]
    if isinstance(x, list) and len(x) == 2 and all(map(positive, x)) and x[0] <= x[1]:
        return x
    raise ValueError("区间单位或上下限错误")


def midpoint(x):
    return mean(interval(x))


def at(x, i):
    pair = interval(x)
    return (pair[0], mean(pair), pair[1])[i]


def guide_bridge(sales, gross, expenses):
    """Pair downside gross profit with high opex. No adjusted to GAAP substitution."""
    if not gross or not expenses or not sales:
        return None
    if interval(gross)[1] > 1:
        raise ValueError("毛利率须用小数")
    return [at(sales, i) * at(gross, i) - at(expenses, 2 - i) for i in range(3)]


def coverage(metrics, booked, raw, realized, i):
    """Only credit a portion of revenues already in the forecast, never sum contracts."""
    rpo = metrics.get("rpo_12m_usdm")
    remaining = 0
    source = None
    if rpo is not None:
        if not numeric(rpo) or rpo < 0:
            raise ValueError("无效剩余履约义务")
        if rpo == 0:
            return 0.0, "rpo_12m"
        if not positive(metrics.get("rpo_usdm")) or rpo > metrics["rpo_usdm"]:
            raise ValueError("缺可核对的剩余履约义务")
        remaining = rpo
        source = "rpo_12m"
    elif positive(booked) and numeric(realized) and realized >= 0:
        remaining = max(0.0, booked - realized) * POLICY["backlog_conversion"][i]
        source = "backlog_proxy"
    return min(raw, remaining), source


def plant_limit(metrics, ttm, i):
    """Capacity in MW is never money. Hold trailing blended sales per MW constant."""
    now = metrics.get("capacity_mw")
    target = metrics.get("target_capacity_mw")
    if not positive(now) or not positive(ttm):
        return None
    if positive(target) and target < now:
        return ttm * target / now
    expansion = max(target / now - 1, 0) if positive(target) else 0.0
    return ttm * (1 + expansion * POLICY["plant_ramp"][i])


def sales_path(profile, route, sales, base, i, *, duration=None):
    """Keep the original linear fade when no duration is specified."""
    normal = profile["growth"][i]
    growth = min(POLICY["steady_growth_limit"], max(0.0, sales / base - 1))
    if route == "cycle":
        growth = normal
    horizon = 5 if duration is None else duration
    if horizon not in (1, 3, 5):
        raise ValueError("Invalid growth duration")
    path = [sales]
    for n in range(2, 11):
        if n <= 5:
            fraction = (n - 1) / 4
            if duration is not None and growth > normal:
                fraction = (
                    1.0
                    if horizon == 1
                    else (0.0 if n <= horizon else (n - horizon) / (5 - horizon))
                )
            g = growth + (normal - growth) * fraction
        else:
            start = growth if duration == 5 and growth > normal else normal
            g = start + (POLICY["terminal_g"][i] - start) * (n - 5) / 5
        sales *= 1 + g
        path.append(sales)
    return path


def operating_path(profile, route, sales, op, base, i, cash_positive, *, duration=None):
    """Discount operating cash after reinvestment. Keep negative early cash in PV."""
    hurdle = profile["return"]
    terminal = POLICY["terminal_g"][i]
    turn = POLICY["sales_per_capital"][i]
    dilution = POLICY["dilution"][i]
    m = op / sales
    target = (
        POLICY["cycle_margin"][i]
        if route == "cycle"
        else min(0.60, max(0.01, m + POLICY["margin_delta"][i]))
    )
    last = base
    pv = 0.0
    for n, revenue in enumerate(
        sales_path(profile, route, sales, base, i, duration=duration), 1
    ):
        margin = m + (target - m) * min(1.0, (n - 1) / 4)
        income = revenue * margin
        after = income - max(0, income) * POLICY["tax"]
        cash = after - max(0, revenue - last) / turn
        if n == 1:
            first = cash
        if n == 5:
            earnings = (
                after * profile["exit_pe"][i] / ((1 + hurdle) * (1 + dilution)) ** n
            )
        pv += cash / (1 + hurdle) ** n / (1 + dilution) ** min(5, n)
        last = revenue
    next_cash = after * (1 + terminal) - last * terminal / turn
    pv += next_cash / (hurdle - terminal) / (1 + hurdle) ** 10 / (1 + dilution) ** 5
    cash_weight = 0.6 if cash_positive else 0.4
    return pv, earnings, first, cash_weight * pv + (1 - cash_weight) * earnings


def mature(symbol, ttm, fcf, shares):
    """Cash-only diagnostic. It never replaces the reviewed operating FCFF."""
    if not all(map(positive, (ttm, shares, fcf))):
        return None
    p = PROFILES[symbol]
    values = []
    for i, g in enumerate(p["growth"]):
        cash = fcf * POLICY["mature_cash"][i] / shares
        value = 0.0
        terminal = POLICY["terminal_g"][i]
        for n in range(1, 11):
            cash *= 1 + g + (terminal - g) * max(0, n - 5) / 5
            value += cash / (1 + p["return"]) ** n
        values.append(
            round(
                value
                + cash
                * (1 + terminal)
                / (p["return"] - terminal)
                / (1 + p["return"]) ** 10,
                2,
            )
        )
    return {"cash_margin": fcf / ttm, "cash_only": values, "execution": False}


def project(s, day, qs, shares, context):
    """Use only reported quarters, prior disclosures and locked assumptions. No prices."""
    route = ROUTES.get(s)
    out = {
        "symbol": s,
        "day": day,
        "route": route,
        "execution": False,
        "alert": False,
        "eligible": False,
        "band": None,
        "stress": None,
        "reason": None,
    }

    def stop(reason):
        return {**out, "reason": reason}

    if not route or not qs:
        return stop("缺适用行业或季度资料")
    q = qs[0]
    for j, x in enumerate(qs[:4]):
        if not (
            x["end"] < x["filed"] < day
            and positive(x.get("revenue"))
            and numeric(x.get("operating"))
        ):
            raise ValueError("不可见或错误季度")
        if j and not 80 <= age(qs[j - 1]["end"], x["end"]) <= 102:
            return stop("财季不连续")
    if age(day, q["end"]) > POLICY["age"]:
        return stop("财报过期")
    if any(d >= day for d in context.get("dates", ())):
        raise ValueError("证据晚于时点")
    ttm = sum(a["revenue"] for a in qs[:4]) if len(qs) >= 4 else None
    cash = (
        sum(a["fcf"] for a in qs[:4])
        if ttm and all(numeric(a.get("fcf")) for a in qs[:4])
        else None
    )
    cur = q["revenue"]
    m = q["operating"] / cur
    base = ttm or cur * 4
    out.update(
        end=q["end"],
        filed=q["filed"],
        sales=cur,
        op=q["operating"],
        shares=shares,
        ttm=ttm,
        fcf=cash,
        source=context.get("sources", []),
        dates=context.get("dates", []),
    )
    if route == "mature":
        out["mature"] = mature(s, ttm, cash, shares)
        return stop("沿用主流程 FCFF，另列现金压力情景")
    metrics = context.get("metrics", {})
    sales = context.get("next_sales")
    gross = context.get("gross")
    opex = metrics.get("next_gaap_opex_usdm")
    guided = guide_bridge(sales, gross, opex)
    seq = cur / qs[1]["revenue"] - 1 if len(qs) > 1 else 0.0
    yoy = cur / q["prior_revenue"] - 1 if positive(q.get("prior_revenue")) else None
    guide_growth = midpoint(sales) / cur - 1 if sales else None
    future = context.get("year_sales")
    growth = midpoint(future) / base - 1 if future and ttm else None
    order = context.get("orders") is True
    demand = context.get("demand")
    if demand is None:
        demand = yoy is not None and yoy > 0 and seq >= 0.10
    supply = context.get("supply") is True
    guide = (
        guide_growth is not None and guide_growth >= POLICY["threshold"] - 1e-9
    ) or (growth is not None and growth >= 0.10)
    alert = (
        guide or (demand and (order or supply)) or (order and context.get("customer"))
    )
    # Positive but uncollected earnings can qualify. A customer's budget alone cannot.
    out.update(
        alert=bool(alert),
        evidence=sum(map(bool, (order, demand, supply, guide))),
        supply=supply,
        orders=order,
        demand=demand,
        guide=guide,
        guide_growth=guide_growth,
        year_growth=growth,
        next_sales=sales,
        next_op=guided,
        raw_metrics=metrics,
        old_seasonal=context.get("implied", False),
    )
    if not positive(shares):
        return stop("缺可比稀释股数")
    if not ttm and not guided:
        return stop("缺四季基数且无完整利润指引")
    if not (sales or future or order or supply):
        return stop("缺当期前瞻证据")
    # For indirect guides, a limited contribution margin on incremental volume.
    norm = sum(a["operating"] for a in qs[:4]) / ttm if ttm else m
    anchor = 0.5 * (m + norm)
    if sales and guided is None:
        out["next_op"] = [
            cur * anchor + (at(sales, i) - cur) * max(0.25, anchor) for i in range(3)
        ]
    if not sales and not future and order and not demand and not supply:
        return stop("单一订单信号待交叉核验")
    scenarios = []
    for i in range(3):
        factor = POLICY["growth_capture"][i]
        if future:
            wanted = at(future, i)
        elif sales:
            wanted = 4 * at(sales, i)
        else:
            wanted = base * (1 + min(0.30, max(0.0, (yoy or 0) * 0.5)))
        # A Q4 forecast and the following FY are different periods.
        floor_q_end = metrics.get("fy2028_revenue_floor_quarter_end", "2026-10-31")
        if (
            positive(metrics.get("fy2028_revenue_floor_usdm"))
            and (floor_q_end == "*" or q["end"] == floor_q_end)
            and sales
        ):
            wanted = at(sales, i) + 0.75 * metrics["fy2028_revenue_floor_usdm"]
        covered, kind = coverage(
            metrics, context.get("backlog"), wanted, context.get("realized"), i
        )
        portion = covered / wanted
        capture = factor + (1 - factor) * portion
        if not (demand or order or supply):
            capture *= 0.75
        budget = base + (wanted - base) * (capture if wanted >= base else 1.0)
        limit = plant_limit(metrics, ttm, i)
        volume = min(budget, limit) if limit else budget
        if sales and volume < at(sales, i):
            return stop("供给上限与指引冲突")
        if guided:
            margin = guided[i] / at(sales, i)
            # Keep the guided quarter, fade the remaining months to a sustainable spread.
            if route == "cycle":
                steady = POLICY["cycle_margin"][i]
                margin = margin * 0.75 + min(steady, margin) * 0.25
            else:
                margin = margin * 0.75 + 0.25 * max(0, min(margin, norm))
            op = guided[i] + (volume - at(sales, i)) * margin
        else:
            inc = max(anchor, [0.20, 0.30, 0.40][i])
            op = base * anchor + (volume - base) * inc
            if route == "cycle":
                op = min(op, volume * POLICY["cycle_margin"][i])
        dcf, profit, first, total = operating_path(
            PROFILES[s], route, volume, op, base, i, numeric(cash) and cash > 0
        )
        debt = context.get("net_debt")
        deduction = max(0.0, debt) if numeric(debt) else 0.0
        scenarios.append(
            {
                "demand": wanted,
                "credited": covered,
                "cover_type": kind,
                "capacity_ceiling": limit,
                "sales": volume,
                "operating": op,
                "margin": op / volume,
                "fcff": first,
                "dcf": (dcf - deduction) / shares,
                "earnings": (profit - deduction) / shares,
                "value": (total - deduction) / shares,
            }
        )
    mid = scenarios[1]
    out.update(
        paths=scenarios,
        first_sales=mid["sales"],
        first_op=mid["operating"],
        first_fcff=mid["fcff"],
        net_debt=context.get("net_debt"),
    )
    if mid["operating"] <= 0 or (guided and guided[1] <= 0):
        return stop("预期营业利润尚未转正")
    band = [round(max(0.0, x["value"]), 2) for x in scenarios]
    if not (all(map(numeric, band)) and 0 <= band[0] < band[1] < band[2]):
        return stop("情景顺序异常或经营价值不足")
    out["band"] = band
    if not alert or out["evidence"] < 2:
        return stop("缺交叉印证")
    if min(mid["dcf"], mid["earnings"]) <= 0:
        return stop("现金与盈利路径分歧")
    out.update(eligible=True, stress=research_discount(band[1], PROFILES[s]["margin"]))
    return out
