"""Frozen controls, funded exposure overlay and independent event/forecast checks."""

from collections import Counter
from math import isclose
from statistics import mean, median

from analysis.investment_policy import portfolio
from analysis.operating_paths import valuation
from harness.ab_turnover import simulate
from harness.historical_valuation import read_series
from harness.investment_orders import MODELS, orders
from harness.v2_backtest import _csv
from harness.v24_replay import read
from harness.v25_replay import END, align_stats
from harness.v28_replay import REF
from harness.v29_replay import BEGIN, CUT
from harness.v29_stability import evaluate as stability
from harness.v211_replay import _evidence
from harness.v212_entries import evaluate
from harness.v212_replay import (
    FOCUS,
    OBS,
    _check,
    _plan,
    _portfolio,
    _realized,
    divergence,
)
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

PROTOCOL = "3a362fd291d275f60f3180c746ee256569bcdc77471c1437315cd9b3c54a9a3f"


def _inputs(root, prior, baseline):
    hashes = read(REF / "v211-baseline.json")["sha256"]
    if (
        sha(REF / "investment-acceptance.md") != PROTOCOL
        or sha(prior / "observations.csv") != OBS
        or any(
            sha(baseline / name) != hashes["results/" + name]
            for name in ("results.json", "nav_main.csv", "nav_no_sndk.csv")
        )
    ):
        raise ValueError("Changed study or frozen evidence")
    observations = {
        (x["asof"], x["symbol"]): x for x in _csv(prior / "observations.csv")
    }
    tapes, groups, panel, _, _ = _evidence(root, prior)
    raw = {
        s: read_series(root / "source/cache", s, "none", END)
        for s in sorted({s for _, s in observations})
    }
    return observations, tapes, groups, panel, raw


def _join(log, r, observation):
    fcf = observation["fcf_ttm"]
    v = valuation(r, float(fcf) if fcf else None)
    row = {
        k: log[k]
        for k in (
            "asof",
            "entry",
            "symbol",
            "price",
            "filed",
            "reason",
            "active",
            "weight_v211",
            "weight_v212",
        )
    }
    row.update(
        mode=None,
        band=None,
        quality=None,
        old_entry=None,
        value_entry=None,
        new_entry=None,
        paired=False,
    )
    if v is None:
        return row
    if not log["paired"]:
        raise ValueError("Unpaired comparison")
    row.update(
        {
            k: v[k]
            for k in (
                "mode",
                "band",
                "quality",
                "cash_bonus",
                "old_entry",
                "spread",
                "old_spread",
                "check",
                "old_mid",
            )
        }
    )
    row.update(
        paired=True,
        old_sales3=log["old_sales3"],
        old_margin3=log["old_margin3"],
        new_sales3=v["base"]["sales3"],
        new_margin3=v["base"]["op3"] / v["base"]["sales3"],
        value_entry=log["new_entry"],
        new_entry=v["entry"],
        hurdle=v["hurdle"],
    )
    return row


def _prepare(observations, tapes, groups, panel, raw):
    sessions = sorted(tapes["SPY.US"])
    paths, logs = {}, {}
    for case, group in groups.items():
        name = "main" if case == "full" else case
        paths[name], logs[name] = [], []
        previous = None
        for p in group:
            d = p["asof"]
            if d < BEGIN:
                continue
            plan, lines = _plan(p, observations, tapes, raw, sessions, panel)
            records = {r["symbol"]: r for r in p["updated"]}
            rows = {
                x["symbol"]: _join(
                    x, records[x["symbol"]], observations[d, x["symbol"]]
                )
                for x in lines
            }
            if set(rows) != set(p["pool"]) or (
                paths[name] and paths[name][-1]["asof"][:7] >= d[:7]
            ):
                raise ValueError("Duplicate rebalance or incomplete pool")
            previous = portfolio(
                plan["weights"]["v211"],
                {s: {**r, "entry": r["new_entry"]} for s, r in rows.items()},
                previous,
            )
            plan["weights"]["candidate"] = previous["weights"]
            plan["withheld"] = previous["withheld"]
            for s, row in rows.items():
                row.update(
                    weight_candidate=previous["weights"][s],
                    steps=previous["steps"][s],
                    decision=previous["states"][s],
                )
                logs[name].append(row)
            paths[name].append(plan)
    if len(logs["main"]) != len(observations):
        raise ValueError("Incomplete panel")
    return paths, logs


