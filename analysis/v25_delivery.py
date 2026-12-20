"""Research-only delivery, dated revisions and long-only position sizing."""

from datetime import date
from math import exp, fsum, isfinite
from statistics import mean

from analysis.ab_risk import _capped


def days(day, earlier):
    return (date.fromisoformat(day) - date.fromisoformat(earlier)).days


def clip(x, limit=1.0):
    return min(limit, max(-limit, x))


def valid(x):
    return type(x) in (float, int) and isfinite(x)


def issuer_prior(training):
    """Freeze pre-2025 labels. Historical vendor vintages are not guaranteed."""
    if any(
        not x.get("public_by")
        or x["public_by"] >= "2025-01-01"
        or not x.get("filed_target")
        or x["filed_target"] >= "2025-01-01"
        or x.get("status") != "matched"
        or not valid(x["gap"])
        for x in training
    ):
        raise ValueError("Invalid training label or cutoff")
    if len({(x["symbol"], x["target_end"]) for x in training}) != len(training):
        raise ValueError("Repeated issuer-quarter")
    if not training:
        return {}
    base = mean(x["gap"] > 0.02 for x in training)
    out = {}
    for s in sorted({x["symbol"] for x in training}):
        v = [x["gap"] > 0.02 for x in training if x["symbol"] == s]
        rate = (sum(v) + 4 * base) / (len(v) + 4)
        out[s] = {
            "n": len(v),
            "hits": sum(v),
            "base": base,
            "rate": rate,
            "edge": clip((rate - base) / 0.30),
        }
    return out


def guide_gap(row):
    if (
        not row["published"] < row["end"] < row["reported"]
        or not row.get("url")
        or not row.get("actual_url")
    ):
        raise ValueError("Missing dated initial guidance or published outcome")
    if "mid" in row:
        mid = row["mid"]
    else:
        if not 0 < row["low"] <= row["high"]:
            raise ValueError("Invalid guidance range")
        mid = (row["low"] + row["high"]) / 2
    if not all(valid(x) and x > 0 for x in (mid, row["actual"])):
        raise ValueError("Expected positive sales in same currency and units")
    return row["actual"] / mid - 1


def delivery(guides, symbol, day):
    seen = sorted(
        (
            r
            for r in guides
            if r["symbol"] == symbol and 0 < days(day, r["reported"]) <= 730
        ),
        key=lambda r: r["end"],
    )
    if len({r["end"] for r in seen}) != len(seen):
        raise ValueError("Duplicate original guidance")
    seen = seen[-8:]
    gaps = [guide_gap(r) for r in seen]
    return {
        "n": len(gaps),
        "last": seen[-1]["reported"] if seen else None,
        "hit": mean(x >= 0 for x in gaps) if gaps else None,
        "gap": fsum(clip(x, 0.05) for x in gaps) / (len(gaps) + 4) if gaps else None,
    }


def visible_revision(records, symbol, day):
    """Release day is excluded even for an after-close report."""
    seen = [
        r
        for r in records
        if r["symbol"] == symbol
        and 0 < days(day, r["published"]) <= 21
        and day < r["release"]
    ]
    if len(seen) > 1:
        raise ValueError("Overlapping quarterly revision signals")
    if not seen:
        return None
    r = seen[0]
    if not valid(r["revision"]) or not r.get("url"):
        raise ValueError("Missing numeric revision or source")
    return r


def operations(qs, day):
    if any(q["filed"] >= day or q["end"] > q["filed"] for q in qs):
        raise ValueError("Unpublished operating inputs")
    out = {"growth": None, "margin_change": None, "cash_positive": None}
    if not qs or not 0 <= days(day, qs[0]["end"]) <= 75:
        return out
    q = qs[0]
    if all(valid(q.get(k)) and q[k] > 0 for k in ("revenue", "prior_revenue")):
        out["growth"] = q["revenue"] / q["prior_revenue"] - 1
        if valid(q.get("operating")) and valid(q.get("prior_operating")):
            out["margin_change"] = (
                q["operating"] / q["revenue"]
                - q["prior_operating"] / q["prior_revenue"]
            )
    if (
        len(qs) >= 4
        and all(valid(x.get("fcf")) for x in qs[:4])
        and all(75 <= days(qs[i]["end"], qs[i + 1]["end"]) <= 105 for i in range(3))
    ):
        out["cash_positive"] = fsum(x["fcf"] for x in qs[:4]) > 0
    return out


