"""V2.3 standalone valuation. USD millions, millions of shares, MW.

Prices and weekly targets cannot enter the operating path or the valuation.
An independent inversion consumes an already calculated valuation.
"""

from datetime import date
from math import isclose, isfinite

from analysis.v22_operations import BOOK, FOCUS, evaluate, visible

YEARS = (3, 5, 7)
G = 0.03
ROIC = {"BE.US": 0.15, "MRVL.US": 0.20}
DECAY = (0.8, 0.6, 0.4, 0.2)
CASES = {"low": (0.01, 0.50), "mid": (0.0, 1 / 3), "high": (-0.01, 0.20)}


def _checked(row, items):
    if any(
        not isinstance(row.get(k), (float, int)) or not isfinite(row[k]) for k in items
    ):
        raise ValueError("Missing finite cash or operating input")


def cash_history(data, ledger):
    """Use only quarters available as filed before the relevant close."""
    symbol, day, qs = data["symbol"], data["day"], data["qs"]
    if len(qs) != 4 or symbol not in FOCUS:
        raise ValueError("Need four actual quarters and an eligible issuer")
    selected = []
    for q in qs:
        _checked(q, ("operating", "revenue", "prior_revenue", "fcf"))
        matches = [
            r
            for r in ledger
            if r["symbol"] == symbol and r["end"] == q["end"] and r["filed"] < day
        ]
        if len(matches) != 1 or not q["end"] < q["filed"] < day:
            raise ValueError(
                "Cash statement missing, duplicate or not available at this close"
            )
        r = matches[0]
        _checked(r, ("cfo", "capex", "sbc", "op", "sales"))
        if not (
            r["end"] < r["filed"]
            and r["url"].startswith("https://")
            and min(r["capex"], r["sbc"]) >= 0
        ):
            raise ValueError("Invalid cash evidence")
        for a, b in [
            (r["op"], q["operating"]),
            (r["sales"], q["revenue"]),
            (r["cfo"] - r["capex"], q["fcf"]),
        ]:
            if not isclose(a, b, abs_tol=0.001):
                raise ValueError("Cash flow evidence not reconciled to issuer")
        if (
            selected
            and not 80
            <= (
                date.fromisoformat(selected[-1]["end"]) - date.fromisoformat(r["end"])
            ).days
            <= 102
        ):
            raise ValueError("Out of sequence reporting")
        selected.append(r)
    totals = {
        k: sum(x[k] for x in selected) for k in ("sales", "op", "cfo", "capex", "sbc")
    }
    sales_delta = totals["sales"] - sum(x["prior_revenue"] for x in qs)
    _checked(data["context"], ("net_debt",))
    net_debt = data["context"]["net_debt"]
    interest = max(0, net_debt) * 0.04
    fcf = totals["cfo"] - totals["capex"]
    cash = fcf - totals["sbc"] + 0.8 * interest
    nopat = totals["op"] - 0.2 * max(totals["op"], 0)
    # Includes working capital, timing differences and accounting effects.
    if sales_delta <= 0 or totals["sales"] <= 0 or data["shares"] <= 0:
        raise ValueError(
            "Reinvestment proxy requires growing sales and a valid share count"
        )
    burden = (nopat - cash) / sales_delta
    return {
        **totals,
        "debt": net_debt,
        "interest": interest,
        "sales_delta": sales_delta,
        "fcf": fcf,
        "fcf_margin": fcf / totals["sales"],
        "owner_proxy": cash,
        "intensity_raw": burden,
        "intensity": min(1, max(0, burden)),
        "quarters": selected,
    }


def _fade(growth, w):
    return G + (growth - G) * w


