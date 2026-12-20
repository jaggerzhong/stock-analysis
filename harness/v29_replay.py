"""Replay the frozen 2022 V2.8 panel with a separately funded V2.9 study."""

import argparse
import json
from math import isclose, prod
from pathlib import Path
from statistics import mean

from analysis.v27_balances import supplement
from analysis.v28_model import study
from analysis.v29_recovery import release, signals
from analysis.v29_selection import budget
from harness.ab_turnover import simulate
from harness.v2_backtest import CASES, _csv
from harness.v2_history import History
from harness.v24_replay import read
from harness.v25_replay import END, align_stats
from harness.v26_replay import contribution
from harness.v28_replay import REF, verify
from harness.v29_stability import evaluate as stability
from harness.v29_valuation import evaluate as valuation
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

BEGIN = "2021-12-31"
CUT = "2024-12-31"
CONTROLS = ("v1", "v28", "watchlist")
REGULAR = (*CONTROLS, "selection_only", "full_selection", "equal_reserve")
INTRAMONTH = {
    "v29": "selection_only",
    "timing_only": "v28",
    "equal_reentry": "equal_reserve",
    "no_value": "unpriced",
}
FROZEN = {
    "evidence.json": "87bf920f1e8baf8820e7d74351a9cbbedd79659982a43579a6c874b2411166f9",
    "nav.csv": "bad637465e2d55a860bf2bc22d761e764714a8a99c090039a5fc70282c90471f",
}


def verify_archive(root):
    for name, digest in FROZEN.items():
        if sha(root / name) != digest:
            raise ValueError("Unexpected 2022 control file " + name)
    for name, digest in read(root / "evidence.json").items():
        path = Path(name)
        file = (
            REF.parent / path.relative_to("skill")
            if path.parts[0] == "skill"
            else root / path
        )
        if sha(file) != digest:
            raise ValueError("Changed historical evidence or model " + name)
    return verify(root / "source", root / "input")


def _plans(root, tapes):
    h = History(root / "source")
    sessions = sorted(tapes["SPY.US"])
    index = {d: i for i, d in enumerate(sessions)}
    guides = read(REF / "v25-guidance.json")
    cache = {}
    result = {}
    for case, drop in CASES.items():
        source = _csv(root / "source/portfolio" / (case + "_monthly.csv"))
        if [x["asof"] for x in source] != h.months[:-1] or h.months[-1] != END:
            raise ValueError("Unmatched month-end controls")
        plans = []
        for control, stop in zip(source, h.months[1:]):
            d = control["asof"]
            if case != "full" and d < BEGIN:
                continue
            pool = sorted(
                s for s in h.symbols if s not in drop and h.price(s, d) is not None
            )
            first = index[d] + 1
            equal = json.loads(control["watchlist"])
            old = json.loads(control["previous"])
            if (
                sorted(equal) != pool
                or not set(old) <= set(pool)
                or control["entry"] != sessions[first]
                or any(not isclose(v, 1 / len(pool)) for v in equal.values())
                or sessions[first][:7] != stop[:7]
            ):
                raise ValueError("Mismatched control date or investable pool")
            rows = []
            for s in pool:
                if (d, s) not in cache:
                    x = supplement(h, h.inputs(s, d))
                    cache[d, s] = study(x, h.price(s, d), guides)
                rows.append(cache[d, s])
            original, r28, candidate, r29 = budget(rows, tapes, sessions, d)
            unpriced = budget(rows, tapes, sessions, d, include_value=False)[2]
            gross = r29["gross"]
            weights = {
                "v1": old,
                "v28": original,
                "watchlist": equal,
                "selection_only": candidate,
                "full_selection": {s: w / gross for s, w in candidate.items()},
                "equal_reserve": {s: w * gross for s, w in equal.items()},
                "unpriced": unpriced,
            }
            mature = [s for s in pool if s not in r29["short"]]
            additions = (
                signals(tapes, sessions, first, index[stop], mature)
                if r29["defensive"]
                else []
            )
            plans.append(
                {
                    "asof": d,
                    "entry": sessions[first],
                    "pool": pool,
                    "qualified": [],
                    "weights": weights,
                    "rows": rows,
                    "events": additions,
                    "prior": r28,
                    "risk": r29,
                }
            )
        result[case] = plans
    return result


def _orders(plans, tapes, fee):
    """Execution marks size the precommitted buy. Other strategies never rebalance here."""
    orders = []
    for p in plans:
        start = {k: p["weights"][base] for k, base in INTRAMONTH.items()}
        core = {"pool": p["pool"], "qualified": []}
        orders.append({**core, "asof": p["asof"], "weights": start})
        for e in p["events"]:
            relative = {
                s: tapes[s][e["entry"]][0] / tapes[s][p["entry"]][0] for s in p["pool"]
            }
            orders.append(
                {
                    **core,
                    "asof": e["asof"],
                    "weights": {
                        k: release(w, relative, e["stage"], fee)
                        for k, w in start.items()
                    },
                }
            )
    return orders


