"""Monthly research replay against frozen V1 weights, with no broker access.

The prior strategy stays invested at its own exposure. A single optional
trial allocation is funded pro rata from that portfolio. The raw open may
cancel the decision made at the preceding close, never choose a runner-up.
"""

import argparse
import csv
import json
from collections import Counter
from math import fsum, isclose, isfinite
from pathlib import Path

from analysis.ab_risk import RULES
from analysis.forward_earnings import POLICY
from harness.ab_turnover import simulate
from harness.duration_backtest import CASES as V1_CASES
from harness.historical_valuation import split_factor
from harness.risk_statistics import paired_test
from harness.v2_history import History
from harness.valuation_experiment import read, sha, table, validated_prices
from harness.valuation_history import write_json

CASES = {k: V1_CASES[k] for k in ("full", "no_sndk", "no_leaders")}
BASE = ("previous", "watchlist")
TRIALS = ("alert", "eligible", "v2")
MODELS = (*BASE, *TRIALS)


def _interval(values, n):
    return (
        isinstance(values, (list, tuple))
        and len(values) == n
        and all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in values)
        and all(values[i] < values[i + 1] for i in range(n - 1))
    )


def _inside(zone, price):
    return _interval(zone, 2) and zone[0] <= price <= zone[1]


def rank(rows, model):
    """No execution price, subsequent filing or outcome is available here."""
    if model not in TRIALS:
        raise ValueError("Unknown V2 model")
    candidates = []
    for s, row in rows.items():
        band = row["band"]
        if not row["alert"] or not _interval(band, 3):
            continue
        if model != "alert" and not row["eligible"]:
            continue
        if model == "v2" and not _inside(row["buy"], row["price"]):
            continue
        candidates.append((-row["score"], -band[1] / row["price"], s))
    return [s for _, _, s in sorted(candidates)]


def overlay(core, symbol):
    """Spend at most three NAV points, preserving all V1 cash and its per-name cap."""
    total = fsum(core.values())
    cap = RULES["max_weight"]
    if total > 1 + 1e-12 or any(not 0 <= w <= cap + 1e-12 for w in core.values()):
        raise ValueError("Invalid V1 weights")
    if sum(w > 0 for w in core.values()) < RULES["min_names"]:
        return core
    held = core.get(symbol, 0)
    # Scaling the whole core also scales down any existing position in symbol.
    room = (cap - held) / (1 - held / total)
    amount = min(POLICY["pilot"], room, total)
    if amount <= 1e-12:
        return core
    weights = {s: w * (1 - amount / total) for s, w in core.items()}
    weights[symbol] = weights.get(symbol, 0) + amount
    if max(weights.values()) > cap + 1e-12 or not isclose(
        fsum(weights.values()), total
    ):
        raise ValueError("Pilot violates V1 exposure limits")
    return weights


def decision(model, rows, core, raw, day, entry):
    ordered = rank(rows, model)
    result = {
        "candidates": len(ordered),
        "chosen": None,
        "status": "none",
        "open_asof": None,
    }
    if not ordered:
        return core, result
    s = ordered[0]
    result.update(
        chosen=s,
        signal_close=rows[s]["price"],
        signal_buy=rows[s]["buy"],
        signal_mid=rows[s]["band"][1],
        score=rows[s]["score"],
    )
    weights = overlay(core, s)
    if weights == core:
        return core, {**result, "status": "capacity"}
    if entry not in raw[s]:
        return core, {**result, "status": "missing_open"}
    offer = raw[s][entry][0] * split_factor(s, day, entry)
    result["open_asof"] = offer
    if model == "v2" and not _inside(rows[s]["buy"], offer):
        return core, {**result, "status": "outside_at_open"}
    return weights, {**result, "status": "filled"}


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def plans_for_case(frozen, signals, raw, sessions, drop):
    """Import only the signal date and V1 target weights. Reprice from raw tapes."""
    index = {day: i for i, day in enumerate(sessions)}
    plans = []
    if [r["asof"] for r in frozen] != sorted(signals):
        raise ValueError("V1/V2 signal dates differ")
    for row in frozen:
        d = row["asof"]
        eligible = {s: r for s, r in signals[d].items() if s not in drop}
        weights = {k: json.loads(row[k]) for k in BASE}
        if set(weights["watchlist"]) != set(eligible) or not set(
            weights["previous"]
        ) <= set(eligible):
            raise ValueError(f"V1/V2 universes differ on {d}")
        entry = sessions[index[d] + 1]
        decisions = {}
        for model in TRIALS:
            weights[model], decisions[model] = decision(
                model, eligible, weights["previous"], raw, d, entry
            )
        plans.append(
            {
                "asof": d,
                "pool": sorted(eligible),
                "qualified": rank(eligible, "v2"),
                "weights": weights,
                "decisions": decisions,
            }
        )
    return plans


