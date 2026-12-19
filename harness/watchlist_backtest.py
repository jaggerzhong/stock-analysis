"""Run the research study on frozen historical files. No broker or live valuation writes."""

import argparse
import csv
import hashlib
from bisect import bisect_left
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import mean

from harness.historical_valuation import ISSUERS, ROOT, build_panel, split_factor
from harness.valuation_history import MARKET_TIME, write_json
from harness.value_backtest import add_months
from harness.watchlist_portfolio import LABELS, match_exposure, simulate, stats
from watchlist_utils import load_valuation_watchlist, load_watchlist_full


def save(path, rows):
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)


def coverage(watch, days, signals, prices, capital):
    rows = []
    for item in watch:
        s = item["symbol"]
        p = prices.get(s, {})
        history = sorted(d for d in p if days[0] <= d <= days[-1])
        ys = [
            v["stocks"][s]
            for d, v in signals.items()
            if days[0] <= d <= days[-1] and s in v["stocks"]
        ]
        note = ISSUERS.get(s, {}).get("exclude_facts", "")
        if s not in load_valuation_watchlist():
            note = "ETF 或指数，排除"
        elif not history:
            note = "区间内无同一发行人的可用行情"
        elif not ys and not note:
            note = "无可用周度信号"
        elif not note and not any(r.get("dcf") for r in ys):
            note = "无合格年度 DCF"
        elif not note and not any(r.get("dual") for r in ys):
            note = "无双模型一致估值"
        if history:
            first = p[history[0]][0]
            period_return = p[history[-1]][1] / first - 1
            pv = peak = first
            dd = 0.0
            for d in history:
                pv = p[d][1]
                peak = max(peak, pv)
                dd = min(dd, pv / peak - 1)
        rows.append(
            {
                "symbol": s,
                "name": item["name"],
                "sector": item["sector"],
                "first": history[0] if history else None,
                "last": history[-1] if history else None,
                "sessions": len(history),
                "hold_return": period_return if history else None,
                "max_dd": dd if history else None,
                "weeks": len(ys),
                "dcf_weeks": sum(bool(r.get("dcf")) for r in ys),
                "cape_weeks": sum(bool(r.get("cape_value")) for r in ys),
                "dual_weeks": sum(bool(r.get("dual")) for r in ys),
                "dcf_discount": sum(
                    bool(r.get("dcf") and r["price"] < r["dcf"]) for r in ys
                ),
                "dual_discount": sum(
                    bool(r.get("dual") and r["price"] < r["dual"]) for r in ys
                ),
                "below_lower": sum(
                    bool(r.get("dual_low") and r["price"] < r["dual_low"]) for r in ys
                ),
                "put_budget_weeks": sum(
                    90 * r["price"] <= capital * 0.1
                    and 100 * r["price"] <= capital * 0.15
                    for r in ys
                ),
                "note": note,
            }
        )
    return rows


def payoff_hurdle(kind, spot, end):
    """No option marks. Price per original share, ignoring dividends, carry and costs."""
    if kind == "put":
        strike = 0.9 * spot
        return {
            "strike": strike,
            "minimum_credit_vs_cash": max(0, strike - end),
            "minimum_credit_vs_stock": max(0, max(0, strike - end) + end - spot),
        }
    if kind == "call":
        strike = 0.75 * spot
        return {"strike": strike, "max_time_value_vs_stock": max(0, strike - end)}
    raise ValueError("Unknown contract type")


