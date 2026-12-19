"""Weekly stock portfolio experiments. Fractions represent adjusted share units."""

from collections import defaultdict
from datetime import date
from math import isfinite
from statistics import mean

from analysis.engine import comprehensive_score_to_position

LABELS = {
    "spy": "SPY 持有",
    "equal": "观察股等权，目标七成",
    "core_dcf": "七成底仓加 DCF 机动仓",
    "core_dual": "七成底仓加双验证",
    "core_market": "七成底仓加双验证和大盘 CAPE",
    "core_speed": "七成底仓加双验证和情绪",
    "core_combined": "允许行业内调仓，双验证加大盘 CAPE 和情绪",
    "core_protected": "七二一，保留底仓，仅用新增额度",
    "core_control": "同一机动目标，分散到全部观察股",
    "temperature": "长桥温度调总仓",
    "eligible": "有 DCF 的股票等权",
    "dcf": "低于年度 DCF 中值",
    "dcf_market": "DCF 加大盘 CAPE",
    "dcf_speed": "DCF 加情绪步长",
    "combined": "DCF 加大盘 CAPE 和情绪",
    "same_budget": "相同目标额度的观察股等权",
    "dual": "DCF 和个股 CAPE 双验证",
    "dual_combined": "双验证加大盘 CAPE 和情绪",
}


def allocate(names, budget, sectors):
    """Equal-weight water filling with a per-name cap and a shared industry cap."""
    remaining = set(names)
    out = {s: 0.0 for s in names}
    while remaining and budget > 1e-10:
        counts = defaultdict(int)
        used = defaultdict(float)
        for s in sorted(out):
            used[sectors[s]] += out[s]
            if s in remaining:
                counts[sectors[s]] += 1
        step = min(
            budget / len(remaining),
            min(0.15 - out[s] for s in remaining),
            min((0.30 - used[k]) / n for k, n in counts.items()),
        )
        if step <= 1e-12:
            break
        for s in sorted(remaining):
            out[s] += step
            used[sectors[s]] += step
        budget -= len(remaining) * step
        remaining = {
            s
            for s in remaining
            if out[s] < 0.15 - 1e-10 and used[sectors[s]] < 0.30 - 1e-10
        }
    return out


def decision(mode, signal, sectors):
    """Research filters only. Missing prices or estimates cannot qualify a name."""
    stocks = signal["stocks"]
    if mode not in LABELS or mode == "spy":
        raise ValueError(f"Unknown stock strategy {mode}")
    if mode.startswith("core_"):
        base = allocate(stocks, 0.70, sectors)
        key = "dcf" if mode == "core_dcf" else "dual"
        picks = [s for s, r in stocks.items() if r.get(key) and r["price"] < r[key]]
        if not picks:
            return base, 0.35
        macro = mode in (
            "core_market",
            "core_combined",
            "core_control",
            "core_protected",
        )
        extra = 0.05 if macro and signal["rank"] >= 0.80 else 0.10
        speed = mode in (
            "core_speed",
            "core_combined",
            "core_control",
            "core_protected",
        )
        step = (
            0.50
            if signal["sentiment"] < 30
            else 0.20
            if signal["sentiment"] >= 70
            else 0.35
        )
        if mode == "core_protected":
            # Limit additional purchases without funding them by reducing the core.
            for k in sorted({sectors[s] for s in picks}):
                selected = [s for s in picks if sectors[s] == k]
                available = max(
                    0.0, 0.30 - sum(w for t, w in base.items() if sectors[t] == k)
                )
                for s in selected:
                    base[s] = min(
                        0.15,
                        base[s] + min(extra / len(picks), available / len(selected)),
                    )
            return base, step
        for s in picks:
            base[s] += extra / len(picks)
        limit_weights(base, sectors)
        if mode == "core_control":
            base = allocate(stocks, sum(base.values()), sectors)
        return base, step if speed else 0.35
    budget = 0.70
    step = 0.35
    if mode == "temperature":
        budget = min(0.80, comprehensive_score_to_position(signal["temperature"]) / 100)
    if mode in ("dcf_market", "combined", "dual_combined") and signal["rank"] >= 0.80:
        budget = 0.50
    if mode in ("dcf_speed", "combined", "dual_combined"):
        step = (
            0.50
            if signal["sentiment"] < 30
            else 0.20
            if signal["sentiment"] >= 70
            else 0.35
        )
    if mode == "same_budget":
        targets, step = decision("combined", signal, sectors)
        budget = sum(targets.values())
    if mode in ("equal", "temperature", "same_budget"):
        selected = stocks
    elif mode == "eligible":
        selected = [s for s, r in stocks.items() if r.get("dcf")]
    else:
        key = "dual" if mode.startswith("dual") else "dcf"
        selected = [s for s, r in stocks.items() if r.get(key) and r["price"] < r[key]]
    return allocate(selected, budget, sectors), step


