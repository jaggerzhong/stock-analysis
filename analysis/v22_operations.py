"""V2.2 operating scenarios. Figures in USD millions and millions of diluted shares.

The research result has no execution path. Neither prices nor Z observations
enter this module. Only date-filtered operating inputs may change the curves.
"""

import json
from datetime import date
from statistics import mean

from analysis.forward_earnings import PROFILES, REF, age, positive
from analysis.v2_duration import Calibration, forecast, prepare
from analysis.v2_model import zones

BOOK = json.loads((REF / "v22-evidence.json").read_text())
SCENARIOS = ("stress", "base", "expansion")
FOCUS = ("BE.US", "MRVL.US")
LOCKED = Calibration(1.3, 1, 1.0)


def visible(symbol, day, book):
    events = {}
    for x in book:
        if x["symbol"] != symbol or x["published"] >= day:
            continue
        date.fromisoformat(x["published"])
        if not x["url"].startswith("https://"):
            raise ValueError("Untraceable evidence")
        kind = x["kind"]
        old = events.get(kind)
        if old and old["published"] == x["published"]:
            raise ValueError("Duplicate event")
        if not old or x["published"] > old["published"]:
            events[kind] = x
    return events


def _profit(row, operating, shares, debt, tax):
    if not (positive(shares) and positive(row["sales"])):
        raise ValueError("Invalid scale")
    pretax = operating - max(debt, 0) * 0.04
    net = pretax - tax * max(0, pretax)
    return {
        **row,
        "op": operating,
        "opm": operating / row["sales"],
        "shares": shares,
        "net": net,
        "eps": net / shares,
    }


def bloom(v, events, index):
    """Annual sales constrained by demand AND average online capacity, in MW."""
    guide = events["outlook"]
    plant = events["plant"]
    backlog = events["backlog"]
    anchor = [
        guide["anchor_range"][0],
        mean(guide["anchor_range"]),
        guide["anchor_range"][1],
    ][index]
    # The old 67 MW acceptance observation only anchors the magnitude.
    # Product recognition and physical acceptance dates can differ.
    asp = (2.6, 3.0, 3.4)[index]
    product = anchor * 0.85
    other = anchor - product
    opening = max(0, backlog["product"] * (0.75, 0.90, 1.0)[index] - product)
    # No incremental revenue for the framework ceiling or NTT headline.
    # Treat the Oracle residual as potentially contained in starting backlog.
    oracle = (
        events.get("contract", {}).get("firm_mw", 0) * (0.25, 0.50, 0.75)[index] * asp
    )
    retained = max(opening, oracle)
    cap = (
        plant["initial_mw"]
        + (plant["target_mw"] - plant["initial_mw"]) * (0.65, 1, 1)[index]
    )
    rows = []
    for i in range(3):
        expansion = min(plant["site_mw"] - cap, (0, 750, 1250)[index])
        avg = cap + expansion / 2
        cap += expansion
        available = avg * (0.68, 0.82, 0.92)[index]
        delivery = available * asp
        # Current verified pipeline is not refreshed for free. Beyond it every
        # additional dollar must be won, delivered and accepted.
        scheduled = max(oracle, retained * 0.75) if i == 0 else retained
        covered = min(delivery, scheduled)
        retained -= covered
        new_demand = (
            product * ((0.70, 0.95, 1.2) if i == 0 else (0.95, 1.18, 1.35))[index]
        )
        new = min(max(0, delivery - covered), new_demand)
        product = covered + new
        other *= 1 + (0.03, 0.10, 0.18)[index]
        sales = product + other
        gm = min(0.40, guide["gross"] + (-0.03, 0.005, 0.015)[index] * (i + 1))
        opex = 4 * guide["opex"] * (sales / anchor) ** (0.80, 0.60, 0.50)[index]
        shares = v["shares"] * (1 + (0.06, 0.035, 0.02)[index]) ** (i + 1)
        row = {
            "fy": guide["fiscal"] + i + 1,
            "sales": sales,
            "existing": covered,
            "new_needed": new,
            "new_fraction": new / product if product else None,
            "product": product,
            "other": other,
            "asp": asp,
            "average_mw": avg,
            "capacity_mw": cap,
            "accepted_mw": product / asp,
            "available_mw": available,
            "gross": gm,
            "opex": opex,
            "incremental_capex": [expansion * x / 1000 for x in plant["capex_per_gw"]],
        }
        rows.append(_profit(row, sales * gm - opex, shares, v["net_debt"], 0.20))
    return {
        "anchor": anchor,
        "backlog_after_runoff": opening,
        "oracle_residual": oracle,
        "opening": max(opening, oracle),
        "rows": rows,
    }


