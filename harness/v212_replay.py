"""Paired valuation diagnostics, funded stock-selection replay and separate entry study."""

import argparse
from datetime import date
from math import isclose
from pathlib import Path
from statistics import mean, median

from analysis.v29_selection import scores
from analysis.v211_selection import allocate
from analysis.v212_valuation import MAX_RATIO, estimate
from harness.ab_turnover import simulate
from harness.historical_valuation import read_series
from harness.v2_backtest import _csv
from harness.v24_replay import read
from harness.v25_replay import END, align_stats
from harness.v28_replay import REF
from harness.v29_replay import BEGIN, CUT
from harness.v29_stability import evaluate as stability
from harness.v210_replay import _orders
from harness.v211_replay import MONTHLY, _evidence
from harness.v212_entries import _stats, evaluate
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

OBS = "033e8c2367ef53325a71fb91028747e56ca726f7aa6b48be8d87c0fb3600a0a5"
MODELS = {"matched_equal": "equal_reserve", "v211": "v211", "v212": "v212"}
FOCUS = ("NVDA.US", "GOOGL.US", "MSFT.US", "SNDK.US")


def _check(nav, reference):
    if len(nav) != len(reference) or any(
        x["day"] != y["day"]
        or any(
            not isclose(x[k], float(y[k]), rel_tol=1e-11, abs_tol=1e-11)
            for k in ("v1", "watchlist", "matched_equal", "v211")
        )
        for x, y in zip(nav, reference)
    ):
        raise ArithmeticError("V2.11 control NAV mismatch")


def _line(p, r, obs, raw):
    d, s = p["asof"], r["symbol"]
    if (
        obs["entry"] != p["entry"]
        or r["price"] != raw[s][d][1]
        or r["day"] != d
        or (obs["filed"] and obs["filed"] >= d)
    ):
        raise ValueError("Inconsistent closing price or valuation date")
    fcf = float(obs["fcf_ttm"]) if obs["fcf_ttm"] else None
    v = estimate(r, fcf)
    if v and (
        not isclose(float(obs["revenue"]), v["sales"], rel_tol=1e-9)
        or not isclose(float(obs["shares_m"]), r["shares"])
        or obs["bounded"] != "False"
    ):
        raise ValueError("Incompatible TTM or share basis")
    fields = (
        "old_mid",
        "check",
        "old_spread",
        "spread",
        "band",
        "relief",
        "old_entry",
        "value_entry",
        "new_entry",
        "wider_entry",
        "probe_entry",
    )
    record = {
        "symbol": s,
        "asof": d,
        "entry": p["entry"],
        "price": r["price"],
        "filed": obs["filed"],
        "reason": obs["reason"],
        "active": r["active"],
        "paired": v is not None,
        **{k: (v or {}).get(k) for k in fields},
    }
    if v is None:
        return r, record
    record.update(
        old_sales3=r["base"]["sales3"],
        old_margin3=r["base"]["op3"] / r["base"]["sales3"],
        new_sales3=v["base"]["sales3"],
        new_margin3=v["base"]["op3"] / v["base"]["sales3"],
    )
    update = {
        **r,
        "base": {**r["base"], "value": v["base"]["value"]},
        "upper": {**r["upper"], "value": v["bull"]["value"]},
    }
    return update, record


def _plan(p, observations, tapes, raw, sessions, panel):
    d = p["asof"]
    evidence = {s: panel[s][d] for s in p["pool"]}
    rows, logs = zip(
        *[_line(p, r, observations[d, r["symbol"]], raw) for r in p["updated"]]
    )
    risk = p["new_risk"]
    signals = scores(rows, tapes, sessions, d, set(p["pool"]) - set(risk["short"]))
    candidate = {**p, "updated": rows, "new_risk": {**risk, "signals": signals}}
    weights = dict(p["weights"])
    for k, plan in (("v211", p), ("v212", candidate)):
        weights[k] = allocate(plan, tapes, sessions, evidence, models=("v211",))[0][
            "v211"
        ]
        for log in logs:
            log["weight_" + k] = weights[k][log["symbol"]]
    return {**p, "weights": weights}, logs


