"""Point-in-time operating growth screen and same-pool ranking experiment."""

import argparse
from collections import Counter
from datetime import date
from functools import partial
from math import prod
from pathlib import Path
from statistics import mean, median

from analysis.growth_regime import RULES, choose, growth_signal
from harness.quarterly_history import quarterly_panel
from harness.valuation_experiment import (
    adjacent,
    portfolios,
    read,
    sha,
    signals,
    table,
    validated_prices,
)
from harness.valuation_history import write_json
from watchlist_utils import load_watchlist

COMMON = {
    "old": partial(choose, model="old"),
    "dcf": partial(choose, model="pure"),
    "new": choose,
    "growth": partial(choose, growth=True),
}
FREE = {k: COMMON[k] for k in ("new", "growth")}


def observed(panel, cpi, report, rules=RULES):
    records = signals(panel, cpi, forecast_sales=True)
    for r in records:
        q = report[r["symbol"]][r["day"]]
        if (
            q["symbol"] != r["symbol"]
            or q["day"] != r["day"]
            or any(src["filed"] >= r["day"] for src in q.get("sources", []))
        ):
            raise ValueError("Quarterly cut-off mismatch")
        r["growth"] = growth_signal(q, r["day"], rules)
        r["pure"] = r["old_pure"][1] if r["old_pure"] else None
        r["quarter_key"] = q.get("accession")
    return records


def candidate_outcomes(records, months, tapes, holdings, fee):
    """Labels joined after ranking. Never feed future returns to the selector."""
    positions = {h["asof"]: h for h in holdings}
    targets = dict(zip(months, months[12:]))
    following = dict(adjacent(sorted(tapes["SPY.US"])))
    outcomes = []
    for r in records:
        s, d = r["symbol"], r["day"]
        pick = positions.get(d, {})
        feature = r["growth"]
        x = {
            "symbol": s,
            "asof": d,
            "price": r["price"],
            "old": r["old"],
            "annual": r["new"],
            "discount": r["new_zone"],
            "discount_hit": bool(
                r["new_zone"] and r["new_zone"][0] <= r["price"] <= r["new_zone"][-1]
            ),
            "pure": r["pure"],
            "cape": r["cape"],
            "joint_old_rule": r["combined"],
            "filed": feature.get("filed"),
            "accession": r["quarter_key"],
            **feature,
            "paired": bool(r["old"] and r["new"]),
            "entry": following.get(d),
            "exit": targets.get(d),
            **{name + "_held": s in pick.get(name, []) for name in COMMON},
        }
        if d in targets:

            def gain(t, x=x):
                series = tapes[t]
                return (1 - fee) * series[x["exit"]][1] / (
                    (1 + fee) * series[x["entry"]][0]
                ) - 1

            ret = gain(s)
            excess = ret - gain("QQQ.US")
            x.update(
                ret=ret,
                excess=excess,
                opportunity=ret >= RULES["strong_outcome_12m"]
                and excess >= RULES["excess_vs_qqq_12m"],
            )
        outcomes.append(x)
    return outcomes


def annual_errors(panel, records):
    """Check the old annual sales assumption, using the first observable vintage for both dates."""
    first = {}
    for item in sorted(panel["rows"], key=lambda x: x["day"]):
        y = item["years"][-1]
        first.setdefault((item["symbol"], y["year"]), (item["day"], y))
    by_day = {(r["symbol"], r["day"]): r for r in records}
    checks = []
    for (sym, year), (day, origin) in sorted(first.items()):
        signal = by_day[sym, day]
        if not signal.get("annual_revenue_forecast"):
            continue
        predicted = signal["annual_revenue_forecast"]
        due, actual = first.get((sym, year + 1), (None, None))
        sample = {
            "symbol": sym,
            "asof": day,
            "year": year,
            "forecast": predicted,
            "source": origin["accession"],
            "naive": origin["revenue"],
            "status": "unscored",
        }
        checks.append(sample)
        if (
            not actual
            or not actual.get("revenue")
            or actual["revenue"] <= 0
            or not day < actual["end"] < actual["filed"] < due
            or not 345
            <= (
                date.fromisoformat(actual["end"]) - date.fromisoformat(origin["end"])
            ).days
            <= 380
        ):
            continue
        sample.update(
            actual=actual["revenue"],
            days_to_period_end=(
                date.fromisoformat(actual["end"]) - date.fromisoformat(day)
            ).days,
            first_seen=due,
            source_next=actual["accession"],
            error=predicted / actual["revenue"] - 1,
            naive_error=origin["revenue"] / actual["revenue"] - 1,
            status="matched",
        )
    scored = [x for x in checks if x["status"] == "matched"]
    stats = {"forecasts": len(checks), "scored": len(scored)}
    if scored:
        stats.update(
            mape=mean(abs(r["error"]) for r in scored),
            bias=mean(r["error"] for r in scored),
            naive_mape=mean(abs(r["naive_error"]) for r in scored),
        )
        long_window = [s for s in scored if s["days_to_period_end"] >= 270]
        if long_window:
            stats["at_least_270d"] = {
                "n": len(long_window),
                "mape": mean(abs(r["error"]) for r in long_window),
                "naive_mape": mean(abs(r["naive_error"]) for r in long_window),
            }
    return checks, stats