def option_checks(days, signals, raw, holdings, sectors, capital):
    rows = []
    blocked_until = {}
    for i, d in enumerate(days):
        if d not in holdings:
            continue
        nav, cash, values = holdings[d]
        for s, r in signals[d]["stocks"].items():
            if not r.get("dual") or r["price"] >= r["dual"]:
                continue
            sector = sum(x for t, x in values.items() if sectors[t] == sectors[s])
            # Scale the observed book to constant capital separately from the growing portfolio.
            stock = values.get(s, 0)

            cash_room = min(0.10, cash / nav - 0.20)
            risk_room = min(
                0.15 - stock / nav,
                0.30 - sector / nav,
                0.80 - sum(values.values()) / nav,
            )
            for kind, span in [("put", 42), ("call", 365)]:
                if kind == "call" and r["price"] >= r["dual_low"]:
                    continue
                spot = r["price"]

                # The share hurdle is necessary only. No assumption that core stock can be sold.
                # Capital thresholds measure feasibility, never a recommendation.
                if kind == "put":
                    minimum = (
                        max(90 * spot / cash_room, 100 * spot / risk_room)
                        if min(cash_room, risk_room) > 0
                        else None
                    )
                else:
                    minimum = 100 * spot * nav / stock if stock > 0 else None

                row = {
                    "signal": d,
                    "symbol": s,
                    "kind": kind,
                    "spot": spot,
                    "nav": nav,
                    "equity_shares": stock / spot,
                    "fixed_shares": stock / nav * capital / spot,
                    "fixed_size_possible": minimum is not None and minimum <= capital,
                    "growing_size_possible": minimum is not None and minimum <= nav,
                    "cash_room": cash_room * capital,
                    "risk_room": risk_room * capital,
                    "cash_for_strike": 90 * spot if kind == "put" else None,
                    "stock_stress": 100 * spot,
                    "verified_chain": False,
                    "executed": False,
                }
                rows.append(row)
                if i + 2 >= len(days):
                    continue
                entry = days[i + 2]
                target = (date.fromisoformat(entry) + timedelta(days=span)).isoformat()
                j = bisect_left(days, target)
                if j >= len(days):
                    continue
                exit_day = days[j]
                start_price = raw[s][entry][0]
                end = raw[s][exit_day][1] * split_factor(s, entry, exit_day)
                key = (kind, s)
                keep = entry > blocked_until.get(key, "")
                if keep:
                    blocked_until[key] = exit_day
                row.update(
                    entry=entry,
                    exit=exit_day,
                    entry_price=start_price,
                    end_split_adjusted=end,
                    non_overlapping=keep,
                    **payoff_hurdle(kind, start_price, end),
                )
    return rows


def horizons(days, signals, prices):
    outcomes = []
    last = {}
    for i, day in enumerate(days[:-2]):
        if day not in signals:
            continue
        for s, r in signals[day]["stocks"].items():
            if not r.get("dcf"):
                continue
            start = days[i + 2]
            for months in (6, 12, 24):
                target = add_months(date.fromisoformat(start), months)
                k = bisect_left(days, target.isoformat())
                for model in ("dcf", "dual"):
                    if not r.get(model):
                        continue
                    group = "below" if r["price"] < r[model] else "other"
                    key = s, months, model, group
                    if start <= last.get(key, ""):
                        continue
                    row = {
                        "signal": day,
                        "entry": start,
                        "symbol": s,
                        "model": model,
                        "group": group,
                        "months": months,
                        "status": "pending",
                    }
                    outcomes.append(row)
                    last[key] = target.isoformat()
                    if k < len(days):
                        end = days[k]
                        last[key] = end

                        def result(ticker, start=start, end=end):
                            return prices[ticker][end][1] / prices[ticker][start][0] - 1

                        row.update(
                            status="measured",
                            exit=end,
                            gain=result(s),
                            spy=result("SPY.US"),
                            excess=result(s) - result("SPY.US"),
                        )
    return outcomes


