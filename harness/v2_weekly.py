"""Offline comparison to a frozen set of Sunday valuation tables.

Only the evaluation harness sees the external rows. They are references, not
labels of fair value, model inputs, trading instructions or a trade history.
"""

import argparse
import csv
from bisect import bisect_left
from calendar import monthrange
from collections import Counter
from datetime import date, datetime, timedelta
from math import isfinite
from pathlib import Path
from statistics import median

from analysis.forward_earnings import project
from analysis.sector_models import historical
from harness.historical_valuation import read_series, split_factor, validate_adjustment
from harness.sector_history import annual_records, annual_years
from harness.v2_history import History
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

SPY = "SPY.US"
EXPECTED = {
    "SNDK.US": 35,
    "NVDA.US": 35,
    "MU.US": 35,
    "BE.US": 35,
    "MRVL.US": 19,
    "GOOG.US": 11,
    "LITE.US": 35,
}
SKIP = {"GOOG.US": "different_share_class_from_GOOGL", "LITE.US": "outside_universe"}
HORIZONS = (1, 3, 6)
FEE = 0.0005
FIELDS = ("buy_low", "buy_high", "fair_low", "fair_high", "sell_low", "sell_high")


def references(path):
    """Check source identity, report dates and price order. Never infer missing rows."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if Counter(r["symbol"] for r in rows) != EXPECTED:
        raise ValueError("Unexpected weekly sample")
    seen, reports = set(), {}
    for r in rows:
        # Python 3.9 does not accept a trailing Z in fromisoformat().
        dt = datetime.strptime(r["published"], "%Y-%m-%dT%H:%M:%SZ")
        topic = r["topic"]
        key = r["symbol"], dt.date()
        if (
            r["member_id"] != "9198235"
            or not topic.isdigit()
            or r["url"] != f"https://longbridge.cn/topics/{topic}"
            or dt.weekday() != 6
            or reports.setdefault(dt.date(), (topic, dt)) != (topic, dt)
            or key in seen
        ):
            raise ValueError(f"Inconsistent reference {key}")
        seen.add(key)
        values = [float(r[k]) for k in FIELDS]
        if not all(isfinite(v) and v > 0 for v in values) or values != sorted(
            set(values)
        ):
            raise ValueError(f"Malformed reference prices {key}")
        r.update(zip(FIELDS, values))
    if len({topic for topic, _ in reports.values()}) != 35 or set(reports) != {
        date(2025, 11, 30) + timedelta(weeks=i) for i in range(35)
    }:
        raise ValueError("Missing or repeated issue")
    return sorted(rows, key=lambda r: (r["published"], r["symbol"]))


def locate(price, zone):
    if not zone:
        return None
    low, high = zone
    if not (0 < low <= high and all(map(isfinite, [low, high, price])) and price > 0):
        raise ValueError("Invalid price or entry range")
    return "below" if price < low else "inside" if price <= high else "above"


def window(tape, days, fee=FEE):
    """Entry at the first open. Daily closing NAV includes final liquidation."""
    start = tape[days[0]][0] * (1 + fee)
    peak, mdd = 1.0, 0.0
    for d in days:
        nav = tape[d][1] / start * (1 - fee if d == days[-1] else 1)
        peak = max(peak, nav)
        mdd = min(mdd, nav / peak - 1)
    return nav - 1, mdd


def label(tapes, sessions, symbol, entry, months):
    """First SPY close on or after the calendar anniversary. No shorter substitute."""
    d = date.fromisoformat(entry)
    year, month0 = divmod(d.year * 12 + d.month - 1 + months, 12)
    month = month0 + 1
    target = date(year, month, min(d.day, monthrange(year, month)[1])).isoformat()
    j = bisect_left(sessions, target)
    if j == len(sessions):
        return {"horizon": months, "target": target, "status": "censored"}
    days = sessions[bisect_left(sessions, entry) : j + 1]
    if days[0] != entry:
        raise ValueError("Missing entry session")
    ret, mdd = window(tapes[symbol], days)
    spy, spy_mdd = window(tapes[SPY], days)
    return {
        "horizon": months,
        "target": target,
        "status": "complete",
        "exit": days[-1],
        "sessions": len(days),
        "net_return": ret,
        "mdd": mdd,
        "spy_return": spy,
        "spy_mdd": spy_mdd,
        "excess": ret - spy,
        "mdd_minus_spy": mdd - spy_mdd,
    }


def observe(ref, history, raw, sessions, annual, evaluate):
    s = ref["symbol"]
    k = bisect_left(sessions, ref["published"][:10])
    if k == 0 or k == len(sessions):
        raise ValueError("Publication not bracketed by SPY sessions")
    day, entry = sessions[k - 1], sessions[k]
    close, op = raw[s][day][1], raw[s][entry][0]
    equivalent = op * split_factor(s, day, entry)
    features = history.inputs(s, day)
    prior = history.inputs(s, day, v1=True)
    qs = prior["qs"]
    v1 = project(s, day, qs, prior["shares"], prior["context"])
    v2 = evaluate(**features)
    if any(
        (v["symbol"], v["day"], v["execution"]) != (s, day, False) for v in (v1, v2)
    ):
        raise ValueError("Unexpected model identifiers or execution flag")
    years = annual_years(s, annual[s], day)
    sector = historical({"symbol": s, "years": years}) if years else {}
    z = (ref["fair_low"] + ref["fair_high"]) / 2
    row = {
        "symbol": s,
        "published": ref["published"],
        "url": ref["url"],
        "asof": day,
        "close": close,
        "entry": entry,
        "open": op,
        "open_in_asof_units": equivalent,
        "quarter_end": qs[0]["end"] if qs else None,
        "quarter_filed": qs[0]["filed"] if qs else None,
        "z_mid": z,
        "z_fair_low": ref["fair_low"],
        "z_fair_high": ref["fair_high"],
        "z_sell_low": ref["sell_low"],
        "z_sell_high": ref["sell_high"],
        "v1_alert": v1["alert"],
        "v1_eligible": v1["eligible"],
        "v1_reason": v1["reason"],
        "pending_8k": features["context"].get("pending_8k"),
        "v2_alert": v2["alert"],
        "v2_eligible": v2["eligible"],
        "v2_state": v2["state"],
        "v2_score": v2["score"],
        "v2_reasons": v2["reasons"],
        "v2_sell": v2["sell"],
        "v2_evidence": v2.get("evidence"),
        "v2_dcf": v2.get("dcf"),
        "v2_earnings": v2.get("earnings"),
        "v2_earnings_weight": v2.get("earnings_weight"),
        "v2_duration": v2.get("duration"),
        "v2_multiple": v2.get("multiple"),
        "v2_spread": v2.get("spread"),
        "v2_net_debt": v2.get("net_debt"),
        "v2_shares": v2.get("shares"),
    }
    for name, band in [
        ("v1", v1["band"]),
        ("v2", v2["band"]),
        ("annual", sector.get("band")),
    ]:
        mid = band[1] if band else None
        row.update(
            {
                name + "_band": band,
                name + "_mid": mid,
                "z_over_" + name: z / mid if mid else None,
                name + "_bias": mid / z - 1 if mid else None,
            }
        )
    for name, zone in [
        ("z", [ref["buy_low"], ref["buy_high"]]),
        ("v1", v1["stress"]),
        ("v2", v2["buy"]),
    ]:
        before, after = locate(close, zone), locate(equivalent, zone)
        row.update(
            {
                name + "_buy_low": zone[0] if zone else None,
                name + "_buy_high": zone[1] if zone else None,
                name + "_close": before,
                name + "_open": after,
                name + "_confirmed": before == after == "inside" if zone else None,
            }
        )
    for model in ("v1", "v2"):
        row[model + "_sim"] = bool(
            row[model + "_alert"]
            and row[model + "_eligible"]
            and row[model + "_band"]
            and row[model + "_confirmed"]
        )
    return row


def signals(row):
    """Membership depends only on information available through the first open."""
    result = {"all": True}
    for key in ("z", "v1", "v2"):
        for timing in ("close", "open"):
            for value in ("inside", "below"):
                result[f"{key}_{timing}_{value}"] = row[f"{key}_{timing}"] == value
        result[key + "_confirmed"] = row[key + "_confirmed"] is True
    for key in ("v1", "v2"):
        for suffix in ("_alert", "_eligible", "_sim"):
            result[key + suffix] = row[key + suffix]
    # Separate a missing estimate from a valid range that was not reached.
    z, v = row["z_open"] == "inside", row["v2_open"] == "inside"
    comparable = row["v2_open"] is not None
    result.update(
        both_zones=comparable,
        both_inside=comparable and z and v,
        z_only_inside=comparable and z and not v,
        v2_only_inside=comparable and v and not z,
        neither_inside=comparable and not z and not v,
        z_inside_no_v2_zone=z and not comparable,
    )
    for position in ("inside", "below"):
        for model in ("v1", "v2"):
            result[f"z_{position}_{model}_alert"] = (
                row["z_open"] == position and row[model + "_alert"]
            )
    return result


def summary(rows):
    result = {"n": len(rows)}
    for key in ("v1", "v2", "annual"):
        valid = [r for r in rows if r[key + "_mid"] is not None]
        result[key + "_n"] = len(valid)
        if valid:
            result["median_z_over_" + key] = median(r["z_over_" + key] for r in valid)
            result[key + "_median_bias"] = median(r[key + "_bias"] for r in valid)
            result[key + "_median_abs_bias"] = median(
                abs(r[key + "_bias"]) for r in valid
            )
    pairs = [r for r in rows if r["v1_mid"] and r["v2_mid"]]
    result["matched"] = len(pairs)
    for key in ("v1", "v2"):
        result[key + "_matched_abs_bias"] = (
            median(abs(r[key + "_bias"]) for r in pairs) if pairs else None
        )
    result["v2_closer"] = sum(abs(r["v2_bias"]) < abs(r["v1_bias"]) for r in pairs)
    return result


def nonoverlap(rows):
    """Rows for ONE signal and horizon. Do not re-enter at the previous exit day's open."""
    out, exits = [], {}
    for r in sorted(rows, key=lambda x: x["entry"]):
        if r["status"] == "complete" and r["entry"] > exits.get(r["symbol"], ""):
            exits[r["symbol"]] = r["exit"]
            out.append(r)
    return out


