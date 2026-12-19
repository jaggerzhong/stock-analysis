"""Validate a fixed confirmation rule against the original monthly portfolios."""

import argparse
from collections import Counter
from math import isclose
from pathlib import Path

from analysis.ab_confirmation import MODELS, VERSION, allocate, classify
from analysis.ab_risk import RULES
from harness.ab_backtest import inputs
from harness.ab_portfolio import signals
from harness.ab_turnover import simulate, targets
from harness.risk_statistics import paired_test
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json


def plans_for(months, records, tapes, drop, *, strict=False):
    lookup = {(r["symbol"], r["day"]): r for r in records}
    if len(lookup) != len(records):
        raise ValueError("Duplicate symbol and signal date")
    plans = signals(months, records, tapes, drop)
    result = []
    for p in targets(plans, records):
        states = {
            s: classify(lookup[s, p["asof"]], strict=strict)
            for s in p["weights"]["reserve"]
        }
        p["weights"].update(allocate(p["weights"]["equal"], states))
        p["decisions"] = states
        result.append(p)
    return result


def check(stats):
    base = stats["equal"]
    revised = stats["revised"]
    gain = revised["cagr"] - base["cagr"]
    risk = revised["mdd"] - base["mdd"]
    return {
        "excess": gain,
        "drawdown_improvement": risk,
        "historical_pass": gain > 1e-12 and risk > 1e-12,
        "execution": False,
    }


CASES = {
    "double": RULES["exclusions"],
    "without_nvda": RULES["exclusions"][:1],
    "full": [],
}


def contrast(monthly, ref):
    return paired_test(
        [x["revised_return"] for x in monthly],
        [x[ref + "_return"] for x in monthly],
        block=min(12, len(monthly)),
    )


def assess(plans, end, tapes, fee=RULES["fee"], delay=1):
    stats, monthly, daily = simulate(plans, end, tapes, fee, delay, models=MODELS)
    for p, r in zip(plans, monthly):
        r["decisions"] = p["decisions"]
        r["cash"] = max(0.0, 1 - sum(r["revised"].values()))
    result = {
        **check(stats),
        "end": end,
        "start": monthly[0]["entry"],
        "fee": fee,
        "delay": delay,
        "overweight_months": sum(
            any(
                v in {"growth", "direct", "corroborated"}
                for v in p["decisions"].values()
            )
            for p in plans
        ),
        "conflict_months": sum("conflict" in p["decisions"].values() for p in plans),
        "selection": stats["revised"]["cagr"] - stats["cash_only"]["cagr"],
        "decisions": dict(Counter(q for p in plans for q in p["decisions"].values())),
        "vs_equal": contrast(monthly, "equal"),
        "vs_cash": contrast(monthly, "cash_only"),
    }
    return result, stats, monthly, daily


def run(source, out):
    from harness.ab_bridge import bridge

    if out.exists() and any(out.iterdir()):
        raise ValueError("Use a fresh output directory")
    panel, records, tapes, base = inputs(source)
    months = panel["months"]
    end = months[-1]
    out.mkdir(parents=True, exist_ok=True)
    corrected, audit = bridge(records)
    write_json(out / "bridge.json", audit)
    tests = []
    rows = []
    influence = []
    for case, drop in CASES.items():
        plans = plans_for(months, records, tapes, drop)

        def record(test, study, stop=end, *, case=case, **options):
            result, stats, monthly, daily = assess(study, stop, tapes, **options)
            tests.append({"case": case, "test": test, **result})
            for x in stats.values():
                rows.append(
                    {
                        "case": case,
                        "test": test,
                        **x,
                        "excess": x["cagr"] - stats["equal"]["cagr"],
                        "drawdown_improvement": x["mdd"] - stats["equal"]["mdd"],
                    }
                )
            if test in ("base", "bridge", "strict_bridge", "strict"):
                table(out / f"{case}_{test}_holdings.csv", monthly)
                table(out / f"{case}_{test}_nav.csv", daily)
            return stats

        main = record("base", plans)
        original = simulate(
            list(targets(signals(months, records, tapes, drop), records)), end, tapes
        )[0]
        for m in ("equal", "reserve", "priced"):
            for metric in ("cagr", "mdd", "cost"):
                if not isclose(
                    original[m][metric], main[m][metric], abs_tol=1e-11, rel_tol=1e-11
                ):
                    raise ValueError(f"Control changed: {case} {m} {metric}")
        for label, data, strict in [
            ("", records, False),
            ("bridge", corrected, False),
            ("strict", records, True),
            ("strict_bridge", corrected, True),
        ]:
            variant = (
                plans_for(months, data, tapes, drop, strict=strict) if label else plans
            )
            if label:
                record(label, variant)
            if case == "double" and label == "strict_bridge":
                # Restore just this month's cash-matched equal allocation.
                # Recompute the entire path including both adjacent trades.
                for i, p in enumerate(variant):
                    w = p["weights"]
                    if w["revised"] == w["cash_only"]:
                        continue
                    changed = list(variant)
                    changed[i] = {**p, "weights": {**w, "revised": w["cash_only"]}}
                    x = simulate(
                        changed, end, tapes, models=("equal", "cash_only", "revised")
                    )[0]
                    influence.append(
                        {
                            "asof": p["asof"],
                            "decisions": p["decisions"],
                            **check(x),
                            "selection": x["revised"]["cagr"] - x["cash_only"]["cagr"],
                        }
                    )
            prefix = label + "_" if label else ""
            record(prefix + "cost20", variant, fee=0.002)
            record(prefix + "delay2", variant, delay=2)
            if case != "double":
                continue
            for i, day in enumerate(months[:-1]):
                if day[5:7] == "12" and i >= 36:
                    record(prefix + "through_" + day, variant[:i], day)
            for s in sorted({s for p in plans for s in p["pool"]}):
                record(
                    prefix + "omit_" + s,
                    plans_for(months, data, tapes, [*drop, s], strict=strict),
                )
    table(out / "summary.csv", rows)
    table(out / "tests.csv", tests)
    table(out / "influence.csv", influence)
    write_json(
        out / "run.json",
        {
            "version": VERSION,
            "rules": RULES,
            "inputs": sha(source / "study/results.json"),
            "watchlist": base["watchlist"],
            "tests": tests,
            "execution": False,
        },
    )
    return tests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for row in run(args.source, args.out):
        print(
            row["case"],
            row["test"],
            round(100 * row["excess"], 3),
            round(100 * row["drawdown_improvement"], 3),
            row["historical_pass"],
        )


if __name__ == "__main__":
    main()
