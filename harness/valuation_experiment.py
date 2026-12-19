"""Matched, as-filed watchlist valuation experiment. See references/valuation-experiment.md."""

import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from itertools import combinations
from math import isfinite
from pathlib import Path
from statistics import mean, median

from analysis.cape_history import cape_series
from analysis.paired_valuation import compare
from analysis.sector_models import PROFILES
from harness.historical_valuation import (
    month,
    read_series,
    split_factor,
    validate_adjustment,
)
from harness.sector_history import month_ends
from harness.valuation_history import write_json

MODELS = ("old", "new", "combined")
BENCH = ("SPY.US", "QQQ.US")


def adjacent(items):
    # Keep compatibility with Python 3.9.
    return ((items[i - 1], items[i]) for i in range(1, len(items)))


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def entry_band(symbol, band):
    """Sector-specific discount from a single central estimate. No compounded discount."""
    margin = PROFILES.get(symbol, {}).get("margin")
    if not band or margin is None or not 0 <= margin < 0.9:
        return None
    if (
        len(band) != 3
        or not all(isfinite(x) and x > 0 for x in band)
        or sorted(band) != list(band)
    ):
        raise ValueError(f"Invalid valuation for {symbol}")
    return [round(band[1] * (1 - margin - 0.1), 2), round(band[1] * (1 - margin), 2)]


def signals(panel, cpi, *, forecast_sales=False):
    """No performance data, future prices, current guidance or future rows passed into compare."""
    observations = []
    cape = cape_series(panel, cpi)
    seen = set()
    for r in sorted(panel["rows"], key=lambda a: (a["day"], a["symbol"])):
        s, d = r["symbol"], r["day"]
        if (
            (s, d) in seen
            or d not in panel["months"]
            or not r["years"]
            or any(y["filed"] >= d or y["end"] >= y["filed"] for y in r["years"])
        ):
            raise ValueError(f"{s} {d} duplicate or unavailable filing")
        seen.add((s, d))
        inputs = {k: r[k] for k in ("symbol", "sector", "day", "price", "years")}
        info = cape.get(s, {}).get(d, {})
        results = compare(inputs, info)
        latest = r["years"][-1]
        rec = {
            "symbol": s,
            "day": d,
            "price": r["price"],
            "filed": latest["filed"],
            "accession": latest["accession"],
            "period": latest["end"],
            "cape": info.get("cape"),
            "stable_months": info.get("good_n"),
            "cape_band": info.get("band"),
            "cape_notes": info.get("reasons"),
            "raw_cape": info.get("raw_band"),
            "old_pure": results["old"].get("dcf_band"),
        }
        for m in MODELS:
            estimate = results[m]
            band = estimate["band"]
            z = entry_band(s, band)
            rec.update(
                {
                    m: band[1] if band else None,
                    m + "_band": band,
                    m + "_zone": z,
                    m + "_method": estimate.get("method"),
                    m + "_why": estimate.get("reasons"),
                }
            )
        if forecast_sales and rec["new"] and rec["new_method"] == "operating_equity":
            rec["annual_revenue_forecast"] = latest["revenue"] * (
                1 + results["new"]["growth"]
            )
        observations.append(rec)
    return observations


def limits(rows, days, raw, tapes, models, months, fee, paired):
    """Both close AND next open in zone, no overlapping symbol within one model and horizon."""
    by_month = {month(d): d for d in days}
    calendar = sorted(tapes["SPY.US"])
    after = dict(adjacent(calendar))
    exits = {}
    trades = []
    for row in sorted(rows, key=lambda r: (r["day"], r["symbol"])):
        d, s = row["day"], row["symbol"]
        if paired and not (row["old"] and row["new"]):
            continue
        entry = after.get(d)
        for m in models:
            zone = row[m + "_zone"]
            if not zone or not zone[0] <= row["price"] <= zone[1]:
                continue
            key = (m, s)
            if month(d) < exits.get(key, -1):
                continue
            out = {
                "day": d,
                "entry": entry,
                "symbol": s,
                "model": m,
                "horizon": months,
                "paired": paired,
                "low": zone[0],
                "high": zone[1],
            }
            trades.append(out)
            if not entry or entry not in raw[s]:
                out["status"] = "no_entry"
                continue
            op = raw[s][entry][0]
            out["open"] = op
            if not zone[0] <= op <= zone[1] or split_factor(s, d, entry) != 1:
                out["status"] = "gap_or_split"
                continue
            end_m = month(d) + months
            exits[key] = end_m
            end = by_month.get(end_m)
            out["exit"] = end
            if end_m > max(by_month):
                out["status"] = "pending"
                continue
            if not end or not all(
                entry in tapes[t] and end in tapes[t] for t in (s, *BENCH)
            ):
                out["status"] = "missing"
                continue

            def net(t, entry=entry, end=end):
                return (1 - fee) * tapes[t][end][1] / (
                    (1 + fee) * tapes[t][entry][0]
                ) - 1

            profit = net(s)
            out.update(
                status="mature",
                stock=profit,
                spy=net("SPY.US"),
                qqq=net("QQQ.US"),
                ex_spy=profit - net("SPY.US"),
                ex_qqq=profit - net("QQQ.US"),
            )
    return trades


