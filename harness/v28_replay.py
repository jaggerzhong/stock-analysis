"""Compare the V2.8 candidate with frozen daily paths. Never authorize trades."""

import argparse
import json
from collections import Counter
from math import isclose
from pathlib import Path
from statistics import mean

from analysis.v27_balances import supplement
from analysis.v27_model import study as previous
from analysis.v27_risk import budget as old_budget
from analysis.v28_model import challenger, study
from analysis.v28_risk import budget
from harness.ab_turnover import simulate
from harness.v2_backtest import CASES, _csv, _validate_inputs
from harness.v2_duration import stats
from harness.v2_history import History
from harness.v24_replay import read
from harness.v25_replay import END, START, compare
from harness.v26_replay import contribution
from harness.v28_annual import extract
from harness.v28_outcomes import evaluate
from harness.v28_seasons import evaluate as seasons
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

REF = Path(__file__).resolve().parents[1] / "references"
CONTROLS = ("v1", "v27", "watchlist")


def verify(source, inputs):
    files = read(inputs / "lock.json")
    paths = {"ref": REF, "source": source, "input": inputs}
    required = {
        "input/v27.json",
        "ref/v25-guidance.json",
        "ref/v28-annual.json",
        "ref/watchlist.json",
        *("source/portfolio/" + k + "_monthly.csv" for k in CASES),
    }
    if not required.issubset(files):
        raise ValueError("Incomplete evidence manifest")
    for name, digest in files.items():
        prefix, rel = name.split("/", 1)
        if sha(paths[prefix] / rel) != digest:
            raise ValueError("Changed input " + name)
    if extract(source) != read(REF / "v28-annual.json"):
        raise ValueError("Annual history no longer matches frozen SEC documents")
    return _validate_inputs(source)[2]


def _vintage(h, s, d, guides):
    x = supplement(h, h.inputs(s, d))
    price = h.price(s, d)
    return (
        previous(x, price, guides),
        study(x, price, guides),
        challenger(x, price, guides),
    )


def _check_daily(a, b):
    if len(a) != len(b):
        raise ValueError("Historical window changed")
    for new, old in zip(a, b):
        if new["day"] != old["day"] or any(
            not isclose(new[k], old[k], rel_tol=1e-11) for k in CONTROLS
        ):
            raise ValueError("Control path differs on " + new["day"])


def _score(test, prev, summary, days, stub):
    if not stub:
        control = prev["tests"][test]["models"]
        for k in CONTROLS:
            for name in ("final", "mdd", "cagr"):
                if not isclose(
                    control[k][name], summary[k][name], rel_tol=1e-10, abs_tol=1e-12
                ):
                    raise ValueError(f"Changed {test}/{k}/{name}")
    for v in summary.values():
        v["return"] = v["final"] - 1
        v.pop("days_above_cap", None)
        if stub:
            for k in ("cagr", "annual_gross_notional", "months", "active"):
                v.pop(k, None)
        else:
            equal = summary["watchlist"]
            v["excess"] = v["cagr"] - equal["cagr"]
            v["saved"] = v["mdd"] - equal["mdd"]
            v["pass"] = v["excess"] > 1e-10 and v["saved"] > 1e-10
    return {} if stub else compare(days, "v28")


def _portfolio(rows, old, tapes, sessions, d):
    # Four counterfactuals isolate the forecast, risk rules, and cash effect.
    full = 1 / len(rows)
    w, risks = budget(rows, tapes, sessions, d)
    gross = risks["gross"]
    return {
        "watchlist": dict.fromkeys(w, full),
        "v27": old_budget(old, tapes, sessions, d)[0],
        "forecast_only": old_budget(rows, tapes, sessions, d)[0],
        "allocation_only": budget(old, tapes, sessions, d)[0],
        "same_exposure": dict.fromkeys(w, full * gross),
        "no_cash": {s: v / gross for s, v in w.items()},
        "v28": w,
    }, risks


