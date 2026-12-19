"""Recheck the frozen A+B monthly rule using only net orders at the next open."""

import argparse
from collections import Counter
from math import fsum, isclose, isfinite, prod
from pathlib import Path

from analysis.ab_risk import RULES, _capped, _tilt
from harness.ab_backtest import inputs, verify
from harness.ab_portfolio import replay, signals
from harness.risk_statistics import drawdown, paired_test
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

MODELS = ("equal", "reserve", "priced", "rotate", "one_budget")


def trade(cash, held, weights, fee):
    """Return cash, marked positions, gross notional traded and fees in NAV units."""
    if (
        not 0 <= fee < 1
        or not isfinite(cash)
        or cash < 0
        or any(not isfinite(x) or x < 0 for x in [*held.values(), *weights.values()])
        or fsum(weights.values()) > 1 + 1e-12
    ):
        raise ValueError("Invalid long-only portfolio or cost")
    before = cash + fsum(held.values())
    if before <= 0:
        raise ValueError("Positive starting NAV required")
    symbols = sorted(set(held) | set(weights))
    # V_after = V_before - fee * sum(abs(w_i * V_after - holding_i)).
    # This is a contraction because fee * sum(weights) < 1.
    lo, hi = 0.0, before
    for _ in range(60):
        amount = (lo + hi) * 0.5
        gross = fsum(abs(amount * weights.get(s, 0) - held.get(s, 0)) for s in symbols)
        if amount + fee * gross > before:
            hi = amount
        else:
            lo = amount
    after = {s: w * lo for s, w in weights.items() if w}
    gross = fsum(abs(after.get(s, 0) - held.get(s, 0)) for s in symbols)
    cost = gross * fee
    remainder = max(0, lo - fsum(after.values()))
    if not isclose(remainder + fsum(after.values()) + cost, before, rel_tol=1e-12):
        raise ArithmeticError("Unfunded rebalance")
    return remainder, after, gross, cost


def targets(plans, records):
    """Audit the number of qualifying candidates before any weight cap."""
    lookup = {(r["day"], r["symbol"]): r for r in records}
    for p in plans:
        weights = p["weights"]
        qualified = []
        for sym in weights["reserve"]:
            r = lookup[p["asof"], sym]
            if (r["growth"]["eligible"] or r["leading"]["families"]) and r["new"] / r[
                "price"
            ] >= RULES["valuation_floor"]:
                qualified.append(sym)
        share = RULES["active_share"]
        cap = RULES["max_weight"]
        target = _capped(
            _tilt(weights["equal"], qualified, len(qualified) * share / 2), cap
        )
        if set(target) != set(weights["priced"]) or any(
            abs(w - weights["priced"][s]) > 1e-12 for s, w in target.items()
        ):
            raise ValueError("Priced rule and underlying evidence disagree")
        # Separate sensitivity only. Never change the pre-existing priced rule.
        weights = {
            **weights,
            "one_budget": _capped(_tilt(weights["equal"], qualified, share), cap),
        }
        yield {**p, "weights": {k: weights[k] for k in MODELS}, "qualified": qualified}


def simulate(plans, end, tapes, fee=RULES["fee"], delay=1, *, models=MODELS):
    sessions = sorted(tapes["SPY.US"])
    idx = {d: i for i, d in enumerate(sessions)}
    if not plans or type(delay) is not int or delay < 1:
        raise ValueError("Missing plans or invalid execution delay")
    starts = [idx[p["asof"]] + delay for p in plans] + [idx[end] + 1]
    if any(starts[j] >= starts[j + 1] for j in range(len(plans))):
        raise ValueError("Empty or inverted trading window")
    daily = [{"day": d} for d in sessions[starts[0] : starts[-1]]]
    monthly = [
        {
            "asof": p["asof"],
            "entry": sessions[i],
            "pool": p["pool"],
            "qualified": p["qualified"],
        }
        for p, i in zip(plans, starts)
    ]
    stats = {}
    for model in models:
        cash = 1.0
        units = {}
        cost = gross = 0.0
        peak_weight = 0.0
        peak_symbol = peak_day = None
        above = 0
        for j, p in enumerate(plans):
            day = monthly[j]["entry"]
            old = {s: u * tapes[s][day][0] for s, u in units.items()}
            initial = cash + fsum(old.values())
            w = p["weights"][model]
            if not set(w) <= set(p["pool"]):
                raise ValueError("Out-of-universe trade")
            cash, values, amount, fees = trade(cash, old, w, fee)
            units = {s: n / tapes[s][day][0] for s, n in values.items()}
            cost += fees
            gross += amount / initial
            row = monthly[j]
            row[model] = w
            row[model + "_traded"] = amount / initial
            row[model + "_fee"] = fees
            for i in range(starts[j], starts[j + 1]):
                d = sessions[i]
                holdings = {s: u * tapes[s][d][1] for s, u in units.items()}
                nav = cash + fsum(holdings.values())
                if holdings:
                    top = max(holdings, key=holdings.get)
                    weight = holdings[top] / nav
                    above += int(weight > RULES["max_weight"] + 1e-12)
                    if weight > peak_weight:
                        peak_symbol, peak_weight, peak_day = top, weight, d
                daily[i - starts[0]][model] = nav
            if j == len(plans) - 1:
                cash, _, amount, fees = trade(cash, holdings, {}, fee)
                gross += amount / nav
                cost += fees
                row[model + "_fee"] += fees
                row[model + "_traded"] += amount / nav
                daily[-1][model] = cash
                final = cash
            else:
                final = cash + fsum(
                    u * tapes[s][sessions[starts[j + 1]]][0] for s, u in units.items()
                )
            row[model + "_return"] = final / initial - 1
        if not isclose(
            prod(1 + r[model + "_return"] for r in monthly), cash, rel_tol=1e-11
        ):
            raise ArithmeticError("Monthly and daily returns differ")
        stats[model] = {
            "model": model,
            "months": len(monthly),
            "active": sum(bool(r[model]) for r in monthly),
            "cagr": cash ** (12 / len(monthly)) - 1,
            "final": cash,
            "cost": cost,
            "annual_gross_notional": gross * 12 / len(monthly),
            "target_max": max(max(r[model].values(), default=0) for r in monthly),
            "close_max": peak_weight,
            "max_symbol": peak_symbol,
            "max_day": peak_day,
            "days_above_cap": above,
            **drawdown(daily, model),
        }
    return stats, monthly, daily


