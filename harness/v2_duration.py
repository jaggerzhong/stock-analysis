"""Fixed-split weekly Z comparison for the V2.1 research overlay.

Fit consumes only fit.csv. Score takes a frozen policy and a non-overlapping
CSV. No published prices are passed to prepare() or forecast().
"""

import argparse
import csv
import json
import math
from bisect import bisect_left
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime
from itertools import product
from pathlib import Path
from statistics import mean, median
from zoneinfo import ZoneInfo

from analysis.forward_earnings import REF, project
from analysis.v2_duration import Calibration, forecast, prepare
from analysis.v2_model import zones
from harness.historical_valuation import split_factor
from harness.v2_history import History
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

DATES = {
    "fit": ("2024-09-01", "2026-02-22"),
    "test": ("2026-03-29", "2026-07-26"),
    "early": ("2024-06-16", "2024-08-25"),
}
GRID = list(product((0.85, 1.0, 1.15, 1.30), (-1, 0, 1), (0.0, 0.5, 1.0)))
NY = ZoneInfo("America/New_York")


def refs(path, part, blocked=()):
    start, stop = DATES[part]
    seen, times, dates = set(), {}, {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        records = list(csv.DictReader(file))
    if not records:
        raise ValueError("Empty sample")
    for r in records:
        p, t, s = r["published"], r["topic"], r["symbol"]
        when = datetime.strptime(p, "%Y-%m-%dT%H:%M:%SZ")
        if (
            not start <= p[:10] <= stop
            or t in blocked
            or r["member_id"] != "9198235"
            or not t.isdigit()
            or times.setdefault(t, p) != p
            or dates.setdefault((s, when.date()), t) != t
            or r["url"] != "https://longbridge.cn/topics/" + t
            or (s, t) in seen
        ):
            raise ValueError(f"Cross-split, duplicate or invalid issue {s} {t}")
        seen.add((s, t))
        for key in ("fair", "buy", "sell"):
            pair = [r[key + "_low"], r[key + "_high"]]
            if (key == "fair" or any(pair)) and (
                not all(pair) or not 0 < float(pair[0]) < float(pair[1]) < math.inf
            ):
                raise ValueError("Invalid bounds")
            r[key] = list(map(float, pair)) if all(pair) else None
        if (r["buy"] and r["buy"][1] >= r["fair"][0]) or (
            r["sell"] and r["fair"][1] >= r["sell"][0]
        ):
            raise ValueError("Reversed zones")
    return sorted(records, key=lambda r: (r["published"], r["symbol"]))


def asof(sessions, published):
    when = datetime.strptime(published, "%Y-%m-%dT%H:%M:%S%z").astimezone(NY)
    k = bisect_left(sessions, when.date().isoformat())
    if not 0 < k < len(sessions):
        raise ValueError("Issue not bracketed by market calendar")
    # Use the prior session even for a weekday article. No same-day information.
    return sessions[k - 1]


def predictions(h, sessions, s, published, policy=None):
    day = asof(sessions, published)
    result = prepare(h.inputs(s, day))
    prev = h.inputs(s, day, v1=True)
    v1 = project(s, day, prev["qs"], prev["shares"], prev["context"])
    old, control = result["original"], result["guided"]

    def mid(v):
        return v["band"][1] if v.get("band") else None

    return {
        "symbol": s,
        "asof": day,
        "close": h.price(s, day),
        "v1": mid(v1),
        "old": mid(old),
        "guided": mid(control),
        "old_band": old["band"],
        "old_buy": old["buy"],
        "old_reason": old["reasons"],
        "signal": result["signal"],
        "candidate": forecast(result["signal"], policy) if policy else None,
        "fiscal": prev["qs"][0]["end"] if prev["qs"] else None,
    }


def observations(h, records, policy=None):
    sessions = sorted(h.sessions)
    result = []
    for r in records:
        s = r["symbol"]
        data = {
            "symbol": s,
            "published": r["published"],
            "topic": r["topic"],
            "url": r["url"],
            "image_url": r["image_url"],
        }
        if s not in h.symbols:
            data["excluded"] = "不同股类或原模型无对应公司"
        else:
            data.update(predictions(h, sessions, s, r["published"], policy))
        data.update(z=mean(r["fair"]), z_band=r["fair"], z_buy=r["buy"])
        result.append(data)
    return result


def fit(records):
    # Equal weights at each level, even if a price was repeated for many weeks.
    pool = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for r in records:
        if r.get("signal"):
            pool[r["symbol"]][r["fiscal"]][tuple(r["z_band"])].append(r)
    if not pool:
        raise ValueError("No training coverage")

    def loss(policy):
        def error(r):
            return abs(math.log(forecast(r["signal"], policy)["band"][1] / r["z"]))

        return mean(
            mean(
                mean(mean(error(r) for r in group) for group in quarter.values())
                for quarter in issuer.values()
            )
            for issuer in pool.values()
        )

    trials = []
    for args in GRID:
        policy = Calibration(*args)
        penalty = 0.04 * (
            abs(math.log(args[0])) + 0.25 * abs(args[1]) + 0.25 * abs(args[2] - 0.5)
        )
        objective = loss(policy)
        trials.append(
            {
                "policy": asdict(policy),
                "error": objective,
                "penalty": penalty,
                "loss": objective + penalty,
            }
        )
    return sorted(trials, key=lambda r: (r["loss"], r["penalty"]))


def invert(estimate, band):
    """Condition on one scenario at a time. Never solve three unknowns with one price."""
    lo, hi = band
    eps, pe = estimate["eps"], estimate["pe"]

    def feasible(shock):
        return [
            n
            for n, m in enumerate(estimate["curve"])
            if eps * m * (1 - shock) <= hi and eps * m * (1 + shock) >= lo
        ]

    years = feasible(0)
    return {
        "required_eps": [lo / pe, hi / pe],
        "required_income": [x / pe * estimate["shares"] for x in band],
        "required_pe": [lo / eps, hi / eps],
        "years": years,
        "years20": feasible(0.2),
        "within_cap": [n for n in years if n <= estimate["cap"]],
        "implied_at_exit_pe": mean(band) / estimate["exit_pe"],
    }


def finalize(records, policy, last):
    for r in records:
        if "excluded" in r:
            continue
        x = r.pop("signal")
        if x:
            if r["candidate"] is None:
                r["candidate"] = forecast(x, policy)
            a = r["candidate"]
            r.update(new=a["band"][1], flat=a["flat"], inverse=invert(a, r["z_band"]))
        else:
            r.update(new=None, flat=None, inverse=None)
        prior = last.get(r["symbol"])
        r["frozen"] = (
            prior[1] / split_factor(r["symbol"], prior[0], r["asof"]) if prior else None
        )


def stats(group, key):
    sub = [r for r in group if r.get(key)]
    if not sub:
        return {"n": 0}
    signed = [r[key] / r["z"] - 1 for r in sub]
    errors = list(map(abs, signed))
    issuers = sorted({r["symbol"] for r in sub})
    score = {
        "n": len(sub),
        "med": median(errors),
        "bias": median(signed),
        "mae": mean(errors),
        "issuer_mae": mean(
            mean(abs(r[key] / r["z"] - 1) for r in sub if r["symbol"] == s)
            for s in issuers
        ),
        "within20": sum(e <= 0.2 + 1e-12 for e in errors),
        "inside": sum(r["z_band"][0] <= r[key] <= r["z_band"][1] for r in sub),
    }
    if key in ("old", "new", "guided", "flat"):

        def hit(r, k):
            a = (
                r["candidate"][k]
                if key == "new"
                else r["old_" + k]
                if key == "old"
                else zones(r[key])[k]
            )
            b = r["z_" + k]
            return max(a[0], b[0]) <= min(a[-1], b[1])

        buy = [r for r in sub if r["z_buy"]]
        score.update(
            overlap=sum(hit(r, "band") for r in sub),
            buy_n=len(buy),
            buy_overlap=sum(hit(r, "buy") for r in buy),
        )
    return score


def comparison(records, prior_zones):
    common = [r for r in records if r.get("old") and r.get("new")]

    def first(keys):
        kept = {}
        for r in common:
            kept.setdefault(tuple(str(r[k]) for k in keys), r)
        return list(kept.values())

    groups = {
        "common": common,
        "first_quarter": first(("symbol", "fiscal")),
        "distinct": first(("symbol", "z_band")),
        "no_sndk": [r for r in common if r["symbol"] != "SNDK.US"],
        "no_sndk_nvda": [
            r for r in common if r["symbol"] not in ("SNDK.US", "NVDA.US")
        ],
        "unseen": [r for r in common if [r["symbol"], *r["z_band"]] not in prior_zones],
        "v1_matched": [r for r in common if r.get("v1")],
        "frozen_matched": [r for r in common if r.get("frozen")],
        "all_models": [r for r in common if r.get("guided")],
    }
    for s in sorted({r["symbol"] for r in records if "excluded" not in r}):
        groups[s] = [r for r in common if r["symbol"] == s]
    scores = {}
    for name, group in groups.items():
        a = [abs(r["old"] / r["z"] - 1) - abs(r["new"] / r["z"] - 1) for r in group]
        scores[name] = {
            "better": sum(x > 0 for x in a),
            "worse": sum(x < 0 for x in a),
            "same": a.count(0),
            "issues": len({r["topic"] for r in group}),
            **{
                k: stats(group, k)
                for k in ("old", "guided", "flat", "new", "v1", "close", "frozen")
            },
        }
    return scores


def fingerprints(source):
    root = REF.parent
    tracked = [
        root / p
        for p in (
            "analysis/v2_duration.py",
            "analysis/v2_model.py",
            "analysis/forward_earnings.py",
            "harness/v2_duration.py",
            "harness/v2_history.py",
            "harness/v2_asof.py",
            "harness/forward_inputs.py",
            "references/v2-policy.json",
            "references/v2-balances.json",
            "references/v2-earnings.json",
            "references/v2-historical-guides.json",
            "references/forward-policy.json",
        )
    ]
    for pattern in (
        "forward-*.json",
        "inflection-*.json",
        "leading-policy.json",
        "history-issuers.json",
        "sector-models.json",
        "growth-policy.json",
    ):
        tracked.extend(sorted(REF.glob(pattern)))
    src = [
        source / "inputs/panel.json",
        source / "study/evidence.json",
        *sorted((source / "cache").glob("*.json")),
    ]
    return {
        **{str(p.relative_to(root)): sha(p) for p in tracked},
        **{"source/" + str(p.relative_to(source)): sha(p) for p in src},
    }


def run(source, path, part, out, lock=None):
    hashes = fingerprints(source)
    if (part == "fit") != (lock is None):
        raise ValueError("Only training produces a frozen policy")
    train = part == "fit"
    state = {} if train else json.loads(lock.read_bytes())
    if not train and (hashes != state["files"] or state["fit_end"] != DATES["fit"][1]):
        raise ValueError("Training lock mismatch")
    inputs = refs(path, part, state.get("topics", []))
    policy = None if train else Calibration(**state["policy"])
    result = observations(History(source), inputs, policy)
    out.mkdir(exist_ok=True, parents=True)
    if train:
        trials = fit(result)
        policy = Calibration(**trials[0]["policy"])
        eligible = [r for r in result if "excluded" not in r]
        state = {
            "policy": asdict(policy),
            "files": hashes,
            "fit_sha": sha(path),
            "fit_end": DATES["fit"][1],
            "topics": sorted({r["topic"] for r in inputs}),
            "fit_rows": sum(bool(r.get("signal")) for r in result),
            "last": {r["symbol"]: [r["asof"], r["z"]] for r in eligible},
            "zones": sorted({(r["symbol"], *r["z_band"]) for r in eligible}),
        }
        write_json(out / "trials.json", trials)
        write_json(out / "policy.json", state, immutable=True)
    finalize(result, policy, state["last"] if part == "test" else {})
    summary = comparison(result, state["zones"] if not train else [])
    report = {
        "part": part,
        "input_sha": sha(path),
        "policy_sha": sha(lock or out / "policy.json"),
        "policy": state["policy"],
        "issues": len({r["topic"] for r in result}),
        "total": len(result),
        "native": sum("excluded" not in r for r in result),
        "valued": {
            k: sum(bool(r.get(k)) for r in result)
            for k in ("v1", "old", "guided", "new")
        },
        "summary": summary,
    }
    write_json(out / "rows.json", result)
    write_json(out / "summary.json", report)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("part", choices=DATES)
    for name in ("source", "input", "out", "lock"):
        p.add_argument("--" + name, type=Path, required=name != "lock")
    args = p.parse_args()
    result = run(args.source, args.input, args.part, args.out, args.lock)
    print(args.part, result["policy"], result["valued"])
    print(result["summary"]["common"])


if __name__ == "__main__":
    main()
