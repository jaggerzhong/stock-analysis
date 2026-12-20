"""Paired V2.10 research. Reconstruct old inputs first, then overlay dated evidence."""

import argparse
from collections import Counter
from copy import deepcopy
from math import fsum, isclose, prod
from pathlib import Path
from statistics import mean

from analysis.v27_balances import supplement as original
from analysis.v28_model import study
from analysis.v29_recovery import release
from analysis.v29_selection import budget
from analysis.v210_balances import supplement as balances
from analysis.v210_cash import supplement as cash
from analysis.v210_quarters import supplement as quarters
from analysis.v210_recovery import calendars
from harness.ab_turnover import simulate
from harness.v2_backtest import _csv
from harness.v2_history import History
from harness.v24_replay import read
from harness.v25_replay import END, align_stats
from harness.v28_replay import REF
from harness.v29_replay import BEGIN, CUT, _plans, verify_archive
from harness.v29_stability import evaluate as stability
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

HASHES = {
    "nav.csv": "e397b828490dd88548d3e1429dcc000a175e92cadff8deb6c6173f443ae82f27",
    "results.json": "0dd61bb90b3721564fbe075a9251b0533ba4b6c595a6ff45d522dcb85bbaa255",
}
CONTROLS = ("v1", "watchlist", "v29")
# Each calendar runs separately so an extra buy cannot rebalance a control.
GROUPS = {
    "monthly": {"v1": "v1", "watchlist": "watchlist", "reserve": "new"},
    "original": {"v29": "selection_only", "data_only": "new"},
    "confirmed": {
        "v210": "new",
        "timing_only": "selection_only",
        "matched_equal": "equal_reserve",
    },
    "first_only": {"first_only": "new"},
    "wait": {"wait": "new"},
    "rising": {"rising": "new"},
}
COUNTS = (
    "four",
    "shares",
    "debt",
    "fcf",
    "cash_sign",
    "valued",
    "active",
    "ranked",
    "tilted",
)


def _status(row):
    if row["status"] != "ok":
        return row["status"]
    if row["quality"] != "full":
        return "incomplete_financials"
    return row["implied_status"]


def _facts(x, row, bounded=False):
    qs = x["qs"]
    ctx = x["context"]
    current = bool(qs) and not ctx.get("pending_8k")
    four = bool(current and len(qs) == 4)
    has_cash = four and all(q.get("fcf") is not None for q in qs)
    return {
        "four": four,
        "shares": current
        and x["shares"] is not None
        and ctx.get("share_basis") != "annual_proxy",
        "debt": current
        and (ctx.get("net_debt") is not None or row.get("debt") is not None),
        "fcf": has_cash and not bounded,
        "cash_sign": has_cash,
        "valued": row["status"] == "ok",
        "active": row["active"],
        "reason": "pending_8k" if ctx.get("pending_8k") else _status(row),
    }


