"""Offline, monthly matched comparison against the strict A+B bridge."""

import argparse
import json
from collections import defaultdict
from datetime import date, timedelta
from math import isclose
from pathlib import Path

from analysis.ab_risk import RULES, _capped
from analysis.growth_regime import RULES as GROWTH
from analysis.growth_regime import numeric
from analysis.inflection import POLICY, assess
from harness.ab_backtest import inputs
from harness.ab_bridge import bridge
from harness.ab_turnover import simulate
from harness.ab_validation import plans_for
from harness.growth_backtest import annual_errors
from harness.historical_valuation import ISSUERS, read_series, split_factor
from harness.quarterly_history import _filings, _point
from harness.risk_statistics import paired_test
from harness.valuation_experiment import table
from harness.valuation_history import write_json

ACTIVE = {"growth", "direct", "corroborated"}
VARIANTS = ("new", "same_pool", "missing_only", "ungated", "discount")
MODELS = ("old", "equal", "expanded_equal", *VARIANTS)
SHARE_TAG = "WeightedAverageNumberOfDilutedSharesOutstanding"


def shift(day, n):
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def diluted(cache, s):
    result = defaultdict(list)
    for cik in ISSUERS[s]["ciks"]:
        facts = json.loads((cache / f"CIK{cik:010d}.json").read_bytes())["facts"]
        for item in (
            facts["us-gaap"].get(SHARE_TAG, {}).get("units", {}).get("shares", [])
        ):
            result[item["accn"]].append(item)
    return result


def denominator(s, day, q, shares):
    values = defaultdict(set)
    for row in shares[q["accession"]]:
        if not (
            row["end"] == q["end"] and row["filed"] == q["filed"] and row.get("start")
        ):
            continue
        if row["start"] == q["start"]:
            values["quarter"].add(row["val"])
        elif (
            q["fp"] == "FY"
            and 350
            <= (date.fromisoformat(q["end"]) - date.fromisoformat(row["start"])).days
            <= 380
        ):
            values["annual_proxy"].add(row["val"])
    for basis in ("quarter", "annual_proxy"):
        if not values[basis]:
            continue
        if len(values[basis]) != 1:
            break
        x = next(iter(values[basis]))
        if numeric(x) and x > 0:
            return x * split_factor(s, q["filed"], day), basis
        break
    return None, None


def window(s, day, docs):
    # Each quarter is frozen at its own filing. No future refile, no lookback through a hole.
    known = {x["end"]: x for x in docs if x["filed"] < day}
    quarters = []
    end = max(known, default=None)
    while end in known and len(quarters) < 4:
        doc = known[end]
        cutoff = day if not quarters else shift(doc["filed"], 1)
        past = [x for x in docs if x["end"] <= end and x["cik"] == doc["cik"]]
        q = _point(s, cutoff, past, None)
        if not q["ok"] or q["accession"] != doc["accession"]:
            break
        if quarters and known[quarters[0]["end"]]["cik"] != doc["cik"]:
            break
        quarters.append(
            {
                **q,
                "operating": q["operating_income"],
                "prior_operating": q["prior_operating_income"],
            }
        )
        end = shift(q["start"], -1)
    return quarters


def features(cache, months, records, tapes):
    lookup = {(x["symbol"], x["day"]): x for x in records}
    raw = {}
    signals = defaultdict(dict)
    for s in sorted(set(tapes) - {"QQQ.US", "SPY.US"}):
        raw[s] = read_series(cache, s, "none", months[-1])
        docs = _filings(cache, s)
        shares = diluted(cache, s)
        for d in months[:-1]:
            if d not in raw[s]:
                continue
            prev = lookup.get((s, d), {})
            qs = window(s, d, docs)
            count, basis = denominator(s, d, qs[0], shares) if qs else (None, None)
            row = assess(s, d, qs, count)
            row.update(
                price=raw[s][d][1],
                share_basis=basis,
                accessions=[q["accession"] for q in qs],
                quarters=[q["end"] for q in qs],
                old_signal=bool(prev.get("growth", {}).get("eligible")),
                old_lead=bool(prev.get("leading", {}).get("families")),
                old_anchor=prev.get("new"),
                old_band=prev.get("new_band"),
                in_old_panel=bool(prev),
            )
            # Preserve the strict A+B annual bridge even if it only restores
            # prior growth. It cannot supply missing quarterly cash or shares.
            if row["old_signal"] and not row["old_growth"]:
                row.update(alert=True, confirmed=True, bridge_signal=True)
                row.setdefault("filed", prev["growth"].get("filed"))
            row["ratio"] = row["band"][1] / row["price"] if row["band"] else None
            signals[d][s] = row
    return signals, raw


