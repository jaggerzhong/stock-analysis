"""Compare forecasts of the same fiscal quarter. All dollar amounts are millions.

The model predicts operating profit, never EPS consensus. The state below is
private to one chronological offline run. Outcomes cannot update old scores.
"""

from math import fsum, isclose

from analysis.v25_delivery import clip, days, valid, visible_revision


def _usable(qs, asof):
    if any(not q["end"] < q["filed"] < asof for q in qs):
        raise ValueError("Non-public filing")
    if len(qs) != 4 or any(
        not 80 <= days(qs[i]["end"], qs[i + 1]["end"]) <= 102 for i in range(3)
    ):
        return False
    return all(
        valid(q.get(k)) and (q[k] > 0 or "operating" in k)
        for i, q in enumerate(qs)
        for k in (
            ("revenue", "operating", "prior_revenue", "prior_operating")
            if i < 3
            else ("revenue", "operating")
        )
    )


def _forecast(qs, lag):
    # For q + 1 and q + 2 the seasonal anchor is q - 3 and q - 2.
    anchor = qs[4 - lag]
    changes, margins = [], []
    for w, q in zip((0.5, 0.3, 0.2), qs):
        r, prev = q["revenue"], q["prior_revenue"]
        changes.append(w * max(-0.5, min(r / prev - 1, 1)))
        margins.append(w * clip(q["operating"] / r - q["prior_operating"] / prev, 0.15))
    sales = anchor["revenue"] * (1 + fsum(changes))
    margin = anchor["operating"] / anchor["revenue"] + 0.5 * fsum(margins)
    return {
        "anchor": anchor["end"],
        "base": anchor["revenue"],
        "revenue": sales,
        "operating": sales * margin,
    }


def _settle(symbol, old, q, day):
    """One new print may settle one prior model. Never join by calendar year."""
    fc = old["near"]
    if not (old["asof"] < q["filed"] and 350 <= days(q["end"], fc["anchor"]) <= 378):
        return None
    revenue_error = q["revenue"] / fc["revenue"] - 1
    income_error = (q["operating"] - fc["operating"]) / fc["revenue"]
    before = old["before"]
    return {
        "symbol": symbol,
        "end": q["end"],
        "filed": q["filed"],
        "known": day,
        "forecast_asof": old["asof"],
        "anchor": fc["anchor"],
        "prior_asof": old["prior_asof"],
        "prior_op": before,
        "forecast_rev": fc["revenue"],
        "forecast_op": fc["operating"],
        "actual_rev": q["revenue"],
        "actual_op": q["operating"],
        "rev_error": revenue_error,
        "op_error": income_error,
        "prior_error": None
        if before is None
        else (q["operating"] - before) / fc["revenue"],
        "score": (clip(revenue_error, 0.1) + clip(income_error, 0.1)) / 2,
    }


def track(symbol, observations):
    """Observations are ascending (asof, pending, newest-first quarters)."""
    latest = None
    last_day = ""
    events = []
    panel = {}
    for day, pending, qs in observations:
        if day <= last_day:
            raise ValueError("Duplicate or inverted observation")
        last_day = day
        panel[day] = {}
        if pending or not qs:
            continue
        usable = _usable(qs, day)
        q = qs[0]
        # A missing comparator should not hide a poor actual outcome.
        if (
            latest
            and 80 <= days(q["end"], latest["end"]) <= 102
            and (not events or events[-1]["end"] < q["end"])
            and valid(q.get("revenue"))
            and q["revenue"] > 0
            and valid(q.get("operating"))
        ):
            settled = _settle(symbol, latest, q, day)
            if settled:
                events.append(settled)
        if (
            not usable
            or days(day, q["end"]) > 140
            or (latest and q["end"] < latest["end"])
            or (events and q["end"] < events[-1]["end"])
        ):
            continue
        if not latest or q["end"] > latest["end"]:
            if days(day, q["end"]) >= 80:
                continue
            near = _forecast(qs, 1)
            before = prior_asof = None
            if latest and latest["end"] == qs[1]["end"]:
                far = latest["far"]
                if (
                    latest["asof"] < q["filed"]
                    and far["anchor"] == near["anchor"]
                    and isclose(far["base"], near["base"], rel_tol=1e-8)
                ):
                    before = far["operating"]
                    prior_asof = latest["asof"]
            latest = {
                "asof": day,
                "end": q["end"],
                "filed": q["filed"],
                "near": near,
                "far": _forecast(qs, 2),
                "prior_asof": prior_asof,
                "before": before,
            }
        # A revision of a published filing cannot overwrite a first forecast.
        fc = latest["near"]
        before = latest["before"]
        seen = [e["score"] for e in events[-4:] if days(latest["end"], e["end"]) <= 300]
        panel[day] = {
            "end": latest["end"],
            "filed": latest["filed"],
            "asof": latest["asof"],
            "prior_asof": latest["prior_asof"],
            "anchor": fc["anchor"],
            "prior_op": before,
            "new_op": fc["operating"],
            "revision": (fc["operating"] - before) / fc["base"]
            if before is not None
            else None,
            "count": len(seen),
            "delivery": fsum(seen) / (len(seen) + 2) if seen else None,
        }
    return panel, events


def analyst(records, symbol, asof, entry):
    if entry <= asof:
        raise ValueError("Execution must follow signal")
    r = visible_revision(records, symbol, asof)
    if r is None or entry >= r["release"]:
        return {}
    return {
        "eps": r["revision"],
        "published": r["published"],
        "release": r["release"],
        "url": r["url"],
    }