def limit_weights(weights, sectors, cap=0.8):
    groups = defaultdict(float)
    for s in weights:
        weights[s] = min(0.15, weights[s])
        groups[sectors[s]] += weights[s]
    for s in weights:
        if groups[sectors[s]] > 0.30:
            weights[s] *= 0.30 / groups[sectors[s]]
    gross = sum(weights.values())
    if gross > cap:
        for s in weights:
            weights[s] *= cap / gross


def simulate(
    days,
    signals,
    prices,
    sectors,
    mode,
    *,
    capital=30000.0,
    fee=0.0005,
    delay=2,
    fixed_budget=None,
):
    if not isfinite(capital) or capital <= 0 or not 0 <= fee < 1 or delay < 1:
        raise ValueError("Invalid portfolio settings")
    if fixed_budget is not None and (mode != "equal" or not 0 <= fixed_budget <= 0.8):
        raise ValueError(
            "Fixed exposure is only used for the equal-weight attribution control"
        )
    cash = peak = capital
    units = defaultdict(float)
    daily = []
    trades = []
    plans = {}
    holdings = {}
    for i, d in enumerate(days):
        turnover = 0.0
        if mode == "spy" and not i:
            plans[i] = ("", {"SPY.US": capital / (1 + fee) / prices["SPY.US"][d][0]})
        if i in plans:
            signal_day, orders = plans.pop(i)
            opened = {s: prices[s][d][0] for s in sorted(set(orders) | set(units))}
            value = {s: units[s] * p for s, p in opened.items()}
            gross = sum(value.values())
            nav = cash + gross
            # No rotation on unreceived sale proceeds. Size buys down after gaps.
            available = cash if mode == "spy" else max(0, cash - 0.20 * nav)
            requested = sum(max(0, q) * opened[s] for s, q in orders.items())
            fraction = (
                min(1.0, available / (requested * (1 + fee))) if requested else 0.0
            )
            if mode != "spy" and requested:
                sums = defaultdict(float)
                buys = defaultdict(float)
                for s, amount in value.items():
                    sums[sectors[s]] += amount
                for s, q in orders.items():
                    if q > 0:
                        buys[sectors[s]] += q * opened[s]
                # Leave room for fees on both sides, including simultaneous sales.
                safe_nav = nav - fee * (gross + available)
                for s, q in list(orders.items()):
                    if q > 0:
                        k = sectors[s]
                        room = min(
                            fraction,
                            (0.15 * safe_nav - value[s]) / (q * opened[s]),
                            (0.30 * safe_nav - sums[k]) / buys[k],
                        )
                        orders[s] = q * max(0, room)
                fraction = 1.0
            for s, q in sorted(orders.items()):
                fill = q * fraction if q > 0 else max(q, -units[s])
                notional = fill * opened[s]
                if abs(notional) < 0.01:
                    continue
                cost = fee * abs(notional)
                cash -= notional + cost
                units[s] += fill
                turnover += abs(notional) / nav
                trades.append(
                    {
                        "strategy": mode,
                        "signal": signal_day,
                        "day": d,
                        "symbol": s,
                        "usd": notional,
                        "fee": cost,
                    }
                )
            if cash < -0.0001 or min(units.values(), default=0) < -1e-8:
                raise ValueError("Borrowing or short stock")
        invested = {s: q * prices[s][d][1] for s, q in units.items() if q > 0}
        nav = cash + sum(invested.values())
        peak = max(peak, nav)
        closing_sectors = defaultdict(float)
        if mode != "spy":
            for ticker, amount in invested.items():
                closing_sectors[sectors[ticker]] += amount
        daily.append(
            {
                "day": d,
                "nav": nav,
                "cash": cash,
                "weight": 1 - cash / nav,
                "drawdown": nav / peak - 1,
                "turnover": turnover,
                "largest_stock": max(invested.values(), default=0.0) / nav
                if mode != "spy"
                else None,
                "largest_sector": max(closing_sectors.values(), default=0.0) / nav
                if mode != "spy"
                else None,
            }
        )
        if mode == "spy" or d not in signals:
            continue
        holdings[d] = (nav, cash, invested)
        targets, step = decision(mode, signals[d], sectors)
        if fixed_budget is not None:
            targets = allocate(signals[d]["stocks"], fixed_budget, sectors)
        core = (
            allocate(signals[d]["stocks"], 0.70, sectors)
            if mode.startswith("core_")
            else {}
        )
        weights = {}
        for s in sorted(set(invested) | set(targets)):
            current = invested.get(s, 0) / nav
            goal = targets.get(s, 0)
            change = goal - current
            # Sentiment changes only the part of a purchase above the core.
            slow = min(max(0.0, core.get(s, 0.0) - current), max(0.0, change))
            weights[s] = (
                current + 0.35 * slow + (change - slow) * (step if change > 0 else 0.35)
            )
            if abs(change) < 0.001 or (goal == 0 and weights[s] < 0.001):
                weights[s] = goal
        limit_weights(weights, sectors)
        plans[i + delay] = (
            d,
            {
                s: nav * w / prices[s][d][1] - units.get(s, 0)
                for s, w in weights.items()
            },
        )
    return daily, trades, holdings