def marvell(v, events, index):
    """A fabless vendor does not own its suppliers' output or their total capacity."""
    guide = events["outlook"]
    supply = events["supply"]
    if supply["fiscal"] != guide["fiscal"] or not guide["orders"]:
        raise ValueError("Missing order or supplier vintage")
    anchor = guide["anchor"]
    other = 4 * guide["other_quarter"]
    dc = anchor - other
    if not positive(dc) or not positive(v["guide"]) or not positive(v["guide_margin"]):
        raise ValueError("Missing sales bridge")
    # One-year management outlook includes all programs. No stacking of orders.
    dc_growth = (guide["demand"] - other) / dc - 1
    # A delivery proxy, never a physical wafer allocation. Stress tests vary
    # the quarterly throughput assumption separately from demand realization.
    cadence = min(0.18, max(0.03, v["step"]))
    amort = supply["amortization"]
    # Remove remaining FY amortization at its quarterly run rate once,
    # then expense each annual schedule exactly once, retaining stock comp.
    start_opm = v["guide_margin"] + amort[0] / supply["quarters"] / v["guide"]
    rows = []
    for i in range(3):
        growth = dc_growth * (1, 0.65, 0.40)[i] * (0.65, 1, 1.12)[index]
        requested = dc * (1 + growth)
        previous = dc + other
        other *= 1 + (-0.05, 0, 0.04)[index]
        locked = supply["commitments"][i]
        # Supplier reservations are a coverage signal, not a revenue floor.
        coverage = locked / ((requested + other) * 0.45)
        # A weak advance reservation matters only in the stress case.
        shock = 0.80 if index == 0 and coverage < 0.25 else 1.0
        sequential = cadence * (0.75, 1.0, 1.20)[index] * (1, 0.8, 0.65)[i] * shock
        ceiling = previous * (1 + sequential) ** 4
        dc = min(requested, ceiling - other)
        sales = dc + other
        leverage = (0.035, 0.075, 0.10)[index] * (sales / anchor - 1)
        before = min(
            (0.29, 0.38, 0.43)[index], start_opm + leverage + (-0.025, 0, 0.015)[index]
        )
        op = sales * before - amort[i + 1]
        shares = v["shares"] * (1 + (0.045, 0.025, 0.01)[index]) ** (i + 1)
        row = {
            "fy": guide["fiscal"] + i + 1,
            "sales": sales,
            "dc": dc,
            "other": other,
            "request": requested + other,
            "delivery_proxy": ceiling,
            "commitment": locked,
            "commitment_coverage": coverage,
            "before_amort": before,
            "amort": amort[i + 1],
        }
        rows.append(_profit(row, op, shares, v["net_debt"], 0.20))
    return {
        "anchor": anchor,
        "outlook": guide["demand"],
        "run_rate": cadence,
        "rows": rows,
    }


def project_three(data, prepared, events, index, policy):
    v = prepared["guided"]
    sym = data["symbol"]
    guide = events["outlook"]
    if (
        guide["end"] != data["qs"][0]["end"]
        or age(data["day"], guide["published"]) > 125
    ):
        raise ValueError("Stale or mismatched fiscal outlook")
    project = bloom if sym == "BE.US" else marvell
    result = project(v, events, index)
    p = PROFILES[sym]
    pe = p["exit_pe"][index] * policy.exit_scale
    # Y3 forward PE belongs at the start of Y3. Include the stub period.
    year = result["rows"][2]["fy"]
    start = date(year - 1, 2, 1) if sym == "MRVL.US" else date(year, 1, 1)
    t = (start - date.fromisoformat(data["day"])).days / 365.25
    if not 1.99 <= t <= 3.05:
        raise ValueError("Valuation beyond forecast calendar")
    eps = result["rows"][2]["eps"]
    value = eps * pe / (1 + p["return"]) ** t if positive(eps) else None
    return {
        **result,
        "value": value,
        "discount_years": t,
        "rate": p["return"],
        "pe": pe,
    }


