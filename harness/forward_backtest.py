"""Compare early evidence with the frozen growth-inflection portfolio."""

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from math import isclose
from pathlib import Path

from analysis.ab_risk import RULES, _capped
from analysis.forward_earnings import POLICY, age, positive, project
from analysis.leading_signals import snapshot
from harness.ab_backtest import inputs
from harness.ab_bridge import bridge
from harness.ab_turnover import simulate
from harness.ab_validation import plans_for
from harness.forward_inputs import assess_release, book, generic
from harness.historical_valuation import ISSUERS, split_factor
from harness.inflection_backtest import (
    ACTIVE,
    denominator,
    diluted,
    features,
    forward,
    window,
)
from harness.inflection_backtest import plans as original_plans
from harness.quarterly_history import _filings
from harness.risk_statistics import paired_test
from harness.valuation_experiment import table
from harness.valuation_history import write_json

FOCUS = POLICY["focus"]
MODELS = (
    "legacy",
    "prior",
    "equal",
    "broad",
    "enriched",
    "probe",
    "discount",
    "broad_probe",
)
CASES = {
    "full": [],
    "double": RULES["exclusions"],
    "no_three": FOCUS,
    "no_five": RULES["exclusions"] + FOCUS,
}


def balance_index(cache, s):
    keys = (
        "CashAndCashEquivalentsAtCarryingValue",
        "LongTermDebt",
        "LongTermDebtNoncurrent",
        "LongTermDebtCurrent",
        "ShortTermBorrowings",
    )
    found = defaultdict(lambda: defaultdict(set))
    for cik in ISSUERS[s]["ciks"]:
        facts = json.loads((cache / f"CIK{cik:010d}.json").read_bytes())["facts"][
            "us-gaap"
        ]
        for k in keys:
            for x in facts.get(k, {}).get("units", {}).get("USD", []):
                found[(x["accn"], x["end"], x["filed"])][k].add(x["val"])
    result = {}
    for key, values in found.items():
        cash, total, long, current, short = [
            next(iter(values[t])) if len(values[t]) == 1 else None for t in keys
        ]
        if total is None and long is not None and current is not None:
            total = long + current
        if cash is not None and total is not None:
            result[key] = (total + (short or 0) - cash) / 1e6
    return result


def usd_millions(q):
    return {
        **q,
        **{
            k: q[k] / 1e6 if q.get(k) is not None else None
            for k in ("revenue", "prior_revenue", "operating", "prior_operating", "fcf")
        },
    }


def panel_data(source, months, records, tapes, *, include_history=False):
    cache = source / "cache"
    prior, raw = features(cache, months, records, tapes)
    evidence = defaultdict(list)
    for a in json.loads((source / "study/evidence.json").read_bytes()):
        evidence[a["symbol"]].append(a)
    data = defaultdict(dict)
    for s in sorted(raw):
        docs = _filings(cache, s)
        shares = diluted(cache, s)
        debt = balance_index(cache, s)
        if s in FOCUS:
            releases, events = book(s, "inflection"), book(s, "forward")
        for d in months[:-1]:
            legacy = prior[d].get(s)
            if legacy is None:
                continue
            qs = window(s, d, docs)
            count, basis = denominator(s, d, qs[0], shares) if qs else (None, None)
            qs = [usd_millions(q) for q in qs]
            count = count / 1e6 if positive(count) else None
            ctx = generic(s, d, qs, snapshot(evidence[s], d), evidence[s])
            if qs:
                q = qs[0]
                ctx["net_debt"] = debt.get((q["accession"], q["end"], q["filed"]))
            broad = project(s, d, qs, count, ctx)
            enriched = (
                assess_release(s, d, qs, count, ctx, releases, events)
                if s in FOCUS
                else broad
            )
            data[d][s] = {
                "price": legacy["price"],
                "basis": basis,
                "prior": legacy,
                "broad": broad,
                "enriched": enriched,
            }
            if include_history:
                by_end = {q["end"]: q for q in qs}
                if s in FOCUS:
                    by_end.update({q["end"]: q for q in releases if q["filed"] < d})
                data[d][s]["history"] = [
                    by_end[k] for k in sorted(by_end, reverse=True)[:4]
                ]
    return prior, raw, data


