"""Point-in-time order and guidance ledger, shared by the close and replay."""

import json
from math import isclose

from analysis.forward_earnings import POLICY, REF, age, interval, positive, project
from harness.historical_valuation import split_factor


def book(s, category):
    data = json.loads((REF / f"{category}-{s.split('.')[0]}.json").read_bytes())
    if data["symbol"] != s:
        raise ValueError("公告与标的不符")
    return data["rows"]


def disclosed(s, d, category):
    rows = []
    for a in book(s, category):
        if a["filed"] >= d:
            continue
        if not (
            a["end"] < a["filed"]
            and a["source"].startswith("https://")
            and (not rows or a["filed"] > rows[-1]["filed"])
        ):
            raise ValueError("披露日期、来源或重复公告异常")
        rows.append(a)
    return rows


def seasonal(qs, fy, year):
    """Split the remaining FY guide using prior-year seasonality. No Q4 annualization."""
    if len(qs) < 4 or not fy:
        return {}
    end = qs[0]["end"]
    done = {"03-31": 1, "06-30": 2, "09-30": 3, "12-31": 0}.get(end[5:])
    if done is None or year != int(end[:4]) + int(done == 0):
        return {}
    ytd = sum(a["revenue"] for a in qs[:done])
    previous = sum(a["revenue"] for a in qs[done:4])
    annual = previous + sum(a["prior_revenue"] for a in qs[:done])
    if not positive(annual) or not positive(previous):
        return {}
    if interval(fy)[0] <= ytd:
        return {}
    share = qs[3]["revenue"] / previous
    return {
        "implied": True,
        "next_sales": [(v - ytd) * share for v in interval(fy)],
        "year_sales": [
            v - ytd + ytd * max(0.75, min(1.25, v / annual)) for v in interval(fy)
        ],
    }


def generic(s, d, qs, lead, observations):
    ctx = {"sources": [], "dates": [], "metrics": {}}
    if not qs:
        return ctx
    cur = qs[0]
    for x in lead.get("evidence", []):
        src = x["source"]
        if not x["hit"] or src["day"] >= d or src["symbol"] != s:
            continue
        if x["family"] == "orders":
            ctx["orders"] = True
            if x["signal"] == "backlog" and src["end"] >= cur["end"]:
                ctx.update(backlog=src["value"] / 1e6, realized=0.0)
        if x["family"] == "capex":
            ctx["customer"] = True
        ctx["dates"].append(src["day"])
        ctx["sources"].append(src["url"])
    guides = [
        x for x in observations if "target" in x and x["day"] < d and x["symbol"] == s
    ]
    if guides:
        g = max(guides, key=lambda a: (a["day"], a["target"]))
        if (
            g["kind"] == "outlook"
            and g.get("comparable", True)
            and g.get("unit") == "USDm"
            and positive(g.get("mid"))
            and cur["end"] < g["day"]
            and age(d, g["day"]) <= POLICY["guide_age"]
            and age(g["day"], cur["end"]) <= 95
        ):
            if (
                g["period"] == "quarter"
                and positive(g.get("last_actual"))
                and isclose(g["last_actual"], cur["revenue"], rel_tol=0.002)
            ):
                ctx["next_sales"] = [g["mid"]] * 2
            elif g["period"] == "year" and s == "BE.US":
                ctx.update(seasonal(qs, [g["mid"]] * 2, int(g["target"][2:6])))
            if ctx.get("next_sales"):
                ctx["dates"].append(g["day"])
                ctx["sources"].append(g["url"])
    return ctx


