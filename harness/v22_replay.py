"""Replay V2.2 on two historical panels with no pricing labels in the model."""

import argparse
import csv
import json
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

from analysis.forward_earnings import REF, positive
from analysis.v2_duration import Calibration
from analysis.v22_operations import FOCUS, LOCKED, evaluate
from harness.v2_duration import asof, fingerprints, stats
from harness.v2_history import History
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

PERIODS = {"fresh": ("2026-03-01", 4), "repeat": ("2026-03-29", 18)}
TICKERS = {"BE.US", "SNDK.US", "NVDA.US", "MU.US", "LITE.US", "MRVL.US"}
MODELS = ("v20", "v21", "v22", "close")


def panel(path, part, blocked):
    with path.open(encoding="utf-8-sig", newline="") as f:
        items = list(csv.DictReader(f))
    day, count = PERIODS[part]
    due = {
        (str(date.fromisoformat(day) + timedelta(weeks=i)), s)
        for i in range(count)
        for s in TICKERS
        if s != "MRVL.US" or part == "repeat" or i == 3
    }
    topics = {}
    for r in items:
        t = r["topic"]
        stamp = r["published"]
        key = (stamp[:10], r["symbol"])
        if (
            t in blocked
            or not t.isdigit()
            or key not in due
            or r["member_id"] != "9198235"
            or r["url"] != "https://longbridge.cn/topics/" + t
            or topics.setdefault(stamp[:10], (t, stamp)) != (t, stamp)
        ):
            raise ValueError("Wrong split, author, identity or duplicate")
        due.remove(key)
        values = [
            float(r[k])
            for k in (
                "buy_low",
                "buy_high",
                "fair_low",
                "fair_high",
                "sell_low",
                "sell_high",
            )
        ]
        if not all(positive(x) for x in values) or any(
            values[i - 1] >= values[i] for i in range(1, len(values))
        ):
            raise ValueError("Invalid valuation table")
    if due or len({x[0] for x in topics.values()}) != count:
        raise ValueError("Incomplete weekly panel")
    return sorted(items, key=lambda x: (x["published"], x["symbol"]))


def priced(history, sessions, sym, stamp):
    d = asof(sessions, stamp)
    if sym not in history.symbols:
        return {"asof": d, "excluded": "原模型无对应公司"}
    data = history.inputs(sym, d)
    result = evaluate(data)
    if result["execution"] or result["eligible"]:
        raise ValueError("No execution in valuation research")
    out = {
        "asof": d,
        "close": history.price(sym, d),
        "estimate": result,
        "fiscal": data["qs"][0]["end"] if data["qs"] else None,
    }
    for k in ("v20", "v21", "v22"):
        band = result["band" if k == "v22" else k]
        out[k] = band[1] if band else None
        out[k + "_band"] = band
    return out


def observe(history, records):
    sessions = sorted(history.sessions)
    result = []
    for r in records:
        # Price first, attach author observations afterwards.
        data = priced(history, sessions, r["symbol"], r["published"])
        band = [float(r["fair_low"]), float(r["fair_high"])]
        data.update(
            symbol=r["symbol"],
            published=r["published"],
            topic=r["topic"],
            url=r["url"],
            image_url=r["image_url"],
            z_band=band,
            z=mean(band),
        )
        if data.get("estimate", {}).get("paths"):
            path = data["estimate"]["paths"]["base"]
            data["required_y3_eps"] = (
                data["z"] * (1 + path["rate"]) ** path["discount_years"] / path["pe"]
            )
        result.append(data)
    return result


def timing(rows, k):
    pairs = moves = hits = extra = 0
    for sym in sorted({r["symbol"] for r in rows}):
        part = [r for r in rows if r["symbol"] == sym]
        for i, b in enumerate(part[1:]):
            a = part[i]
            if (
                not (a.get(k) and b.get(k))
                or (
                    date.fromisoformat(b["published"][:10])
                    - date.fromisoformat(a["published"][:10])
                ).days
                != 7
            ):
                continue
            pairs += 1
            z = b["z"] / a["z"] - 1
            shift = b[k] / a[k] - 1
            if abs(z) > 0.05:
                moves += 1
                hits += int(abs(shift) > 0.05 and shift * z > 0)
            else:
                extra += int(abs(shift) > 0.05)
    return {"pairs": pairs, "moves": moves, "hits": hits, "extra": extra}


