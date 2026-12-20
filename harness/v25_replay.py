"""Offline V2.5 comparison. Baselines, portfolio signals and outcomes are separate."""

import argparse
import json
from bisect import bisect_right
from datetime import date
from math import fsum, isclose
from pathlib import Path
from statistics import mean, median

from analysis.v25_delivery import (
    ALL,
    adjustment,
    days,
    delivery,
    features,
    guide_gap,
    issuer_prior,
    risk_target,
    valid,
    weights,
)
from harness.ab_turnover import simulate
from harness.risk_statistics import paired_test
from harness.v2_backtest import CASES, _csv, _validate_inputs
from harness.v2_duration import stats
from harness.v2_forecasts import first_reports
from harness.v2_history import History
from harness.v24_replay import holding, read
from harness.v25_risk import attribution, diagnostics
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

REF = Path(__file__).resolve().parents[1] / "references"
START = "2025-01-31"
END = "2026-11-30"
GATED = {
    "dynamic": ALL,
    "same": (),
    "no_prior": ALL[1:],
    "no_analyst": tuple(k for k in ALL if k != "analyst"),
    "no_guide": tuple(k for k in ALL if k != "guide"),
    "trend_risk": ("trend",),
    "delivery_risk": ALL[:3],
    "no_trend": ALL[:-1],
}


def relative_return(tapes, s, day, base):
    if base not in tapes[s]:
        return None
    return (
        tapes[s][day][1] / tapes[s][base][1]
        - tapes["SPY.US"][day][1] / tapes["SPY.US"][base][1]
    )


def schedule(months, sessions, tapes, start, end, pools):
    """Check SPY weekly and at month ends, starting each window fully invested."""
    gross = 1.0
    monthly = set(months)
    pool = None
    for i, d in enumerate(sessions):
        if d < start or d >= end:
            continue
        regular = d in monthly
        if regular:
            pool = pools[d]
        if (
            not regular
            and date.fromisoformat(d).isocalendar()[:2]
            == date.fromisoformat(sessions[i + 1]).isocalendar()[:2]
        ):
            continue
        if pool is None or i < 199:
            raise ValueError("Missing pool or warmup")
        closes = [tapes["SPY.US"][x][1] for x in sessions[i - 199 : i + 1]]
        new = risk_target(gross, closes)
        if regular or new != gross:
            yield {
                "day": d,
                "entry": sessions[i + 1],
                "regular": regular,
                "pool": pool,
                "change": new != gross,
                "gross": new,
                "price": closes[-1],
                "ma200": mean(closes),
                "drawdown126": closes[-1] / max(closes[-126:]) - 1,
                "base": sessions[i - 126],
            }
        gross = new


def month_returns(daily, model):
    marks = {x["day"][:7]: x[model] for x in daily}
    sequence = [1.0, *marks.values()]
    return [sequence[i] / sequence[i - 1] - 1 for i in range(1, len(sequence))]


def align_stats(summary, daily, months):
    """Simulator periods are orders. Compound over calendar months instead."""
    if len(month_returns(daily, next(iter(summary)))) != months:
        raise ValueError("Incomplete calendar or duplicate month")
    for v in summary.values():
        v["orders"] = v["months"]
        v["active_periods"] = v.pop("active")
        v.pop("days_above_cap", None)
        v["annual_gross_notional"] *= v["orders"] / months
        v["months"] = months
        v["cagr"] = v["final"] ** (12 / months) - 1


def compare(daily, model="dynamic"):
    x, y = month_returns(daily, model), month_returns(daily, "watchlist")
    return {
        **paired_test(x, y, block=3, repeats=5000, seed=20261220),
        "wins": sum(a > b for a, b in zip(x, y)),
        "months": len(x),
    }


