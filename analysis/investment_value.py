"""Five-year FCFF scenarios for profitable, nonfinancial going concerns.

Use nominal after-tax rates as fractions. Revenue, net debt and diluted shares
all use the same scale. Market price is in currency units per share. Negative
net debt represents excess cash. The caller verifies the evidence and dates.
"""

import json
import math
import re

YEARS = 5
CASES = ("bear", "base", "bull")
INPUTS = ("revenue", "net_debt", "shares", "price", "operating_margin", "tax_rate")
DRIVERS = (
    "growth",
    "target_margin",
    "roic",
    "wacc",
    "terminal_growth",
    "terminal_roic",
)


def _numbers(data, keys):
    if not isinstance(data, dict) or not data:
        raise ValueError("Expected a nonempty JSON object")
    values = {}
    for key in keys:
        v = data.get(key)
        if type(v) not in (float, int) or not math.isfinite(v):
            raise ValueError(f"{key} must be a finite JSON number")
        values[key] = float(v)
    return values


def _validate(d):
    if d["growth"] <= -1 or not 0 < d["target_margin"] <= 1:
        raise ValueError("Require growth > -1 and target_margin in (0, 1]")
    if d["roic"] <= 0 or not 0 < d["wacc"] < 1:
        raise ValueError("Require positive incremental roic and wacc in (0, 1)")
    if not 0 <= d["terminal_growth"] < min(d["wacc"], d["terminal_roic"]):
        raise ValueError(
            "terminal_growth must be nonnegative and below wacc and terminal_roic"
        )


def _margin(data, d, year):
    return (
        data["operating_margin"]
        + (d["target_margin"] - data["operating_margin"]) * year / YEARS
    )


def _case(data, d):
    _validate(d)
    # Volume growth needs investment. Margin changes represent operating leverage.
    # A contraction does not imply asset sales. A rate > 1 requires outside funds.
    rate = max(0.0, d["growth"]) / d["roic"]
    revenue = data["revenue"]
    flow = []
    for year in range(1, YEARS + 1):
        revenue *= 1 + d["growth"]
        margin = _margin(data, d, year)
        nopat = revenue * margin * (1 - data["tax_rate"])
        reinvestment = nopat * rate
        fcff = nopat - reinvestment
        flow.append(
            {
                "year": year,
                "revenue": revenue,
                "operating_margin": margin,
                "nopat": nopat,
                "reinvestment": reinvestment,
                "fcff": fcff,
                "pv_fcff": fcff / (1 + d["wacc"]) ** year,
            }
        )
    pv_explicit = math.fsum(row["pv_fcff"] for row in flow)
    g = d["terminal_growth"]
    terminal_rate = g / d["terminal_roic"]
    terminal_fcff = flow[-1]["nopat"] * (1 + g) * (1 - terminal_rate)
    terminal_value = terminal_fcff / (d["wacc"] - g)
    pv_terminal = terminal_value / (1 + d["wacc"]) ** YEARS
    ev = pv_explicit + pv_terminal
    equity = ev - data["net_debt"]
    raw = equity / data["shares"]
    return {
        "assumptions": d,
        "forecast": flow,
        "reinvestment_rate": rate,
        "pv_explicit": pv_explicit,
        "terminal_reinvestment_rate": terminal_rate,
        "terminal_fcff": terminal_fcff,
        "terminal_value": terminal_value,
        "pv_terminal": pv_terminal,
        "terminal_share": pv_terminal / ev if ev > 0 else None,
        "enterprise_value": ev,
        "equity_value": equity,
        "raw_value_per_share": raw,
        "value_per_share": max(0.0, raw),
    }


def _roots(coeff, lo, hi):
    """All finite real roots on a bounded interval, including tangent roots.

    A polynomial is monotone between successive roots of its derivative.
    Here the maximum degree is six. A single bisection could miss two roots.
    """
    if len(coeff) < 2:
        return []
    if not all(math.isfinite(c) for c in coeff):
        raise ValueError("Nonfinite reverse DCF coefficients")

    def value(x):
        terms = [c * x**i for i, c in enumerate(coeff)]
        total = math.fsum(terms)
        if not math.isfinite(total):
            raise ValueError("Nonfinite reverse DCF result")
        return 0.0 if abs(total) <= 1e-13 * math.fsum(map(abs, terms)) else total

    derivative = [i * coeff[i] for i in range(1, len(coeff))]
    points = [lo, *_roots(derivative, lo, hi), hi]
    found = [x for x in points if value(x) == 0]
    for i in range(1, len(points)):
        left, right = points[i - 1], points[i]
        a, b = value(left), value(right)
        if not (a < 0 < b or b < 0 < a):
            continue
        for _ in range(64):
            mid = (left + right) / 2
            y = value(mid)
            if y == 0:
                break
            if (a < 0) == (y < 0):
                left = mid
            else:
                right = mid
        found.append(mid)
    return sorted(set(found))