def _vintage(h, d, s, guides, prior=None):
    initial = original(h, h.inputs(s, d))
    price = h.price(s, d)
    if prior is None:
        prior = study(initial, price, guides)
    x, quarter = quarters(h, deepcopy(initial))
    x, balance = balances(h, x)
    x, flows = cash(h, x)
    if (
        x["day"] != d
        or x["symbol"] != s
        or any(not q["end"] < q["filed"] < d for q in x["qs"])
        or any(t >= d for t in x["context"]["dates"])
        or (initial["context"].get("pending_8k") and not x["context"].get("pending_8k"))
    ):
        raise ValueError("Invalid historical evidence")
    r = study(x, price, guides)
    ranges = {i["end"]: i for i in flows if i["method"] == "bounded"}
    if ranges:
        alt = deepcopy(x)
        for q in alt["qs"]:
            if q["end"] in ranges:
                q["fcf"] = ranges[q["end"]]["high"]
        if study(alt, price, guides) != r:
            raise ValueError("Ambiguous cash flow changes decision")
    qs = x["qs"]
    four = len(qs) == 4
    sales = fsum(q["revenue"] for q in qs) if four else None
    income = fsum(q["operating"] for q in qs) if four else None
    old = _facts(initial, prior)
    now = _facts(x, r, bool(ranges))
    line = {
        "symbol": s,
        "asof": d,
        "currency": "USD",
        "unit": "millions",
        "basis": "TTM" if four else "incomplete",
        "end": qs[0]["end"] if qs else None,
        "filed": qs[0]["filed"] if qs else None,
        "revenue": sales,
        "operating": income,
        "margin": income / sales if sales else None,
        "latest_q_revenue": qs[0]["revenue"] if qs else None,
        "latest_q_operating": qs[0]["operating"] if qs else None,
        "shares_m": x["shares"] if qs else None,
        "share_basis": x["context"].get("share_basis") if qs else None,
        "net_debt": r.get("debt", x["context"].get("net_debt"))
        if now["debt"]
        else None,
        "fcf_ttm": fsum(q["fcf"] for q in qs) if now["fcf"] else None,
        "quarter_changed": bool(quarter),
        "debt_added": balance["status"] == "filled",
        "cash_added": bool(flows),
        "bounded": bool(ranges),
        **{"prior_" + k: v for k, v in old.items()},
        **now,
    }
    return (
        r,
        line,
        {
            "quarters": quarter,
            "balance": balance,
            "cash": flows,
            "sources": x["context"].get("quarter_sources"),
        },
    )


def _enrich(root, tapes, prior):
    h = History(root / "source")
    days = sorted(tapes["SPY.US"])
    index = {day: i for i, day in enumerate(days)}
    guides = read(REF / "v25-guidance.json")
    data = {}
    observations = []
    proof = []
    enriched = {}
    for case, plans in prior.items():
        enriched[case] = []
        for p, stop in zip(plans, [x["asof"] for x in plans[1:]] + [END]):
            d = p["asof"]
            rows = []
            for old in p["rows"]:
                key = d, old["symbol"]
                if key not in data:
                    data[key] = _vintage(h, d, old["symbol"], guides, old)
                rows.append(data[key][0])
            _, _, new, risk = budget(rows, tapes, days, d)
            if (
                risk["gross"] != p["risk"]["gross"]
                or risk["short"] != p["risk"]["short"]
                or risk["breadth"] != p["risk"]["breadth"]
            ):
                raise ArithmeticError("Fundamentals changed the market calendar")
            mature = [s for s in p["pool"] if s not in risk["short"]]
            paths = calendars(
                tapes, days, index[p["entry"]], index[stop], mature, p["events"]
            )
            weights = {**p["weights"], "new": new}
            enriched[case].append(
                {
                    **p,
                    "weights": weights,
                    "new_risk": risk,
                    "paths": paths,
                    "updated": rows,
                }
            )
            if case != "full" or d < BEGIN:
                continue
            for s in p["pool"]:
                _, line, ev = data[d, s]
                sample = {**line, "entry": p["entry"]}
                for prefix, r, w in (
                    ("prior_", p["risk"], weights["selection_only"]),
                    ("", risk, new),
                ):
                    sample[prefix + "ranked"] = "ranks" in r["signals"][s]
                    sample[prefix + "tilted"] = (
                        abs(w[s] - weights["equal_reserve"][s]) > 1e-10
                    )
                    sample[prefix + "weight"] = w[s]
                observations.append(sample)
                proof.append({"asof": d, "symbol": s, **ev})
    latest = []
    for s in h.symbols:
        _, line, ev = _vintage(h, END, s, guides)
        latest.append(line)
        proof.append({"asof": END, "symbol": s, **ev})
    return enriched, observations, proof, latest


