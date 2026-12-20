"""Point-in-time V2.6 replay with isolated current research and outcome panels."""

import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from math import fsum, isclose
from pathlib import Path
from statistics import mean

from analysis.v26_margins import current_bridges
from analysis.v26_risk import allocate
from analysis.v26_selection import assess, target
from harness.ab_turnover import simulate, trade
from harness.v2_backtest import CASES, _validate_inputs
from harness.v2_duration import stats
from harness.v2_history import History
from harness.v24_replay import holding, read
from harness.v25_replay import END, START, compare
from harness.v26_current import current_data
from harness.v26_diagnostics import calibration, relative
from harness.v26_outcomes import evaluate
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

REF = Path(__file__).resolve().parents[1] / "references"


def make_weights(rows, tapes, sessions, day):
    equal = {x["symbol"]: 1.0 / len(rows) for x in rows}
    exploratory, ranks = relative(rows)
    ranked, detail = allocate(exploratory, tapes, sessions, day)
    joint = target(rows)
    result, info = allocate(joint, tapes, sessions, day)
    only, _ = allocate(equal, tapes, sessions, day)
    info["relative_ranks"] = ranks
    w = {
        "relative": exploratory,
        "relative_risk": ranked,
        "relative_same": {s: x * detail["gross"] for s, x in equal.items()},
        "watchlist": equal,
        "execution_only": target(rows, "delivery_signal"),
        "growth_only": target(rows, "growth_signal"),
        "combined": joint,
        "risk_only": only,
        "v26": result,
        "same": {s: x * info["gross"] for s, x in equal.items()},
    }
    if not isclose(fsum(result.values()), fsum(w["same"].values()), abs_tol=1e-9):
        raise ArithmeticError("Gross exposure mismatch")
    return w, info


def annotate(rows, w, info):
    return [
        {
            **x,
            "selected": w["combined"][x["symbol"]],
            "relative_rank": info["relative_ranks"][x["symbol"]],
            "relative_target": w["relative_risk"][x["symbol"]],
            "target": w["v26"][x["symbol"]],
            "risk_share": info["risk_contribution"][x["symbol"]],
        }
        for x in rows
    ]


def selection_outcomes(rows, tapes, sessions, end):
    """Future returns are joined after all allocations have been computed."""
    groups = defaultdict(list)
    for x in rows:
        s = x["symbol"]
        k = bisect_right(sessions, x["asof"])
        path = holding(tapes[s], sessions, k, 63)
        if not path or path["exit"] > end:
            continue
        g = x["state"]
        groups[g].append(path)
        groups["all"].append(path)
    return {
        k: {
            "n": len(v),
            "mean_63": mean(x["return"] for x in v),
            "win_share": mean(x["return"] > 0 for x in v),
            "mean_dd": mean(x["mdd"] for x in v),
        }
        for k, v in groups.items()
    }


def contribution(monthly, model, tapes, end, fee, final):
    """Mark units from each open to the next open or final close, net of fees."""
    cash = 1.0
    held = {}
    pnl = defaultdict(float)
    for i, row in enumerate(monthly):
        cash, post, _, cost = trade(cash, held, row[model], fee)
        pnl["fees"] -= cost
        last = i == len(monthly) - 1
        day = end if last else monthly[i + 1]["entry"]
        held = {}
        for s, v in post.items():
            held[s] = v * tapes[s][day][int(last)] / tapes[s][row["entry"]][0]
            pnl[s] += held[s] - v
    pnl["fees"] -= fsum(held.values()) * fee
    if not isclose(fsum(pnl.values()), final - 1, abs_tol=1e-10):
        raise ArithmeticError("Return attribution does not reconcile")
    return dict(pnl)


