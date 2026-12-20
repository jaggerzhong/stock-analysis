"""Paired December vintages using the V2.7 reporting clock and flat control.

All errors are fractions. The signed error is forecast minus actual. Revenue
and operating profit errors use actual revenue as denominator, while each
margin uses its own revenue. Upper misses are strict. Equality is not a win.
The company-weighted view gives each issuer the same total weight, split over
its observations. Counts always refer to original observations.
"""

from collections import Counter
from math import fsum, lcm
from statistics import mean

from analysis.forward_earnings import numeric, positive
from analysis.v27_balances import supplement
from analysis.v28_model import study
from harness import v27_outcomes as prior
from harness.v2_forecasts import first_reports

LEADERS = ("NVDA.US", "SMCI.US", "SNDK.US")
SPLIT = "2020-01-01"


def _key(row):
    return row["symbol"], row["day"], row["years"]


def _index(rows):
    index = {_key(r): r for r in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate December forecast key")
    return index


def _verify(history, guides, baseline):
    """Reproduce the entire previous panel, including every missing forecast."""
    if baseline.get("cutoff") != history.end:
        raise ValueError("V2.7 report cutoff changed")
    frozen = _index(baseline["rows"])
    rerun = prior.evaluate(history, guides)
    checked = _index(rerun["rows"])
    if frozen.keys() != checked.keys():
        raise ValueError(
            f"Changed V2.7 coverage: {sorted(frozen.keys() ^ checked.keys())}"
        )
    for key, row in checked.items():
        if frozen[key] != row:
            raise ValueError(f"V2.7 forecast or first report changed at {key}")
    if baseline.get("summary") != rerun["summary"]:
        raise ValueError("V2.7 outcome summary changed")
    return checked


def _forecast(history, guides, symbol, day, *, forecast=None):
    price = history.price(symbol, day)
    if not positive(price):
        return
    data = supplement(history, history.inputs(symbol, day))
    qs = data["qs"]
    model = (forecast or study)(data, price, guides)
    for years in prior.YEARS:
        row = {
            "symbol": symbol,
            "day": day,
            "years": years,
            "status": model["status"],
            "quarters": len(qs),
            "end": qs[0]["end"] if qs else None,
        }
        if model["status"] != "ok":
            yield {**row, "outcome": "unavailable"}
            continue
        row["flat_sales"] = 4 * mean(q["revenue"] for q in qs)
        row["flat_op"] = 4 * mean(q["operating"] for q in qs)
        for case in ("base", "upper"):
            sales, op = model[case][f"sales{years}"], model[case][f"op{years}"]
            if not positive(sales) or not numeric(op):
                raise ValueError(f"Invalid operating forecast at {_key(row)}")
            row[case + "_sales"], row[case + "_op"] = sales, op
        yield row


def _pair(row, old):
    """Both clocks must agree even if one model could not value the issuer."""
    fields = ["end", "quarters"]
    if row["status"] == old["status"] == "ok":
        fields += ["target", "flat_sales", "flat_op"]
        if row["outcome"] != "duplicate" and old["outcome"] != "duplicate":
            fields.append("outcome")
        fields += [
            "actual_sales",
            "actual_op",
            "actual_ends",
            "actual_filed",
            "actual_sources",
        ]
    if any(row.get(k) != old.get(k) for k in fields):
        raise ValueError(f"Misaligned V2.7 and V2.8 data at {_key(row)}")
    current = row["outcome"] == "reported"
    previous = old["outcome"] == "reported"
    if previous and current:
        return "matched"
    if previous:
        return "v27_only"
    return "v28_only" if current else "neither"


def _median(values, weights):
    """Exact weighted median, averaging adjacent values at an even split."""
    ordered = sorted(zip(values, weights))
    half, remainder = divmod(sum(weights), 2)
    count = 0
    for i, (value, weight) in enumerate(ordered):
        count += weight
        if count > half:
            return value
        if count == half and not remainder:
            return (value + ordered[i + 1][0]) / 2
    raise ValueError("Missing positive observation weights")


def _error(row, case, metric):
    sales, op = row[case + "_sales"], row[case + "_op"]
    actual = row["actual_sales"]
    if metric == "sales":
        return (sales - actual) / actual
    if metric == "margin":
        return op / sales - row["actual_op"] / actual
    return (op - row["actual_op"]) / actual


def _metrics(rows, weights, model, metric):
    def average(values):
        if not rows:
            return None
        return fsum(w * v for w, v in zip(weights, values)) / sum(weights)

    panel = [r["v27"] for r in rows] if model == "v27" else rows
    flat = [_error(r, "flat", metric) for r in panel]
    if model == "flat":
        errors = flat
        upper = None
    else:
        errors = [_error(r, "base", metric) for r in panel]
        upper = [_error(r, "upper", metric) < 0 for r in panel]
    absolute = list(map(abs, errors))
    return {
        "median_abs": _median(absolute, weights) if rows else None,
        "mean_abs": average(absolute),
        "bias": average(errors),
        "under_rate": average(v < 0 for v in errors),
        "above_upper_rate": average(upper) if upper is not None else None,
        "beats_flat_rate": average(a < abs(b) for a, b in zip(absolute, flat))
        if model != "flat"
        else None,
    }


def _group(rows, issuer_equal=False):
    counts = Counter(r["symbol"] for r in rows)
    # Integer weights avoid rounding at a median boundary.
    scale = lcm(*counts.values()) if issuer_equal else 1
    weights = [scale // counts[r["symbol"]] if issuer_equal else 1 for r in rows]
    return {
        "n": len(rows),
        "companies": len(counts),
        **{
            m: {k: _metrics(rows, weights, m, k) for k in ("sales", "margin", "op")}
            for m in ("v27", "v28", "flat")
        },
    }


def _coverage(rows):
    outcomes = Counter(r["outcome"] for r in rows)
    unavailable = Counter(r["status"] for r in rows if r["outcome"] == "unavailable")
    return {
        "available": len(rows) - outcomes["unavailable"],
        "unavailable": outcomes["unavailable"],
        "unavailable_reasons": dict(unavailable),
        "pending": outcomes["pending"],
        "gap": outcomes["gap"],
        "duplicates": outcomes["duplicate"],
        "reported": outcomes["reported"],
    }


def _summary(rows):
    pairs = Counter(r["pair"] for r in rows)
    common = [r for r in rows if r["pair"] == "matched"]
    return {
        "total": len(rows),
        **_coverage(rows),
        **{"v27_" + k: v for k, v in _coverage([r["v27"] for r in rows]).items()},
        "v27_only": pairs["v27_only"],
        "v28_only": pairs["v28_only"],
        "matched": _group(common),
        "issuer_equal": _group(common, issuer_equal=True),
        "full_ttm": _group([r for r in common if r["quarters"] == 4]),
        "no_leaders": _group([r for r in common if r["symbol"] not in LEADERS]),
        **{
            "no_" + s.split(".")[0].lower(): _group(
                [r for r in common if r["symbol"] != s]
            )
            for s in LEADERS
        },
        "early": _group([r for r in common if r["day"] < SPLIT]),
        "late": _group([r for r in common if r["day"] >= SPLIT]),
        "by_year": {
            y: _group([r for r in common if r["day"][:4] == y])
            for y in sorted({r["day"][:4] for r in rows})
        },
    }


def evaluate(history, guides, baseline, *, forecast=None):
    """Verify V2.7, then pair forecasts and first reports without dropping gaps."""
    old = _verify(history, guides, baseline)
    dates = sorted({d for d in history.months if d[5:7] == "12" and d <= history.end})
    rows = []
    for symbol in sorted(history.symbols):
        forecasts = [
            r
            for d in dates
            for r in _forecast(history, guides, symbol, d, forecast=forecast)
        ]
        reports = first_reports(history.cache, symbol, history.end)
        seen = set()
        for row in forecasts:
            if row["status"] == "ok":
                prior._score(row, reports, history.end, seen)
        rows.extend(forecasts)
    current = _index(rows)
    if current.keys() != old.keys():
        raise ValueError("Changed V2.8 December panel")
    for key, row in current.items():
        row.update(pair=_pair(row, old[key]), v27=old[key])
    return {
        "cutoff": history.end,
        "split": SPLIT,
        "rows": rows,
        "summary": {
            str(n): _summary([r for r in rows if r["years"] == n]) for n in prior.YEARS
        },
    }
