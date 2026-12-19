"""Growth persistence: a paired comparison with the previous forward overlay."""

import argparse
from datetime import date, timedelta
from pathlib import Path

from analysis.ab_risk import RULES
from analysis.growth_duration import RULES as DURATION
from analysis.growth_duration import evaluate, watch
from harness.forward_backtest import (
    add_plans,
    bridge,
    inputs,
    original_plans,
    panel_data,
    plans_for,
    simulate,
    table,
    usd_millions,
    write_json,
)
from harness.inflection_backtest import forward, window
from harness.quarterly_history import _filings
from harness.risk_statistics import paired_test

CASES = {
    "full": [],
    "no_sndk": ["SNDK.US"],
    "no_three": ["SNDK.US", "BE.US", "MRVL.US"],
    "no_leaders": ["SNDK.US", "NVDA.US", "SMCI.US"],
}
MODELS = ("previous", "duration", "equal", "union", "watchlist", "strict")


def enrich(data):
    for d, by_symbol in data.items():
        for s, item in by_symbol.items():
            old = item["enriched"]
            updated = evaluate(old, item["history"])
            updated["evidence"] = old.get("evidence", 0)
            item["duration"] = updated
            item["early"] = watch(s, d)["confirmed"]


def equal_weight(names):
    return {s: 1 / len(names) for s in sorted(names)}


def targets(months, records, tapes, drop, prior, raw, data, sessions, delay=1):
    base = plans_for(months, records, tapes, drop, strict=True)
    previous = original_plans(base, prior, raw, sessions, drop, delay)
    old = add_plans(base, previous, data, raw, sessions, drop, delay)
    updated = {
        d: {s: {**a, "enriched": a["duration"]} for s, a in items.items()}
        for d, items in data.items()
    }
    new = add_plans(base, previous, updated, raw, sessions, drop, delay)
    plans = []
    for a, b in zip(old, new):
        d = a["asof"]
        universe = set(data[d]) - set(drop)
        union = set(a["pool"]) | set(b["pool"])
        if not union <= universe:
            raise ValueError("Missing as-of quote")
        w = {
            "previous": a["weights"]["enriched"],
            "duration": b["weights"]["enriched"],
            "strict": b["weights"]["discount"],
            "equal": a["weights"]["equal"],
            "union": equal_weight(union),
            "watchlist": equal_weight(universe),
        }
        picks = {
            "previous": a["picks"]["enriched"],
            "duration": b["picks"]["enriched"],
            "strict": b["picks"]["discount"],
            "shared": a["picks"]["prior"],
        }
        if any(not set(x) <= universe for x in w.values()) or set(
            picks.values()
        ).intersection(drop):
            raise ValueError("Exclusion or availability leak")
        plans.append(
            {
                "asof": d,
                "pool": sorted(universe),
                "qualified": sorted(union),
                "picks": picks,
                "weights": w,
            }
        )
    return plans


def forecast_errors(cache, month_data, end):
    """Score only the first prediction per fiscal period against original filings."""
    result = []
    for s in sorted({s for a in month_data.values() for s in a}):
        docs = _filings(cache, s)
        actual = {}
        for doc in docs:
            if doc["filed"] >= end or doc["end"] in actual:
                continue
            day = (date.fromisoformat(doc["filed"]) + timedelta(days=1)).isoformat()
            qs = window(s, day, docs)
            if qs and qs[0]["accession"] == doc["accession"]:
                actual[doc["end"]] = usd_millions(qs[0])
        seen = set()
        for d in sorted(month_data):
            row = month_data[d].get(s, {}).get("duration", {})
            if not row.get("scenarios") or row["end"] in seen:
                continue
            q = row["end"]
            seen.add(q)
            following = [actual[k] for k in sorted(actual) if k > q]
            for h in (3, 5):
                trailing = following[: 4 * h]
                forecast = {
                    "symbol": s,
                    "day": d,
                    "end": q,
                    "duration": row["years"],
                    "horizon": h,
                    "old": row["scenarios"]["prior"]["sales"][h - 1],
                    "new": row["sales"][h - 1],
                    "status": "not_due"
                    if (date.fromisoformat(end) - date.fromisoformat(q)).days < 365 * h
                    else "gap",
                }
                result.append(forecast)
                if (
                    len(trailing) != 4 * h
                    or trailing[0]["end"] <= d
                    or any(x["filed"] <= d for x in trailing)
                ):
                    continue
                prev = q
                for a in trailing:
                    if (
                        date.fromisoformat(a["start"]) - date.fromisoformat(prev)
                    ).days != 1:
                        break
                    prev = a["end"]
                else:
                    val = sum(a["revenue"] for a in trailing[-4:])
                    forecast.update(
                        status="matched",
                        actual=val,
                        target_end=prev,
                        last_filed=max(x["filed"] for x in trailing),
                        old_err=abs(forecast["old"] / val - 1),
                        new_err=abs(forecast["new"] / val - 1),
                    )
    return result