def features(data, prior, guides, revisions, relative, *, entry):
    s, day = data["symbol"], data["day"]
    guide = delivery(guides, s, day)
    rev = visible_revision(revisions, s, day)
    if entry <= day:
        raise ValueError("Entry must follow the close")
    if rev and rev["release"] <= entry:
        rev = None
    edge = prior.get(s, {}).get("edge") if day >= "2025-01-01" else None
    ops = operations(data["qs"], day)
    growth = ops["growth"]
    return {
        "symbol": s,
        "day": day,
        **ops,
        "prior_edge": edge,
        "guide_n": guide["n"],
        "guide_gap": guide["gap"],
        "guide_last": guide["last"],
        "relative": relative,
        "revision": rev["revision"] if rev else None,
        "article": rev["published"] if rev else None,
        "issuer": 0.65 * (edge or 0),
        "guide": 0.45 * (guide["gap"] or 0) / 0.05,
        "fundamentals": (
            0.45 * clip((growth - 0.10) / 0.40) if growth is not None else 0
        )
        + 0.25 * clip((ops["margin_change"] or 0) / 0.10)
        + 0.1 * bool(ops["cash_positive"]),
        "analyst": 0.30 * clip(rev["revision"] / 0.05) if rev else 0,
        "trend": 0.70 * clip((relative or 0) / 0.40),
    }


ALL = ("issuer", "guide", "fundamentals", "analyst", "trend")


def weights(factors, gross=1.0, use=ALL):
    if (
        not factors
        or gross not in (1.0, 0.7)
        or len(set(use)) != len(use)
        or not set(use) <= set(ALL)
    ):
        raise ValueError("Invalid universe, exposure or model")
    tilted = {}
    for row in factors:
        s = row["symbol"]
        score = fsum(row[k] for k in use)
        if s in tilted or not isfinite(score):
            raise ValueError("Invalid or duplicate signal")
        tilted[s] = max(0.35, min(2.5, exp(score)))
    scaled = _capped(tilted, max(0.15, 1 / len(tilted)))
    return {s: w * gross for s, w in scaled.items()}


def risk_target(previous, spy):
    """Weekly close or month-end through today. Return next-open target."""
    if (
        previous not in (0.7, 1.0)
        or len(spy) < 200
        or not all(valid(x) and x > 0 for x in spy[-200:])
    ):
        raise ValueError("Require 200 complete sessions and a valid initial state")
    close = spy[-1]
    avg = mean(spy[-200:])
    high = max(spy[-126:])
    if close < avg or close <= 0.92 * high:
        return 0.7
    if close > avg and close >= 0.95 * high:
        return 1.0
    return previous


def adjustment(data, guides, revisions, previous):
    """USD per share, short-term EPS replacement and separate Y2/Y3 effect."""
    symbol, day = data["symbol"], data["day"]
    guide = delivery(guides, symbol, day)
    rev = visible_revision(revisions, symbol, day)
    qs, shares = data["qs"], data["shares"]
    long_delta = 0.0
    if (
        guide["gap"] is not None
        and qs
        and qs[0]["filed"] < day
        and 0 <= days(day, qs[0]["end"]) <= 180
        and valid(qs[0].get("revenue"))
        and qs[0]["revenue"] > 0
        and valid(shares)
        and shares > 0
    ):
        earnings = 4 * qs[0]["revenue"] * guide["gap"] * 0.40 * 0.8 / shares
        long_delta = earnings * (0.5 / 1.11**2 + 0.25 / 1.11**3)
    replaces = bool(
        rev and valid(rev.get("eps")) and rev["eps"] > 0 and rev["revision"] > -1
    )
    short_delta = previous or 0.0
    if replaces:
        short_delta = (rev["eps"] - rev["eps"] / (1 + rev["revision"])) / 1.11**0.25
    return {
        "guide_n": guide["n"],
        "guide_delta": long_delta,
        "eps_delta": short_delta,
        "replaced": replaces,
        "delta25": short_delta + long_delta,
    }