def backtest(source, history, tapes, sessions, old, prior, guides, revisions):
    previous = {r["asof"]: r for r in old["monthly"]}
    rows = _csv(source / "portfolio/full_monthly.csv")
    pools = {r["asof"]: sorted(json.loads(r["watchlist"])) for r in rows}
    v1 = {r["asof"]: json.loads(r["previous"]) for r in rows}
    if [r["asof"] for r in rows] != history.months[:-1]:
        raise ValueError("Missing or reordered monthly inputs")
    for row in rows:
        d = row["asof"]
        w = json.loads(row["watchlist"])
        if sorted(w) != sorted(
            s for s in history.symbols if history.price(s, d) is not None
        ) or not all(isclose(v, 1 / len(w)) for v in w.values()):
            raise ValueError("Unexpected equal-weight historical pool")
    cache = {}

    def one(start=START, end=END, drop=(), fee=5):
        regular, extra, log, factors = [], [], [], []
        for event in schedule(history.months, sessions, tapes, start, end, pools):
            d = event["day"]
            pool = [s for s in event["pool"] if s not in drop]
            group = []
            for s in pool:
                if (s, d) not in cache:
                    rel = relative_return(tapes, s, d, event["base"])
                    cache[s, d] = features(
                        history.inputs(s, d),
                        prior,
                        guides,
                        revisions,
                        rel,
                        entry=event["entry"],
                    )
                group.append(cache[s, d])
            gross = event["gross"]
            w = {k: weights(group, gross, use) for k, use in GATED.items()}
            plan = {"asof": d, "pool": pool, "qualified": []}
            extra.append({**plan, "weights": w})
            for f in group:
                s = f["symbol"]
                factors.append(
                    {
                        **f,
                        "entry": event["entry"],
                        "regular": event["regular"],
                        "target": w["dynamic"][s],
                        "same": w["same"][s],
                    }
                )
            log.append({**event, "pool": pool})
            if not event["regular"]:
                continue
            control = {
                "watchlist": weights(group, use=()),
                "delivery": weights(group, use=ALL[:3]),
                "trend": weights(group, use=("trend",)),
                "full_risk": weights(group),
            }
            if not drop:
                control["previous"] = v1[d]
                if start >= START:
                    row = previous[d]
                    if sorted(row["watchlist"]) != pool or row["previous"] != v1[d]:
                        raise ValueError("V2.4 pool or baseline changed")
                    control.update(v2=row["v2"], combined=row["combined"])
            regular.append({**plan, "weights": control})
        report = {}
        combined = {}

        def replay(sequence):
            models = tuple(sequence[0]["weights"])
            summary, _, daily = simulate(
                sequence, end, tapes, fee / 10000, 1, models=models
            )
            align_stats(summary, daily, len(regular))
            report.update(summary)
            for x in daily:
                combined.setdefault(x["day"], {}).update(x)

        replay(regular)
        replay(extra)
        additional = diagnostics(regular, sessions, tapes, end, combined)
        for plans in additional:
            replay(plans)
        daily = list(combined.values())
        if any(len(x) != len(report) + 1 for x in daily):
            raise ValueError("Calendar mismatch")
        main = start == START and end == END and fee == 5 and not drop
        if main and (
            len(old["daily"]) != len(daily)
            or any(
                a["day"] != b["day"]
                or any(
                    not isclose(a[k], b[k], rel_tol=1e-10)
                    for k in ("watchlist", "previous", "v2", "combined")
                )
                for a, b in zip(old["daily"], daily)
            )
        ):
            raise ValueError("Frozen daily controls differ")
        bench = report["watchlist"]
        for v in report.values():
            v["excess"] = v["cagr"] - bench["cagr"]
            v["saved"] = v["mdd"] - bench["mdd"]
            v["pass"] = v["excess"] > 0 and v["saved"] > 0
        meta = {
            "start": daily[0]["day"],
            "end": end,
            "bps": fee,
            "models": report,
            "paired": compare(daily),
            "core_paired": compare(daily, "core"),
            "changes": sum(x["change"] for x in log),
        }
        if main:
            peak, trough = (report["dynamic"][k] for k in ("peak", "trough"))
            meta["pnl"] = {
                k: attribution(p, k, fee / 10000, tapes, daily, peak, trough)
                for p, k in (
                    (regular, "watchlist"),
                    (extra, "dynamic"),
                    (extra, "same"),
                )
            }
            meta["supplement"] = [
                {"day": p["asof"], "model": k, "gross": fsum(w.values()), "weights": w}
                for seq in additional
                for p in seq
                for k, w in p["weights"].items()
                if not k.endswith("_equal")
            ]
        return meta, daily, log, factors

    result, daily, log, factors = one()
    first = history.months[0]
    stress = {"main": result}
    for k, params in {
        "20bp": {"fee": 20},
        "no_sndk": {"drop": CASES["no_sndk"]},
        "no_leaders": {"drop": CASES["no_leaders"]},
        "2025": {"end": "2025-12-31"},
        "2026": {"start": "2025-12-31"},
        "early": {"start": first, "end": "2024-12-31"},
        "long": {"start": first},
    }.items():
        stress[k] = one(**params)[0]
    return stress, daily, log, factors


