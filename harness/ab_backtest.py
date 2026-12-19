"""Rebuild the A+B portfolio and matched risk controls from a frozen leading study."""

import argparse
import csv
from collections import Counter
from math import isclose, prod
from pathlib import Path

from analysis.ab_risk import RULES
from harness.ab_portfolio import align_exposure, replay, signals
from harness.growth_backtest import observed
from harness.leading_backtest import attach
from harness.quarterly_history import quarterly_panel
from harness.risk_attribution import attribute
from harness.risk_statistics import paired_test
from harness.valuation_experiment import read, sha, table, validated_prices
from harness.valuation_history import write_json
from watchlist_utils import load_watchlist


def inputs(source):
    base = read(source / "study/results.json")
    cache = source / "cache"
    panel_path = source / "inputs/panel.json"
    evidence = source / "study/evidence.json"
    cpis = [f for f in (source / "inputs").glob("CPI*.json") if sha(f) == base["cpi"]]
    if (
        sha(panel_path) != base["panel"]
        or sha(evidence) != base["evidence"]
        or len(cpis) != 1
    ):
        raise ValueError("Historical research inputs differ")
    if {f.name: sha(f) for f in sorted(cache.glob("*.json"))} != base["cache"]:
        raise ValueError("Price or SEC archive differs")
    panel = read(panel_path)
    symbols = list(load_watchlist())
    if (
        symbols != base["watchlist"]
        or [r["symbol"] for r in panel["coverage"]] != symbols
    ):
        raise ValueError("Watchlist differs. Rebuild the underlying study first.")
    q = quarterly_panel(
        cache,
        {"rows": [{"symbol": x["symbol"], "day": x["day"]} for x in panel["rows"]]},
    )
    records = attach(observed(panel, read(cpis[0]), q), read(evidence))
    _, tapes = validated_prices(panel, records, cache, cache)
    return panel, records, tapes, base


def verify(source, prior, case, stats):
    if case == "double":
        drop = " + ".join(RULES["exclusions"])
        with (source / "study/concentration.csv").open(encoding="utf-8-sig") as f:
            original = {r["model"]: r for r in csv.DictReader(f) if r["drop"] == drop}
    else:
        label = "independent" if case == "full" else "independent_without_focus"
        original = {r["model"]: r for r in prior["portfolios"] if r["case"] == label}
    for model in ("equal", "growth", "reserve"):
        for field in ("months", "active", "total", "cagr", "mdd"):
            if not isclose(
                stats[model][field],
                float(original[model][field]),
                abs_tol=1e-11,
                rel_tol=1e-11,
            ):
                raise ValueError(f"Unmatched baseline {case} {model} {field}")
    return 3


def summarize(stats, case, model, test="base"):
    x = stats[model]
    equal = stats["equal"]
    return {
        "case": case,
        "test": test,
        **x,
        "equal_cagr": equal["cagr"],
        "equal_mdd": equal["mdd"],
        "excess": x["cagr"] - equal["cagr"],
        "dd_improvement": x["mdd"] - equal["mdd"],
        "beats_both": x["cagr"] > equal["cagr"] + 1e-12
        and x["mdd"] > equal["mdd"] + 1e-12,
    }


def stresses(months, records, tapes, drop, plans, case):
    fee = RULES["fee"]
    split = RULES["test_start"]
    boundary = (
        next((i for i, d in enumerate(months) if d[:7] >= split), len(months)) - 1
    )
    for test, subset, cost, delay, overrides in [
        ("cost20bp", months, 0.002, 1, {}),
        ("delay2", months, fee, 2, {}),
        ("earlier", months[: boundary + 1], fee, 1, {}),
        ("recent", months[boundary:], fee, 1, {}),
        ("active15", months, fee, 1, {"active_share": 0.15}),
        ("active40", months, fee, 1, {"active_share": 0.4}),
        ("trend8", months, fee, 1, {"trend_months": 8}),
        ("trend12", months, fee, 1, {"trend_months": 12}),
        ("ceiling_low", months, fee, 1, {"valuation_floor": 0.4}),
        ("ceiling_high", months, fee, 1, {"valuation_floor": 0.6}),
    ]:
        if len(subset) < 2 or (
            test in ("earlier", "recent") and not 0 < boundary < len(months) - 1
        ):
            continue
        use = (
            plans
            if not overrides and subset == months
            else signals(subset, records, tapes, drop, {**RULES, **overrides})
        )
        stats, _, _, _ = replay(use, subset[-1], tapes, cost, delay, False)
        yield from (summarize(stats, case, k, test) for k in stats)