def summarize(rows, labels):
    centers, counts, stats = [], [], []
    keys = sorted(signals(rows[0]))
    for s in ["ALL", *sorted({r["symbol"] for r in rows})]:
        dates = [r for r in rows if s == "ALL" or r["symbol"] == s]
        centers.append(dict(symbol=s, **summary(dates)))
        for key in keys:
            group = [r for r in dates if key in r["flags"]]
            first = group[0] if group else {}
            counts.append(
                {
                    "symbol": s,
                    "signal": key,
                    "n": len(group),
                    "first_asof": first.get("asof"),
                    "first_published": first.get("published"),
                    "first_entry": first.get("entry"),
                    "seen_at_start": first.get("entry") == dates[0]["entry"],
                }
            )
            for horizon in HORIZONS:
                candidates = [labels[r["symbol"], r["entry"], horizon] for r in group]
                complete = [r for r in candidates if r["status"] == "complete"]
                if not candidates:
                    continue
                for kind, obs in [
                    ("weekly", complete),
                    ("nonoverlap", nonoverlap(complete)),
                ]:
                    agg = {
                        "symbol": s,
                        "signal": key,
                        "horizon": horizon,
                        "mode": kind,
                        "n": len(obs),
                        "censored": len(group) - len(complete),
                        "overlaps_removed": len(complete) - len(obs),
                    }
                    if obs:
                        for col in (
                            "net_return",
                            "spy_return",
                            "excess",
                            "mdd",
                            "spy_mdd",
                            "mdd_minus_spy",
                        ):
                            agg["median_" + col] = median(r[col] for r in obs)
                        agg["wins"] = sum(r["excess"] > 0 for r in obs)
                        agg["worst_mdd"] = min(r["mdd"] for r in obs)
                    stats.append(agg)
    return centers, counts, stats