def weekly(old, history, guides, revisions):
    from analysis.forward_earnings import project
    from analysis.v2_model import evaluate

    rows = []
    for part, block in old["weekly"].items():
        for r in block["rows"]:
            s, d = r["symbol"], r["asof"]
            data = history.inputs(s, d)
            if d >= r["published"][:10]:
                raise ValueError("Late valuation")
            v1 = history.inputs(s, d, v1=True)
            one = project(s, d, v1["qs"], v1["shares"], v1["context"])["band"]
            two = evaluate(**data)["band"]
            a = adjustment(data, guides, revisions, r["delta"])
            rows.append(
                {
                    **r,
                    **a,
                    "part": part,
                    "v1": one[1] if one else None,
                    "v20": two[1] if two else None,
                    "pe25": round(r["v22"] + a["delta25"], 2),
                    "dcf25": round(r["d5"] + a["delta25"], 2),
                }
            )
    unique = {}
    for x in rows:
        unique.setdefault((x["symbol"], tuple(x["z_band"])), x)
    groups = {
        "all": rows,
        "unique": list(unique.values()),
        "matched": [x for x in rows if x["v1"] and x["v20"]],
        "focus": [x for x in rows if x["symbol"] in ("MRVL.US", "BE.US")],
    }
    for k in ("part", "symbol"):
        for val in sorted({x[k] for x in rows}):
            groups[val] = [x for x in rows if x[k] == val]
    scores = {}
    for name, sub in groups.items():
        item = {
            k: stats(sub, k)
            for k in (
                "v1",
                "v20",
                "v21",
                "v22",
                "d5",
                "pe24",
                "pe25",
                "dcf24",
                "dcf25",
                "close",
            )
        }
        diff = [abs(r["pe25"] - r["z"]) - abs(r["pe24"] - r["z"]) for r in sub]
        item.update(
            n=len(sub),
            changed=sum(x != 0 for x in diff),
            closer=sum(x < 0 for x in diff),
            eps_available=sum(r["replaced"] for r in sub),
            eps_nonzero=sum(r["replaced"] and r["eps_delta"] != 0 for r in sub),
            replacements=sum(r["replaced"] and r["delta"] is not None for r in sub),
        )
        scores[name] = item
    return {"rows": rows, "scores": scores}


def events(history, calendar, revisions, labels, tapes, sessions):
    """Score-only panel, independent of portfolio construction."""
    first = {s: first_reports(history.cache, s, history.end) for s in calendar}
    observations = []
    for article in revisions:
        s, d = article["symbol"], article["release"]
        qs = [
            q
            for q in first[s]
            if 0 < days(d, q["end"]) <= 90
            and valid(q.get("revenue"))
            and 0 <= days(q["filed"], d) <= 60
        ]
        row = {
            **article,
            "direction": "up"
            if article["revision"] > 0
            else "down"
            if article["revision"] < 0
            else "flat",
        }
        if len(qs) == 1:
            q = qs[0]
            row["end"] = q["end"]
            match = [
                x
                for x in labels
                if x["symbol"] == s
                and abs(days(x["end"], q["end"])) <= 10
                and x["currency"] == "USD"
                and valid(x["revenue"])
                and q["revenue"] > 0
                and abs(x["revenue"] / 1e6 / q["revenue"] - 1) <= 0.002
            ]
            if len(match) == 1:
                x = match[0]
                if valid(x.get("est_revenue")) and x["est_revenue"] > 0:
                    row["sales_gap"] = x["revenue"] / x["est_revenue"] - 1
                # Compare vendor-paired adjusted EPS only. Never mix article and GAAP EPS.
                if valid(x.get("normalized_eps")) and valid(
                    x.get("est_normalized_eps")
                ):
                    row["beat"] = x["normalized_eps"] > x["est_normalized_eps"]
                    row["actual_eps"] = x["normalized_eps"]
                    row["consensus_eps"] = x["est_normalized_eps"]
        idx = bisect_right(sessions, article["published"])
        if idx < len(sessions) and sessions[idx] < d:
            for n in (21, 63):
                w = holding(tapes[s], sessions, idx, n)
                if w:
                    row.update({str(n) + "_" + k: v for k, v in w.items()})
        observations.append(row)
    groups = {}
    for name in ("up", "flat", "down", "all"):
        sample = [x for x in observations if name == "all" or x["direction"] == name]
        eps = [x["beat"] for x in sample if "beat" in x]
        sales = [x["sales_gap"] > 0.02 for x in sample if "sales_gap" in x]
        v = {
            "n": len(sample),
            "eps_n": len(eps),
            "eps_hits": sum(eps),
            "sales_n": len(sales),
            "sales_hits": sum(sales),
        }
        for n in ("21", "63"):
            paths = [x for x in sample if n + "_return" in x]
            v[n] = {
                "n": len(paths),
                **{
                    k: median(x[n + "_" + k] for x in paths) if paths else None
                    for k in ("return", "mdd", "entry_loss")
                },
            }
        groups[name] = v
    return {"rows": observations, "groups": groups}