def resize(weights, equal, s):
    unit = POLICY["pilot"]
    w = {k: v - unit * equal[k] for k, v in weights.items()}
    w[s] = w.get(s, 0) + unit
    total = sum(weights.values())
    if min(w.values()) < 0:
        raise ValueError("Insufficient core")
    result = {k: v * total for k, v in _capped(w, RULES["max_weight"] / total).items()}
    if not isclose(sum(result.values()), total):
        raise ValueError("Changed reserve")
    return result


def choose(candidates, variant):
    choices = []
    mode = "broad" if variant in ("broad", "broad_probe") else "enriched"
    for s, item in candidates.items():
        a = item[mode]
        if not a["eligible"]:
            continue
        ratio = a["band"][1] / item["price"]
        if variant not in ("probe", "broad_probe") and ratio < POLICY["mark_floor"]:
            continue
        if (
            variant == "discount"
            and not a["stress"][0] <= item["price"] <= a["stress"][1]
        ):
            continue
        choices.append((-a["evidence"], -ratio, s))
    return min(choices)[2] if choices else None


def add_plans(baseline, prev, data, raw, sessions, drop, delay):
    plans = []
    for base, p in zip(baseline, prev):
        d = p["asof"]
        if base["asof"] != d:
            raise ValueError("Plan dates do not match")
        start = sessions[sessions.index(d) + delay]
        equal = p["weights"]["equal"]
        w = {
            "legacy": p["weights"]["old"],
            "prior": p["weights"]["new"],
            "equal": equal,
        }
        picked = {"prior": p["picks"]["new"]}
        blocked = {
            s for s, v in base["decisions"].items() if v in ACTIVE | {"conflict"}
        }
        free = (
            not picked["prior"]
            and len(blocked) < 2
            and len(equal) >= RULES["min_names"]
        )
        choices = {
            s: x for s, x in data[d].items() if s not in drop and s not in blocked
        }
        for model in MODELS[3:]:
            s = choose(choices, model) if free else None
            if s and model == "discount":
                lo, hi = choices[s]["enriched"]["stress"]
                if not lo <= raw[s][start][0] * split_factor(s, d, start) <= hi:
                    s = None
            picked[model] = s
            w[model] = resize(w["prior"], equal, s) if s else w["prior"]
        pool = set(p["pool"]) | {
            s
            for s, x in choices.items()
            if x["broad"]["eligible"] or x["enriched"]["eligible"]
        }
        if pool.intersection(drop):
            raise ValueError("Exclusion leak")
        plans.append(
            {
                "asof": d,
                "pool": sorted(pool),
                "weights": w,
                "qualified": p["qualified"],
                "picks": picked,
            }
        )
    return plans


def labels(data, plans, sessions, tapes):
    detail = []
    events = []
    last = {}
    for plan in plans:
        d = plan["asof"]
        for s, x in data[d].items():
            new = x["enriched"]
            old = x["prior"]
            broad = x["broad"]
            flags = {
                "prior_alert": old["alert"],
                "prior_lead": old["old_lead"],
                "prior_priced": old["qualified"],
                "broad_alert": broad["alert"],
                "alert": new["alert"],
                "priced": new["eligible"],
                "old_or_new": old["alert"] or old["old_lead"] or new["alert"],
                "prior_any": old["alert"] or old["old_lead"],
                "broad_any": old["alert"] or old["old_lead"] or broad["alert"],
                **{k: s == v for k, v in plan["picks"].items()},
            }
            detail.append(
                dict(
                    symbol=s,
                    day=d,
                    price=x["price"],
                    in_old_panel=old["in_old_panel"],
                    **forward(s, d, tapes, sessions),
                    basis=x["basis"],
                    **flags,
                    prior_band=old["band"],
                    band=new["band"],
                    stress=new["stress"],
                    reason=new["reason"],
                    broad_model=broad,
                    model=new,
                    prior_weight=plan["weights"]["prior"].get(s, 0),
                    new_weight=plan["weights"]["enriched"].get(s, 0),
                )
            )
            for k, v in flags.items():
                if v and not last.get((s, k)):
                    events.append(
                        dict(
                            symbol=s,
                            day=d,
                            event=k,
                            price=x["price"],
                            band=new["band"],
                            **forward(s, d, tapes, sessions),
                        )
                    )
                last[s, k] = v
    return detail, events