def signal_rows(plans, data, sessions, tapes):
    rows = []
    events = []
    previous = {}
    for plan in plans:
        d = plan["asof"]
        for s, x in data[d].items():
            a, b = x["enriched"], x["duration"]
            flags = {
                "old_alert": a["alert"],
                "new_alert": a["alert"] or x["early"],
                "earlier_evidence": x["early"],
                "old_eligible": a["eligible"],
                "duration_eligible": b["eligible"],
                **{k + "_seat": s == v for k, v in plan["picks"].items()},
            }
            rows.append(
                dict(
                    symbol=s,
                    day=d,
                    price=x["price"],
                    **flags,
                    prior_band=a.get("band"),
                    new_band=b.get("band"),
                    persistence=b,
                    old_weight=plan["weights"]["previous"].get(s, 0),
                    new_weight=plan["weights"]["duration"].get(s, 0),
                )
            )
            for k, v in flags.items():
                if v and not previous.get((s, k)):
                    events.append(
                        dict(
                            symbol=s,
                            day=d,
                            event=k,
                            price=x["price"],
                            **forward(s, d, tapes, sessions),
                        )
                    )
                previous[s, k] = v
    return rows, events


def run(source, out):
    panel, records, tapes, _ = inputs(source)
    records, _ = bridge(records)
    months = panel["months"]
    end = months[-1]
    sessions = sorted(d for d in tapes["SPY.US"] if d <= end)
    prior, raw, data = panel_data(source, months, records, tapes, include_history=True)
    enrich(data)
    out.mkdir(parents=True, exist_ok=False)
    summary = []
    comparison = []
    for case, drop in CASES.items():
        for fee, delay in ((RULES["fee"], 1), (0.002, 1), (RULES["fee"], 5)):
            if case not in ("full", "no_sndk") and (fee != RULES["fee"] or delay != 1):
                continue
            plans = targets(
                months, records, tapes, drop, prior, raw, data, sessions, delay
            )
            stats, monthly, daily = simulate(
                plans, end, tapes, fee, delay, models=MODELS
            )
            for k, row in stats.items():
                summary.append(
                    dict(
                        case=case,
                        fee=fee,
                        delay=delay,
                        changed=sum(m[k] != m["previous"] for m in monthly),
                        **row,
                    )
                )
            if fee != RULES["fee"] or delay != 1:
                continue
            for x, p in zip(monthly, plans):
                x["picks"] = p["picks"]
            table(out / f"{case}_monthly.csv", monthly)
            table(out / f"{case}_daily.csv", daily)
            for ref in ("previous", "watchlist", "equal", "union"):
                comparison.append(
                    dict(
                        case=case,
                        ref=ref,
                        **paired_test(
                            [m["duration_return"] for m in monthly],
                            [m[ref + "_return"] for m in monthly],
                            block=12,
                        ),
                    )
                )
            if case == "full":
                signals, events = signal_rows(plans, data, sessions, tapes)
                table(out / "signals.csv", signals)
                table(out / "events.csv", events)
    table(out / "forecast_scores.csv", forecast_errors(source / "cache", data, end))
    table(out / "coverage.csv", panel["coverage"])
    table(out / "summary.csv", summary)
    table(out / "comparisons.csv", comparison)
    write_json(
        out / "results.json",
        {
            "policy": DURATION,
            "summary": summary,
            "comparisons": comparison,
            "events": events,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    run(options.source, options.output)