def overlay(base, equal, s):
    unit = RULES["active_share"] / 2
    total = sum(base.values())
    w = {k: v - unit * equal[k] for k, v in base.items()}
    w[s] = w.get(s, 0) + unit
    if min(w.values()) < 0:
        raise ValueError("No spare core")
    capped = _capped(w, RULES["max_weight"] / total)
    out = {k: v * total for k, v in capped.items()}
    if not isclose(sum(out.values()), total, abs_tol=1e-10):
        raise ValueError("Cash exposure changed")
    return out


def in_band(r, price):
    return r["discount"][0] <= price <= r["discount"][1]


def choose(variant, eligible, equal):
    choices = []
    for s, x in eligible.items():
        if variant != "ungated" and x["ratio"] < RULES["valuation_floor"]:
            continue
        if variant == "same_pool" and s not in equal:
            continue
        if variant == "missing_only" and x["old_anchor"]:
            continue
        if variant == "discount" and not in_band(x, x["price"]):
            continue
        choices.append((not x["cash_positive"], -x["ratio"], s))
    return min(choices)[2] if choices else None


def plans(old, sigs, raw, sessions, drop, delay=1):
    result = []
    for p in old:
        d = p["asof"]
        entry = sessions[sessions.index(d) + delay]
        equal = p["weights"]["equal"]
        base = p["weights"]["revised"]
        occupied = {s for s, x in p["decisions"].items() if x in ACTIVE | {"conflict"}}
        eligible = {
            s: x for s, x in sigs[d].items() if s not in drop and x["qualified"]
        }
        pool = sorted(set(equal) | set(eligible))
        w = {
            "old": base,
            "equal": equal,
            "expanded_equal": {s: 1 / len(pool) for s in pool},
        }
        choices = {s: x for s, x in eligible.items() if s not in occupied}
        picks = {}
        for variant in VARIANTS:
            s = (
                choose(variant, choices, equal)
                if len(occupied) < 2 and len(equal) >= RULES["min_names"]
                else None
            )
            if s and variant == "discount":
                # A price gap can cancel the sole pending order, never change the pick.
                offer = raw[s][entry][0] * split_factor(s, d, entry)
                if not in_band(choices[s], offer):
                    s = None
            w[variant] = overlay(base, equal, s) if s else base
            picks[variant] = s
        result.append(
            {
                "asof": d,
                "pool": pool,
                "qualified": sorted(eligible),
                "weights": w,
                "picks": picks,
                "incumbent": sorted(
                    s for s, v in p["decisions"].items() if v in ACTIVE
                ),
            }
        )
    return result


def forward(s, day, tapes, sessions):
    idx = sessions.index(day) + 1
    result = {"entry": sessions[idx]}
    for n in (63, 126, 252):
        days = sessions[idx : idx + n]
        if len(days) < n or not all(d in tapes[s] for d in days):
            continue
        a = tapes[s]
        start = a[days[0]][0]
        closes = [a[d][1] / start for d in days]
        q = tapes["QQQ.US"]
        result[f"r{n}"] = closes[-1] - 1
        result[f"qqq{n}"] = q[days[-1]][1] / q[days[0]][0] - 1
        result[f"low{n}"] = min([1.0] + closes) - 1
    return result


def events(signals, sessions, tapes):
    last = {}
    rows = []
    for d in sorted(signals):
        for s, x in signals[d].items():
            flags = {
                "old_growth": x["old_signal"],
                "old_lead": x["old_lead"],
                "alert": x["alert"],
                "confirm": x["confirmed"],
                "priced_confirm": x["qualified"],
                "old_active": x["old_active"],
                "new_active": x["new_active"],
                "extra": x["extra"],
                "ungated": x["ungated"],
                "discount": x["discount_trade"],
            }
            for k, v in flags.items():
                if v and not last.get((s, k)):
                    rows.append(
                        {
                            "symbol": s,
                            "event": k,
                            "day": d,
                            "price": x["price"],
                            "band": x["band"],
                            "discount": x["discount"],
                            "filed": x.get("filed"),
                            **forward(s, d, tapes, sessions),
                        }
                    )
                last[s, k] = v
    return rows


