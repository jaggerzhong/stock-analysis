"""Frozen V2.11 stock-selection experiments under the V2.10 recovery calendar."""

import argparse
from math import isclose
from pathlib import Path

from analysis.v210_quarters import supplement
from analysis.v211_forecasts import analyst, track
from analysis.v211_selection import TRIALS, allocate
from harness.ab_turnover import simulate
from harness.v2_backtest import CASES, _csv
from harness.v2_history import History
from harness.v24_replay import read
from harness.v25_replay import END, align_stats
from harness.v26_replay import contribution
from harness.v28_replay import REF
from harness.v29_replay import BEGIN, CUT, _plans, verify_archive
from harness.v29_stability import evaluate
from harness.v210_replay import _enrich, _orders
from harness.v211_exclusions import omissions
from harness.v211_metrics import coverage, selection, skill, verdict
from harness.v211_report import render
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

PRIOR = {
    "results.json": "daed8bf2bbabb5272767311640881b937ed880771888b1ed17545af981268718",
    "nav.csv": "2776b3e939dc571d4ac567aeb179249df423098b0cad13df53a03115de20886c",
}
REVISIONS = {
    "v25-revisions.json": "3267640b4e3519ca9265868896ceabe7ebde6b47134462ef9b520fa1889d8473",
    "v211-revisions.json": "1c1e559d59cc966c27cc093d8d6ee236d0efc5dab155fd86792edbbcf6067812",
}
MONTHLY = {"v1": "v1", "watchlist": "watchlist"}
CONFIRMED = {"v210": "new", "matched_equal": "equal_reserve", **{k: k for k in TRIALS}}
CONTROLS = ("v1", "watchlist", "v210", "matched_equal")


def _evidence(root, prior):
    if any(sha(prior / k) != v for k, v in PRIOR.items()):
        raise ValueError("Changed V2.10 results")
    if any(sha(REF / k) != v for k, v in REVISIONS.items()):
        raise ValueError("Changes to revision sources require a new experiment")
    records = [r for name in REVISIONS for r in read(REF / name)]
    if len({(r["symbol"], r["release"]) for r in records}) != len(records):
        raise ValueError("Duplicate earnings preview")
    tapes = verify_archive(root)
    groups, _, _, _ = _enrich(root, tapes, _plans(root, tapes))
    h = History(root / "source")
    panel = {}
    settled = []
    for s in h.symbols:
        observations = []
        for d in h.months:
            if h.price(s, d) is None:
                continue
            x = supplement(h, h.inputs(s, d))[0]
            observations.append((d, x["context"].get("pending_8k"), x["qs"]))
        panel[s], events = track(s, observations)
        # Preserve the entire warm-up for the signals, only evaluate forecasts
        # available at an investable signal date in the study period.
        settled.extend(
            e for e in events if BEGIN <= e["forecast_asof"] < e["known"] <= END
        )
    return tapes, groups, panel, settled, records


def _plans_with_scores(groups, tapes, panel, records):
    paths, logs, risks = {}, {}, []
    sessions = sorted(tapes["SPY.US"])
    for case, drop in CASES.items():
        name = "main" if case == "full" else case
        logs[name], paths[name] = [], []
        for p in groups[case]:
            d = p["asof"]
            if d < BEGIN:
                continue
            if set(p["pool"]) & set(drop) or p["entry"] <= d:
                raise ValueError("Unexpected trading pool or entry")
            obs = {
                s: {**panel[s][d], **analyst(records, s, d, p["entry"])}
                for s in p["pool"]
            }
            w, signals, limits = allocate(p, tapes, sessions, obs)
            risk = p["new_risk"]
            paths[name].append({**p, "weights": {**p["weights"], **w}})
            risks.extend(
                {"case": name, "signal": d, "gross": risk["gross"], "model": k, **v}
                for k, v in limits.items()
            )
            for s in p["pool"]:
                old = risk["signals"][s]
                logs[name].append(
                    {
                        "case": name,
                        "signal": d,
                        "entry": p["entry"],
                        "symbol": s,
                        "ranked": "ranks" in old,
                        **obs[s],
                        "revision_rank": signals[s].get("revision_rank"),
                        "delivery_rank": signals[s].get("delivery_rank"),
                        "score_v210": old["combined"],
                        **{"score_" + k: signals[s][k] for k in TRIALS},
                        "weight_v210": p["weights"]["new"][s],
                        "weight_matched_equal": p["weights"]["equal_reserve"][s],
                        **{"weight_" + k: w[k][s] for k in TRIALS},
                    }
                )
    return paths, logs, risks


