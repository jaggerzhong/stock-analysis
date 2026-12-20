"""Frozen research replay. Market snapshots and analyst tables are never trade labels."""

import argparse
import json
from collections import Counter
from math import fsum, isclose
from pathlib import Path
from statistics import mean

from analysis.v26_risk import allocate
from analysis.v27_balances import supplement
from analysis.v27_model import scores, study, transfer
from analysis.v27_risk import budget
from harness.ab_turnover import simulate
from harness.v2_backtest import CASES, _csv, _validate_inputs
from harness.v2_duration import stats
from harness.v2_history import History
from harness.v24_replay import read
from harness.v25_replay import END, START, compare
from harness.v26_replay import contribution, selection_outcomes
from harness.v27_outcomes import evaluate
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

REF = Path(__file__).resolve().parents[1] / "references"


def signal(h, s, d, guides):
    data = supplement(h, h.inputs(s, d))
    x = study(data, h.price(s, d), guides)
    evidence = data["context"].get("balance_evidence")
    return {**x, "balance_evidence": evidence} if evidence else x


def weekly(h, previous, guides):
    rows = []
    for x in previous["weekly"]["rows"]:
        s, d = x["symbol"], x["asof"]
        r = signal(h, s, d, guides)
        if d >= x["published"][:10] or not isclose(
            r["price"], x["close"], abs_tol=0.011
        ):
            raise ValueError("Mismatched external comparison")
        rows.append(
            {
                **x,
                "v27": r.get("base", {}).get("value"),
                "up27": r.get("upper", {}).get("value"),
                "reason": r["status"],
            }
        )
    keys = ("pe25", "dcf25", "base5", "upper5", "v27", "up27", "close")
    common = [x for x in rows if all(x[k] for k in keys)]
    groups = {"matched": common}
    for s in sorted({x["symbol"] for x in rows}):
        groups[s] = [x for x in common if x["symbol"] == s]
    return {
        "rows": rows,
        "summary": {s: {k: stats(sub, k) for k in keys} for s, sub in groups.items()},
    }


def measures(info, signals):
    priced = [x for x in signals if x["status"] == "ok"]
    overweight = [x for x in signals if x["weight"] > x["equal"] + 1e-10]
    return {
        "stocks": len(signals),
        "priced": sum(x["status"] == "ok" for x in signals),
        "eligible": sum(x["active"] for x in signals),
        "with_guidance": sum(
            x["active"] and bool(x.get("guide_count")) for x in signals
        ),
        "above_base": sum(x["price"] > x["base"]["value"] for x in priced),
        "above_upper": sum(x["price"] > x["upper"]["value"] for x in priced),
        "stress_above_base": sum(
            x["stress"]["value"] > x["base"]["value"] for x in priced
        ),
        "overweight_count": len(overweight),
        "overweight_above_upper": sum(
            x["price"] > x["upper"]["value"] for x in overweight
        ),
        "recovered": sum(bool(x.get("balance_evidence")) for x in signals),
        "months": len(info),
        "tilted": sum(x["active_share"] > 1e-8 for x in info),
        "mean_active_share": mean(x["active_share"] for x in info),
        "max_active_share": max(x["active_share"] for x in info),
        "max_weight": max(x["max_weight"] for x in info),
        "max_te": max(x["tracking_error"] for x in info),
        "inherited_months": sum(bool(x["inherited"]) for x in info),
        "max_variance_share": max(x["max_variance_share"] for x in info),
        "max_legacy_variance": max(
            max(x["equal_variance_share"].values()) for x in info
        ),
        "overweight_missing": sum(
            not x["active"] and x["weight"] > x["equal"] + 1e-10 for x in signals
        ),
    }