def evaluate_labels(rows, tapes, sessions):
    """Only after simulation. Keep overlapping opportunities separate from events."""
    labels = []
    for r in rows:
        result = forward(r["symbol"], r["day"], tapes, sessions)
        if "r252" not in result:
            continue
        gain = result["r252"]
        win = (
            gain >= GROWTH["strong_outcome_12m"]
            and gain - result["qqq252"] >= GROWTH["excess_vs_qqq_12m"]
        )
        labels.append(
            {
                **{
                    k: r[k]
                    for k in (
                        "symbol",
                        "day",
                        "old_signal",
                        "old_lead",
                        "alert",
                        "confirmed",
                        "qualified",
                        "old_active",
                        "new_active",
                        "in_old_panel",
                    )
                },
                "opportunity": win,
                "old_any": r["old_signal"] or r["old_lead"],
                "new_any": r["alert"] or r["old_lead"],
                **result,
            }
        )
    return labels


def forecast_pairs(panel, records, signals):
    """Compare next fiscal-year sales only when both forecasts start at that FY close."""
    pairs = []
    for check in annual_errors(panel, records)[0]:
        s, d = check["symbol"], check["asof"]
        entry = signals.get(d, {}).get(s, {})
        if (
            check["status"] != "matched"
            or not entry.get("band")
            or entry["accessions"][0] != check["source"]
            or not isclose(entry["sales"], check["naive"], rel_tol=1e-5)
        ):
            continue
        pairs.append(
            {
                **check,
                "quarter_model": entry["first_sales"],
                "quarter_error": entry["first_sales"] / check["actual"] - 1,
            }
        )
    return pairs


def run(source, out):
    p, records, tapes, _ = inputs(source)
    records, _ = bridge(records)
    months = p["months"]
    end = months[-1]
    sessions = sorted(d for d in tapes["SPY.US"] if d <= end)
    signals, raw = features(source / "cache", months, records, tapes)
    summary = []
    comparisons = []
    out.mkdir(parents=True, exist_ok=False)
    for case, excluded in (
        ("full", ()),
        ("double", RULES["exclusions"]),
        ("no_three", POLICY["focus"]),
        ("no_nvda", ["NVDA.US"]),
        ("no_five", [*RULES["exclusions"], *POLICY["focus"]]),
    ):
        old = plans_for(months, records, tapes, excluded, strict=True)
        for fee, delay in ((RULES["fee"], 1), (0.002, 1), (RULES["fee"], 5)):
            if case not in ("full", "double") and (delay != 1 or fee != RULES["fee"]):
                continue
            plan = plans(old, signals, raw, sessions, excluded, delay)
            stats, monthly, daily = simulate(
                plan, end, tapes, fee, delay, models=MODELS
            )
            for name, value in stats.items():
                summary.append(
                    dict(
                        case=case,
                        fee=fee,
                        delay=delay,
                        changes=sum(
                            x["weights"][name] != x["weights"]["old"] for x in plan
                        ),
                        **value,
                    )
                )
            if fee != RULES["fee"] or delay != 1:
                continue
            for ref in ("old", "equal", "expanded_equal"):
                comparisons.append(
                    dict(
                        case=case,
                        ref=ref,
                        **paired_test(
                            [x["new_return"] for x in monthly],
                            [x[ref + "_return"] for x in monthly],
                            block=12,
                        ),
                    )
                )
            for x, m in zip(plan, monthly):
                m.update(picks=x["picks"], incumbent=x["incumbent"])
                if case == "full":
                    for s, r in signals[x["asof"]].items():
                        a = s in x["incumbent"]
                        extra = s == x["picks"]["new"]
                        r.update(
                            old_active=a,
                            new_active=a or extra,
                            extra=extra,
                            ungated=s == x["picks"]["ungated"],
                            discount_trade=s == x["picks"]["discount"],
                            old_weight=m["old"].get(s, 0),
                            new_weight=m["new"].get(s, 0),
                        )
            table(out / f"{case}_monthly.csv", monthly)
            table(out / f"{case}_daily.csv", daily)
    rows = [r for d in sorted(signals) for r in signals[d].values()]
    ev = events(signals, sessions, tapes)
    table(out / "outcomes.csv", evaluate_labels(rows, tapes, sessions))
    table(out / "sales.csv", forecast_pairs(p, records, signals))
    table(out / "events.csv", ev)
    table(out / "signals.csv", rows)
    table(out / "summary.csv", summary)
    table(out / "coverage.csv", p["coverage"])
    write_json(
        out / "results.json",
        {
            "policy": POLICY,
            "start": months[0],
            "end": end,
            "summary": summary,
            "comparisons": comparisons,
            "events": ev,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    run(args.source, args.output)