def _portfolio(plans, tapes, end=END, bp=5):
    fee = bp / 10000
    stats, nav, ledger = {}, [], []
    for rule, models in (("monthly", MONTHLY), ("confirmed", MODELS)):
        orders = _orders(plans, tapes, fee, rule, models)
        metrics, executed, path = simulate(
            orders, end, tapes, fee, models=tuple(models)
        )
        align_stats(metrics, path, len(plans))
        expected = [
            d
            for p in plans
            for d in [p["entry"]] + [e["entry"] for e in p["paths"].get(rule, [])]
        ]
        if [x["entry"] for x in executed] != expected:
            raise ArithmeticError("Missing execution")
        if not nav:
            nav = [{"day": x["day"]} for x in path]
        if [x["day"] for x in nav] != [x["day"] for x in path]:
            raise ArithmeticError("Shifted trading dates")
        for row, x in zip(nav, path):
            row.update(x)
        ledger.extend({"calendar": rule, **x} for x in executed)
        stats.update(metrics)
    return (
        {
            "start": nav[0]["day"],
            "end": end,
            "months": len(plans),
            "fee_bp": bp,
            "models": stats,
        },
        nav,
        ledger,
    )


def divergence(rows):
    common = [r for r in rows if r["paired"]]
    return {
        "total": len(rows),
        "n": len(common),
        "companies": len({r["symbol"] for r in common}),
        "active": sum(r["active"] for r in common),
        "closer": sum(r["spread"] < r["old_spread"] for r in common),
        "widened": sum(r["relief"] > 0 for r in common),
        **{
            k: {
                "median": median(r[k] for r in common),
                "outside": mean(r[k] > MAX_RATIO for r in common),
            }
            for k in ("old_spread", "spread")
            if common
        },
    }


def _events(logs, tapes, raw):
    stats, events = evaluate(logs, tapes, END, raw=raw)
    # Pair by actual date and issuer, not by position in an event list.
    filled = [x for x in events if x["months"] == 6 and x["filled"]]
    cohorts = {
        k: {(e["asof"], e["symbol"]): e for e in filled if e["model"] == k}
        for k in stats
    }
    for k, base in (
        ("new", "value"),
        ("wider", "old"),
        ("new", "old"),
        ("probe", "new"),
        ("probe", "old"),
    ):
        for name, first, second in (("added", k, base), ("lost", base, k)):
            group = [v for i, v in cohorts[first].items() if i not in cohorts[second]]
            stats[k][name + "_vs_" + base] = _stats(group)
    return stats, events


def _realized(logs, observations):
    """Post-study diagnostic. Join after weights, entries and NAV are final.

    Keep the first eligible forecast per fiscal end, with the first observed
    TTM report three fiscal years later. No interpolation across earnings dates.
    """
    actuals = {}
    for (day, s), obs in sorted(observations.items()):
        if (
            obs["revenue"]
            and obs["operating"]
            and obs["filed"]
            and obs["end"] < obs["filed"] < day
        ):
            actuals.setdefault(
                (s, obs["end"]), (day, float(obs["revenue"]), float(obs["operating"]))
            )
    seen = set()
    rows = []
    for log in sorted(logs, key=lambda x: (x["asof"], x["symbol"])):
        s, d = log["symbol"], log["asof"]
        end = observations[d, s]["end"]
        if not log["paired"] or (s, end) in seen:
            continue
        seen.add((s, end))
        matches = [
            (t, *values)
            for (symbol, t), values in actuals.items()
            if symbol == s
            and d < t
            and abs((date.fromisoformat(t) - date.fromisoformat(end)).days - 1096) <= 14
        ]
        if len(matches) != 1:
            continue
        t, known, sales, op = matches[0]
        row = {
            "symbol": s,
            "asof": d,
            "origin": end,
            "target": t,
            "known_by": known,
            "sales": sales,
            "margin": op / sales,
        }
        for model in ("old", "new"):
            row[model + "_sales"] = log[model + "_sales3"]
            row[model + "_margin"] = log[model + "_margin3"]
            row[model + "_sales_error"] = row[model + "_sales"] / sales - 1
            row[model + "_margin_error"] = row[model + "_margin"] - row["margin"]
        rows.append(row)
    summary = {}
    for name in ["all", *FOCUS]:
        group = [r for r in rows if name == "all" or r["symbol"] == name]
        summary[name] = {
            "n": len(group),
            "companies": len({r["symbol"] for r in group}),
        }
        if group:
            for key in ("old_sales", "new_sales", "old_margin", "new_margin"):
                errors = [x[key + "_error"] for x in group]
                summary[name][key] = {
                    "mae": mean(map(abs, errors)),
                    "medae": median(map(abs, errors)),
                    "bias": median(errors),
                }
    return summary, rows