def _reverse(data, d):
    """Solve EV(g) = price * diluted shares + net debt at fixed base drivers."""
    lo, hi = min(-0.95, d["growth"]), max(1.0, d["growth"])
    # Let x = 1+g. Discounted NOPAT in year t is a[t] * x**t.
    sales = data["revenue"] * (1 - data["tax_rate"])
    a = [0.0] + [
        sales * _margin(data, d, t) / (1 + d["wacc"]) ** t for t in range(1, YEARS + 1)
    ]
    coeff = list(a)
    coeff[0] = -(data["price"] * data["shares"] + data["net_debt"])
    g = d["terminal_growth"]
    coeff[-1] += a[-1] * (1 + g) * (1 - g / d["terminal_roic"]) / (d["wacc"] - g)
    roots = _roots(coeff, 1 + lo, 1.0)
    # For x >= 1, subtract discounted NOPAT times (x - 1) / incremental ROIC.
    coeff.append(0.0)
    for t in range(1, YEARS + 1):
        coeff[t] += a[t] / d["roic"]
        coeff[t + 1] -= a[t] / d["roic"]
    roots += _roots(coeff, 1.0, 1 + hi)
    solutions = []
    for x in sorted(roots):
        growth = x - 1
        if solutions and abs(growth - solutions[-1]) < 1e-9:
            continue
        check = _case(data, dict(d, growth=growth))["raw_value_per_share"]
        if not math.isclose(check, data["price"], rel_tol=1e-7):
            raise ValueError("Reverse DCF failed price reconciliation")
        solutions.append(growth)
    status = (
        "solved"
        if len(solutions) == 1
        else "ambiguous"
        if solutions
        else "out_of_range"
    )
    return {
        "status": status,
        "growth_bounds": [lo, hi],
        "solutions": solutions,
        "implied_growth": solutions[0] if status == "solved" else None,
    }


def _sensitivity(data, base):
    rows = []
    for field in ("wacc", "target_margin"):
        for shift in (-0.01, 0.01):
            d = {**base, field: base[field] + shift}
            row = {"field": field, "shift": shift, "assumption": d[field]}
            try:
                _validate(d)
            except ValueError as exc:
                row.update(status="invalid", value_per_share=None, reason=str(exc))
            else:
                row.update(
                    status="ok", value_per_share=_case(data, d)["value_per_share"]
                )
            rows.append(row)
    return rows


def _evaluate(payload):
    data = _numbers(payload, INPUTS)
    currency, unit = payload.get("currency"), payload.get("unit")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError("currency must be a three-letter uppercase currency code")
    if unit not in ("ones", "thousands", "millions", "billions"):
        raise ValueError("Specify the same unit for monetary totals and share counts")
    if min(data["revenue"], data["shares"], data["price"]) <= 0:
        raise ValueError("revenue, shares and price must be positive")
    if not 0 < data["operating_margin"] <= 1 or not 0 <= data["tax_rate"] < 1:
        raise ValueError(
            "Require positive operating_margin <= 1 and tax_rate in [0, 1)"
        )
    raw = payload.get("scenarios")
    if not isinstance(raw, dict) or set(raw) != set(CASES):
        raise ValueError("Expected bear, base and bull scenarios")
    cases = {name: _case(data, _numbers(raw[name], DRIVERS)) for name in CASES}
    prices = [case["value_per_share"] for case in cases.values()]
    base = cases["base"]["assumptions"]
    reverse = _reverse(data, base)
    risks = [
        "只适用于盈利、非金融的持续经营企业。收入增长带来再投资，利润率变化视作经营杠杆，未单独预测营运资本和融资稀释。",
        "区间覆盖三组假设，不能解释为统计置信区间。反推仅改变前五年的收入增速。",
    ]
    if prices != sorted(prices):
        risks.append("情景价值未按悲观、基准、乐观递增。检查资本回报和再投资假设。")
    for name, case in cases.items():
        if case["reinvestment_rate"] > 1:
            risks.append(f"{name} 再投资超过税后营业利润，需核查融资来源。")
        if case["terminal_share"] is not None and case["terminal_share"] >= 0.8:
            risks.append(f"{name} 终值现值占企业价值至少 80%，对长期假设敏感。")
        if case["equity_value"] <= 0:
            risks.append(
                f"{name} 股权剩余价值非正，每股展示下限为零，需另查偿债和重组。"
            )
    if reverse["status"] == "out_of_range":
        risks.append("搜索区间内无匹配现价的增长率。")
    if reverse["status"] == "ambiguous":
        risks.append("多种增速能解释同一股价，不能从价格推断唯一增长预期。")
    if any(g > base["roic"] for g in reverse["solutions"]):
        risks.append("部分隐含增速需要额外融资，请核对资本需求。")
    return {
        "currency": currency,
        "unit": unit,
        "years": YEARS,
        "inputs": data,
        "scenarios": cases,
        "range": [min(prices), max(prices)],
        "reverse_dcf": reverse,
        "sensitivity": _sensitivity(data, base),
        "risks": risks,
    }


def evaluate_value(payload: dict) -> dict:
    """Evaluate three independently specified scenarios. Never produce a trade."""
    try:
        result = _evaluate(payload)
        json.dumps(result, allow_nan=False)
        return result
    except ArithmeticError as exc:
        raise ValueError("Valuation inputs exceed numerical limits") from exc