def run(folder, out, start, end, capital):
    if end >= datetime.now(MARKET_TIME).date().isoformat() or start >= end:
        raise ValueError("Use completed sessions only")
    out.mkdir(parents=True, exist_ok=True)
    watch = load_watchlist_full()["watchlist"]
    sectors = {w["symbol"]: w["sector"] for w in watch}
    days, signals, prices, raw, prices_spy = build_panel(folder, start, end)
    prices["SPY.US"] = prices_spy
    rows = [
        dict(
            day=d,
            symbol=s,
            temperature=r["temperature"],
            sentiment=r["sentiment"],
            market_cape_rank=r["rank"],
            **v,
        )
        for d, r in signals.items()
        for s, v in r["stocks"].items()
    ]
    save(out / "signals.csv", rows)
    save(out / "coverage.csv", coverage(watch, days, signals, prices, capital))
    horizon = horizons(days, signals, prices)
    save(out / "horizons.csv", horizon)
    totals = []
    trades = []
    daily = []
    annual = []
    options = []
    years = sorted({d[:4] for d in days})
    for mode, label in {**LABELS, "matched": "事后匹配温度组平均仓位"}.items():
        if mode == "matched":
            average = next(
                x["avg_weight"] for x in totals if x["strategy"] == "temperature"
            )
            path, orders, matched_budget = match_exposure(
                days, signals, prices, sectors, capital, average
            )
            for order in orders:
                order["strategy"] = mode
        else:
            path, orders, book = simulate(
                days, signals, prices, sectors, mode, capital=capital
            )
        if mode == "core_protected":
            options = option_checks(days, signals, raw, book, sectors, capital)
        daily.extend(dict(strategy=mode, **r) for r in path)
        trades.extend(orders)
        totals.append(
            dict(
                strategy=mode,
                label=label,
                **stats(path, capital),
                fills=len(orders),
                fees=sum(r["fee"] for r in orders),
            )
        )
        base = capital
        for y in years:
            current = [r for r in path if r["day"].startswith(y)]
            annual.append(dict(strategy=mode, year=y, **stats(current, base)))
            base = current[-1]["nav"]
    for name, data in [
        ("result", totals),
        ("trades", trades),
        ("daily", daily),
        ("annual", annual),
        ("option_hurdles", options),
    ]:
        save(out / (name + ".csv"), data)
    robustness = []
    runs = [
        ("no_fees", 0, 2, signals),
        ("20bp", 0.002, 2, signals),
        ("next_open", 0.0005, 1, signals),
    ]
    for ticker in ("NVDA.US", "AAPL.US"):
        subset = {
            d: {**r, "stocks": {k: v for k, v in r["stocks"].items() if k != ticker}}
            for d, r in signals.items()
        }
        runs.append(("without_" + ticker, 0.0005, 2, subset))
    for name, fee, delay, panel in runs:
        for mode in (
            "equal",
            "temperature",
            "core_combined",
            "core_protected",
            "core_control",
            "dual_combined",
        ):
            path, _, _ = simulate(
                days,
                panel,
                prices,
                sectors,
                mode,
                fee=fee,
                delay=delay,
                capital=capital,
            )
            robustness.append(dict(case=name, strategy=mode, **stats(path, capital)))
    save(out / "sensitivity.csv", robustness)
    files = sorted(
        [
            p
            for p in folder.iterdir()
            if p.name in ("sp.csv", "cpi.json")
            or p.name.startswith("CIK")
            or any(t in p.name for t in ("_forward_", "_none_", "_temp_"))
        ]
    )
    files.extend(
        ROOT / "references" / s for s in ("history-issuers.json", "watchlist.json")
    )
    files.append(ROOT / "analysis/config.yaml")

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    summary = {
        "first": days[0],
        "last": days[-1],
        "capital": capital,
        "fee": 0.0005,
        "delay": 2,
        "retrospective_equal_weight_budget": matched_budget,
        "research_only": True,
        "watchlist": load_valuation_watchlist(),
        "sessions": len(days),
        "weekly_signals": len(signals),
        "options": Counter(r["kind"] for r in options),
        "option_fills": 0,
        "chains_available": False,
        "inputs": {p.name: digest(p) for p in files},
    }
    write_json(out / "manifest.json", summary)
    for r in totals:
        print(
            f"{r['strategy']:16} {r['cagr']:7.2%} {r['max_dd']:7.2%} {r['avg_weight']:7.2%} {r['end_nav']:10.2f}"
        )
    for kind in ("put", "call"):
        a = [r for r in options if r["kind"] == kind]
        print(
            kind,
            len(a),
            *[
                sum(bool(r.get(k)) for r in a)
                for k in (
                    "fixed_size_possible",
                    "growing_size_possible",
                    "non_overlapping",
                )
            ],
        )
    for m in (6, 12, 24):
        for model in ("dcf", "dual"):
            a = [
                r["excess"]
                for r in horizon
                if r["months"] == m
                and r["status"] == "measured"
                and r["group"] == "below"
                and r["model"] == model
            ]
            if a:
                print(m, model, len(a), f"{mean(a):.2%}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2016, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    parser.add_argument("--capital", type=float, default=30000)
    args = parser.parse_args()
    run(args.cache, args.out, str(args.start), str(args.end), args.capital)