def run(root, prior, baseline, out):
    if out.exists():
        raise FileExistsError("Use a new output directory")
    checks = read(REF / "v211-baseline.json")["sha256"]
    if sha(prior / "observations.csv") != OBS or any(
        sha(baseline / name) != checks["results/" + name]
        for name in ("nav_main.csv", "nav_no_sndk.csv", "results.json")
    ):
        raise ValueError("Changed baseline evidence")
    observations = {
        (x["asof"], x["symbol"]): x for x in _csv(prior / "observations.csv")
    }
    tapes, groups, panel, _, _ = _evidence(root, prior)
    raw = {
        s: read_series(root / "source/cache", s, "none", END)
        for s in sorted({s for _, s in observations})
    }
    sessions = sorted(tapes["SPY.US"])
    paths, logs = {}, {}
    for case, group in groups.items():
        name = "main" if case == "full" else case
        paths[name], logs[name] = [], []
        for p in group:
            if p["asof"] < BEGIN:
                continue
            plan, lines = _plan(p, observations, tapes, raw, sessions, panel)
            paths[name].append(plan)
            logs[name].extend(lines)
    if len(logs["main"]) != len(observations):
        raise ValueError("Incomplete issuer panel")
    ex = paths["no_sndk"]
    tests, navs, orders = {}, {}, {}
    controls = read(baseline / "results.json")["tests"]
    for key, plans, end, bp in (
        ("no_sndk", ex, END, 5),
        ("main", paths["main"], END, 5),
        ("no_leaders", paths["no_leaders"], END, 5),
        ("no_sndk_20bp", ex, END, 20),
        ("no_sndk_early", [p for p in ex if p["asof"] < CUT], CUT, 5),
        ("no_sndk_late", [p for p in ex if p["asof"] >= CUT], END, 5),
    ):
        tests[key], navs[key], orders[key] = _portfolio(plans, tapes, end, bp)
        if key in ("main", "no_sndk"):
            _check(navs[key], _csv(baseline / ("nav_" + key + ".csv")))
        for model in ("v211", "v1", "watchlist", "matched_equal"):
            for field in ("cagr", "mdd", "final", "annual_gross_notional"):
                if not isclose(
                    controls[key]["models"][model][field],
                    tests[key]["models"][model][field],
                    abs_tol=1e-11,
                ):
                    raise ValueError("Baseline drift: " + key)
    result = {
        "execution": False,
        "tests": tests,
        "stability": {},
        "divergence": {},
        "entries": {},
    }
    out.mkdir(parents=True)
    for case in ("main", "no_sndk", "no_leaders"):
        result["divergence"][case] = divergence(logs[case])
        result["entries"][case], events = _events(logs[case], tapes, raw)
        table(out / ("events_" + case + ".csv"), events)
        table(out / ("observations_" + case + ".csv"), logs[case])
        if case != "no_leaders":
            result["stability"][case] = {
                k: stability(navs[case], "v212", k) for k in ("v211", "watchlist")
            }
    result["realized"], forecast_rows = _realized(logs["main"], observations)
    table(out / "realized3.csv", forecast_rows)
    result["focus"] = {
        s: divergence([x for x in logs["main"] if x["symbol"] == s]) for s in FOCUS
    }
    for key, nav in navs.items():
        table(out / ("nav_" + key + ".csv"), nav)
        table(out / ("orders_" + key + ".csv"), orders[key])
    table(
        out / "summary.csv",
        [
            {"pool": case, "model": model, **x}
            for case, r in tests.items()
            for model, x in r["models"].items()
        ],
    )
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "previous", "baseline", "out"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    run(args.archive, args.previous, args.baseline, args.out)


if __name__ == "__main__":
    main()