def events(rows):
    """Do not count a repeated monthly signal as another independent bet."""
    last = {}
    result = []
    for x in sorted(rows, key=lambda x: (x["asof"], x["symbol"])):
        if not x["eligible"] or not x["exit"] or x["asof"] < last.get(x["symbol"], ""):
            continue
        result.append(x)
        last[x["symbol"]] = x["exit"]
    return result


def quality(outcomes):
    sample = [x for x in outcomes if x.get("exit") and x["paired"]]
    counts = []
    opportunities = sum(x["opportunity"] for x in sample)
    for model in COMMON:
        selected = [x for x in sample if x[model + "_held"]]
        captured = sum(x["opportunity"] for x in selected)
        counts.append(
            {
                "model": model,
                "denominator": opportunities,
                "hits": captured,
                "n": len(selected),
                "hit_fraction": captured / len(selected) if selected else None,
                "recall": captured / opportunities if opportunities else None,
                "losses": sum(x["ret"] < 0 for x in selected),
            }
        )
    return counts


def event_stats(records):
    if not records:
        return {"count": 0}
    return {
        "count": len(records),
        "symbols": len({r["symbol"] for r in records}),
        "losses": sum(r["ret"] < 0 for r in records),
        "big_winners": sum(r["opportunity"] for r in records),
        "median_return": median(x["ret"] for x in records),
        "median_excess": median(x["excess"] for x in records),
        "wins_qqq": sum(x["excess"] > 0 for x in records),
    }


def capture(orders, symbol):
    details = []
    for start, end in [
        (orders[0]["entry"][:7], orders[-1]["entry"][:7]),
        ("2023-01", "2024-12"),
        ("2023-01", "2023-12"),
        ("2024-01", "2024-12"),
    ]:
        subset = [r for r in orders if start <= r["entry"][:7] <= end]
        for name in COMMON:
            selected = [r for r in subset if symbol in r[name]]
            details.append(
                {
                    "start": start,
                    "end": end,
                    "model": name,
                    "n": len(selected),
                    "first": selected[0]["entry"] if selected else None,
                    "total": len(subset),
                    "portfolio_return": prod(1 + r[name + "_return"] for r in subset)
                    - 1
                    if subset
                    else None,
                }
            )
    return details