def match_exposure(days, signals, prices, sectors, capital, average):
    """Retrospective control only, not an investable signal."""
    low, high = 0.0, 0.8
    for _ in range(16):
        budget = (low + high) / 2
        path, orders, _ = simulate(
            days,
            signals,
            prices,
            sectors,
            "equal",
            capital=capital,
            fixed_budget=budget,
        )
        if mean(x["weight"] for x in path) < average:
            low = budget
        else:
            high = budget
    return path, orders, budget


def stats(rows, capital):
    years = (
        1
        + (
            date.fromisoformat(rows[-1]["day"]) - date.fromisoformat(rows[0]["day"])
        ).days
    ) / 365.2425
    peak = capital
    low = 0.0
    trough = ""
    for r in rows:
        peak = max(peak, r["nav"])
        dd = r["nav"] / peak - 1
        if dd < low:
            low = dd
            trough = r["day"]
    gain = rows[-1]["nav"] / capital
    return {
        "sessions": len(rows),
        "end_nav": rows[-1]["nav"],
        "total": gain - 1,
        "cagr": gain ** (1 / years) - 1,
        "max_dd": low,
        "trough": trough,
        "avg_weight": mean(x["weight"] for x in rows),
        "min_cash_weight": min(x["cash"] / x["nav"] for x in rows),
        "stock_drift_days": sum(x["largest_stock"] > 0.15 for x in rows)
        if rows[0]["largest_stock"] is not None
        else None,
        "sector_drift_days": sum(x["largest_sector"] > 0.30 for x in rows)
        if rows[0]["largest_sector"] is not None
        else None,
        "annual_traded": sum(x["turnover"] for x in rows) / years,
    }
