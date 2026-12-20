"""Fixed-cutoff study of pre-announcement signals, entry drawdowns and Z distances."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory

import numpy as np

from analysis.forward_earnings import REF, numeric, positive
from analysis.v2_model import evaluate
from analysis.v24_surprise import (
    START,
    THRESHOLD,
    days,
    features,
    fit,
    predict,
    revision,
    tilt,
)
from harness.ab_turnover import simulate
from harness.risk_statistics import drawdown
from harness.v2_asof import CALENDAR
from harness.v2_backtest import CASES, _csv, _validate_inputs, plans_for_case
from harness.v2_duration import stats
from harness.v2_forecasts import first_reports
from harness.v2_history import History
from harness.v23_replay import run as prior_run
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

FEE = 0.0005
SLEEVES = ("signal", "risk", "combined")
FLAGS = ("all", "old_alert", "fund_flag", "full_flag", "guarded", "risk_ok")
WINDOWS = (21, 63, 126)


def read(path):
    return json.loads(path.read_bytes())


def label(f, first, records, entry, calendar):
    """Never use an estimate, future outcome or date to construct a signal."""
    due = [q for q in first if 80 <= days(q["end"], f["end"]) <= 102]
    if len(due) != 1:
        return {"status": "no_single_next_report"}
    q = due[0]
    end = q["end"]
    public = min([q["filed"], *(d for d in calendar if end <= d <= q["filed"])])
    base = {
        "target_end": end,
        "filed_target": q["filed"],
        "public_by": public,
        "actual_source": q["source"],
        "lead": days(public, f["day"]),
    }
    if not f["day"] < entry <= end < public or not positive(q.get("revenue")):
        return {**base, "status": "invalid_timing_or_filing"}
    choices = [
        x
        for x in records
        if x["symbol"] == f["symbol"] and abs(days(x["end"], end)) <= 10
    ]
    if len(choices) != 1:
        return {**base, "status": "no_single_consensus"}
    x = choices[0]
    if (
        x["currency"] != "USD"
        or not positive(x.get("revenue"))
        or not positive(x.get("est_revenue"))
    ):
        return {**base, "status": "missing_or_wrong_units"}
    if abs(x["revenue"] / 1e6 / q["revenue"] - 1) > 0.002:
        return {**base, "status": "revenue_disagreement"}
    # Vendor matched actual and estimate. SEC independently checks scope and period.
    eps = (
        (x["eps"] > x["est_eps"])
        if numeric(x.get("eps")) and numeric(x.get("est_eps"))
        else None
    )
    return {
        **base,
        "status": "matched",
        "actual": x["revenue"] / 1e6,
        "estimate": x["est_revenue"] / 1e6,
        "gap": x["revenue"] / x["est_revenue"] - 1,
        "eps_beat": eps,
        "vendor_end": x["end"],
        "fy": x["fy"],
        "quarter": x["quarter"],
        "source": x["source"],
    }


def holding(tape, sessions, index, n, fee=FEE):
    dates = sessions[index : index + n]
    if len(dates) != n or any(d not in tape for d in dates):
        return None
    cost = tape[dates[0]][0] * (1 + fee)
    nav = [{"day": d, "v": tape[d][1] / cost} for d in dates]
    nav[-1]["v"] *= 1 - fee
    dd = drawdown(nav, "v")
    return {
        "entry": dates[0],
        "exit": dates[-1],
        "return": nav[-1]["v"] - 1,
        "mdd": dd["mdd"],
        "trough": dd["trough"],
        "entry_loss": min(0, min(x["v"] for x in nav) - 1),
    }


def event_rows(history, monthly, labels, tapes, sessions):
    reports = {s: first_reports(history.cache, s, history.end) for s in history.symbols}
    seen = set()
    for d, pool in sorted(monthly.items()):
        ix = sessions.index(d) + 1
        for s, f in pool.items():
            key = s, f["end"]
            if key in seen or days(d, f["end"]) > 75:
                continue
            seen.add(key)
            meta = label(f, reports[s], labels, sessions[ix], CALENDAR[s])
            yield {**f, **meta, "entry": sessions[ix], "all": True}


def auc(items, key):
    pos = [x[key] for x in items if x["gap"] > THRESHOLD]
    neg = [x[key] for x in items if x["gap"] <= THRESHOLD]
    if not pos or not neg:
        return None
    return mean(float(p > n) + 0.5 * (p == n) for p in pos for n in neg)


def performance(items):
    if not items:
        return {"n": 0}
    dd = [x["mdd"] for x in items]
    return {
        "n": len(items),
        "median_dd": median(dd),
        "mean_dd": mean(dd),
        "worst": min(dd),
        "p10_dd": float(np.quantile(dd, 0.1)),
        "loss20": mean(v <= -0.2 for v in dd),
        "entry_loss": median(x["entry_loss"] for x in items),
        "mean_ret": mean(x["return"] for x in items),
        "median_ret": median(x["return"] for x in items),
        "positive": mean(x["return"] > 0 for x in items),
    }


def quality(rows):
    eligible = [x for x in rows if x["status"] == "matched"]
    total = sum(x["gap"] > THRESHOLD for x in eligible)
    out = {}
    for k in FLAGS:
        selected = [x for x in rows if x[k]]
        items = [x for x in eligible if x[k]]
        positive_n = sum(x["gap"] > THRESHOLD for x in items)
        eps = [int(x["eps_beat"]) for x in items if x["eps_beat"] is not None]
        measures = {
            "selected": len(selected),
            "n": len(items),
            "hits": positive_n,
            "missed": total - positive_n,
            "false": len(items) - positive_n,
            "eps_n": len(eps),
            "recall": positive_n / total if total else None,
            "eps_beat": mean(eps) if eps else None,
        }
        if items:
            measures.update(
                precision=positive_n / len(items),
                simple=mean(x["gap"] > 0 for x in items),
                median_gap=median(x["gap"] for x in items),
                lead=median(x["lead"] for x in items),
            )
        measures["windows"] = {
            str(n): performance(
                [x["holding"][str(n)] for x in selected if x["holding"][str(n)]]
            )
            for n in WINDOWS
        }
        out[k] = measures
    return out


def metrics(rows, prevalence):
    eligible = [x for x in rows if x["status"] == "matched"]
    if not eligible:
        raise ValueError("No scored holdout")
    counts = sum(x["old_alert"] for x in eligible)
    models = {}
    for k in ("score", "fund", "full"):
        top = sorted(eligible, key=lambda x: (-x[k], x["day"], x["symbol"]))[:counts]
        models[k] = {
            "auc": auc(eligible, k),
            "brier": mean((r[k] - (r["gap"] > THRESHOLD)) ** 2 for r in eligible),
            "top_n": len(top),
            "top_hits": sum(r["gap"] > THRESHOLD for r in top),
            "gap_mae": mean(abs(r[k + "_gap"] - r["gap"]) for r in eligible),
        }
    models["constant"] = {
        "brier": mean((prevalence - (r["gap"] > THRESHOLD)) ** 2 for r in eligible),
        "zero_mae": mean(abs(r["gap"]) for r in eligible),
    }
    return models


def interval(rows):
    """Exploratory paired bootstrap of whole calendar quarters, fixed seed."""
    blocks = defaultdict(list)
    for f in rows:
        blocks[(f["day"][:4], (int(f["day"][5:7]) - 1) // 3)].append(f)
    rng = np.random.default_rng(2401)
    data = list(blocks.values())
    results = defaultdict(list)
    for _ in range(2000):
        sub = [row for j in rng.integers(len(data), size=len(data)) for row in data[j]]
        for name, flag, field in (
            ("precision", "full_flag", "hit"),
            ("guarded_precision", "guarded", "hit"),
            ("median_mdd", "guarded", "mdd"),
        ):

            def values(k, sub=sub, field=field):
                if field == "hit":
                    return [
                        int(r["gap"] > THRESHOLD)
                        for r in sub
                        if r[k] and r["status"] == "matched"
                    ]
                return [
                    r["holding"]["63"]["mdd"]
                    for r in sub
                    if r[k] and r["holding"]["63"]
                ]

            a, b = values(flag), values("old_alert")
            if a and b:
                fn = mean if field == "hit" else median
                results[name].append(fn(a) - fn(b))
    return {
        k: {
            "blocks": len(data),
            "replicates": len(v),
            "lo": float(np.quantile(v, 0.025)),
            "hi": float(np.quantile(v, 0.975)),
        }
        for k, v in results.items()
    }


def portfolio(source, history, signals, forecasts, raw, tapes, sessions):
    out = {}
    all_monthly = []
    all_daily = []
    end = history.months[-1]
    models = ("watchlist", "previous", "v2", *SLEEVES)
    for case, drop in CASES.items():
        frozen = _csv(source / "portfolio" / (case + "_monthly.csv"))
        frozen = [r for r in frozen if r["asof"] >= START]
        old = {d: v for d, v in signals.items() if START <= d < end}
        plans = plans_for_case(frozen, old, raw, sessions, drop)
        for p in plans:
            w = p["weights"]
            for mode in SLEEVES:
                w[mode] = tilt(w["v2"], forecasts[p["asof"]], mode)
        for bps in (5, 20):
            stats, monthly, daily = simulate(
                plans, end, tapes, bps / 10000, 1, models=models
            )
            out[case + str(bps)] = stats
            if case == "full" and bps == 5:
                all_daily = daily
                all_monthly = monthly
    return out, all_daily, all_monthly


def previous_study(source, inputs):
    with TemporaryDirectory() as temp:
        result = prior_run(source, inputs / "previous", Path(temp))
        if sha(Path(temp) / "results.json") != read(inputs / "lock.json")["previous"]:
            raise ValueError("V2.3 history is not identical")
    return result


def zscore(prev, history, tapes, sessions, model):
    studies = {}
    for part, old in prev["samples"].items():
        records = []
        for row in old["rows"]:
            d = row["asof"]
            i = sessions.index(d)
            s = row["symbol"]
            data = history.inputs(s, d)
            f = features(data, evaluate(**data), tapes, sessions[i - 63 : i + 1])
            pred = predict(model, f) if f else None
            delta = revision(f, pred)
            records.append(
                {
                    **{
                        k: row[k]
                        for k in (
                            "published",
                            "url",
                            "topic",
                            "symbol",
                            "asof",
                            "z",
                            "z_band",
                            "close",
                            "v21",
                            "v22",
                            "d5",
                            "fiscal",
                        )
                    },
                    "prediction": pred["full_gap"] if pred else None,
                    "delta": delta,
                    "pe24": round(row["v22"] + (delta or 0), 2),
                    "dcf24": round(row["d5"] + (delta or 0), 2),
                }
            )
        focus = [r for r in records if r["symbol"] in ("BE.US", "MRVL.US")]
        groups = {
            "all": records,
            "focus": focus,
            "revised": [r for r in records if r["delta"] is not None],
            **{
                s: [r for r in records if r["symbol"] == s]
                for s in sorted({r["symbol"] for r in records})
            },
        }
        unique = {}
        for item in focus:
            unique.setdefault((item["symbol"], tuple(item["z_band"])), item)
        groups["unique"] = list(unique.values())
        report = {}
        for name, obs in groups.items():
            group = {
                k: stats(obs, k) for k in ("v21", "v22", "pe24", "d5", "dcf24", "close")
            }
            group["changed"] = sum(x["pe24"] != x["v22"] for x in obs)
            group["closer"] = sum(
                abs(x["pe24"] - x["z"]) < abs(x["v22"] - x["z"]) for x in obs
            )
            report[name] = group
        studies[part] = {"rows": records, "scores": report}
    return studies


def validate(inputs):
    lock = read(inputs / "lock.json")
    for name, digest in lock["inputs"].items():
        if sha(inputs / name) != digest:
            raise ValueError(f"Changed study input {name}")
    if read(inputs / "earnings.json") != CALENDAR:
        raise ValueError("Mismatch in 8-K calendar")


def build_monthly(history, tapes, sessions):
    snapshots = {}
    signals = {}
    for d in history.months:
        if d < "2021-01-01":
            continue
        i = sessions.index(d)
        signals[d] = {}
        snapshots[d] = {}
        for s in sorted(history.symbols):
            price = history.price(s, d)
            if price is None:
                continue
            data = history.inputs(s, d)
            old = evaluate(**data)
            signals[d][s] = {**old, "price": price}
            f = features(data, old, tapes, sessions[i - 63 : i + 1])
            if f:
                snapshots[d][s] = f
    return signals, snapshots


def run(source, inputs, out):
    validate(inputs)
    history = History(source)
    panel, raw, tapes = _validate_inputs(source)
    sessions = sorted(tapes["SPY.US"])
    coverage = {r["symbol"]: r["reason"] or "" for r in panel["coverage"]}
    if set(coverage) != {
        r["symbol"] for r in read(inputs / "watchlist.json")["watchlist"]
    }:
        raise ValueError("Study universe changed")
    labels = read(inputs / "labels.json")
    signals, snapshots = build_monthly(history, tapes, sessions)
    origins = list(event_rows(history, snapshots, labels, tapes, sessions))
    training = [
        r for r in origins if r["status"] == "matched" and r["filed_target"] < START
    ]
    model = fit(training)
    forecasts = {
        d: {s: {**f, **predict(model, f)} for s, f in pool.items()}
        for d, pool in snapshots.items()
        if d >= START
    }
    test = []
    for f in origins:
        if f["day"] < START:
            continue
        ix = sessions.index(f["entry"])
        path = {str(n): holding(tapes[f["symbol"]], sessions, ix, n) for n in WINDOWS}
        test.append({**f, **forecasts[f["day"]][f["symbol"]], "holding": path})
    portfolio_stats, daily, monthly = portfolio(
        source, history, signals, forecasts, raw, tapes, sessions
    )
    groups = {
        "all": test,
        "2025": [x for x in test if x["day"][:4] == "2025"],
        "2026": [x for x in test if x["day"][:4] == "2026"],
        "no_leaders": [x for x in test if x["symbol"] not in CASES["no_leaders"]],
        "no_sndk": [x for x in test if x["symbol"] != "SNDK.US"],
    }
    by_symbol = {}
    for s, reason in coverage.items():
        rows = [x for x in test if x["symbol"] == s]
        paired = [
            x
            for x in labels
            if x["symbol"] == s
            and positive(x["revenue"])
            and positive(x["est_revenue"])
        ]
        by_symbol[s] = {
            "reason": reason,
            "vendor_pairs": len(paired),
            "in_panel": s in history.symbols,
            "train": sum(x["symbol"] == s for x in training),
            "stats": quality(rows),
        }
    # Historical targets are opened after the models and all investment results are computed.
    z = zscore(previous_study(source, inputs), history, tapes, sessions, model)
    public = {}
    for item in read(inputs / "spotcheck.json"):
        matches = [
            x
            for x in labels
            if x["symbol"] == item["symbol"] and abs(days(item["end"], x["end"])) <= 10
        ]
        if len(matches) == 1:
            x = matches[0]
            public[item["symbol"] + item["end"]] = {
                **item,
                "longbridge": x["est_revenue"] / 1e6,
                "actual": x["revenue"] / 1e6,
                "vendor_gap": x["revenue"] / x["est_revenue"] - 1,
                "article_gap": x["revenue"] / 1e6 / item["estimate_usdm"] - 1,
            }
    res = {
        "model": model,
        "train": training,
        "holdout": test,
        "portfolio": portfolio_stats,
        "daily": daily,
        "monthly": monthly,
        "classification": metrics(test, model["prevalence"]),
        "bounds": interval(test),
        "by_symbol": by_symbol,
        "quality": {k: quality(v) for k, v in groups.items()},
        "status": dict(Counter(r["status"] for r in test)),
        "weekly": z,
        "external": public,
        "execution": False,
        "eligible": False,
        "inputs": sha(inputs / "lock.json"),
        "implementation": {
            p.name: sha(p)
            for p in (Path(__file__), REF.parent / "analysis/v24_surprise.py")
        },
    }
    write_json(out / "results.json", res)
    return res


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "inputs", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    x = run(args.source, args.inputs, args.out)
    print(x["model"]["training"], x["status"])
    for k, s in x["quality"]["all"].items():
        print(
            k,
            s["hits"],
            s["n"],
            s.get("precision"),
            s["windows"]["63"].get("median_dd"),
        )
    for k, v in x["portfolio"]["full5"].items():
        print(k, v["cagr"], v["mdd"])


if __name__ == "__main__":
    main()