def run(source, out):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Use a fresh output directory")
    panel, records, tapes, previous = inputs(source)
    out.mkdir(exist_ok=True, parents=True)
    months = panel["months"]
    rows = []
    years = []
    details = []
    endpoints = []
    checks = 0
    for case, drop in (
        ("double", RULES["exclusions"]),
        ("without_nvda", RULES["exclusions"][:1]),
        ("full", ()),
    ):
        original = signals(months, records, tapes, drop)
        control = replay(original, months[-1], tapes, detail=False)[0]
        checks += verify(source, previous, case, control)
        plans = list(targets(original, records))
        no_fee = replay(plans, months[-1], tapes, fee=0, detail=False)[0]
        for test, cost, delay in [
            ("base", RULES["fee"], 1),
            ("cost20", 0.002, 1),
            ("delay2", RULES["fee"], 2),
            ("free", 0, 1),
        ]:
            stats, monthly, daily = simulate(plans, months[-1], tapes, cost, delay)
            if test == "free":
                for m in MODELS:
                    if any(
                        not isclose(stats[m][k], no_fee[m][k], abs_tol=1e-11)
                        for k in ["mdd", "cagr"]
                    ):
                        raise ValueError("Zero-cost parity check failed")
            for m, summary in stats.items():
                item = {
                    "case": case,
                    "test": test,
                    **summary,
                    "excess": summary["cagr"] - stats["equal"]["cagr"],
                }
                if test == "base":
                    if m in control:
                        item.update(
                            roundtrip_cagr=control[m]["cagr"],
                            roundtrip_mdd=control[m]["mdd"],
                        )
                    if m == "priced":
                        item.update(
                            paired_test(
                                [x["priced_return"] for x in monthly],
                                [x["equal_return"] for x in monthly],
                                block=min(12, len(monthly)),
                            )
                        )
                rows.append(item)
            if test != "base":
                continue
            table(out / f"{case}_nav.csv", daily)
            table(out / f"{case}_holdings.csv", monthly)
            for y in sorted({r["entry"][:4] for r in monthly}):
                part = [r for r in monthly if r["entry"].startswith(y)]
                years.append(
                    {
                        "case": case,
                        "year": y,
                        "months": len(part),
                        **{
                            m: prod(1 + r[m + "_return"] for r in part) - 1
                            for m in MODELS
                        },
                    }
                )
            sizes = Counter(len(r["qualified"]) for r in monthly if r["equal"])
            details.append(
                {
                    "case": case,
                    "cash": sum(not r["equal"] for r in monthly),
                    "zero": sizes[0],
                    "one": sizes[1],
                    "two": sizes[2],
                    "names": dict(Counter(s for r in monthly for s in r["qualified"])),
                }
            )
        # Settle each cut at its own closing prices, with a final sale and no
        # exposure to the next year's opening gap.
        for i, end in enumerate(months):
            if i and (end[5:7] == "12" or end == months[-1]):
                truncated = simulate(plans[:i], end, tapes)[0]
                endpoints.append(
                    {
                        "case": case,
                        "end": end,
                        "months": i,
                        **{m: truncated[m]["cagr"] for m in MODELS},
                        "excess": truncated["priced"]["cagr"]
                        - truncated["equal"]["cagr"],
                    }
                )
    table(out / "summary.csv", rows)
    table(out / "years.csv", years)
    table(out / "qualifiers.csv", details)
    table(out / "endpoints.csv", endpoints)
    write_json(
        out / "run.json",
        {
            "inputs": sha(source / "study/results.json"),
            "rules": RULES,
            "baseline_checks": checks,
            "details": details,
            "summary": rows,
            "outputs": {f.name: sha(f) for f in sorted(out.glob("*.csv"))},
        },
    )
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for row in run(args.source, args.out):
        if row["test"] == "base":
            print(
                row["case"],
                row["model"],
                *(f"{row[k]:.2%}" for k in ["cagr", "mdd", "excess", "close_max"]),
            )