def _extend(symbol, path, cash, plant):
    """Each horizon has identical operations up to its own transition date."""
    series = [dict(row) for row in path["rows"]]
    end = series[2]
    core = "dc" if symbol == "MRVL.US" else "product"
    growth = end[core] / series[1][core] - 1
    dilution = end["shares"] / series[1]["shares"] - 1
    if symbol == "MRVL.US":
        throughput = end["delivery_proxy"] / series[1]["sales"] - 1
    for weight in DECAY:
        prev = series[-1]
        demand = prev[core] * (1 + _fade(growth, weight))
        if symbol == "MRVL.US":
            ceiling = prev["sales"] * (1 + _fade(throughput, weight))
            other = prev["other"]
            delivered = min(demand, ceiling - other)
            detail = {
                "dc": delivered,
                "delivery_proxy": ceiling,
                "request": demand + other,
            }
        else:
            last = prev["capacity_mw"]
            cap = min(plant["site_mw"], last + 750)
            avg = (cap + last) / 2
            available = avg * 0.82
            delivered = min(demand, available * end["asp"])
            other = prev["other"] * (1 + _fade(0.10, weight))
            detail = {
                "product": delivered,
                "capacity_mw": cap,
                "average_mw": avg,
                "accepted_mw": delivered / end["asp"],
                "asp": end["asp"],
                "available_mw": available,
                "new_needed": delivered,
                "new_fraction": 1.0,
                "request": demand + other,
            }
        sales = delivered + other
        op = sales * end["opm"]
        net = op - cash["interest"]
        net -= 0.2 * max(0, net)
        shares = prev["shares"] * (1 + dilution)
        series.append(
            {
                **detail,
                "sales": sales,
                "other": other,
                "fy": prev["fy"] + 1,
                "opm": end["opm"],
                "op": op,
                "net": net,
                "shares": shares,
                "eps": net / shares,
            }
        )
    return series


def _times(symbol, day, fy):
    # Approximate Marvell fiscal boundary, consistent with the frozen V2.2.
    start = date(fy - 1, 2, 1) if symbol == "MRVL.US" else date(fy, 1, 1)
    return (start - date.fromisoformat(day)).days / 365.25


def _dcf(model, n, case="mid", growth=None, detail=False):
    """Value a business after reinvestment. Never deduct reinvestment twice."""
    if n not in YEARS:
        raise ValueError("Unsupported horizon")
    delta, steady = CASES[case]
    rate = model["rate"] + delta
    if rate <= G or model["roic"] <= G:
        raise ValueError("Terminal assumptions invalid")
    cash = model["cash"]
    stub = model["stub"]
    # Partial current year excluded from PE, included once in DCF.
    stub_pv = model["stub_cash"] / (1 + rate) ** stub
    pv = stub_pv
    prior = model["anchor"]
    entries = []
    for i, row in enumerate(model["rows"][:n], start=1):
        sales = row["sales"] if growth is None else prior * (1 + growth)
        profit = sales * row["opm"]
        nopat = profit - 0.2 * max(0, profit)
        intensity = steady + (cash["intensity"] - steady) * (0.5**i)
        investment = max(0, sales - prior) * intensity
        flow = nopat - investment
        discounted = flow / (1 + rate) ** row["end_time"]
        pv += discounted
        if detail:
            entries.append(
                {
                    "fy": row["fy"],
                    "intensity": intensity,
                    "nopat": nopat,
                    "net_investment": investment,
                    "fcff": flow,
                    "pv": discounted,
                }
            )
        prior = sales
    terminal_nopat = nopat * (1 + G)
    terminal = (
        terminal_nopat
        * (1 - G / model["roic"])
        / (rate - G)
        / (1 + rate) ** row["end_time"]
    )
    ev = pv + terminal
    value = (ev - cash["debt"]) / model["shares"]
    if not detail:
        return value
    return {
        "value": value,
        "terminal_pv": terminal,
        "stub_pv": stub_pv,
        "explicit_pv": pv,
        "ev": ev,
        "terminal_weight": terminal / ev if ev > 0 else None,
        "rate": rate,
        "cashflows": entries,
    }