def _replay(plans, tapes, end=END, bp=5):
    fee = bp / 10000
    rows, daily, stats = [], [], {}
    for rule, models in (("monthly", MONTHLY), ("confirmed", CONFIRMED)):
        orders = _orders(plans, tapes, fee, rule, models)
        m, ledger, path = simulate(orders, end, tapes, fee, models=tuple(models))
        align_stats(m, path, len(plans))
        expected = [
            d
            for p in plans
            for d in [p["entry"]] + [e["entry"] for e in p["paths"].get(rule, [])]
        ]
        if [x["entry"] for x in ledger] != expected:
            raise ArithmeticError("Missing or shifted execution")
        rows.extend({"calendar": rule, **x} for x in ledger)
        if not daily:
            daily = [{"day": x["day"]} for x in path]
        if [x["day"] for x in daily] != [x["day"] for x in path]:
            raise ArithmeticError("Mismatched NAV dates")
        for x, y in zip(daily, path):
            x.update(y)
        stats.update(m)
    for v in stats.values():
        v.update(
            total=v["final"] - 1,
            excess=v["cagr"] - stats["watchlist"]["cagr"],
            dd_improved=v["mdd"] - stats["watchlist"]["mdd"],
            vs_v210=v["cagr"] - stats["v210"]["cagr"],
            vs_matched=v["cagr"] - stats["matched_equal"]["cagr"],
        )
        v["pass"] = v["excess"] > 1e-10 and v["dd_improved"] > 1e-10
    return (
        {
            "start": daily[0]["day"],
            "end": end,
            "fee_bp": bp,
            "months": len(plans),
            "models": stats,
        },
        daily,
        rows,
    )


def _verify(tests, previous, nav, reference):
    if (
        len(nav) != 1232
        or len(nav) != len(reference)
        or any(
            x["day"] != y["day"]
            or any(
                not isclose(x[k], float(y[k]), rel_tol=1e-11, abs_tol=1e-11)
                for k in CONTROLS
            )
            for x, y in zip(nav, reference)
        )
    ):
        raise ValueError("Daily V2.10 control changed")
    for case in ("no_sndk", "main", "no_leaders"):
        t, b = tests[case], previous[case]
        if any(t[k] != b[k] for k in ("months", "start", "end", "fee_bp")) or any(
            not isclose(
                t["models"][m][k], b["models"][m][k], abs_tol=1e-11, rel_tol=1e-11
            )
            for m in CONTROLS
            for k in ("final", "cagr", "mdd", "annual_gross_notional")
        ):
            raise ValueError("Changed V2.10 controls in " + case)