def replay(h, tapes, guides, old):
    sessions = sorted(tapes["SPY.US"])
    assessment = {}
    cache = {}

    def one(start=START, end=END, drop=(), fee=5):
        plans = []
        risk = []
        signals = []
        for d in h.months:
            if not start <= d < end:
                continue
            key = (d, tuple(drop))
            if key not in cache:
                entries = []
                for s in sorted(set(h.symbols) - set(drop)):
                    close = h.price(s, d)
                    if close is None:
                        continue
                    if (s, d) not in assessment:
                        assessment[s, d] = assess(h.inputs(s, d), close, guides)
                    entries.append(assessment[s, d])
                weights, info = make_weights(entries, tapes, sessions, d)
                cache[key] = (
                    {
                        "asof": d,
                        "pool": [x["symbol"] for x in entries],
                        "weights": weights,
                        "qualified": [],
                    },
                    info,
                    annotate(entries, weights, info),
                )
            plan, info, observations = cache[key]
            plans.append(plan)
            risk.append(info)
            signals.extend(observations)
        models = tuple(plans[0]["weights"])
        scores, monthly, daily = simulate(
            plans, end, tapes, fee / 10000, 1, models=models
        )
        benchmark = scores["watchlist"]
        for v in scores.values():
            v.pop("days_above_cap", None)
            v.update(
                excess=v["cagr"] - benchmark["cagr"], saved=v["mdd"] - benchmark["mdd"]
            )
            v["pass"] = v["excess"] > 0 and v["saved"] > 0
        checks = {
            "months": len(risk),
            "invested": mean(x["gross"] for x in risk),
            "max_name": max(x["max_weight"] for x in risk),
            "max_contribution": max(x["max_risk_contribution"] for x in risk),
            "max_group": max(max(x["sector_weights"].values()) for x in risk),
            "cluster_months": sum(bool(x["clusters"]) for x in risk),
            "short_months": sum(bool(x["short_history"]) for x in risk),
            "fallback": sum(x["parity_fallback"] for x in risk),
            "covered": sum(x["model"]["status"] == "ok" for x in signals),
            "signals": len(signals),
        }
        return (
            {
                "models": scores,
                "limits": checks,
                "start": daily[0]["day"],
                "end": end,
                "cost_bp": fee,
                "paired": compare(daily, "v26"),
            },
            monthly,
            daily,
            signals,
            risk,
        )

    primary, monthly, daily, signals, risk = one()
    for x, y in zip(daily, old["daily"]):
        if x["day"] != y["day"] or not isclose(
            x["watchlist"], y["watchlist"], rel_tol=1e-11
        ):
            raise ValueError("Different comparison pools")
        x.update(v25=y["dynamic"], core=y["core"], v24=y["combined"], v1=y["previous"])
    if len(daily) != len(old["daily"]):
        raise ValueError("Different benchmark windows")
    tests = {"main": primary}
    for k, params in {
        "20bp": {"fee": 20},
        "2025": {"end": "2025-12-31"},
        "2026": {"start": "2025-12-31"},
        "early": {"start": h.months[0], "end": "2024-12-31"},
        "long": {"start": h.months[0]},
        "no_sndk": {"drop": CASES["no_sndk"]},
        "no_leaders": {"drop": CASES["no_leaders"]},
    }.items():
        tests[k] = one(**params)[0]
    for k, x in tests.items():
        comp = old["stress"][k]["models"]
        if any(
            not isclose(
                x["models"]["watchlist"][j], comp["watchlist"][j], rel_tol=1e-10
            )
            for j in ("final", "mdd")
        ):
            raise ValueError("Stress benchmark changed")
        for label, name in (
            ("v25", "dynamic"),
            ("core", "core"),
            ("v1", "previous"),
            ("v24", "combined"),
        ):
            if name in comp:
                x["models"][label] = comp[name]
    return {
        "tests": tests,
        "contribution": {
            k: contribution(
                monthly, k, tapes, END, 0.0005, primary["models"][k]["final"]
            )
            for k in ("v26", "same", "combined", "watchlist", "execution_only")
        },
        "monthly": monthly,
        "daily": daily,
        "signals": signals,
        "limits": risk,
        "states": dict(Counter(x["state"] for x in signals)),
        "outcomes63": selection_outcomes(signals, tapes, sessions, END),
    }