def _orders(plans, tapes, fee, rule, models):
    result = []
    for p in plans:
        core = {"pool": p["pool"], "qualified": []}
        w = {name: p["weights"][key] for name, key in models.items()}
        result.append({**core, "asof": p["asof"], "weights": w})
        for e in p["paths"].get(rule, []):
            rel = {
                s: tapes[s][e["entry"]][0] / tapes[s][p["entry"]][0] for s in p["pool"]
            }
            result.append(
                {
                    **core,
                    "asof": e["asof"],
                    "weights": {
                        k: release(v, rel, e["stage"], fee) for k, v in w.items()
                    },
                }
            )
    return result


def _test(plans, end, tapes, bp=5):
    fee = bp / 10000
    stats = {}
    daily = []
    ledger = []
    net = {}
    for rule, models in GROUPS.items():
        orders = _orders(plans, tapes, fee, rule, models)
        metrics, rows, path = simulate(orders, end, tapes, fee, models=tuple(models))
        align_stats(metrics, path, len(plans))
        if not daily:
            daily = [{"day": row["day"]} for row in path]
        if [r["day"] for r in path] != [r["day"] for r in daily]:
            raise ValueError("Replays must have identical trading calendars")
        for a, b in zip(daily, path):
            a.update(b)
        stats.update(metrics)
        ledger.extend({"rule": rule, **r} for r in rows)
        for key, field in models.items():
            item = stats[key]
            item["max_after_order"] = item["target_max"]
            item["target_max"] = max(
                max(p["weights"][field].values(), default=0) for p in plans
            )
            i = 0
            net[key] = {}
            for p in plans:
                events = p["paths"].get(rule, [])
                block = rows[i : i + 1 + len(events)]
                i += len(block)
                if [r["entry"] for r in block] != [p["entry"]] + [
                    e["entry"] for e in events
                ]:
                    raise ValueError("Trade must execute at the next open")
                net[key][p["entry"]] = prod(1 + r[key + "_return"] for r in block) - 1
            if not isclose(
                prod(1 + r for r in net[key].values()), item["final"], rel_tol=1e-11
            ):
                raise ArithmeticError("Non-reconciling holding returns")
            item.update(
                total=item["final"] - 1,
                excess=item["cagr"] - stats["watchlist"]["cagr"],
                dd_improved=item["mdd"] - stats["watchlist"]["mdd"],
            )
            item["pass"] = item["excess"] > 1e-10 and item["dd_improved"] > 1e-10
    episodes = []
    for p in plans:
        if not p["risk"]["defensive"]:
            continue
        entry = p["entry"]
        a = p["paths"]

        def when(rule, i, paths=a):
            return paths[rule][i]["entry"] if len(paths[rule]) > i else None

        row = {
            "entry": entry,
            "first": when("original", 0),
            "old_second": when("original", 1),
            "new_second": when("confirmed", 1),
            "wait_date": when("wait", 1),
            "rising_date": when("rising", 1),
            **{k: v[entry] for k, v in net.items()},
        }
        row.update(
            timing_effect=row["v210"] - row["data_only"],
            second_effect=row["v210"] - row["first_only"],
        )
        episodes.append(row)
    return (
        {
            "start": daily[0]["day"],
            "end": end,
            "fee_bp": bp,
            "months": len(plans),
            "models": stats,
            "defensive": len(episodes),
            "second": sum(bool(x["new_second"]) for x in episodes),
        },
        daily,
        ledger,
        episodes,
    )


def _verify(tests, prior, daily, nav):
    if (
        len(daily) != 1232
        or len(nav) != len(daily)
        or any(
            x["day"] != y["day"]
            or any(
                not isclose(x[k], float(y[k]), abs_tol=1e-11, rel_tol=1e-11)
                for k in CONTROLS
            )
            for x, y in zip(daily, nav)
        )
    ):
        raise ValueError("Control NAV changed")
    for case, t in tests.items():
        prev = prior[case]
        if any(t[k] != prev[k] for k in ("start", "end", "months", "fee_bp")) or any(
            not isclose(
                prev["models"][m][k], t["models"][m][k], rel_tol=1e-10, abs_tol=1e-11
            )
            for m in CONTROLS
            for k in ("cagr", "mdd", "final", "annual_gross_notional")
        ):
            raise ValueError(f"Control mismatch for {case}")