def _funded(plans, tapes, end, bp):
    test, nav, controls = _portfolio(plans, tapes, end, bp)
    fee = bp / 10000
    stats, trades, marks = simulate(
        orders(plans, tapes, fee), end, tapes, fee, models=MODELS
    )
    align_stats(stats, marks, len(plans))
    if [x["day"] for x in nav] != [x["day"] for x in marks] or [
        x["entry"] for x in controls if x["calendar"] == "confirmed"
    ] != [x["entry"] for x in trades]:
        raise ValueError("Unmatched position calendar")
    for item, new in zip(nav, marks):
        item.update(new)
    test["models"].update(stats)
    test["mean_withheld"] = mean(p["withheld"] for p in plans)
    test["max_withheld"] = max(p["withheld"] for p in plans)
    return test, nav, trades


def _audit_controls(nav, test, key, baseline, controls):
    if key in ("main", "no_sndk"):
        if len(nav) != 1232:
            raise ValueError("Incomplete daily marks")
        _check(nav, _csv(baseline / ("nav_" + key + ".csv")))
    for m in ("v211", "v1", "watchlist", "matched_equal"):
        for field in ("cagr", "mdd", "final", "annual_gross_notional"):
            if not isclose(
                controls[key]["models"][m][field],
                test["models"][m][field],
                rel_tol=1e-11,
                abs_tol=1e-11,
            ):
                raise ArithmeticError("Baseline drift: " + key)


def _gaps(rows):
    paired = [r for r in rows if r["paired"]]
    result = divergence([{**r, "relief": 0} for r in rows])
    result.pop("widened")
    valid = [r for r in paired if r["new_entry"] and r["old_entry"]]
    result.update(
        cash_bonus_count=sum(r["cash_bonus"] for r in paired),
        comparable_zones=len(valid),
        higher_ceiling=sum(r["new_entry"][1] > r["old_entry"][1] for r in valid),
        wider_width=sum(
            r["new_entry"][1] - r["new_entry"][0]
            > r["old_entry"][1] - r["old_entry"][0] + 1e-10
            for r in valid
        ),
        missing_zone_holds=sum(
            not r["new_entry"] and (not r["quality"] or r["price"] > r["band"][2])
            for r in paired
        ),
    )
    return result


def _by_company(years):
    for s in sorted({r["symbol"] for r in years}):
        rows = [r for r in years if r["symbol"] == s]
        yield {
            "symbol": s,
            "n": len(rows),
            **{
                k: median(abs(r[k + "_error"]) for r in rows)
                for k in ("old_sales", "new_sales", "old_margin", "new_margin")
            },
        }


def _events(logs, tapes, raw):
    stats, events = evaluate(logs, tapes, END, raw=raw)
    evidence = {(r["asof"], r["symbol"]): r["quality"] for r in logs}
    for e in events:
        e["quality"] = evidence[e["asof"], e["symbol"]]
    for model, item in stats.items():
        mature = [
            e
            for e in events
            if e["model"] == model
            and e["months"] == 6
            and e["filled"]
            and e["status"] == "complete"
        ]
        item["quality6"] = sum(e["quality"] is True for e in mature)
        item["issuers6"] = dict(sorted(Counter(e["symbol"] for e in mature).items()))
        item["months6"] = len({e["asof"] for e in mature})
    return stats, events


def _beats(test, m):
    new, ref = test["models"]["candidate"], test["models"][m]
    return new["cagr"] > ref["cagr"] + 1e-10 and new["mdd"] >= ref["mdd"] - 1e-10