def summarize(trades):
    group = [x for x in trades if x["status"] == "mature"]
    result = {
        "attempts": len(trades),
        "n": len(group),
        "companies": len({x["symbol"] for x in group}),
        "pending": sum(t["status"] == "pending" for t in trades),
        "missing": sum(t["status"] in {"missing", "no_entry"} for t in trades),
        "gaps": sum(t["status"] == "gap_or_split" for t in trades),
    }
    if group:
        result.update(
            median_return=median(r["stock"] for r in group),
            win_rate=mean(r["stock"] > 0 for r in group),
            worst=min(r["stock"] for r in group),
        )
        for b in ("spy", "qqq"):
            diffs = [r["ex_" + b] for r in group]
            result["win_" + b] = mean(x > 0 for x in diffs)
            result["median_ex_" + b] = median(diffs)
    return result


def pair_ranks(records, months, tapes, horizon):
    """Does a higher value/price actually predict a higher total price return?

    Compare the same two companies over the same holding period. Equal costs
    drop out. The overlapping observations measure discrimination, not alpha.
    """
    sessions = sorted(tapes["SPY.US"])
    following = dict(adjacent(sessions))
    targets = dict(zip(months, months[horizon:]))
    groups = defaultdict(list)
    for row in records:
        if row["old"] and row["new"] and row["day"] in targets:
            groups[row["day"]].append(row)
    scores = []
    for d, group in sorted(groups.items()):
        entry = following[d]
        end = targets[d]

        def growth(row, entry=entry, end=end):
            series = tapes[row["symbol"]]
            return series[end][1] / series[entry][0]

        for a, b in combinations(group, 2):
            delta = growth(a) - growth(b)
            score = {
                "day": d,
                "entry": entry,
                "end": end,
                "months": horizon,
                "a": a["symbol"],
                "b": b["symbol"],
                "return_diff": delta,
            }
            for m in ("old", "new"):
                product = (a[m] / a["price"] - b[m] / b["price"]) * delta
                score[m] = 0.5 if product == 0 else float(product > 0)
            scores.append(score)
    return scores


