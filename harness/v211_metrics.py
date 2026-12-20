"""Outcome-only diagnostics. No prices or test statistics flow back to selection."""

from collections import defaultdict
from math import fsum, sqrt
from statistics import mean, median

from analysis.v28_risk import _rank


def skill(events):
    """Paired, same issuer and fiscal quarter, with a common revenue denominator."""
    if len({(x["symbol"], x["end"]) for x in events}) != len(events):
        raise ValueError("Duplicate settlement")
    usable = [x for x in events if x["prior_error"] is not None]
    if not usable:
        return {"n": 0}
    before = [abs(x["prior_error"]) for x in usable]
    after = [abs(x["op_error"]) for x in usable]
    return {
        "n": len(usable),
        "companies": len({x["symbol"] for x in usable}),
        "mae_before": mean(before),
        "mae_after": mean(after),
        "median_before": median(before),
        "median_after": median(after),
        "better": sum(a < b for a, b in zip(after, before)),
        "tie": sum(a == b for a, b in zip(after, before)),
        "up": sum(x["forecast_op"] > x["prior_op"] for x in usable),
    }


def _rank_test(score, returns):
    """Ties use midranks. Top and bottom terciles use fractional boundary weights."""
    if len(score) < 4 or len(set(score.values())) < 2:
        return None
    n = len(score)
    x, y = (
        {s: _rank(m, s) for s in score} for m in (score, {s: returns[s] for s in score})
    )
    scale = sqrt(fsum(z * z for z in x.values()) * fsum(z * z for z in y.values()))
    if not scale:
        return None

    def basket(sign):
        k = n // 3
        cutoff = sorted(sign * v for v in score.values())[-k]
        best = [returns[s] for s, v in score.items() if sign * v > cutoff]
        at = [returns[s] for s, v in score.items() if sign * v == cutoff]
        return (fsum(best) + (k - len(best)) * mean(at)) / k

    return {
        "n": n,
        "ic": fsum(x[s] * y[s] for s in score) / scale,
        "spread": basket(1) - basket(-1),
    }


def selection(rows, tapes, end):
    groups = defaultdict(list)
    for r in rows:
        groups[r["entry"]].append(r)
    months = sorted(groups)
    report = []
    for d, nxt in zip(months, months[1:] + [None]):
        r = {}
        for row in groups[d]:
            if not row["ranked"]:
                continue
            s = row["symbol"]
            tape = tapes[s]
            r[s] = (tape[nxt][0] if nxt else tape[end][1]) / tape[d][0] - 1
        for key in ("revision", "delivery", "score_v210", "score_v211"):
            score = {
                a["symbol"]: a[key]
                for a in groups[d]
                if a["ranked"] and a.get(key) is not None
            }
            result = _rank_test(score, r)
            if result:
                report.append({"entry": d, "indicator": key, **result})
    agg = {}
    for k in sorted({t["indicator"] for t in report}):
        data = [t for t in report if t["indicator"] == k]
        agg[k] = {
            "n": len(data),
            "ic": mean(t["ic"] for t in data),
            "spread": mean(t["spread"] for t in data),
            "wins": sum(t["ic"] > 0 for t in data),
        }
    return agg, report


def coverage(rows):
    pool = [x for x in rows if x["ranked"]]
    return {
        "months": len(rows),
        "ranked": len(pool),
        "issuers": len({r["symbol"] for r in rows}),
        "model_revisions": sum(x.get("revision_rank") is not None for x in pool),
        "deliveries": sum(x.get("delivery_rank") is not None for x in pool),
        "unique_revisions": len(
            {
                (r["symbol"], r["end"])
                for r in pool
                if r.get("revision_rank") is not None
            }
        ),
        "analyst_all": sum(x.get("eps") is not None for x in rows),
        "analyst_ranked": sum(x.get("eps") is not None for x in pool),
        "analyst_added": sum(
            x.get("eps") is not None and x["published"] < "2025-01-01" for x in pool
        ),
        "consensus_changed": sum(
            abs(x["weight_both_eps"] - x["weight_v211"]) > 1e-10
            for x in pool
            if x.get("eps") is not None
        ),
        "changed": sum(abs(x["weight_v210"] - x["weight_v211"]) > 1e-10 for x in pool),
    }


def verdict(tests, stability, name):
    primary = tests["no_sndk"]["models"]
    checks = {
        "primary": primary[name]["pass"],
        "rolling": all(
            (stability["rolling"][m]["win_rate"] or 0) > 0.5 for m in ("12", "24", "36")
        ),
        "years": (stability["full_years"]["win_rate"] or 0) > 0.5,
        "interval": stability["paired"]["p05"] is not None
        and stability["paired"]["p05"] > 0,
        "stress": all(
            tests[c]["models"][name]["pass"]
            for c in ("main", "no_leaders", "no_sndk_20bp")
        ),
    }
    return {
        **checks,
        "stable": all(checks.values()),
        "beats_selection_controls": all(
            primary[name]["cagr"] > primary[k]["cagr"] + 1e-10
            for k in ("v210", "matched_equal")
        ),
    }