def summary(rows):
    common = [r for r in rows if r.get("v21") and r.get("v22")]

    def first(keys):
        keep = {}
        for r in common:
            keep.setdefault(tuple(str(r[k]) for k in keys), r)
        return list(keep.values())

    groups = {
        "common": common,
        "all_three": [r for r in common if r["v20"]],
        "focus": [r for r in common if r["symbol"] in FOCUS],
        "other": [r for r in common if r["symbol"] not in FOCUS],
        "unique": first(["symbol", "z_band"]),
        "first": first(["symbol", "fiscal"]),
    }
    groups.update(
        {
            s: [r for r in common if r["symbol"] == s]
            for s in sorted(TICKERS - {"LITE.US"})
        }
    )
    scores = {}
    for label, sub in groups.items():
        gains = [abs(r["v21"] / r["z"] - 1) - abs(r["v22"] / r["z"] - 1) for r in sub]
        item = {
            "n": len(sub),
            "better": sum(x > 0 for x in gains),
            "worse": sum(x < 0 for x in gains),
            "same": gains.count(0),
        }
        for k in MODELS:
            stat = stats(sub, k)
            if k != "close":
                stat["overlap"] = sum(
                    r[k + "_band"][0] <= r["z_band"][1]
                    and r[k + "_band"][2] >= r["z_band"][0]
                    for r in sub
                    if r[k]
                )
                stat.update(timing(sub, k))
            item[k] = stat
        scores[label] = item
    return {
        "scores": scores,
        "total": len(rows),
        "issues": len({r["topic"] for r in rows}),
        "covered": {k: sum(bool(r.get(k)) for r in rows) for k in MODELS},
    }


def run(source, inputs, out):
    state = json.loads((inputs / "v21-lock.json").read_bytes())
    if (
        Calibration(**state["policy"]) != LOCKED
        or state["fit_end"] != "2026-02-22"
        or fingerprints(source) != state["files"]
    ):
        raise ValueError("Locked V2.1 or reference data changed")
    blocked = set(state["topics"])
    history = History(source)
    samples = {}
    for part in PERIODS:
        refs = panel(inputs / (part + ".csv"), part, blocked)
        blocked.update(r["topic"] for r in refs)
        obs = observe(history, refs)
        samples[part] = {**summary(obs), "rows": obs}
    latest = json.loads((inputs / "latest.json").read_bytes())
    if (
        len(latest) != 2
        or {x["symbol"] for x in latest} != set(FOCUS)
        or any(x["day"] != "2026-12-18" for x in latest)
    ):
        raise ValueError("Latest snapshot is separate and dated")
    models = [evaluate(x) for x in latest]
    if any(not x.get("paths") for x in models):
        raise ValueError("Incomplete operating scenarios")
    hashes = {
        p.name: sha(p)
        for p in [
            Path(__file__),
            REF.parent / "analysis/v22_operations.py",
            REF / "v22-evidence.json",
            *(
                inputs / f
                for f in ("fresh.csv", "repeat.csv", "latest.json", "v21-lock.json")
            ),
        ]
    }
    payload = {
        "samples": samples,
        "current": models,
        "hashes": hashes,
        "execution": False,
    }
    write_json(out / "results.json", payload)
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "inputs", "out"):
        parser.add_argument("--" + field, type=Path, required=True)
    a = parser.parse_args()
    for k, x in run(a.source, a.inputs, a.out)["samples"].items():
        q = x["scores"]["common"]
        print(k, x["issues"], x["covered"], q["v21"].get("med"), q["v22"].get("med"))


if __name__ == "__main__":
    main()