def run(
    panel_path, cpi_path, cache, out, qqq_cache=None, focus="NVDA.US", prior_path=None
):
    panel = read(panel_path)
    if [x["symbol"] for x in panel["coverage"]] != list(load_watchlist()):
        raise ValueError("Watchlist differs from panel. Rebuild it before comparing.")
    if len(panel["months"]) < 2:
        raise ValueError("Need completed months")
    if out.exists() and any(out.iterdir()):
        raise ValueError("Use a new study directory")
    out.mkdir(parents=True, exist_ok=True)
    # Quarterly reconstruction cannot see outcome labels or even the stock price.
    reports = quarterly_panel(
        cache,
        {"rows": [{"symbol": r["symbol"], "day": r["day"]} for r in panel["rows"]]},
    )
    recs = observed(panel, read(cpi_path), reports)
    if not any(x["growth"]["stage"] != "missing" for x in recs):
        raise ValueError("No usable quarterly comparisons. Check SEC cache.")
    _, tapes = validated_prices(panel, recs, cache, qqq_cache or cache)
    checked = False
    if prior_path:
        prior = read(prior_path)
        if sha(panel_path) != prior["panel"] or sha(cpi_path) != prior["cpi"]:
            raise ValueError("Historical baseline inputs differ")
    cost = RULES["fee"]
    stats = []
    base = None
    for case, fee, delay, drop in [
        ("common", cost, 1, ()),
        ("independent", cost, 1, ()),
        ("independent_without_focus", cost, 1, (focus,)),
        ("without_focus", cost, 1, (focus,)),
        ("later", cost, 1, ()),
        ("cost", 0.002, 1, ()),
        ("delay", cost, 2, ()),
        ("growth15", cost, 1, ()),
        ("growth25", cost, 1, ()),
    ]:
        months = [d for d in panel["months"] if case != "later" or d >= "2020-12-01"]
        if len(months) < 2:
            continue
        use = recs
        if case in {"growth15", "growth25"}:
            rules = {**RULES, "revenue_yoy": int(case[-2:]) / 100}
            use = [
                {
                    **r,
                    "growth": growth_signal(
                        reports[r["symbol"]][r["day"]], r["day"], rules
                    ),
                }
                for r in recs
            ]
        free = case.startswith("independent")
        summary, holdings, nav = portfolios(
            months,
            use,
            tapes,
            fee,
            drop,
            delay,
            selectors=FREE if free else COMMON,
            eligible=(lambda r: bool(r["new"])) if free else None,
        )
        stats.extend({"case": case, **s} for s in summary)
        if case == "common":
            base = holdings
            if prior_path:
                lookup = {
                    r["model"]: r for r in prior["comparisons"] if r["case"] == "base"
                }
                for series in summary:
                    if (
                        series["model"] != "growth"
                        and series["model"] != "dcf"
                        and any(
                            series[k] != lookup[series["model"]][k]
                            for k in ("cagr", "mdd", "months", "total")
                        )
                    ):
                        raise ValueError("Previous matched benchmark changed")
                checked = True
            table(out / "nav.csv", nav)
        if case in ("common", "independent"):
            table(out / (case + "_holdings.csv"), holdings)
        if case == "independent":
            table(out / "independent_nav.csv", nav)
            independent = holdings
    labeled = candidate_outcomes(recs, panel["months"], tapes, base, cost)
    free_picks = {x["asof"]: x for x in independent}
    for row in labeled:
        for m in FREE:
            row["independent_" + m] = row["symbol"] in free_picks.get(
                row["asof"], {}
            ).get(m, [])
    errors, audit = annual_errors(panel, recs)
    hits = events(labeled)
    coverage = []
    for issuer in panel["coverage"]:
        s = issuer["symbol"]
        rows = [r for r in labeled if r["symbol"] == s]
        active = [x for x in rows if x["eligible"]]
        tests = [x for x in hits if x["symbol"] == s]
        coverage.append(
            {
                "symbol": s,
                "months": len(rows),
                "common": sum(x["paired"] for x in rows),
                "valid": sum(x["stage"] != "missing" for x in rows),
                "flagged": len(active),
                "filings": len({x["period"] for x in active}),
                "first_flag": active[0]["asof"] if active else None,
                "independent_growth": sum(r["independent_growth"] for r in rows),
                **{m: sum(x[m + "_held"] for x in rows) for m in COMMON},
                **event_stats(tests),
                "gap": issuer.get("reason")
                or (
                    "、".join(rows[-1]["reasons"])
                    if rows and rows[-1]["stage"] == "missing"
                    else ""
                ),
            }
        )
    focus_rows = [x for x in labeled if x["symbol"] == focus]
    output = {
        "focus": focus,
        "policy": RULES,
        "baseline_checked": checked,
        "input_hashes": {
            k: sha(v) for k, v in (("panel", panel_path), ("cpi", cpi_path))
        },
        "portfolios": stats,
        "opportunities": quality(labeled),
        "opportunities_without_focus": quality(
            [x for x in labeled if x["symbol"] != focus]
        ),
        "substitutions": dict(
            Counter(t for row in base for t in set(row["growth"]) - set(row["new"]))
        ),
        "annual_validation": audit,
        "capture": capture(base, focus),
        "events": event_stats(hits),
        "events_without_focus": event_stats([x for x in hits if x["symbol"] != focus]),
        "coverage": coverage,
        "counts": dict(Counter(x["stage"] for x in labeled)),
        "n": len(labeled),
        "n_common": sum(x["paired"] for x in labeled),
        "n_independent": sum(bool(x["annual"]) for x in labeled),
        "active_months": sum(set(h["new"]) != set(h["growth"]) for h in base),
    }
    for filename, items in (
        ("coverage", coverage),
        ("portfolios", stats),
        ("signals", labeled),
        ("events", hits),
        ("focus", focus_rows),
        ("capture", output["capture"]),
        ("opportunities", output["opportunities"]),
        ("annual_validation", errors),
    ):
        table(out / (filename + ".csv"), items)
    write_json(out / "quarters.json", reports)
    output["outputs"] = {p.name: sha(p) for p in sorted(out.iterdir()) if p.is_file()}
    write_json(out / "results.json", output, immutable=True)
    return output


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("panel", "cpi", "cache", "output"):
        p.add_argument(name, type=Path)
    p.add_argument("--qqq-cache", type=Path)
    p.add_argument("--focus", default="NVDA.US")
    p.add_argument("--previous", type=Path)
    a = p.parse_args()
    result = run(a.panel, a.cpi, a.cache, a.output, a.qqq_cache, a.focus, a.previous)
    print(result["n"], "observations", result["counts"])
    for item in result["portfolios"]:
        if item["case"] == "common":
            print(item["model"], f"{item['cagr']:.2%}", f"{item['mdd']:.2%}")