def external(history, old, guides):
    panel = []
    for r in old["weekly"]["rows"]:
        s, d = r["symbol"], r["asof"]
        if not isclose(history.price(s, d), r["close"], abs_tol=0.011):
            raise ValueError("Unreconciled weekly price")
        q = assess(history.inputs(s, d), r["close"], guides)["model"]
        paths = q["horizons"]
        panel.append(
            {
                k: r[k]
                for k in (
                    "symbol",
                    "url",
                    "asof",
                    "published",
                    "z",
                    "z_band",
                    "pe25",
                    "dcf25",
                    "close",
                )
            }
            | {"status": q["status"]}
            | {
                v + n: paths.get(n, {}).get(v + "_value")
                for n in ("3", "5")
                for v in ("base", "upper")
            }
        )
    samples = {
        k: [x for x in panel if (s is None or x["symbol"] == s) and x["base5"]]
        for k, s in [
            ("all", None),
            *((s, s) for s in sorted({x["symbol"] for x in panel})),
        ]
    }
    groups = {
        k: {
            metric: stats(v, metric)
            for metric in (
                "pe25",
                "dcf25",
                "base3",
                "upper3",
                "base5",
                "upper5",
                "close",
            )
        }
        for k, v in samples.items()
    }
    return {"rows": panel, "groups": groups}


def current(inputs, history, tapes, guides):
    """Current research after the close is never joined to the historical panel."""
    now = read(inputs / "current/current.json")
    prices = read(inputs / "source/US-result.json")["quotes"]
    today = now["scans"]["US"]["price_date"]
    fresh = current_data(inputs, history)
    by_symbol = {v["symbol"]: v for v in now["rows"]}
    appended = {}
    research = []
    for s in sorted(history.symbols):
        quote = prices[s]
        if (
            quote["prev_price_date"] != history.end
            or quote["price_date"] != today
            or today <= history.end
            or not isclose(
                quote["prev_close"], history.price(s, history.end), abs_tol=0.011
            )
            or not isclose(quote["last"], by_symbol[s]["price"], abs_tol=0.001)
        ):
            raise ValueError("Incomplete or adjusted current reference")
        last = tapes[s][history.end][1]
        appended[s] = {
            **tapes[s],
            today: (0.0, last * quote["last"] / quote["prev_close"]),
        }
        if s in fresh:
            research.append(assess(fresh[s], quote["last"], guides, allow_live=True))
        else:
            research.append(
                {
                    "symbol": s,
                    "price": quote["last"],
                    "asof": today,
                    "state": "no_model",
                    "signal": 0.0,
                    "delivery_signal": 0.0,
                    "growth_signal": 0.0,
                    "model": {"status": "no_model", "horizons": {}},
                }
            )
    w, limits = make_weights(
        research, appended, sorted(tapes["SPY.US"]) + [today], today
    )
    selected = {x["symbol"]: x for x in annotate(research, w, limits)}
    coverage = []
    for s, r in by_symbol.items():
        info = selected.get(
            s,
            {
                "symbol": s,
                "asof": today,
                "state": "out_of_pool",
                "model": {"status": "out_of_pool", "horizons": {}},
                "price": r.get("price"),
            },
        )
        coverage.append(
            {
                **info,
                "currency": r["currency"],
                "reason": r["reasons"] if info["state"] == "no_model" else None,
                "in_pool": s in selected,
                "actionable": False,
            }
        )
    return {"rows": coverage, "risk": limits, "close": today, "scans": now["scans"]}


def run(source, inputs, out):
    for name, digest in read(inputs / "lock.json").items():
        p = (REF / name[4:]) if name.startswith("ref/") else (inputs / name)
        if sha(p) != digest:
            raise ValueError("Modified study input " + name)
    old = read(inputs / "v25.json")
    guides = read(REF / "v25-guidance.json")
    h = History(source)
    _, _, tapes = _validate_inputs(source)
    portfolio = replay(h, tapes, guides, old)
    result = {
        "execution": False,
        "actionable": False,
        **portfolio,
        "fundamentals": evaluate(h),
        "weekly": external(h, old, guides),
        "current": current(inputs, h, tapes, guides),
    }
    result["stress_calibration"] = calibration(
        result["fundamentals"], result["current"]
    )
    current_bridges(result["current"]["rows"])
    write_json(out / "results.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("source", "inputs", "out"):
        p.add_argument("--" + k, required=True, type=Path)
    study = run(**vars(p.parse_args()))
    for k, t in study["tests"].items():
        print(
            k,
            *[
                f"{m} {t['models'][m]['cagr']:.3%} {t['models'][m]['mdd']:.3%}"
                for m in ("watchlist", "combined", "v26")
            ],
        )


if __name__ == "__main__":
    main()