def verify_daily(frozen, daily):
    if len(frozen) != len(daily):
        raise ValueError("V1/V2 session counts differ")
    for expected, actual in zip(frozen, daily):
        if expected["day"] != actual["day"] or any(
            not isclose(float(expected[m]), actual[m], abs_tol=1e-11, rel_tol=1e-11)
            for m in BASE
        ):
            raise ValueError(f"V1 daily NAV mismatch on {actual['day']}")


def _paths(history, evaluate):
    result = {}
    for day in history.months[:-1]:
        result[day] = {}
        for s in sorted(history.symbols):
            price = history.price(s, day)
            if price is None:
                continue
            data = history.inputs(s, day)
            row = evaluate(**data)
            if row["symbol"] != s or row["day"] != day or row["execution"] is not False:
                raise ValueError("Invalid V2 research result")
            result[day][s] = {
                **row,
                "price": price,
                "quarter_count": len(data["qs"]),
                "quarter_sources": data["context"]["quarter_sources"],
                "input_annual_eps": data["context"]["annual_eps"],
                "input_share_basis": data["context"]["share_basis"],
                "input_shares": data["shares"],
                "raw_net_debt": data["context"]["net_debt"],
                "pending_8k": data["context"].get("pending_8k"),
                "balance_basis": data["context"].get("balance_basis"),
            }
    return result


def _coverage(panel, signals):
    for item in panel["coverage"]:
        s = item["symbol"]
        rows = [data[s] for data in signals.values() if s in data]
        yield {
            "symbol": s,
            "quoted_months": len(rows),
            "excluded": item["reason"],
            "four_quarters": sum(r["quarter_count"] == 4 for r in rows),
            "valued": sum(_interval(r["band"], 3) for r in rows),
            "alerts": sum(r["alert"] for r in rows),
            "eligible": sum(r["eligible"] for r in rows),
            "in_buy_zone": sum(bool(rank({s: r}, "v2")) for r in rows),
            "states": dict(Counter(r["state"] for r in rows)),
        }


def _holdings(monthly, plans, tapes, end):
    """Attach outcomes only after selection and execution are complete."""
    for i, (m, p) in enumerate(zip(monthly, plans)):
        m["decisions"] = p["decisions"]
        last = i == len(monthly) - 1
        exit_day = end if last else monthly[i + 1]["entry"]
        for model, action in p["decisions"].items():
            s = action["chosen"]
            if not s:
                continue
            held = action["status"] == "filled"
            gross = (
                tapes[s][exit_day][int(last)] / tapes[s][m["entry"]][0] - 1
                if held
                else None
            )
            yield {
                "model": model,
                "asof": m["asof"],
                "entry": m["entry"],
                **action,
                "exit": exit_day if held else None,
                "exit_at_close": last if held else None,
                "before_weight": m["previous"].get(s, 0),
                "target_weight": m[model].get(s, 0),
                "stock_gross_return": gross,
                "net_portfolio_return": m[model + "_return"],
                "net_portfolio_minus_v1": m[model + "_return"] - m["previous_return"],
            }