def memory(signal, estimate, events):
    """Account for near-term commitments without capitalizing peak prices forever."""
    m = signal["guide_margin"]
    if not positive(m) or not positive(signal["guide"]):
        raise ValueError("Missing memory guidance")
    excess = max(0, 1 - 0.20 / m)
    contract = events.get("agreements")
    rpo = events.get("rpo")
    annualized = 4 * signal["guide"]
    coverage = min(1, rpo["next_12m"] / annualized) if rpo else 0
    # Demand beyond the disclosed annual minimum is uncertain. Recognize only
    # half of a qualitative agreement as protection in the reversion stress.
    protected = coverage + (1 - coverage) * (0.5 if contract else 0)
    fade = 0.25 if m >= 0.40 else 0
    if rpo and rpo["bit_growth"] <= 0 and rpo["asp_growth"] > 0:
        fade += 0.10
    retention = 1 - excess * fade * (1 - protected)
    return {
        "center": estimate["eps"] * estimate["pe"] * retention,
        "assumed_retention": retention,
        "contract_coverage": coverage,
        "margin": m,
        "agreement": bool(contract),
        "mode": "cycle",
    }


def evaluate(data, policy=LOCKED, book=BOOK):
    prepared = prepare(data)
    old = forecast(prepared["signal"], policy)
    sym = data["symbol"]
    base = {
        "symbol": sym,
        "day": data["day"],
        "execution": False,
        "eligible": False,
        "band": None,
        "buy": None,
        "sell": None,
        "mode": "missing",
        "alerts": [],
        "v20": prepared["original"].get("band"),
        "v21": old["band"] if old else None,
    }
    if not old:
        base["alerts"] = prepared["original"]["reasons"] or [
            "缺合格四季、股本、盈利或净债"
        ]
        return base
    events = visible(sym, data["day"], book)
    # Monetary and volume fields of a memory contract apply to its reporting
    # vintage only. A new quarter requires updated evidence.
    if sym in ("SNDK.US", "MU.US"):
        events = {
            k: x for k, x in events.items() if x["published"] > data["qs"][0]["end"]
        }
    applicable = {k: v for k, v in events.items() if k != "standalone_check"}
    out = {"center": old["band"][1], "mode": "unchanged"}
    try:
        if sym in FOCUS:
            paths = {
                name: project_three(data, prepared, applicable, i, policy)
                for i, name in enumerate(SCENARIOS)
            }
            out = {
                "center": paths["base"]["value"],
                "mode": "three_year",
                "paths": paths,
            }
            if not positive(out["center"]):
                raise ValueError("Nonpositive third-year earnings")
            if sym == "BE.US":
                base["alerts"].append("未确认的新单与验收假设，须核对资金需求")
            else:
                base["alerts"].append("代工交付速度为代理假设，未合并 Lumentum")
        elif sym in ("SNDK.US", "MU.US"):
            out = memory(prepared["guided"], old, applicable)
        elif sym == "NVDA.US" and "capex" in applicable:
            x = applicable["capex"]
            if (
                old["guide_date"]
                and x["published"] > old["guide_date"]
                and age(data["day"], x["published"]) <= 60
            ):
                # Broad capex includes infrastructure, so pass through 25% at most.
                pulse = max(-0.05, min(0.05, 0.25 * (x["updated"] / x["prior"] - 1)))
                out = {
                    "center": old["eps"] * old["pe"] * (1 + pulse),
                    "mode": "customer",
                    "adjustment": pulse,
                }
        prices = zones(out["center"])
    except (KeyError, ValueError, ZeroDivisionError) as exc:
        base["alerts"].append(str(exc))
        return base
    if (
        not positive(old["dcf"])
        or max(out["center"] / old["dcf"], old["dcf"] / out["center"]) > 3
    ):
        base["alerts"].append("DCF 非正或与研究中点相差超过三倍")
    return {
        **base,
        **prices,
        **out,
        "sources": {k: [v["published"], v["url"]] for k, v in applicable.items()},
        "dcf": old["dcf"],
        "standalone_check": events.get("standalone_check"),
    }
