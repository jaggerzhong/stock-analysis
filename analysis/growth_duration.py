"""Dated growth persistence checks. No price or realized return enters the thesis."""

import json
from pathlib import Path

from analysis.forward_earnings import age, operating_path, positive, sales_path
from analysis.growth_regime import numeric
from analysis.sector_models import PROFILES, research_discount

REF = Path(__file__).resolve().parents[1] / "references"
RULES = json.loads((REF / "duration-policy.json").read_bytes())
LEDGER = json.loads((REF / "duration-events.json").read_bytes())


def watch(s, d, events=None):
    items = [
        a
        for a in (events if events is not None else LEDGER)
        if a["symbol"] == s
        and 0 < age(d, a["filed"]) <= RULES["project_window_days"]
        and a["source"].startswith("https://")
    ]
    buyers = {
        a["buyer"].strip().casefold()
        for a in items
        if a["kind"] == "customer"
        and isinstance(a.get("buyer"), str)
        and a["buyer"].strip()
    }
    ramp = any(
        a["kind"] == "ramp" and a.get("segment_yoy", 0) >= RULES["growth_min"]
        for a in items
    )
    return {
        "confirmed": ramp or len(buyers) >= 2,
        "buyers": sorted(buyers),
        "records": items,
        "execution": False,
    }


def persistence(row, quarters):
    result = {"years": 1, "reasons": [], "execution": False}
    qs = quarters[:4]
    for i, q in enumerate(qs):
        if not q["end"] < q["filed"] < row["day"]:
            raise ValueError("Non-public quarterly history")
        if i and not 80 <= age(qs[i - 1]["end"], q["end"]) <= 102:
            return {**result, "reasons": ["财季不连续"]}
    if (
        len(qs) != 4
        or qs[0]["end"] != row.get("end")
        or age(row["day"], qs[0]["end"]) > 160
        or not all(
            positive(q.get("prior_revenue"))
            and positive(q.get("revenue"))
            and numeric(q.get("operating"))
            for q in qs
        )
    ):
        return {**result, "reasons": ["缺四个连续可比季度"]}
    if any(day >= row["day"] for day in row.get("dates", ())):
        raise ValueError("Future evidence")

    def margin(periods):
        return sum(q["operating"] for q in periods) / sum(q["revenue"] for q in periods)

    now = margin(qs[:2])
    delta = now - margin(qs[2:])
    growth = [q["revenue"] / q["prior_revenue"] - 1 for q in qs]
    good = [x + 1e-10 >= RULES["growth_min"] for x in growth]
    backed = row.get("orders") is True and row.get("supply") is True
    funded = all(numeric(q.get("fcf")) for q in qs) and sum(q["fcf"] for q in qs) > 0
    if not good[0] or sum(good) < RULES["min_quarters"]:
        result["reasons"].append("收入增长不连续")
    if now <= 0 or delta + 1e-10 < -RULES["max_margin_loss"]:
        result["reasons"].append("半年营业利润率未稳")
    if not backed and not funded:
        result["reasons"].append("缺订单与供给印证且现金未确认")
    if row.get("route") == "cycle":
        result["reasons"].append("周期行业不外推峰值")
    if not result["reasons"]:
        result["years"] = 3
    result.update(
        growth=growth,
        hits=sum(good),
        margin=now,
        change=delta,
        backed=backed,
        funded=funded,
        ends=[q["end"] for q in qs],
        filings=[q["filed"] for q in qs],
    )
    return result


def evaluate(row, quarters):
    """Hold the prior model's year one and capital assumptions constant."""
    result = {
        "symbol": row["symbol"],
        "day": row["day"],
        "band": None,
        "stress": None,
        "eligible": False,
        "execution": False,
        "prior_band": row.get("band"),
    }
    if not row.get("paths") or not row.get("end") or not positive(row.get("shares")):
        return {**result, "reason": row.get("reason") or "缺可比预测"}
    state = persistence(row, quarters)
    result.update(state, end=row["end"])
    s = row["symbol"]
    profile = PROFILES[s]
    base = row.get("ttm") or row["sales"] * 4
    route = row["route"]
    mid = row["paths"][1]
    paths = {}
    for horizon in [None, *RULES["horizons"]]:
        sales = sales_path(profile, route, mid["sales"], base, 1, duration=horizon)
        prices = []
        for i, x in enumerate(row["paths"]):
            _, _, _, total = operating_path(
                profile,
                route,
                x["sales"],
                x["operating"],
                base,
                i,
                positive(row["fcf"]),
                duration=horizon,
            )
            debt = max(0.0, row.get("net_debt") or 0.0)
            prices.append(round(max(0.0, (total - debt) / row["shares"]), 2))
        paths[str(horizon) if horizon else "prior"] = {
            "sales": sales[:5],
            "prices": prices,
        }
    if row.get("band") and row["band"] != paths["prior"]["prices"]:
        raise ValueError("Prior value did not reconcile")
    result["scenarios"] = paths
    chosen = paths[str(state["years"])]
    result["sales"] = chosen["sales"]
    if not row.get("band"):
        return {**result, "reason": row["reason"]}
    band = chosen["prices"]
    if not 0 <= band[0] < band[1] < band[2]:
        return {**result, "reason": "估值情景顺序异常"}
    result["band"] = band
    result["eligible"] = bool(row.get("eligible") and state["years"] == 3)
    if result["eligible"]:
        result["stress"] = research_discount(band[1], profile["margin"])
    return result