def smooth_exposure(risk):
    """Post-hoc sensitivity. No threshold search and no change to the primary."""
    breadth = risk["breadth"]
    if not 0 <= breadth <= 1:
        raise ValueError("Invalid equity participation")
    return 1 - 0.10 * max(0.0, 1 - breadth / 0.40) if risk["defensive"] else 1.0


def replay(source, h, tapes, guides, prev):
    sessions = sorted(tapes["SPY.US"])
    frozen = {
        k: {x["asof"]: x for x in _csv(source / "portfolio" / (k + "_monthly.csv"))}
        for k in CASES
    }
    observations = {}
    cache = {}

    def plan(case, d, stub):
        key = case, d, stub
        if key in cache:
            return cache[key]
        pool = sorted(
            s for s in h.symbols if s not in CASES[case] and h.price(s, d) is not None
        )
        for s in pool:
            if (s, d) not in observations:
                observations[s, d] = _vintage(h, s, d, guides)
        old, rows, sensitivity = zip(*(observations[s, d] for s in pool))
        weights, risk = _portfolio(rows, old, tapes, sessions, d)
        weights["v28b"] = budget(sensitivity, tapes, sessions, d)[0]
        risk["smooth_gross"] = smooth_exposure(risk)
        weights["smooth"] = {
            s: w * risk["smooth_gross"] for s, w in weights["no_cash"].items()
        }
        if case != "full":
            # Attribution only. The counterfactual keeps the old market clock.
            full = plan("full", d, stub)[1]
            risk["full_breadth"] = full["breadth"]
            risk["full_gross"] = full["gross"]
            weights["fixed_clock"] = {
                s: w * full["gross"] for s, w in weights["no_cash"].items()
            }
        if not stub:
            base = frozen[case][d]
            if sorted(json.loads(base["watchlist"])) != pool:
                raise ValueError("Mismatched investable pool")
            weights["v1"] = json.loads(base["previous"])
            if not set(weights["v1"]) <= set(pool):
                raise ValueError("V1 holds an ineligible issuer")
        signals = [
            {
                **x,
                "weight": weights["v28"][s],
                "weight_b": weights["v28b"][s],
                "v27_weight": weights["v27"][s],
                "equal": weights["watchlist"][s],
                "same_exposure": weights["same_exposure"][s],
                "signal": risk["signals"][s],
                "v27_value": prior.get("base", {}).get("value"),
                "v27_growth": prior.get("base", {}).get("growth"),
            }
            for s, x, prior in zip(pool, rows, old)
        ]
        cache[key] = (
            {"asof": d, "pool": pool, "qualified": [], "weights": weights},
            risk,
            signals,
        )
        return cache[key]

    def one(test, case="full", start=START, end=END, bps=5, stub=False):
        plans, info, records = zip(
            *(plan(case, d, stub) for d in h.months if start <= d < end)
        )
        signals = [x for group in records for x in group]
        summary, monthly, daily = simulate(
            plans, end, tapes, bps / 10000, 1, models=tuple(plans[0]["weights"])
        )
        paired = _score(test, prev, summary, daily, stub)
        evidence = {
            "stocks": len(signals),
            "priced": sum(x["status"] == "ok" for x in signals),
            "active": sum(x["active"] for x in signals),
            "modes": dict(Counter(x["drivers"]["mode"] for x in signals)),
            "defensive": sum(x["defensive"] for x in info),
            "gross": mean(x["gross"] for x in info),
            "active_share": mean(x["active_share"] for x in info),
            "tilted": sum(x["active_share"] > 1e-10 for x in info),
            "max_te": max(x["tracking_error"] for x in info),
            "max_risk": max(x["max_variance_share"] for x in info),
            "inherited": sum(bool(x["inherited"]) for x in info),
            "overweight_missing": sum(
                not x["active"] and x["weight"] > x["same_exposure"] + 1e-10
                for x in signals
            ),
        }
        if evidence["overweight_missing"]:
            raise ValueError("Missing issuer overweight")
        return (
            {
                "start": daily[0]["day"],
                "end": end,
                "fee": bps,
                "sessions": len(daily),
                "evidence": evidence,
                "models": summary,
                "paired": paired,
                "breadth_changes": [
                    {
                        k: item[k]
                        for k in (
                            "day",
                            "breadth",
                            "full_breadth",
                            "gross",
                            "full_gross",
                            "smooth_gross",
                        )
                    }
                    for item in info
                    if item.get("full_gross", item["gross"]) != item["gross"]
                ],
            },
            monthly,
            daily,
            info,
            signals,
        )

    main, monthly, daily, risk, signals = one("main")
    _check_daily(daily, prev["daily"])
    tests = {"main": main}
    for k, params in {
        "20bp": {"bps": 20},
        "no_sndk": {"case": "no_sndk"},
        "no_leaders": {"case": "no_leaders"},
        "2025": {"end": "2025-12-31"},
        "2026": {"start": "2025-12-31"},
        "early": {"start": h.months[0], "end": "2024-12-31"},
        "long": {"start": h.months[0]},
        "extension": {"start": END, "end": h.end, "stub": True},
    }.items():
        tests[k] = one(k, **params)[0]
    pnl = {
        name: contribution(
            monthly, name, tapes, END, 0.0005, main["models"][name]["final"]
        )
        for name in (*CONTROLS, "v28")
    }
    return {
        "tests": tests,
        "daily": daily,
        "monthly": monthly,
        "risk": list(risk),
        "signals": signals,
        "pnl": pnl,
    }