def coverage(old, guides, calendar, events, prior, factors):
    out = []
    for s, v in old["by_symbol"].items():
        all_signals = [x for x in factors if x["symbol"] == s]
        monthly = [x for x in all_signals if x["regular"]]
        last = all_signals[-1] if all_signals else {}
        rr = [x for x in events["rows"] if x["symbol"] == s]
        values = [x["beat"] for x in rr if "beat" in x]
        out.append(
            {
                "symbol": s,
                "reason": v["reason"],
                "in_panel": v["in_panel"],
                "months": len(monthly),
                "operating": sum(x["growth"] is not None for x in monthly),
                "guide_months": sum(x["guide_n"] > 0 for x in monthly),
                "prior_n": prior.get(s, {}).get("n"),
                "prior_rate": prior.get(s, {}).get("rate"),
                "reports": len(calendar.get(s, [])),
                "articles": len(rr),
                "visible": sum(x["revision"] is not None for x in monthly),
                "nonzero": sum(bool(x["revision"]) for x in monthly),
                "eps_n": len(values),
                "eps_hits": sum(values),
                "target_day": last.get("day"),
                "target_entry": last.get("entry"),
                "latest_weight": last.get("target"),
                **delivery(guides, s, END),
            }
        )
    return out


def run(source, inputs, out):
    for name, digest in read(inputs / "lock.json").items():
        if sha((REF if name.startswith("v25-") else inputs) / name) != digest:
            raise ValueError(f"Changed frozen evidence: {name}")
    _, _, tapes = _validate_inputs(source)
    history = History(source)
    sessions = sorted(tapes["SPY.US"])
    old = read(inputs / "v24.json")
    calendar = read(inputs / "calendar.json")
    news = read(inputs / "earnings.json")
    if {x["symbol"] for x in read(inputs / "watchlist.json")["watchlist"]} != set(
        old["by_symbol"]
    ) or set(calendar) != set(history.symbols):
        raise ValueError("Frozen list and control pool disagree")
    guides = read(REF / "v25-guidance.json")
    revisions = read(REF / "v25-revisions.json")
    for row in guides:
        guide_gap(row)
    if len({(x["symbol"], x["end"]) for x in guides}) != len(guides):
        raise ValueError("Duplicate guidance")
    if len({(x["symbol"], x["release"]) for x in revisions}) != len(revisions) or any(
        not 0 < days(r["release"], r["published"]) <= 14
        or r["release"] not in calendar[r["symbol"]]
        or r["release"] not in news[r["symbol"]]
        or not valid(r["revision"])
        or not r["url"].startswith("https://www.zacks.com/stock/news/")
        for r in revisions
    ):
        raise ValueError("Unverified article date, revision or calendar")
    prior = issuer_prior(old["train"])
    stress, daily, log, factors = backtest(
        source, history, tapes, sessions, old, prior, guides, revisions
    )
    z = weekly(old, history, guides, revisions)
    study = events(
        history, calendar, revisions, read(inputs / "labels.json"), tapes, sessions
    )
    result = {
        "execution": False,
        "eligible": False,
        "stress": stress,
        "daily": daily,
        "log": log,
        "factors": factors,
        "weekly": z,
        "events": study,
        "prior": prior,
        "coverage": coverage(old, guides, calendar, study, prior, factors),
    }
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("source", "inputs", "out"):
        parser.add_argument("--" + k, type=Path, required=True)
    payload = run(**vars(parser.parse_args()))
    for k, case in payload["stress"].items():
        print(
            k,
            *(
                f"{m} {case['models'][m]['cagr']:.2%} {case['models'][m]['mdd']:.2%}"
                for m in ("watchlist", "dynamic", "same")
            ),
        )


if __name__ == "__main__":
    main()