def enrich(s, d, qs, ctx, events):
    if not qs:
        return ctx
    ctx = {
        **ctx,
        "metrics": {},
        "dates": list(ctx["dates"]),
        "sources": list(ctx["sources"]),
    }
    end = qs[0]["end"]

    def cite(a):
        if a["source"] not in ctx["sources"]:
            ctx["dates"].append(a["filed"])
            ctx["sources"].append(a["source"])

    scope = [a for a in events if a["filed"] < d and a["end"] <= end]
    now = [
        a
        for a in scope
        if a["end"] == end and age(d, a["filed"]) <= POLICY["guide_age"]
    ]
    if not now:
        return ctx
    metrics = ctx["metrics"]
    # Capacity is a dated fact. A later target is not present-day output.
    for a in scope:
        if age(d, a["filed"]) > 366:
            continue
        z = a["metrics"]
        if positive(z.get("capacity_mw")):
            metrics.update(
                capacity_mw=z["capacity_mw"],
                target_capacity_mw=z.get("target_capacity_mw"),
            )
            cite(a)
        if positive(z.get("product_backlog_usdm")):
            used = [x for x in qs if x["end"] > a["end"]]
            if any(x["end"] == a["end"] for x in qs):
                ctx.update(
                    backlog=z["product_backlog_usdm"],
                    realized=sum(x["revenue"] for x in used),
                )
                cite(a)
    for a in now:
        cite(a)
        for key in ("supply", "orders", "demand"):
            if a.get(key) is not None:
                if type(a[key]) is not bool:
                    raise ValueError("经营证据类型异常")
                ctx[key] = a[key]
        metrics.update({k: v for k, v in a["metrics"].items() if v is not None})
    quarterly = metrics.get("next_revenue_usdm")
    if quarterly:
        ctx["next_sales"] = interval(quarterly)
        if qs[0].get("next_sales") and quarterly != qs[0]["next_sales"]:
            raise ValueError("销售指引冲突")
        ctx["gross"] = [
            v / 100 for v in interval(metrics["next_gaap_gross_margin_pct"])
        ]
        if qs[0].get("gross_guide") and not all(
            isclose(x, y, abs_tol=1e-6)
            for x, y in zip(ctx["gross"], qs[0]["gross_guide"])
        ):
            raise ValueError("毛利率指引冲突")
    if "rpo_12m_usdm" in metrics and (
        not 0 <= metrics["rpo_12m_pct"] <= 100
        or not isclose(
            metrics["rpo_usdm"] * metrics["rpo_12m_pct"] / 100,
            metrics["rpo_12m_usdm"],
            abs_tol=0.01,
        )
    ):
        raise ValueError("十二个月履约额复核失败")
    if s == "BE.US":
        ctx.update(
            seasonal(qs, metrics.get("fy_revenue_usdm"), metrics.get("fy_target"))
        )
    return ctx


def augment(s, d, qs, shares, ctx, releases, events):
    # An earlier issuer release can supersede the latest SEC quarter. It does
    # not move a later filing's date, balance sheet or later updates backwards.
    visible = [x for x in releases if x["filed"] < d]
    quarters = {x["end"]: x for x in qs}
    for a in visible:
        if a["end"] in quarters and not isclose(
            a["revenue"], quarters[a["end"]]["revenue"], rel_tol=0.001
        ):
            raise ValueError("SEC 与公告收入口径不符")
        quarters[a["end"]] = a
    amended = sorted(quarters.values(), key=lambda a: a["end"], reverse=True)[:4]
    if not amended:
        return [], None, ctx
    if not qs or amended[0]["end"] != qs[0]["end"]:
        ctx = {
            k: v
            for k, v in ctx.items()
            if k not in ("year_sales", "next_sales", "implied", "net_debt")
        }
        shares = None
    ctx = enrich(s, d, amended, ctx, events)
    q = amended[0]
    if q.get("diluted_shares"):
        shares = q["diluted_shares"] * split_factor(s, q["filed"], d)
    forward = ctx["metrics"].get("next_gaap_shares_m")
    if positive(forward):
        shares = max(shares or 0, forward * split_factor(s, q["filed"], d))
    return amended, shares, ctx


def assess_release(s, d, qs, shares, ctx, releases, events):
    actual, n, info = augment(s, d, qs, shares, ctx, releases, events)
    result = project(s, d, actual, n, info)
    if actual:
        result["release"] = actual[0]["filed"]
    return result