def weekly(h, prev, guides):
    rows = []
    for row in prev["weekly"]["rows"]:
        old, new, alt = _vintage(h, row["symbol"], row["asof"], guides)
        if (
            old.get("base", {}).get("value") != row["v27"]
            or row["asof"] >= row["published"][:10]
        ):
            raise ValueError("Weekly table control changed")
        rows.append(
            {
                **row,
                "v28": new.get("base", {}).get("value"),
                "up28": new.get("upper", {}).get("value"),
                "v28b": alt.get("base", {}).get("value"),
            }
        )
    keys = ("pe25", "v27", "v28", "up27", "up28", "v28b", "close")
    common = [x for x in rows if all(x[k] for k in keys)]
    return {"rows": rows, "summary": {k: stats(common, k) for k in keys}}


def assess(tests, summary):
    def improved(v):
        return v["n"] > 0 and all(
            v["v28"][k]["median_abs"] < v["v27"][k]["median_abs"]
            for k in ("sales", "margin")
        )

    checks = {
        "forecast_pass": all(
            improved(summary[n]["matched"]) and not summary[n]["v27_only"]
            for n in ("3", "5")
        ),
        "main_pass": tests["main"]["models"]["v28"]["pass"],
        "robust": all(
            v["models"]["v28"]["pass"] for k, v in tests.items() if k != "extension"
        ),
    }
    # All periods belong to the previously studied panel. Passing can promote
    # the candidate to a prospective comparison, never retroactively make it blind.
    return {
        **checks,
        "stage": "forward_validation" if all(checks.values()) else "research",
        "evidence": "reused_history",
    }


def run(source, inputs, out):
    tapes = verify(source, inputs)
    h = History(source)
    prev = read(inputs / "v27.json")
    guides = read(REF / "v25-guidance.json")
    result = replay(source, h, tapes, guides, prev)
    fundamentals = evaluate(h, guides, prev["fundamentals"])
    result.update(
        version="2.8",
        execution=False,
        actionable=False,
        fundamentals=fundamentals,
        sensitivity=evaluate(h, guides, prev["fundamentals"], forecast=challenger),
        seasons={
            "primary": seasons(h, guides, study),
            "sensitivity": seasons(h, guides, challenger),
        },
        assessment=assess(result["tests"], fundamentals["summary"]),
        weekly=weekly(h, prev, guides),
    )
    write_json(out / "results.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "inputs", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    r = run(**vars(p.parse_args()))
    print(r["assessment"])
    for k, x in r["tests"].items():
        print(
            k,
            *[
                f"{s} {v.get('cagr', v['return']):.3%}/{v['mdd']:.3%}"
                for s, v in x["models"].items()
                if s in (*CONTROLS, "v28")
            ],
        )


if __name__ == "__main__":
    main()