def annual(monthly, case, keys):
    for year in sorted({row["entry"][:4] for row in monthly}):
        rows = [r for r in monthly if r["entry"][:4] == year]
        for model in keys:
            gain = prod(1 + x[model + "_return"] for x in rows) - 1
            benchmark = prod(1 + x["equal_return"] for x in rows) - 1
            yield {
                "case": case,
                "year": year,
                "model": model,
                "months": len(rows),
                "active": sum(sum(x[model].values()) > 0 for x in rows),
                "equal_active": sum(bool(x["equal"]) for x in rows),
                "return": gain,
                "equal": benchmark,
                "delta": gain - benchmark,
            }


def walk_forward(plans, tapes, rules=RULES):
    """At December close select using only the prior three years' daily paths.

    Settle the training window at the decision close, not the unknown next open.
    The chosen rule is fixed for the next calendar year's monthly rebalances.
    """
    current = "equal"
    lookback = rules["training_months"]
    methods = [*rules["tests"], *rules["exploratory"], *rules["combined"]]
    output = []
    decisions = []
    for index, p in enumerate(plans):
        if p["asof"][5:7] == "12":
            current = "equal"
            window = plans[max(0, index - lookback) : index]
            active = sum(bool(x["weights"]["equal"]) for x in window)
            decision = {"asof": p["asof"], "months": len(window), "active": active}
            if len(window) == lookback and active >= rules["training_active"]:
                training = [
                    {**q, "weights": {k: q["weights"][k] for k in ["equal", *methods]}}
                    for q in window
                ]
                stats, _, _, _ = replay(
                    training, p["asof"], tapes, fee=rules["fee"], detail=False
                )
                ok = [
                    k for k in methods if summarize(stats, "training", k)["beats_both"]
                ]
                if ok:
                    current = max(ok, key=lambda k: stats[k]["cagr"])
                decision.update(
                    candidates=ok,
                    training_cagr=stats[current]["cagr"],
                    training_mdd=stats[current]["mdd"],
                    equal_cagr=stats["equal"]["cagr"],
                    equal_mdd=stats["equal"]["mdd"],
                )
            decisions.append({**decision, "choice": current})
        output.append(
            {
                **p,
                "rule": current,
                "weights": {**p["weights"], "walk": p["weights"][current]},
            }
        )
    return output, decisions