def replay(source, h, tapes, guides, prev):
    sessions = sorted(tapes["SPY.US"])
    frozen = {
        k: {x["asof"]: x for x in _csv(source / "portfolio" / (k + "_monthly.csv"))}
        for k in CASES
    }
    inputs = {}
    cache = {}

    def plan(case, d, stub):
        key = case, d
        if key in cache:
            return cache[key]
        pool = sorted(set(h.symbols) - set(CASES[case]))
        pool = [s for s in pool if h.price(s, d) is not None]
        rows = []
        for s in pool:
            if (s, d) not in inputs:
                inputs[s, d] = signal(h, s, d, guides)
            rows.append(inputs[s, d])
        ranked = scores(rows)
        raw = transfer(ranked)
        w, risk = budget(rows, tapes, sessions, d)
        alt, limits = budget(rows, tapes, sessions, d, relative=True)
        risk["ranked_share"] = limits["active_share"]
        guarded, controls = budget(rows, tapes, sessions, d, guard=True)
        risk["guarded_share"] = controls["active_share"]
        legacy, strict = allocate(raw, tapes, sessions, d)
        equal = dict.fromkeys(pool, 1 / len(pool))
        model = {
            "watchlist": equal,
            "delivery": transfer(ranked, "quality"),
            "expectation": transfer(ranked, "growth"),
            "unconstrained": raw,
            "v27": w,
            "ranked": alt,
            "guarded": guarded,
            "ranked_raw": transfer(scores(rows, relative=True)),
            "absolute": legacy,
            "same_strict": dict.fromkeys(pool, strict["gross"] / len(pool)),
        }
        if not stub:
            base = frozen[case][d]
            if sorted(json.loads(base["watchlist"])) != pool:
                raise ValueError("Changed historical pool")
            model["v1"] = json.loads(base["previous"])
            model["v1_gross_equal"] = dict.fromkeys(
                pool, fsum(model["v1"].values()) / len(pool)
            )
        out = [
            {
                **r,
                "guarded_weight": guarded[r["symbol"]],
                "ranked_weight": alt[r["symbol"]],
                "weight": w[r["symbol"]],
                "equal": equal[r["symbol"]],
                "score": ranked[r["symbol"]]["combined"],
                "rank": ranked[r["symbol"]]["rank"],
                "rc": risk["variance_share"][r["symbol"]],
            }
            for r in rows
        ]
        cache[key] = (
            {"asof": d, "pool": pool, "qualified": [], "weights": model},
            risk,
            out,
        )
        return cache[key]

    def one(k, case="full", start=START, end=END, bps=5, stub=False):
        plans, info, signals = [], [], []
        for d in h.months:
            if not start <= d < end:
                continue
            row, risk, obs = plan(case, d, stub)
            plans.append(row)
            info.append(risk)
            signals.extend(obs)
        summary, monthly, daily = simulate(
            plans, end, tapes, bps / 10000, 1, models=tuple(plans[0]["weights"])
        )
        if not stub:
            old = prev["tests"][k]["models"]
            for key in ("watchlist", "v1"):
                if key in old and any(
                    not isclose(
                        summary[key][q], old[key][q], rel_tol=1e-10, abs_tol=1e-10
                    )
                    for q in ("final", "mdd")
                ):
                    raise ValueError(f"Baseline mismatch {k}/{key}")
            for name in ("core", "v26", "v25", "v24"):
                if name in old:
                    summary[name] = dict(old[name])
        bench = summary["watchlist"]
        for name, x in summary.items():
            x.pop("days_above_cap", None)
            x["return"] = x["final"] - 1
            if stub:
                for key in ("cagr", "annual_gross_notional", "months", "active"):
                    x.pop(key, None)
            else:
                x.update(
                    excess=x["cagr"] - bench["cagr"], saved=x["mdd"] - bench["mdd"]
                )
                x["pass"] = x["excess"] > 0 and x["saved"] > 0
        meta = {
            "start": daily[0]["day"],
            "end": end,
            "sessions": len(daily),
            "fee": bps,
            "models": summary,
            "evidence": measures(info, signals),
        }
        if not stub:
            meta["paired"] = compare(daily, "v27")
            meta["ranked_paired"] = compare(daily, "ranked")
            meta["guarded_paired"] = compare(daily, "guarded")
        return meta, monthly, daily, info, signals

    main, monthly, daily, risk, signals = one("main")
    if len(daily) != len(prev["daily"]):
        raise ValueError("V2.6 replay length changed")
    for a, b in zip(daily, prev["daily"]):
        if a["day"] != b["day"] or any(
            not isclose(a[k], b[k], rel_tol=1e-10) for k in ("watchlist", "v1")
        ):
            raise ValueError("Control not reproduced")
        a.update({k: b[k] for k in ("v26", "core", "v25", "v24")})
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
        k: contribution(monthly, k, tapes, END, 0.0005, main["models"][k]["final"])
        for k in ("watchlist", "v1", "v27", "absolute")
    }
    # Never pass realized returns or the external forecast table to plan().
    observed = []
    for x in signals:
        change = x["weight"] - x["equal"]
        group = "neutral" if x["active"] else "unavailable"
        if change > 1e-10:
            group = (
                "over_above_upper"
                if x["price"] > x["upper"]["value"]
                else "over_inside"
            )
        elif change < -1e-10:
            group = "under"
        observed.append({"asof": x["day"], "symbol": x["symbol"], "state": group})
    return {
        "tests": tests,
        "daily": daily,
        "monthly": monthly,
        "signals": signals,
        "risk": risk,
        "pnl": pnl,
        "outcomes63": selection_outcomes(observed, tapes, sessions, END),
        "reasons": dict(Counter(x["status"] for x in signals)),
    }


def run(source, inputs, out):
    files = read(inputs / "lock.json")
    for name, digest in files.items():
        path = (
            (REF / name[4:])
            if name.startswith("ref/")
            else (source / name if name.startswith("portfolio/") else inputs / name)
        )
        if sha(path) != digest:
            raise ValueError("Changed evidence " + name)
    prev = read(inputs / "v26.json")
    guides = read(REF / "v25-guidance.json")
    _, _, tapes = _validate_inputs(source)
    h = History(source)
    result = replay(source, h, tapes, guides, prev)
    result.update(
        version="2.7",
        execution=False,
        actionable=False,
        weekly=weekly(h, prev, guides),
        fundamentals=evaluate(h, guides),
    )
    write_json(out / "results.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "inputs", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    result = run(**vars(p.parse_args()))
    for k, x in result["tests"].items():
        print(
            k,
            *[
                f"{s} {x['models'][s].get('cagr', x['models'][s]['return']):.3%} {x['models'][s]['mdd']:.3%}"
                for s in ("watchlist", "v27", "ranked", "guarded", "absolute")
            ],
        )


if __name__ == "__main__":
    main()