def score_forecasts(cache, data, end):
    """First SEC vintage after each forecast. No outcomes enter selection."""
    scores = []
    for s in sorted({k for day in data.values() for k in day}):
        docs = _filings(cache, s)
        actual = {}
        for doc in docs:
            if doc["filed"] >= end or doc["end"] in actual:
                continue
            cutoff = (date.fromisoformat(doc["filed"]) + timedelta(days=1)).isoformat()
            qs = window(s, cutoff, docs)
            if qs and qs[0]["accession"] == doc["accession"]:
                actual[doc["end"]] = usd_millions(qs[0])
        seen = set()
        for d in sorted(data):
            if s not in data[d]:
                continue
            item = data[d][s]
            a = item["enriched"]
            q = a.get("end")
            if not q or q in seen or not a.get("paths"):
                continue
            seen.add(q)
            following = [actual[k] for k in sorted(actual) if k > q]
            if not following or following[0]["end"] <= d:
                continue
            row = {
                "symbol": s,
                "day": d,
                "end": q,
                "op": a["op"],
                "sales": a["sales"],
                "guided_op": bool(a["raw_metrics"].get("next_gaap_opex_usdm")),
            }
            first = following[0]
            if not 80 <= age(first["end"], q) <= 102 or first["filed"] <= d:
                continue
            if a["next_sales"]:
                row.update(
                    predicted_sales=sum(a["next_sales"]) / 2,
                    actual_sales=first["revenue"],
                    predicted_op=a["next_op"][1],
                    actual_op=first["operating"],
                    filed=first["filed"],
                )
            if len(following) >= 4 and all(
                80 <= age(x["end"], y) <= 102
                for x, y in zip(
                    following[:4], [q] + [a0["end"] for a0 in following[:3]]
                )
            ):
                row.update(
                    ntm_sales=a["first_sales"],
                    ntm_op=a["first_op"],
                    actual_ntm_sales=sum(x["revenue"] for x in following[:4]),
                    actual_ntm_op=sum(x["operating"] for x in following[:4]),
                )
                prior = item["prior"]
                if prior.get("first_sales") and prior.get("end") == q:
                    row["prior_ntm_sales"] = prior["first_sales"] / 1e6
            scores.append(row)
    return scores


def run(source, out):
    panel, r, tapes, _ = inputs(source)
    records, _ = bridge(r)
    months = panel["months"]
    end = months[-1]
    sessions = sorted(d for d in tapes["SPY.US"] if d <= end)
    prior, raw, data = panel_data(source, months, records, tapes)
    results = []
    tests = []
    out.mkdir(parents=True, exist_ok=False)
    for case, drop in CASES.items():
        base = plans_for(months, records, tapes, drop, strict=True)
        for fee, delay in ((0.0005, 1), (0.002, 1), (0.0005, 5)):
            if case not in ("full", "double") and (fee, delay) != (0.0005, 1):
                continue
            prev = original_plans(base, prior, raw, sessions, drop, delay)
            plan = add_plans(base, prev, data, raw, sessions, drop, delay)
            stats, monthly, daily = simulate(
                plan, end, tapes, fee, delay, models=MODELS
            )
            for model, x in stats.items():
                changes = sum(
                    p["weights"][model] != p["weights"]["prior"] for p in plan
                )
                results.append(
                    dict(case=case, fee=fee, delay=delay, changes=changes, **x)
                )
            if (fee, delay) != (0.0005, 1):
                continue
            for model in MODELS[3:]:
                tests.append(
                    dict(
                        case=case,
                        model=model,
                        **paired_test(
                            [m[model + "_return"] for m in monthly],
                            [m["prior_return"] for m in monthly],
                            block=12,
                        ),
                    )
                )
            for m, p in zip(monthly, plan):
                m.update(picks=p["picks"])
            table(out / f"{case}_monthly.csv", monthly)
            table(out / f"{case}_daily.csv", daily)
            if case == "full":
                detail, events = labels(data, plan, sessions, tapes)
                table(out / "signals.csv", detail)
                table(out / "events.csv", events)
    table(out / "summary.csv", results)
    table(out / "forecast_scores.csv", score_forecasts(source / "cache", data, end))
    table(out / "comparisons.csv", tests)
    table(out / "coverage.csv", panel["coverage"])
    write_json(
        out / "results.json",
        {
            "start": months[0],
            "end": end,
            "policy": POLICY,
            "results": results,
            "comparisons": tests,
            "events": events,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.source, args.output)