def _test(plans, end, tapes, bp=5):
    fee = bp / 10000
    stats, regular, daily = simulate(plans, end, tapes, fee, models=REGULAR)
    extra, orders, path = simulate(
        _orders(plans, tapes, fee), end, tapes, fee, models=tuple(INTRAMONTH)
    )
    if [x["day"] for x in path] != [x["day"] for x in daily]:
        raise ValueError("Unaligned event and monthly NAV")
    align_stats(extra, path, len(plans))
    for a, b in zip(daily, path):
        a.update(b)
    stats.update(extra)
    for key, x in stats.items():
        x.pop("days_above_cap", None)
        x.update(
            total=x["final"] - 1,
            excess=x["cagr"] - stats["watchlist"]["cagr"],
            dd_improved=x["mdd"] - stats["watchlist"]["mdd"],
        )
        x["pass"] = x["excess"] > 1e-10 and x["dd_improved"] > 1e-10
        if key in INTRAMONTH:
            # Post-add weights include passive drift. Keep separate from initial targets.
            x["max_after_order"] = x["target_max"]
            x["target_max"] = (
                stats[INTRAMONTH[key]]["target_max"]
                if key != "no_value"
                else max(max(p["weights"]["unpriced"].values()) for p in plans)
            )
    return (
        {
            "start": daily[0]["day"],
            "end": end,
            "months": len(plans),
            "fee_bp": bp,
            "models": stats,
        },
        daily,
        regular,
        orders,
    )


def _check(daily, prior):
    if (
        len(daily) != len(prior)
        or not daily
        or any(
            x["day"] != y["day"]
            or any(
                not isclose(x[k], float(y[k]), abs_tol=1e-11, rel_tol=1e-11)
                for k in CONTROLS
            )
            for x, y in zip(daily, prior)
        )
    ):
        raise ValueError("Replayed V1, V2.8 or equal control changed")


def _decisions(plans, regular, orders):
    episodes = []
    i = 0
    for p, r in zip(plans, regular):
        n = len(p["events"])
        bundle = orders[i : i + n + 1]
        i += n + 1
        if [x["entry"] for x in bundle] != [r["entry"]] + [
            e["entry"] for e in p["events"]
        ]:
            raise ArithmeticError("Unexpected order date")
        if not p["risk"]["defensive"]:
            continue

        def compounded(k, rows=bundle):
            return prod(1 + x[k + "_return"] for x in rows) - 1

        episodes.append(
            {
                "entry": r["entry"],
                "first": bundle[1]["entry"] if n else None,
                "second": bundle[2]["entry"] if n == 2 else None,
                "v29": compounded("v29"),
                "without_add": r["selection_only_return"],
                "difference": compounded("v29") - r["selection_only_return"],
                "equal_add": compounded("equal_reentry"),
                "equal_reserve": r["equal_reserve_return"],
            }
        )
    if i != len(orders):
        raise ArithmeticError("Unmatched orders")
    return episodes


def _first_only(plans, tapes, daily, episodes):
    """After-the-fact attribution. Skip the second buy without adding a rebalance."""
    reduced = [{**p, "events": p["events"][:1]} for p in plans]
    stats, trades, path = simulate(
        _orders(reduced, tapes, 0.0005), END, tapes, 0.0005, models=("v29",)
    )
    align_stats(stats, path, len(plans))
    if [x["day"] for x in path] != [x["day"] for x in daily]:
        raise ValueError("Unaligned stage diagnostic")
    by_entry = {x["entry"]: x["v29_return"] for x in trades}
    for episode in episodes:
        entries = (episode["entry"], episode["first"])
        gain = prod(1 + by_entry[d] for d in entries if d) - 1
        episode.update(
            first_only=gain,
            first_effect=gain - episode["without_add"],
            second_effect=episode["v29"] - gain,
        )
    return stats["v29"]


def _coverage(root, plans):
    out = []
    for item in read(root / "source/inputs/panel.json")["coverage"]:
        s = item["symbol"]
        listed = [p for p in plans if s in p["pool"]]
        ranked = [p for p in listed if "ranks" in p["risk"]["signals"][s]]
        active = [
            p
            for p in ranked
            if abs(p["weights"]["selection_only"][s] - p["weights"]["equal_reserve"][s])
            > 1e-10
        ]
        out.append(
            {
                "symbol": s,
                "first": listed[0]["entry"] if listed else None,
                "months": len(listed),
                "ranked": len(ranked),
                "tilted": len(active),
                "reason": item["reason"],
            }
        )
    return out


def assess(tests, s):
    checks = {
        "main_pass": tests["main"]["models"]["v29"]["pass"],
        "window_majority": all(
            (s["rolling"][n]["win_rate"] or 0) > 0.5 for n in ("12", "24", "36")
        ),
        "annual_majority": (s["full_years"]["win_rate"] or 0) > 0.5,
        "interval_positive": s["paired"]["p05"] is not None and s["paired"]["p05"] > 0,
        "stress_pass": all(
            tests[k]["models"]["v29"]["pass"] for k in ("20bp", "no_sndk", "no_leaders")
        ),
    }
    return {**checks, "stable": all(checks.values()), "evidence": "reused_history"}