def _decision(result):
    tests = result["tests"]
    primary = tests["no_sndk"]
    real = result["realized"]["all"]
    div = result["divergence"]["main"]
    values = {
        "spread": bool(div["n"])
        and div["spread"]["median"] < div["old_spread"]["median"],
        **{
            k: bool(real["n"])
            and real["new_" + k]["medae"] <= real["old_" + k]["medae"]
            for k in ("sales", "margin")
        },
    }

    def held(case, m):
        return result["entries"][case][m]["horizons"]["6"]["filled"]

    new, old = held("no_sndk", "new"), held("no_sndk", "old")
    stripped = held("no_leaders", "new")
    count = len(result["entries"]["no_sndk"]["new"]["issuers6"])
    entry = {
        "sufficient": new["n"] >= 20 and count >= 5,
        "more": new["n"] > old["n"],
        "excess": bool(new["n"] and old["n"])
        and new["excess"] > 0
        and new["excess"] >= old["excess"],
        "drawdown": bool(new["n"] and old["n"]) and new["mean_mdd"] >= old["mean_mdd"],
        "excluding_three": bool(stripped["n"]) and stripped["excess"] > 0,
    }
    funded = {
        "primary": _beats(primary, "v211") and _beats(primary, "watchlist"),
        "matched": primary["models"]["candidate"]["cagr"]
        > primary["models"]["risk_matched"]["cagr"] + 1e-10,
        "stress": all(
            _beats(v, "watchlist") for v in tests.values() if v is not primary
        ),
    }
    for m, r in result["stability"]["no_sndk"].items():
        funded["years_" + m] = r["full_years"]["win_rate"] > 0.5
        funded["rolling_" + m] = all(
            r["rolling"][k]["win_rate"] > 0.5 for k in ("12", "24", "36")
        )
        funded["interval_" + m] = r["paired"]["p05"] > 0
    return {
        k: {"checks": v, "pass": all(v.values())}
        for k, v in (("valuation", values), ("entry", entry), ("portfolio", funded))
    }


def replay(root, prior, baseline, out):
    """Write to the caller's unpublished staging directory. Never re-fit on labels."""
    observations, tapes, groups, panel, raw = _inputs(root, prior, baseline)
    paths, logs = _prepare(observations, tapes, groups, panel, raw)
    controls = read(baseline / "results.json")["tests"]
    result = {
        "execution": False,
        "protocol": PROTOCOL,
        "controls_verified": False,
        "tests": {},
        "divergence": {},
        "entries": {},
        "stability": {},
    }
    ex = paths["no_sndk"]
    for key, plans, end, bp in (
        ("no_sndk", ex, END, 5),
        ("main", paths["main"], END, 5),
        ("no_leaders", paths["no_leaders"], END, 5),
        ("no_sndk_20bp", ex, END, 20),
        ("no_sndk_early", [p for p in ex if p["asof"] < CUT], CUT, 5),
        ("no_sndk_late", [p for p in ex if p["asof"] >= CUT], END, 5),
    ):
        test, nav, trades = _funded(plans, tapes, end, bp)
        _audit_controls(nav, test, key, baseline, controls)
        result["tests"][key] = test
        table(out / ("nav_" + key + ".csv"), nav)
        table(out / ("orders_" + key + ".csv"), trades)
        if key in ("no_sndk", "main"):
            result["stability"][key] = {
                k: stability(nav, "candidate", k) for k in ("watchlist", "v211")
            }
    result["controls_verified"] = True
    for case, rows in logs.items():
        result["divergence"][case] = _gaps(rows)
        result["entries"][case], events = _events(rows, tapes, raw)
        table(out / ("observations_" + case + ".csv"), rows)
        table(out / ("events_" + case + ".csv"), events)
    result["realized"], years = _realized(logs["main"], observations)
    table(out / "realized3.csv", years)
    result["issuers"] = list(_by_company(years))
    table(out / "forecast_errors.csv", result["issuers"])
    result["focus"] = {
        s: _gaps([x for x in logs["main"] if x["symbol"] == s]) for s in FOCUS
    }
    result["coverage"] = dict(
        sorted(Counter(r["symbol"] for r in logs["main"] if r["paired"]).items())
    )
    result["pool"] = sorted({r["symbol"] for r in logs["main"]})
    result["decision"] = _decision(result)
    table(
        out / "summary.csv",
        [
            {"pool": k, "model": m, **v}
            for k, t in result["tests"].items()
            for m, v in t["models"].items()
        ],
    )
    write_json(out / "results.json", result)
    return result
