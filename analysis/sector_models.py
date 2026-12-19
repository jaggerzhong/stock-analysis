"""Sector scenarios. No quote-dependent valuation assumptions or broker actions."""

import json
import math
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import mean, median

from analysis.ai_cash_flow import classify, from_live
from analysis.longbridge_data import number

BOOK = json.loads(
    (Path(__file__).resolve().parents[1] / "references/sector-models.json").read_text()
)
PROFILES = {symbol: p for p in BOOK["profiles"] for symbol in p["symbols"]}
AI_CASH = BOOK["ai_cash_flow"]


def _valid(x):
    return isinstance(x, (float, int)) and not isinstance(x, bool) and math.isfinite(x)


def _positive(x):
    return _valid(x) and x > 0


def research_discount(anchor, margin):
    if not _positive(anchor) or not _positive(margin) or margin >= 0.9:
        return None
    base = Decimal(str(anchor))
    discount = Decimal(str(margin))
    return [
        float(
            (base * (Decimal(factor) - discount)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        for factor in ("0.90", "1")
    ]


def cash_pv(base, growth, hurdle, terminal):
    """Ten years of per-share cash generation with a five-year linear fade."""
    if not (0 <= terminal < hurdle and growth > -1):
        raise ValueError("Check growth and required return")
    value = 0
    for n in range(1, 11):
        g = growth + (terminal - growth) * max(0, n - 5) / 5
        base *= 1 + g
        value += base / (1 + hurdle) ** n
    return value + base * (1 + terminal) / (hurdle - terminal) / (1 + hurdle) ** 10


def _normalized(series, length):
    values = series[:length]
    return mean(values) if len(values) == length and all(map(_valid, values)) else None


def estimate(symbol, eps, cash, op, earnings, cash_years, *, dps=None, quality=None):
    """Inputs are nominal per share. Both FY series start with the latest complete year."""
    p = PROFILES.get(symbol)
    result = {
        "symbol": symbol,
        "version": BOOK["version"],
        "profile": p,
        "band": None,
        "zone": None,
        "earnings_case": None,
        "cash_case": None,
        "reasons": [],
    }
    reasons = result["reasons"]
    if quality:
        result["cash_quality"] = quality
    if not p or p["basis"] == "segments":
        reasons.append("缺可核实的分部单位经济数据" if p else "未配置行业方法")
        return result
    basis = p["basis"]
    hurdle = p["return"]
    if basis == "cycle":
        eps = _normalized(earnings, 5)
        cash = _normalized(cash_years, 5)
        if eps is None or cash is None:
            reasons.append("缺连续五年周期数据")
    elif basis == "utility":
        if not _positive(dps) or not _positive(eps) or dps >= eps:
            reasons.append("股息及覆盖率待核")
            dps = None
        cash = dps
    else:
        if _positive(eps):
            if not _valid(op):
                reasons.append("缺营业利润")
            else:
                eps = min(eps, op * 0.80)
        if basis in ("platform", "manufacturing"):
            if len(cash_years) < 3 or not all(map(_valid, cash_years[:3])):
                reasons.append("缺连续三年现金流")
                cash = None
            else:
                normal = median(cash_years[:3])
                if not _positive(cash):
                    reasons.append("最近现金流非正或缺失")
                elif basis == "platform":
                    if (
                        cash < normal * 0.5
                        and (quality or {}).get("state") != "investment"
                    ):
                        reasons.append("现金流不足过去三年中位数一半")
                    cash = (cash + normal) / 2
                else:
                    cash = min(cash, normal)
        if basis == "manufacturing" and sum(_positive(x) for x in earnings[:3]) < 2:
            reasons.append("近三年盈利未稳定")
    result["eps_base"], result["cash_base"] = eps, cash
    if _positive(eps):
        values = []
        for g, pe in zip(p["growth"], p["exit_pe"]):
            value = eps * pe * ((1 + g) / (1 + hurdle)) ** 5
            if basis == "utility" and _positive(cash):
                value += sum(cash * ((1 + g) / (1 + hurdle)) ** n for n in range(1, 6))
            values.append(value)
        result["earnings_case"] = [round(v, 2) for v in values]
    else:
        reasons.append("盈利基数非正或缺失")
    if _positive(cash):
        pv = [
            cash_pv(cash, g, hurdle, term)
            for g, term in zip(p["growth"], [0.015, 0.02, 0.025])
        ]
        result["cash_case"] = [round(v, 2) for v in pv]
    else:
        reasons.append("现金基数非正或缺失")
    if _positive(eps) and _positive(cash):
        agreement = min(values[1], pv[1]) / max(values[1], pv[1])
        result["agreement"] = round(agreement, 4)
        if agreement < 0.55:
            reasons.append("行业双模型中枢分歧")
        if not reasons:
            band = [math.sqrt(a * b) for a, b in zip(values, pv)]
            result["band"] = [round(v, 2) for v in band]
            result["zone"] = [
                round(band[1] * (1 - p["margin"] - extra), 2) for extra in (0.10, 0.0)
            ]
    return result


def historical(row):
    years = list(reversed(row["years"]))

    def per_share(y, key):
        if _positive(y.get("shares")) and _valid(y.get(key)):
            return y[key] / y["shares"]

    current = years[0]
    quality = None
    if row["symbol"] in AI_CASH["symbols"]:
        previous = years[1] if len(years) > 1 else None
        quality = classify(current, previous, margin=AI_CASH["margin"])
    earnings = [y.get("eps") for y in years]
    cash = [
        y["fcf"] / current["shares"]
        if _valid(y.get("fcf")) and _positive(current.get("shares"))
        else None
        for y in years
    ]
    return estimate(
        row["symbol"],
        earnings[0],
        cash[0],
        per_share(current, "operating_income"),
        earnings,
        cash,
        dps=current.get("dps"),
        quality=quality,
    )


def _dividends(row):
    actions = ((row.get("research_evidence") or {}).get("corporate_actions") or {}).get(
        "data"
    ) or {}
    if (
        row["symbol"] != "DUK.US"
        or not row.get("price_date")
        or not isinstance(actions, dict)
    ):
        return None
    end = date.fromisoformat(row["price_date"])
    amounts = {}
    for item in actions.get("items") or []:
        if item.get("action") != "DividendExDate" or item.get("date_type") != "Ex Date":
            continue
        try:
            day = datetime.strptime(item["date"], "%Y%m%d").date()
        except (TypeError, KeyError, ValueError):
            return None
        if end - timedelta(days=365) < day <= end:
            match = re.fullmatch(
                r"Cash dividend ([0-9.]+) USD", item.get("act_desc") or ""
            )
            value = number(match[1]) if match else None
            if not _positive(value) or amounts.setdefault(day, value) != value:
                return None
    return sum(amounts.values()) if len(amounts) == 4 else None


def live(row):
    inputs = row.get("inputs") or {}
    symbol = row["symbol"]
    shares = inputs.get("shares_outstanding")

    def per_share(value):
        return value / shares if _positive(shares) and _valid(value) else None

    currency = inputs.get("statement_currency")

    def series(items, is_cash):
        lookup = {
            r["year"]: number(r.get("value"))
            for r in items
            if isinstance(r.get("year"), int)
            and (not is_cash or r.get("currency") == currency)
        }
        if not lookup:
            return []
        return [
            per_share(lookup.get(year)) if is_cash else lookup.get(year)
            for year in range(max(lookup), max(lookup) - 5, -1)
        ]

    earnings = series(
        inputs.get("sector_annual_eps") or inputs.get("annual_eps_observations") or [],
        False,
    )
    cash = series(inputs.get("annual_fcf_history") or [], True)
    result = estimate(
        symbol,
        inputs.get("eps"),
        per_share(inputs.get("free_cash_flow")),
        per_share(inputs.get("operating_income")),
        earnings,
        cash,
        dps=_dividends(row),
        quality=from_live(row, AI_CASH["margin"])
        if symbol in AI_CASH["symbols"]
        else None,
    )
    result["price"] = row.get("current_price")
    result["price_date"] = row.get("price_date")
    result["period"] = row.get("financial_period")
    gate = row.get("research_gate") or {}
    review = row.get("valuation_review") or {}
    checks = []
    if not (review.get("issuer_check") or {}).get("matched"):
        checks.append("身份待核")
    if (
        currency != ("HKD" if symbol.endswith(".HK") else "USD")
        or currency != inputs.get("eps_currency")
        or symbol in ("BABA.US", "SBSW.US")
    ):
        checks.append("币种或存托股待核")
    if (
        not row.get("data_quality_clean")
        or row.get("data_quality_warnings")
        or not _positive(shares)
    ):
        checks.append("报表质量待核")
    if (
        not gate
        or gate.get("pending")
        or gate.get("gaps")
        or inputs.get("price_source") != "regular_session_close"
        or inputs.get("price_warning")
        or not _positive(result["price"])
        or inputs.get("eps_basis") != "four reported quarters"
        or (row.get("continuity") or {}).get("state") not in ("tracking", "unassigned")
    ):
        checks.append("证据或风险待核")
    if checks:
        result["reasons"].extend(checks)
        result["zone"] = result["band"] = None
        if "cash_quality" in result:
            result["cash_quality"]["bonus"] = None
    result["signal"] = "暂停"
    if result["zone"]:
        lo, hi = result["zone"]
        result["signal"] = (
            "跌破研究区，复核"
            if result["price"] < lo
            else ("进入模拟观察区" if result["price"] <= hi else "高于观察区")
        )
    result["execution"] = False
    return result


def describe(rows):
    def band(values):
        return " / ".join(f"{v:,.2f}" for v in values) if values else "—"

    lines = [
        "## 分行业情景检验",
        "",
        (
            "单位为每股报价币种。前两列模型为压力、中性、乐观假设。仅当两者及数据检查均通过时合并。"
            "模拟观察带用于检验折价条件，未解除主模型或事件暂停。未计入未商业化业务的期权价值。"
        ),
        "",
        "| 公司 | 行业 | 收盘 | 盈利情景 | 现金或股息情景 | 综合情景 | 模拟观察带 | 复核事项 |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        p = row["profile"] or {}
        price = f"{row['price']:.2f}" if row.get("price") else "—"
        diagnostic = "，".join(row["reasons"]) or row["signal"]
        lines.append(
            f"| {row['symbol']} | {p.get('name', '待分类')} | {price} | {band(row['earnings_case'])} | {band(row['cash_case'])} | {band(row['band'])} | {band(row['zone'])} | {diagnostic}。{p.get('watch', '')} |"
        )
    cash_rows = [r for r in rows if r.get("cash_quality")]
    if cash_rows:
        lines += [
            "",
            "### AI 产业链现金流复核",
            "",
            "近四季与此前四季比较，单位为十亿报价币种。资本开支仅含现金支出。加分仅用于研究，缺数或待核时不评分。",
            "",
            "| 公司 | 经营现金流 | 现金资本开支 | 自由现金流 | 自由现金流率 | 质量加分 | 核验 |",
            "|---|---:|---:|---:|---:|---:|---|",
        ]
        for r in cash_rows:
            q = r["cash_quality"]

            def pair(k, q=q):
                if not q.get("current"):
                    return "—"
                return f"{q['prior'][k] / 1e9:.2f} → {q['current'][k] / 1e9:.2f}"

            rate = f"{q['margin']:.1%}" if q.get("margin") is not None else "—"
            bonus = {1: "+1", 0: "0", None: "—"}[q["bonus"]]
            detail = "，".join([q["label"], *q.get("flags", [])])
            lines.append(
                f"| {r['symbol']} | {pair('cfo')} | {pair('capex')} | {pair('fcf')} | {rate} | {bonus} | {detail} |"
            )
    return lines + [""]