def run(root, out):
    tapes = verify_archive(root)
    pools = _plans(root, tapes)
    main = [p for p in pools["full"] if p["asof"] >= BEGIN]
    if len(main) != 59 or main[0]["asof"] != BEGIN or main[0]["entry"] != "2022-01-03":
        raise ValueError("Unexpected baseline coverage")
    base, daily, monthly, orders = _test(main, END, tapes)
    _check(daily, _csv(root / "nav.csv"))
    tests = {"main": base}
    for name, plans, end, bp in (
        ("20bp", main, END, 20),
        ("no_sndk", pools["no_sndk"], END, 5),
        ("no_leaders", pools["no_leaders"], END, 5),
        ("early", [p for p in pools["full"] if p["asof"] < BEGIN], BEGIN, 5),
        ("first", [p for p in main if p["asof"] < CUT], CUT, 5),
        ("last", [p for p in main if p["asof"] >= CUT], END, 5),
    ):
        tests[name] = _test(plans, end, tapes, bp)[0]
    episodes = _decisions(main, monthly, orders)
    stage = _first_only(main, tapes, daily, episodes)
    diagnostics = {
        "defensive": len(episodes),
        "first_add": sum(bool(e["first"]) for e in episodes),
        "second_add": sum(bool(e["second"]) for e in episodes),
        "improved_months": sum(e["difference"] > 1e-10 for e in episodes),
        "repaired": sum(p["risk"]["transfers"] > 0 for p in main),
        "inherited": sum(bool(p["risk"]["inherited"]) for p in main),
        "company_months": sum(len(p["pool"]) for p in main),
        "pool": sorted(set().union(*(p["pool"] for p in main))),
        "ranked": sorted(
            {s for p in main for s, x in p["risk"]["signals"].items() if "ranks" in x}
        ),
        "control_days": len(daily),
    }
    for key, version in (("prior", "28"), ("risk", "29")):
        shares = [p[key]["active_share"] for p in main]
        diagnostics["flat" + version] = sum(x < 1e-10 for x in shares)
        diagnostics["active_share" + version] = mean(shares)
    comparison = {s: stability(daily, s) for s in ("v1", "v28", "v29")}
    labels, detail = valuation(main, tapes, END)
    attribution = {
        k: contribution(
            orders if k in INTRAMONTH else monthly, k, tapes, END, 0.0005, v["final"]
        )
        for k, v in base["models"].items()
    }
    result = {
        "version": "2.9",
        "execution": False,
        "actionable": False,
        "evidence": FROZEN,
        "tests": tests,
        "stability": comparison,
        "valuation": labels,
        "diagnostics": diagnostics,
        "daily": daily,
        "episodes": episodes,
        "coverage": _coverage(root, main),
        "first_only": stage,
        "attribution": attribution,
        "assessment": assess(tests, comparison["v29"]),
    }
    from harness.v29_report import render

    html = render(result)
    out.mkdir(parents=True, exist_ok=False)
    for key, rows in {
        "nav": daily,
        "monthly": monthly,
        "orders": orders,
        "recovery": episodes,
        "coverage": result["coverage"],
        "triggers": [
            dict(month=p["entry"], **event) for p in main for event in p["events"]
        ],
        "risk": [p["risk"] for p in main],
        "valuation": detail,
        "signals": [
            dict(
                asof=p["asof"],
                symbol=s,
                weight=p["weights"]["selection_only"][s],
                v28=p["weights"]["v28"][s],
                **x,
            )
            for p in main
            for s, x in p["risk"]["signals"].items()
        ],
        "annual": [
            dict(model=k, **v) for k, x in comparison.items() for v in x["annual"]
        ],
        "rolling": [
            dict(model=k, months=length, **row)
            for k, x in comparison.items()
            for length, w in x["rolling"].items()
            for row in w["windows"]
        ],
        "summary": [
            dict(test=k, start=x["start"], end=x["end"], fee_bp=x["fee_bp"], **row)
            for k, x in tests.items()
            for row in x["models"].values()
        ],
    }.items():
        table(out / (key + ".csv"), rows)
    (out / "report.html").write_text(html, encoding="utf8")
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--archive", required=True, type=Path, help="Unpacked V2.8 from-2022 study"
    )
    parser.add_argument("--out", required=True, type=Path, help="New study directory")
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Use an unused output path")
    result = run(args.archive, args.out)
    print(result["assessment"])
    for name, x in result["tests"].items():
        print(
            name,
            *[
                f"{k} {r['cagr']:.4%}/{r['mdd']:.4%}"
                for k, r in x["models"].items()
                if k in (*CONTROLS, "v29")
            ],
        )


if __name__ == "__main__":
    main()