def _coverage(observations, prior):
    result = []
    for item in prior:
        sample = [x for x in observations if x["symbol"] == item["symbol"]]
        if (
            len(sample) != item["months"]
            or sum(x["prior_ranked"] for x in sample) != item["ranked"]
            or sum(x["prior_tilted"] for x in sample) != item["tilted"]
        ):
            raise ValueError("Unexpected prior coverage")
        counts = {
            pre + k: sum(bool(x[pre + k]) for x in sample)
            for k in COUNTS
            for pre in ("prior_", "")
        }
        other = {
            k: sum(bool(x[k]) for x in sample)
            for k in ("quarter_changed", "debt_added", "cash_added", "bounded")
        }
        result.append(
            {
                **item,
                **counts,
                **other,
                "reasons": dict(
                    Counter(x["reason"] for x in sample if not x["active"])
                ),
            }
        )
    if len(observations) != sum(r["months"] for r in result):
        raise ValueError("Unmatched observation")
    return result


def assess(tests, s):
    checks = {
        "main_pass": tests["main"]["models"]["v210"]["pass"],
        "window_majority": all(
            (s["rolling"][n]["win_rate"] or 0) > 0.5 for n in ("12", "24", "36")
        ),
        "annual_majority": (s["full_years"]["win_rate"] or 0) > 0.5,
        "interval_positive": s["paired"]["p05"] is not None and s["paired"]["p05"] > 0,
        "stress_pass": all(
            tests[k]["models"]["v210"]["pass"]
            for k in ("20bp", "no_sndk", "no_leaders")
        ),
    }
    return {**checks, "stable": all(checks.values()), "evidence": "reused_history"}


def _latest(coverage, listed, root):
    from harness.v210_foreign import foreign_rows
    from harness.v210_panel import reference

    history = History(root / "source")
    records = {r["symbol"]: reference(history, r) for r in listed}
    for row in foreign_rows(END):
        if row["symbol"] in records or row["portfolio_eligible"]:
            raise ValueError("Unexpected overlapping report panel")
        records[row["symbol"]] = {
            **{k: v for k, v in row.items() if k != "periods"},
            "basis": row["period"],
        }
    return [
        records.get(
            x["symbol"],
            {
                "asof": END,
                "symbol": x["symbol"],
                "basis": "non_company",
                "currency": None,
                "revenue": None,
                "operating": None,
                "end": None,
                "reason": x["reason"],
            },
        )
        for x in coverage
    ]


def _no_bounds(plans, tapes, observations):
    """Post-run sensitivity. Keep the same constituents, disable bounded tilts."""
    skip = {(x["asof"], x["symbol"]) for x in observations if x["bounded"]}
    days = sorted(tapes["SPY.US"])
    neutral = []
    for p in plans:
        rows = [
            dict(r, active=False) if (p["asof"], r["symbol"]) in skip else r
            for r in p["updated"]
        ]
        w = budget(rows, tapes, days, p["asof"])[2]
        neutral.append({**p, "weights": {"strict": w}})
    orders = _orders(neutral, tapes, 0.0005, "confirmed", {"strict": "strict"})
    stats, _, path = simulate(orders, END, tapes, 0.0005, models=("strict",))
    align_stats(stats, path, len(plans))
    return stats["strict"]