def run(source, inputs, out):
    from analysis.v2_model import evaluate

    source, inputs, out = map(Path, (source, inputs, out))
    refs = references(inputs)
    excluded = [
        dict(**r, reason=SKIP[r["symbol"]]) for r in refs if r["symbol"] in SKIP
    ]
    history = History(source)
    symbols = sorted(set(EXPECTED) - set(SKIP))
    if not set(symbols) <= set(history.symbols):
        raise ValueError("The history lacks an exact-share match")
    raw = {s: read_series(history.cache, s, "none", history.end) for s in symbols}
    tapes = {
        s: read_series(history.cache, s, "forward", history.end)
        for s in [SPY, *symbols]
    }
    for s in symbols:
        validate_adjustment(s, tapes[s], raw[s])
    sessions = sorted(tapes[SPY])
    annual = {s: annual_records(history.cache, s) for s in symbols}
    rows = [
        observe(r, history, raw, sessions, annual, evaluate)
        for r in refs
        if r["symbol"] not in SKIP
    ]
    labels = {}
    for r in rows:
        r["flags"] = [k for k, active in signals(r).items() if active]
        for m in HORIZONS:
            s, d = r["symbol"], r["entry"]
            labels[s, d, m] = dict(
                symbol=s,
                published=r["published"],
                entry=d,
                flags=r["flags"],
                **label(tapes, sessions, s, d, m),
            )
            for col in (
                "status",
                "exit",
                "net_return",
                "mdd",
                "spy_return",
                "spy_mdd",
                "excess",
            ):
                r[f"m{m}_{col}"] = labels[s, d, m].get(col)
    centers, counts, stats = summarize(rows, labels)
    out.mkdir(parents=True, exist_ok=True)
    for name, data in [
        ("weekly", rows),
        ("SNDK", [r for r in rows if r["symbol"] == "SNDK.US"]),
        ("excluded", excluded),
        ("windows", list(labels.values())),
        ("centers", centers),
        ("signals", counts),
        ("outcomes", stats),
    ]:
        table(out / (name + ".csv"), data)
    root = Path(__file__).resolve().parents[1]
    result = {
        "input_sha256": sha(inputs),
        "model_sha256": sha(root / "analysis/v2_model.py"),
        "policy_sha256": sha(root / "references/v2-policy.json"),
        "balances_sha256": sha(root / "references/v2-balances.json"),
        "v1_sha256": sha(root / "analysis/forward_earnings.py"),
        "end": history.end,
        "fee_per_side": FEE,
        "reference_rows": len(refs),
        "evaluated": len(rows),
        "excluded": len(excluded),
        "horizons": HORIZONS,
        "counts": Counter(r["status"] for r in labels.values()),
        "centers": centers,
    }
    write_json(out / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(run(args.source, args.input, args.out)["counts"])


if __name__ == "__main__":
    main()
