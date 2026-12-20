"""Explain free cash flow changes without adding back investment or forecasting returns."""

import math
import re
from datetime import date, timedelta

from analysis.longbridge_data import number


def _period(label):
    parts = re.fullmatch(r"Q([1-4]) (\d{4})", label or "")
    if parts:
        return int(parts[2]) * 4 + int(parts[1]) - 1
    return None


def _growth_inputs(income, currency, latest, q):
    """Optional. Never turn missing operating income into a cash-data error."""
    accounts = [a for a in income if a.get("field") == "OperatingIncome"]
    if len(accounts) != 1 or f"({currency})" not in (accounts[0].get("name") or ""):
        return None
    ops = {}
    for row in accounts[0].get("values") or []:
        period = _period(row.get("period"))
        if period is None or latest - period not in (0, 4):
            continue
        offset = latest - period
        stamp = number(row.get("fp_end"))
        value = number(row.get("value"))
        if (
            offset in ops
            or value is None
            or not stamp
            or int(stamp) // 86400 != q[offset]["end"]
        ):
            return None
        ops[offset] = value
    if len(ops) != 2 or any(q[k]["revenue"] <= 0 for k in (0, 1, 4, 5)):
        return None
    try:
        end = (date(1970, 1, 1) + timedelta(days=q[0]["end"])).isoformat()
    except OverflowError:
        return None
    return {
        "end": end,
        "margin": ops[0] / q[0]["revenue"],
        "prior_margin": ops[4] / q[4]["revenue"],
        "revenue_yoy": q[0]["revenue"] / q[4]["revenue"] - 1,
        "prev_revenue_yoy": q[1]["revenue"] / q[5]["revenue"] - 1,
        "fcf": q[0]["cfo"] - abs(q[0]["capex"]),
    }


def quarterly_windows(income, cash, period, currency):
    """Join eight identified fiscal quarters by quarter and statement end date."""
    latest = _period(period)
    if latest is None or not currency:
        return None
    wanted = list(range(latest, latest - 8, -1))
    quarters = {k: {} for k in wanted}
    for key, field, source in (
        ("cfo", "NetOperateCashFlow", cash),
        ("capex", "CapEx", cash),
        ("revenue", "OperatingRevenue", income),
    ):
        matches = [a for a in source if a.get("field") == field]
        if len(matches) != 1 or f"({currency})" not in (matches[0].get("name") or ""):
            return None
        for row in matches[0].get("values") or []:
            k = _period(row.get("period"))
            if k not in quarters:
                continue
            value, end = number(row.get("value")), number(row.get("fp_end"))
            if value is None or end is None or end <= 0 or key in quarters[k]:
                return None
            fiscal_day = int(end) // 86400
            if quarters[k].setdefault("end", fiscal_day) != fiscal_day:
                return None
            quarters[k][key] = value
    q = list(quarters.values())
    if any(len(x) != 4 for x in q) or any(
        not 70 <= q[i - 1]["end"] - q[i]["end"] <= 110 for i in range(1, len(q))
    ):
        return None
    if any(x["capex"] > 0 for x in q) and any(x["capex"] < 0 for x in q):
        return None

    def total(rows):
        cfo = sum(x["cfo"] for x in rows)
        capex = abs(sum(x["capex"] for x in rows))
        return {
            "cfo": cfo,
            "capex": capex,
            "fcf": cfo - capex,
            "revenue": sum(x["revenue"] for x in rows),
        }

    return {
        "current": total(q[:4]),
        "growth_inputs": _growth_inputs(income, currency, latest, q),
        "prior": total(q[4:]),
        "quarter": total(q[:1]),
        "prior_quarter": total(q[4:5]),
        "period": period,
        "currency": currency,
    }