def _validate_inputs(source):
    base = read(source / "study/results.json")
    inputs = source / "inputs/panel.json"
    evidence = source / "study/evidence.json"
    cache = source / "cache"
    if (
        sha(inputs) != base["panel"]
        or sha(evidence) != base["evidence"]
        or {f.name: sha(f) for f in cache.glob("*.json")} != base["cache"]
    ):
        raise ValueError("Frozen V1 inputs changed")
    panel = read(inputs)
    raw, tapes = validated_prices(panel, panel["rows"], cache, cache)
    return panel, raw, tapes


def run(source, out):
    from analysis.v2_model import evaluate

    source, out = Path(source), Path(out)
    panel, raw, tapes = _validate_inputs(source)
    history = History(source)
    signals = _paths(history, evaluate)
    end = history.months[-1]
    sessions = sorted(d for d in history.sessions if d <= end)
    all_cases = {}
    for case, drop in CASES.items():
        frozen = source / "portfolio"
        rows = _csv(frozen / f"{case}_monthly.csv")
        plans = plans_for_case(rows, signals, raw, sessions, drop)
        stats, monthly, daily = simulate(
            plans, end, tapes, RULES["fee"], 1, models=MODELS
        )
        verify_daily(_csv(frozen / f"{case}_daily.csv"), daily)
        all_cases[case] = (stats, monthly, daily, plans)

    out.mkdir(parents=True, exist_ok=False)
    table(out / "signals.csv", [r for data in signals.values() for r in data.values()])
    table(out / "coverage.csv", list(_coverage(panel, signals)))
    summary, comparisons = [], []
    for case, (stats, monthly, daily, plans) in all_cases.items():
        picks = list(_holdings(monthly, plans, tapes, end))
        for m, x in stats.items():
            counts = Counter(r["status"] for r in picks if r["model"] == m)
            summary.append(
                {
                    "case": case,
                    **x,
                    "changed": sum(a[m] != a["previous"] for a in monthly),
                    "chosen": sum(counts.values()),
                    "filled": counts["filled"],
                    "outside_at_open": counts["outside_at_open"],
                    "missing_open": counts["missing_open"],
                    "capacity": counts["capacity"],
                    "cagr_vs_v1": x["cagr"] - stats["previous"]["cagr"],
                    "mdd_vs_v1": x["mdd"] - stats["previous"]["mdd"],
                }
            )
        for m in TRIALS:
            for b in (*BASE, "alert", "eligible") if m == "v2" else BASE:
                comparisons.append(
                    {
                        "case": case,
                        "model": m,
                        "ref": b,
                        **paired_test(
                            [x[m + "_return"] for x in monthly],
                            [x[b + "_return"] for x in monthly],
                            block=min(12, len(monthly)),
                        ),
                    }
                )
        table(out / f"{case}_monthly.csv", monthly)
        table(out / f"{case}_daily.csv", daily)
        table(out / f"{case}_holdings.csv", picks)
    table(out / "summary.csv", summary)
    table(out / "comparisons.csv", comparisons)
    write_json(
        out / "results.json",
        {
            "fee": RULES["fee"],
            "pilot": POLICY["pilot"],
            "max_weight": RULES["max_weight"],
            "execution": False,
            "source": sha(source / "study/results.json"),
            "v1_daily_checked": {
                case: len(values[2]) for case, values in all_cases.items()
            },
            "summary": summary,
            "comparisons": comparisons,
            "outputs": {p.name: sha(p) for p in sorted(out.glob("*.csv"))},
        },
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for item in run(args.source, args.out):
        print(
            item["case"],
            item["model"],
            item["filled"],
            f"{item['cagr']:.2%}",
            f"{item['mdd']:.2%}",
        )