def run(root, previous, out):
    from harness.v210_foreign import foreign_rows, verify_frozen

    if out.exists():
        raise FileExistsError("Use a new output directory")
    if any(sha(previous / k) != v for k, v in HASHES.items()):
        raise ValueError("Unexpected V2.9 control archive")
    prior = read(previous / "results.json")
    tapes = verify_archive(root)
    count = verify_frozen(root / "source/cache")
    frozen = _plans(root, tapes)
    groups, observations, proof, latest = _enrich(root, tapes, frozen)
    core = [p for p in groups["full"] if p["asof"] >= BEGIN]
    main, daily, ledger, episodes = _test(core, END, tapes)
    tests = {"main": main}
    for name, plans, end, bp in (
        ("20bp", core, END, 20),
        ("no_sndk", groups["no_sndk"], END, 5),
        ("no_leaders", groups["no_leaders"], END, 5),
        ("early", [p for p in groups["full"] if p["asof"] < BEGIN], BEGIN, 5),
        ("first", [p for p in core if p["asof"] < CUT], CUT, 5),
        ("last", [p for p in core if p["asof"] >= CUT], END, 5),
    ):
        tests[name] = _test(plans, end, tapes, bp)[0]
    _verify(tests, prior["tests"], daily, _csv(previous / "nav.csv"))
    coverage = _coverage(observations, prior["coverage"])
    closing = _latest(coverage, latest, root)
    comparison = {
        k: stability(daily, k)
        for k in ("v1", "v29", "v210", "first_only", "wait", "rising")
    }
    result = {
        "version": "2.10",
        "execution": False,
        "actionable": False,
        "frozen": HASHES,
        "tests": tests,
        "episodes": episodes,
        "daily": daily,
        "stability": comparison,
        "coverage": coverage,
        "latest": closing,
        "assessment": assess(tests, comparison["v210"]),
        "without_bounds": _no_bounds(core, tapes, observations),
        "diagnostics": {
            "control_days": len(daily),
            "foreign_matches": count,
            "mean_share": mean(p["new_risk"]["active_share"] for p in core),
            "inherited": sum(bool(p["new_risk"]["inherited"]) for p in core),
            "confirmed_wins": sum(
                e["second_effect"] > 1e-10 for e in episodes if e["new_second"]
            ),
            "changed_dates": sum(e["old_second"] != e["new_second"] for e in episodes),
            "timing_wins": sum(
                e["timing_effect"] > 1e-10
                for e in episodes
                if e["old_second"] != e["new_second"]
            ),
            "flat": sum(p["new_risk"]["active_share"] < 1e-10 for p in core),
        },
    }
    from harness.v210_report import render

    html = render(result)
    out.mkdir(parents=True, exist_ok=False)
    for name, rows in {
        "summary": [
            dict(test=case, start=t["start"], end=t["end"], fee_bp=t["fee_bp"], **v)
            for case, t in tests.items()
            for v in t["models"].values()
        ],
        "nav": daily,
        "recovery": episodes,
        "orders": ledger,
        "triggers": [
            dict(month=p["entry"], rule=rule, **item)
            for p in core
            for rule, events in p["paths"].items()
            for item in events
        ],
        "risk": [p["new_risk"] for p in core],
        "observations": observations,
        "coverage": coverage,
        "latest": closing,
        "other_issuers": [
            {k: v for k, v in x.items() if k != "periods"}
            for p in core
            for x in foreign_rows(p["asof"])
        ],
        "annual": [
            dict(model=k, **v) for k, x in comparison.items() for v in x["annual"]
        ],
        "rolling": [
            dict(model=k, months=period, **row)
            for k, x in comparison.items()
            for period, w in x["rolling"].items()
            for row in w["windows"]
        ],
    }.items():
        table(out / (name + ".csv"), rows)
    write_json(out / "evidence.json", proof)
    (out / "report.html").write_text(html, encoding="utf8")
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("archive", "previous", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    result = run(args.archive, args.previous, args.out)
    print(result["assessment"])
    for name, x in result["tests"].items():
        print(
            name,
            *[
                f"{k} {r['cagr']:.4%}/{r['mdd']:.4%}"
                for k, r in x["models"].items()
                if k in (*CONTROLS, "v210")
            ],
        )


if __name__ == "__main__":
    main()