def reported_quarters(accounts, period):
    """Normalize actual Longbridge qf accounts. EBIT estimates are never read."""
    windows = quarterly_windows(accounts, accounts, period, "USD")
    if not windows or not windows["growth_inputs"]:
        raise ValueError("缺连续八季同币种现金流及经营数据")
    latest = _period(period)
    periods = range(latest, latest - 8, -1)
    data = {p: {} for p in periods}
    for field in ("OperatingRevenue", "OperatingIncome", "NetOperateCashFlow", "CapEx"):
        (account,) = [a for a in accounts if a["field"] == field]
        if "(USD)" not in account["name"]:
            raise ValueError("季度财报非美元")
        for row in account["values"]:
            q = data.get(_period(row["period"]))
            if q is None:
                continue
            value, stamp = number(row["value"]), number(row["fp_end"])
            if value is None or stamp is None or isinstance(row["value"], bool):
                raise ValueError("季度财报缺值或日期")
            end = (date(1970, 1, 1) + timedelta(days=int(stamp) // 86400)).isoformat()
            if field in q or q.setdefault("end", end) != end:
                raise ValueError("季度财报重复或日期不一致")
            q[field] = value / 1e6
    if any(len(q) != 5 for q in data.values()):
        raise ValueError("缺少同比营业利润")
    return [
        {
            "end": q["end"],
            "filed": None,
            "revenue": q["OperatingRevenue"],
            "prior_revenue": old["OperatingRevenue"],
            "operating": q["OperatingIncome"],
            "prior_operating": old["OperatingIncome"],
            "fcf": q["NetOperateCashFlow"] - abs(q["CapEx"]),
        }
        for q, old in zip(list(data.values())[:4], list(data.values())[4:])
    ]


def optional_reported_quarters(income, cash, period, currency):
    """Keep the live-only USD series separate from the basic cash-flow check."""
    if currency == "USD":
        try:
            return reported_quarters([*income, *cash], period)
        except (KeyError, ValueError, TypeError, ArithmeticError, AttributeError):
            pass
    return None


def reconciles(observation):
    keys = ("revenue", "cfo", "capex", "fcf")
    return bool(
        observation
        and all(
            isinstance(observation.get(k), (float, int))
            and math.isfinite(observation[k])
            for k in keys
        )
        and observation["revenue"] > 0
        and observation["capex"] >= 0
        and math.isclose(
            observation["fcf"],
            observation["cfo"] - observation["capex"],
            rel_tol=1e-8,
            abs_tol=0.01,
        )
    )


def classify(current, prior, *, margin, quarter=None, prior_quarter=None):
    """An additive research flag, independent of price, market mood and trading gates."""
    if not reconciles(current) or not reconciles(prior):
        return {"state": "missing", "bonus": None, "label": "缺可比现金流，待核"}
    cfo = current["cfo"]
    fcf = current["fcf"]
    delta = cfo - prior["cfo"]
    invested = current["capex"] - prior["capex"]
    falling = fcf < prior["fcf"]
    rate = fcf / current["revenue"]
    capex_led = (
        cfo > 0
        and prior["cfo"] > 0
        and delta >= 0
        and invested > 0
        and falling
        and current["revenue"] >= prior["revenue"]
    )
    if cfo <= 0:
        state, label = "operating_deficit", "经营现金流非正，查回款及营运资金"
    elif delta < 0:
        state, label = "operating_decline", "经营现金流下降，查订单和回款"
    elif capex_led:
        state, label = "investment", "经营现金流未降，新增资本开支压低自由现金流"
    elif fcf <= 0:
        state, label = "funding", "经营现金流无法覆盖投资"
    else:
        state, label = "other", "经营现金流覆盖投资"
    flags = []
    if fcf < 0:
        flags.append("核查融资缺口与稀释")
    if current["revenue"] < prior["revenue"]:
        flags.append("收入下降")
    if quarter and prior_quarter and reconciles(quarter) and reconciles(prior_quarter):
        if quarter["cfo"] <= 0:
            flags.append("最新单季经营现金流非正")
        elif quarter["cfo"] < prior_quarter["cfo"]:
            flags.append("最新单季经营现金流同比下降")
        if quarter["fcf"] < 0:
            flags.append("最新单季自由现金流为负")
    positive = (
        prior["fcf"] > 0 and fcf > 0 and rate >= margin and delta >= 0 and not flags
    )
    return {
        "state": state,
        "label": label,
        "bonus": int(positive),
        "margin": rate,
        "capex_share": current["capex"] / cfo if cfo > 0 else None,
        "cfo_delta": delta,
        "capex_delta": invested,
        "fcf_delta": fcf - prior["fcf"],
        "current": current,
        "prior": prior,
        "flags": flags,
        "quarter": quarter,
        "prior_quarter": prior_quarter,
    }


def from_live(row, margin):
    inputs = row.get("inputs") or {}
    data = inputs.get("cash_windows") or {}
    actual = inputs.get("cash_components") or {}
    current = data.get("current")
    if (
        not reconciles(current)
        or data.get("currency") != inputs.get("statement_currency")
        or data.get("period") != row.get("financial_period")
        or any(
            not isinstance(value, (int, float))
            or not math.isclose(current[k], value, rel_tol=1e-8, abs_tol=0.01)
            for k, value in (
                ("cfo", actual.get("operating")),
                ("capex", actual.get("capex")),
                ("fcf", inputs.get("free_cash_flow")),
                ("revenue", inputs.get("revenue")),
            )
        )
    ):
        return classify(None, None, margin=margin)
    return classify(
        current,
        data.get("prior"),
        margin=margin,
        quarter=data.get("quarter"),
        prior_quarter=data.get("prior_quarter"),
    )