def detailed(out, case, plans, end, tapes):
    with_walk, decisions = walk_forward(plans, tapes)
    table(out / (case + "_decisions.csv"), decisions)
    expanded = align_exposure(with_walk, RULES["matched"])
    stats, monthly, nav, ledger = replay(expanded, end, tapes)
    reports = []
    causes = []
    for k, s in stats.items():
        reports.append(summarize(stats, case, k))
        if k in (
            "equal",
            "growth",
            "reserve",
            "walk",
            *RULES["tests"],
            *RULES["exploratory"],
            *RULES["combined"],
        ):
            for period, ref in [("own", s), ("old", stats["reserve"])]:
                parts = attribute(nav, ledger, k, ref["peak"], ref["trough"])
                causes.extend(
                    {
                        "case": case,
                        "model": k,
                        "episode": period,
                        "peak": ref["peak"],
                        "trough": ref["trough"],
                        **x,
                    }
                    for x in parts
                )
            if k != "equal":
                deltas = [r[k + "_return"] - r["equal_return"] for r in monthly]
                reports[-1].update(
                    changed=sum(
                        any(
                            abs(r[k].get(t, 0) - r["equal"].get(t, 0)) > 1e-12
                            for t in r["pool"]
                        )
                        for r in monthly
                    ),
                    wins=sum(x > 1e-12 for x in deltas),
                    losses=sum(x < -1e-12 for x in deltas),
                    **paired_test(
                        [r[k + "_return"] for r in monthly],
                        [r["equal_return"] for r in monthly],
                        block=min(12, len(monthly)),
                    ),
                )
            matched = stats.get("equal_" + k)
            fixed = stats.get("fixed_" + k)
            if matched:
                paired = paired_test(
                    [r[k + "_return"] for r in monthly],
                    [r["equal_" + k + "_return"] for r in monthly],
                    block=min(12, len(monthly)),
                )
                reports[-1].update(
                    matched_cagr=matched["cagr"],
                    matched_mdd=matched["mdd"],
                    matched_p05=paired["p05"],
                    matched_p95=paired["p95"],
                )
            if fixed:
                reports[-1].update(fixed_cagr=fixed["cagr"], fixed_mdd=fixed["mdd"])
    table(out / (case + "_nav.csv"), nav)
    table(out / (case + "_holdings.csv"), monthly)
    return stats, reports, causes, list(annual(monthly, case, stats))


def run(source, out):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Use an empty study directory")
    panel, records, tapes, prior = inputs(source)
    months = panel["months"]
    excluded = tuple(RULES["exclusions"])
    if excluded[0] != prior["focus"] or not all(
        any(x["symbol"] == s and x["new"] for x in records) for s in excluded
    ):
        raise ValueError("Unexpected prior focal companies")
    out.mkdir(parents=True, exist_ok=True)
    summary = []
    periods = []
    causes = []
    sensitivity = []
    separate = []
    checks = 0
    pools = {}
    for case, drop in [
        ("double", excluded),
        ("full", ()),
        ("without_nvda", excluded[:1]),
    ]:
        plans = signals(months, records, tapes, drop)
        pools[case] = dict(Counter(len(p["pool"]) for p in plans))
        stats, rows, attribution, by_year = detailed(
            out, case, plans, months[-1], tapes
        )
        checks += verify(source, prior, case, stats)
        summary.extend(rows)
        causes.extend(attribution)
        periods.extend(by_year)
        if case == "double":
            members = sorted({s for p in plans for s in p["pool"]})
            for sym in members:
                reduced = signals(months, records, tapes, (*drop, sym))
                result, _, _, _ = replay(reduced, months[-1], tapes, detail=False)
                separate.extend(summarize(result, case, k, sym) for k in result)
        if case != "without_nvda":
            sensitivity.extend(stresses(months, records, tapes, drop, plans, case))
    cover = []
    for row in panel["coverage"]:
        symbol = row["symbol"]
        valid = [x for x in records if x["symbol"] == symbol and x["day"] < months[-1]]
        eligible = sum(bool(x["new"]) for x in valid)
        cover.append(
            {
                "symbol": symbol,
                "months": len(valid),
                "eligible": eligible,
                "excluded": symbol in excluded,
                "double": 0 if symbol in excluded else eligible,
                "note": "双剔除"
                if symbol in excluded
                else (row["reason"] or ("可入池" if eligible else "缺可用估值")),
            }
        )
    table(out / "coverage.csv", cover)
    table(out / "performance.csv", summary)
    table(out / "attribution.csv", causes)
    table(out / "annual.csv", periods)
    table(out / "sensitivity.csv", sensitivity)
    table(out / "leave_one_out.csv", separate)
    write_json(
        out / "results.json",
        {
            "rules": RULES,
            "prior": sha(source / "study/results.json"),
            "checks": checks,
            "pools": pools,
            "performance": summary,
            "outputs": {f.name: sha(f) for f in sorted(out.glob("*.csv"))},
        },
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for s in run(args.source, args.out):
        if s["case"] == "double":
            print(
                s["model"], f"{s['cagr']:.2%}", f"{s['mdd']:.2%}", f"{s['excess']:+.2%}"
            )