def portfolios(
    months,
    records,
    tapes,
    fee=0.0005,
    drop=(),
    delay=1,
    *,
    selectors=None,
    eligible=None,
):
    """Top two value/price, matched candidates. Monthly full liquidation, daily mark, no leverage."""
    if not 0 <= fee < 1 or delay < 1:
        raise ValueError("Invalid transaction costs or entry delay")
    sessions = sorted(tapes["SPY.US"])
    index = {d: i for i, d in enumerate(sessions)}
    if not set(months) <= index.keys():
        raise ValueError("Missing market month-end")
    universe = defaultdict(list)
    for r in records:
        included = eligible(r) if eligible else r["new"] and r["old"]
        if r["symbol"] not in drop and included:
            universe[r["day"]].append(r)
    choices = []
    days = []
    weights = Counter()
    names = tuple(selectors) if selectors else ("old", "new")
    paths = {name: {} for name in (*names, "equal", *BENCH)}
    capital = dict.fromkeys(paths, 1.0)
    for a, b in adjacent(months):
        i, j = index[a] + delay, index[b] + delay
        if i > index[b]:
            raise ValueError("Invalid delayed start")
        last = b == months[-1]
        if last:
            j = index[b] + 1
        ds = sessions[i:j]
        if not ds:
            raise ValueError("Missing trading days")
        active = universe[a]
        groups = {}
        for m in names:
            if selectors:
                basket = selectors[m](active) if len(active) >= 3 else []
                if basket and (
                    len(basket) != 2
                    or len(set(basket)) != 2
                    or not set(basket) <= {x["symbol"] for x in active}
                ):
                    raise ValueError("Invalid basket")
                groups[m] = basket
                continue
            groups[m] = (
                [
                    x["symbol"]
                    for x in sorted(
                        active, key=lambda x: (-x[m] / x["price"], x["symbol"])
                    )[:2]
                ]
                if len(active) >= 3
                else []
            )
        groups["equal"] = (
            sorted(r["symbol"] for r in active) if len(active) >= 3 else []
        )
        for t in BENCH:
            groups[t] = [t]
        pick = {
            "asof": a,
            "entry": ds[0],
            "common": len(active),
            **{m: groups[m] for m in names},
            "equal": groups["equal"],
        }
        choices.append(pick)
        for name, basket in groups.items():
            start = capital[name]
            pick[name + "_return"] = 0.0
            if not basket:
                paths[name].update(dict.fromkeys(ds, start))
                continue
            weights[name] += 1
            units = {
                s: start / len(basket) / (1 + fee) / tapes[s][ds[0]][0] for s in basket
            }
            for d in ds:
                try:
                    paths[name][d] = sum(tapes[s][d][1] * u for s, u in units.items())
                except KeyError as exc:
                    raise ValueError(f"Missing open position close {d}, {exc}") from exc
            if last:
                capital[name] = paths[name][ds[-1]] * (1 - fee)
                paths[name][ds[-1]] = capital[name]
            else:
                capital[name] = sum(
                    tapes[s][sessions[j]][0] * u for s, u in units.items()
                ) * (1 - fee)
            pick[name + "_return"] = capital[name] / start - 1
        days.extend(ds)
    data = []
    for name, path in paths.items():
        peak = 1.0
        dd = 0.0
        for nav in path.values():
            peak = max(peak, nav)
            dd = min(dd, nav / peak - 1)
        data.append(
            {
                "model": name,
                "start": days[0],
                "end": days[-1],
                "months": len(choices),
                "active": weights[name],
                "total": capital[name] - 1,
                "cagr": capital[name] ** (12 / len(choices)) - 1,
                "mdd": dd,
            }
        )
    return (
        data,
        choices,
        [{"day": d, **{k: v[d] for k, v in paths.items()}} for d in days],
    )


def table(path, rows):
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=list(dict.fromkeys(k for row in rows for k in row))
        )
        w.writeheader()
        for row in rows:
            w.writerow(
                {
                    k: json.dumps(v, ensure_ascii=False)
                    if isinstance(v, (list, dict))
                    else v
                    for k, v in row.items()
                }
            )


def validated_prices(panel, recs, cache, qqq_cache):
    raw = {}
    tapes = {}
    stocks = sorted({r["symbol"] for r in recs})
    for s in [*stocks, *BENCH]:
        root = qqq_cache if s == "QQQ.US" else cache
        candles = read_series(root, s, "forward", panel["end"], panel["start"])
        tapes[s] = dict(sorted(candles.items()))
        if s not in BENCH:
            raw[s] = read_series(cache, s, "none", panel["end"], panel["start"])
            validate_adjustment(s, tapes[s], raw[s])
    if panel["months"] != list(
        month_ends(tapes["SPY.US"], panel["start"], panel["end"]).values()
    ):
        raise ValueError("Mismatch in SPY month-end calendar")
    if any(
        month(b) - month(a) != 1 for a, b in zip(panel["months"], panel["months"][1:])
    ):
        raise ValueError("Missing month")
    for r in recs:
        if raw[r["symbol"]][r["day"]][1] != r["price"]:
            raise ValueError("Panel differs from unadjusted close")
    return raw, tapes