def run(root, previous, out):
    if out.exists():
        raise FileExistsError("Use a new output directory")
    tapes, groups, panel, outcomes, records = _evidence(root, previous)
    paths, logs, risks = _plans_with_scores(groups, tapes, panel, records)
    restricted = paths["no_sndk"]
    tests, paths_daily, ledgers = {}, {}, {}
    for key, plans, end, bp in (
        ("no_sndk", restricted, END, 5),
        ("main", paths["main"], END, 5),
        ("no_leaders", paths["no_leaders"], END, 5),
        ("no_sndk_20bp", restricted, END, 20),
        ("no_sndk_early", [x for x in restricted if x["asof"] < CUT], CUT, 5),
        ("no_sndk_late", [x for x in restricted if x["asof"] >= CUT], END, 5),
    ):
        tests[key], paths_daily[key], ledgers[key] = _replay(plans, tapes, end, bp)
    _verify(
        tests,
        read(previous / "results.json")["tests"],
        paths_daily["main"],
        _csv(previous / "nav.csv"),
    )
    stability = {
        case: {
            m: evaluate(paths_daily[case], m)
            for m in (*CONTROLS, *TRIALS)
            if m != "watchlist"
        }
        for case in ("no_sndk", "main")
    }
    selection_checks = {
        k: evaluate(paths_daily["no_sndk"], "v211", k)
        for k in ("v210", "matched_equal")
    }
    assessments = {m: verdict(tests, x, m) for m, x in stability["no_sndk"].items()}
    ic = []
    forecasts, ranks = {}, {}
    for k, rows in logs.items():
        pool = {r["symbol"] for r in rows}
        forecasts[k] = skill([x for x in outcomes if x["symbol"] in pool])
        ranks[k], values = selection(rows, tapes, END)
        ic.extend({"case": k, **r} for r in values)
    contributions = {}
    for case in logs:
        legs = {}
        for k in (*CONTROLS, "v211"):
            legs[k] = contribution(
                [x for x in ledgers[case] if k in x],
                k,
                tapes,
                END,
                0.0005,
                tests[case]["models"][k]["final"],
            )
        names = sorted({s for leg in legs.values() for s in leg})
        contributions[case] = [
            {
                "symbol": s,
                **{k: leg.get(s, 0.0) for k, leg in legs.items()},
                **{
                    "vs_" + k: legs["v211"].get(s, 0.0) - legs[k].get(s, 0.0)
                    for k in CONTROLS
                },
            }
            for s in names
        ]
    result = {
        "version": "2.11",
        "execution": False,
        "actionable": False,
        "controls": PRIOR,
        "revision_sources": REVISIONS,
        "tests": tests,
        "assessment": assessments,
        "stability": stability,
        "selection": selection_checks,
        "ranks": ranks,
        "coverage": {k: coverage(v) for k, v in logs.items()},
        "forecasts": forecasts,
        "contributions": contributions,
        "omissions": omissions(restricted, tapes, panel),
    }
    out.mkdir(parents=True, exist_ok=False)
    for name, rows in {
        "summary": [
            {
                "case": k,
                "start": t["start"],
                "end": t["end"],
                "fee_bp": t["fee_bp"],
                **m,
            }
            for k, t in tests.items()
            for m in t["models"].values()
        ],
        "signals": [x for v in logs.values() for x in v],
        "risk": risks,
        "contributions": [
            {"case": k, **v} for k, values in contributions.items() for v in values
        ],
        "forecast_errors": outcomes,
        "omissions": result["omissions"],
        "rank_diagnostics": ic,
        "analyst": [r for r in logs["main"] if r.get("eps") is not None],
        "annual": [
            {"case": c, "model": k, **v}
            for c, x in stability.items()
            for k, w in x.items()
            for v in w["annual"]
        ],
        "rolling": [
            {"case": c, "model": k, "months": n, **v}
            for c, x in stability.items()
            for k, w in x.items()
            for n, series in w["rolling"].items()
            for v in series["windows"]
        ],
        **{"nav_" + k: v for k, v in paths_daily.items()},
        **{"orders_" + k: v for k, v in ledgers.items() if k in logs},
    }.items():
        table(out / (name + ".csv"), rows)
    (out / "report.html").write_text(render(result, paths_daily), encoding="utf-8")
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("archive", "previous", "out"):
        parser.add_argument("--" + arg, type=Path, required=True)
    opts = parser.parse_args()
    result = run(opts.archive, opts.previous, opts.out)
    for name, test in result["tests"].items():
        print(
            name,
            *[f"{k} {x['cagr']:.4%}/{x['mdd']:.4%}" for k, x in test["models"].items()],
        )
    print(result["assessment"]["v211"])


if __name__ == "__main__":
    main()