def fundamental(data, ledger, book=BOOK):
    """Compute three intrinsic values plus time-matched earnings controls."""
    symbol, day = data["symbol"], data["day"]
    cash = cash_history(data, ledger)
    old = evaluate(data, book=book)
    if not old.get("paths") or old["execution"] or old["eligible"]:
        raise ValueError("Missing comparable operating forecast")
    path = old["paths"]["base"]
    plant = visible(symbol, day, book).get("plant")
    series = _extend(symbol, path, cash, plant)
    for row in series:
        row["start_time"] = _times(symbol, day, row["fy"])
        row["end_time"] = _times(symbol, day, row["fy"] + 1)
    stub = series[0]["start_time"]
    if not 0 <= stub <= 1.05 or not all(
        r["opm"] > 0 and r["sales"] > 0 for r in series
    ):
        raise ValueError("Outside the valid forecast period")
    model = {
        "symbol": symbol,
        "day": day,
        "cash": cash,
        "rows": series,
        "stub": stub,
        "stub_cash": stub * path["anchor"] * cash["owner_proxy"] / cash["sales"],
        "roic": ROIC[symbol],
        "rate": path["rate"],
        "exit_pe": path["pe"],
        "shares": data["shares"],
        "anchor": path["anchor"],
        "horizons": {},
        "execution": False,
        "eligible": False,
    }
    for n in YEARS:
        last = series[n - 1]
        pe_value = last["eps"] * path["pe"] / (1 + path["rate"]) ** last["start_time"]
        if n == 3 and not isclose(pe_value, path["value"], abs_tol=1e-8):
            raise ValueError("V2.2 horizon drift")
        dcf = _dcf(model, n, detail=True)
        band = [_dcf(model, n, "low"), dcf["value"], _dcf(model, n, "high")]
        if not 0 < band[0] <= band[1] <= band[2]:
            raise ValueError("Positive ordered DCF scenarios unavailable")
        model["horizons"][str(n)] = {
            "year": last["fy"],
            "pe_value": pe_value,
            "eps": last["eps"],
            "sales": last["sales"],
            "cagr": (last["sales"] / path["anchor"]) ** (1 / n) - 1,
            "band": band,
            "dcf": dcf,
        }
    return model


def implied(model, n, price):
    """Conditional constant sales CAGR. Operating margins and cash drag stay fixed."""
    if not isfinite(price) or price <= 0 or n not in YEARS:
        raise ValueError("Invalid reverse input")
    horizon = model["horizons"][str(n)]
    last = model["rows"][n - 1]
    out = {
        "required_pe": model["exit_pe"] * price / horizon["pe_value"],
        "required_eps": last["eps"] * price / horizon["pe_value"],
        "growth": None,
        "status": "unbracketed",
    }
    lo, hi = -0.30, 1.0
    grid = [_dcf(model, n, growth=i / 100) for i in range(-30, 101, 5)]
    out.update(price_at_floor=grid[0], price_at_ceiling=grid[-1])
    if any(grid[i] <= grid[i - 1] for i in range(1, len(grid))):
        return {**out, "status": "nonmonotonic"}
    if not grid[0] <= price <= grid[-1]:
        return out
    for _ in range(60):
        mid = (lo + hi) / 2
        if _dcf(model, n, growth=mid) < price:
            lo = mid
        else:
            hi = mid
    rate = (lo + hi) / 2
    sales = model["anchor"] * (1 + rate) ** n
    if model["symbol"] == "BE.US":
        needed = max(0, sales - last["other"]) / last["asp"] / 0.82
        limit = last["average_mw"]
        unit = "MW"
    else:
        needed = sales
        limit = last["delivery_proxy"]
        unit = "USDm"
    return {
        **out,
        "growth": rate,
        "sales": sales,
        "needed": needed,
        "limit": limit,
        "unit": unit,
        "ratio": needed / limit,
        "status": "solved",
        "repriced": _dcf(model, n, growth=rate),
    }