def run(panel_path, cpi_path, cache, qqq_cache, out):
    panel = read(panel_path)
    cpi = read(cpi_path)
    out.mkdir(exist_ok=True, parents=True)
    recs = signals(panel, cpi)
    raw, tapes = validated_prices(panel, recs, cache, qqq_cache)
    cost = 0.0005
    events = []
    stats = []
    for paired in (False, True):
        for h in (6, 12, 24):
            trials = limits(recs, panel["months"], raw, tapes, MODELS, h, cost, paired)
            events.extend(trials)
            for m in MODELS:
                stats.append(
                    {
                        "paired": paired,
                        "horizon": h,
                        "model": m,
                        **summarize([t for t in trials if t["model"] == m]),
                    }
                )
    coverage = []
    for item in panel["coverage"]:
        s = item["symbol"]
        matches = [r for r in recs if r["symbol"] == s]
        counts = {m: sum(bool(x[m]) for x in matches) for m in MODELS}
        last = matches[-1] if matches else {}
        reasons = item.get("reason") or "、".join(last.get("new_why") or [])
        common = sum(bool(r["old"] and r["new"]) for r in matches)
        row = dict(
            symbol=s,
            total=len(matches),
            common=common,
            **counts,
            reason=reasons,
            pure_dcf=sum(bool(x["old_pure"]) for x in matches),
            stable_cape=sum(bool(x["cape_band"]) for x in matches),
        )
        for m in MODELS:
            e = [
                t
                for t in events
                if not t["paired"]
                and t["model"] == m
                and t["horizon"] == 12
                and t["symbol"] == s
            ]
            row[m + "_mature"] = summarize(e)["n"]
            row[m + "_median_ex_spy"] = summarize(e).get("median_ex_spy")
        coverage.append(row)
    tables = {
        "signals": recs,
        "entries": events,
        "horizons": stats,
        "coverage": coverage,
    }
    rank_summary = []
    ranks = []
    for h in (6, 12, 24):
        sample = pair_ranks(recs, panel["months"], tapes, h)
        ranks.extend(sample)
        if sample:
            rank_summary.append(
                {
                    "months": h,
                    "pairs": len(sample),
                    "days": len({r["day"] for r in sample}),
                    **{m: mean(r[m] for r in sample) for m in ("old", "new")},
                }
            )
    tables["ranks"] = ranks
    comparisons = []
    for case, fee, delay, drop in (
        ("base", cost, 1, ()),
        ("later", cost, 1, ()),
        ("delay", cost, 2, ()),
        ("cost", 0.002, 1, ()),
        ("no_nvda", cost, 1, ("NVDA.US",)),
        ("no_aapl", cost, 1, ("AAPL.US",)),
    ):
        months = [d for d in panel["months"] if case != "later" or d >= "2020-12-01"]
        portfolio, orders, daily = portfolios(months, recs, tapes, fee, drop, delay)
        if case == "base":
            tables.update(holdings=orders, nav=daily)
        comparisons.extend([dict(case=case, **item) for item in portfolio])
    tables["portfolios"] = comparisons
    vetoes = Counter(why for r in recs if r["cape_band"] for why in r["combined_why"])
    audit = {
        "panel": sha(panel_path),
        "cpi": sha(cpi_path),
        "start": panel["months"][0],
        "end": panel["months"][-1],
        "stable_cape_vetoes": dict(vetoes),
        "rank_comparison": rank_summary,
        "price_hashes": {
            s: hashlib.sha256(
                json.dumps(
                    [tapes[s], raw.get(s)], sort_keys=True, allow_nan=False
                ).encode()
            ).hexdigest()
            for s in tapes
        },
        "cost_one_side": cost,
        "observations": len(recs),
        "coverage": coverage,
        "horizons": stats,
        "comparisons": comparisons,
        "assumptions": "Current constituents; annual reconstruction, adjusted returns; no trading.",
    }
    for stem, rows in tables.items():
        table(out / (stem + ".csv"), rows)
    audit["outputs"] = {name: sha(out / (name + ".csv")) for name in tables}
    write_json(out / "comparison.json", audit)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("panel", "cpi", "cache", "out"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--qqq-cache", type=Path)
    args = parser.parse_args()
    result = run(
        args.panel, args.cpi, args.cache, args.qqq_cache or args.cache, args.out
    )
    for r in result["comparisons"][:5]:
        print(r)
