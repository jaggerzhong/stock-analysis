"""As-filed annual research comparison. Never uses quotes or outcome labels.

The frozen panel has no balance sheet / financing bridge or as-of guidance.
The new model therefore prices cash to equity with zero net borrowing, not
the quarterly enterprise forecast. No quote, portfolio or order calls.
"""

import math
from datetime import date
from statistics import mean, median

import numpy as np

from analysis.engine import (
    StockData,
    get_config,
    material_valuation_disagreement,
)
from analysis.engine import ValuationMetricsCalculator as Engine
from analysis.sector_models import PROFILES, cash_pv

VERSION = "annual-pair-1"
TERMINAL_GROWTH = 0.025
TERMINAL_RETURN = 0.15  # research assumption for incremental retained earnings
RATE_SHIFT = 0.01

_UNSUPPORTED = {
    "SBSW.US": "IFRS、币种和存托凭证待核",
    "BABA.US": "人民币与美元存托股未对齐",
    "SPCX.US": "独立分部现金流和股本待核",
}


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _positive(v):
    return _number(v) and v > 0


def _valid_band(band):
    return (
        isinstance(band, (list, tuple))
        and len(band) == 3
        and all(map(_positive, band))
        and band[0] <= band[1] <= band[2]
    )


def _result(method, band=None, reason=None, **detail):
    if band is not None and not _valid_band(band):
        band, reason = None, "每股估值非正或区间次序异常"
    return dict(
        version=VERSION,
        method=method,
        band=list(band) if band is not None else None,
        reasons=[reason] if reason else [],
        execution=False,
        **detail,
    )


def _check(row):
    symbol = row.get("symbol", "")
    if symbol in _UNSUPPORTED:
        return _UNSUPPORTED[symbol]
    if (
        symbol not in PROFILES
        or not symbol.endswith(".US")
        or row.get("currency", "USD") != "USD"
    ):
        return "未覆盖行业、非美元或非美国年报口径"
    years = row.get("years")
    if not years:
        return "缺历史年报"
    try:
        day = date.fromisoformat(row["day"])
        prev = None
        for y in years:
            end = date.fromisoformat(y["end"])
            if not end < date.fromisoformat(y["filed"]) < day:
                return "财期或申报日越过研究截点"
            if prev is not None and not 345 <= (end - prev).days <= 380:
                return "年报不连续或重复"
            prev = end
            if y.get("currency", "USD") != "USD":
                return "年报币种不符"
        if (day - prev).days > 550:
            return "年报已过期"
    except (KeyError, ValueError, TypeError, AttributeError):
        return "年报或观测时点缺失"
    if not _positive(years[-1].get("shares")):
        return "缺当期稀释股数"
    return None


def _legacy(symbol, years, cape):
    """Replay historical_valuation.estimate's annual DCF gates and 55/45 rule."""
    history = []
    for y in reversed(years):
        if not _number(y.get("fcf")):
            break
        history.append({"value": y["fcf"], "currency": "USD"})
    if not history or history[0]["value"] <= 0:
        return _result("dcf", reason="最近年度现金流非正或缺失")
    # The legacy API requires a positive placeholder to calculate price ratios.
    # Only its independent DCF output is consumed, never the price ratios.
    stock = StockData(
        symbol,
        [1.0],
        shares_outstanding=years[-1]["shares"],
        free_cash_flow=history[0]["value"],
        annual_fcf_history=history,
    )
    report = Engine.analyze_stock_valuation(stock, legacy_cape=True)
    diag, dcf = report["dcf_diagnostics"], report.get("dcf_result")
    if diag.get("cycle_sensitive"):
        return _result(
            "dcf", reason="周期均值与当年现金流估值分歧", cycle_sensitive=True
        )
    if not dcf or not _positive(dcf["dcf_value"]):
        return _result("dcf", reason="缺有效现金流或缺五年周期均值")
    if diag["base_basis"] == "trailing four quarters" and any(
        x["value"] <= 0 for x in history[:4]
    ):
        return _result("dcf", reason="近四年现金流含非正数")
    raw = cape.get("raw_band")
    dcf_band = [dcf["dcf_lower"], dcf["dcf_value"], dcf["dcf_upper"]]
    details = {
        "dcf_band": dcf_band,
        "growth": diag["growth_rate"],
        "rate": dcf["cost_of_equity"],
    }
    if raw is None:
        return _result("dcf", dcf_band, **details)
    if not _comparable(cape, "hist_n") or not _valid_band(raw):
        return _result("legacy_55_45", reason="旧口径 CAPE 数据无效", **details)
    # engine.py receives NumPy quantiles; its tie-breaking at half a cent
    # differs from round(float(...), 2), including in the weighted final band.
    shiller = {
        f"shiller_intrinsic_{k}": round(np.float64(v), 2)
        for k, v in zip(("lower", "mid", "upper"), raw)
    }
    joint = Engine.calculate_valuation_range(dcf, shiller, legacy_cape=True)
    if joint["valuation_mid"] is None:
        return _result(
            "legacy_55_45",
            reason="旧 DCF 与 CAPE 中枢分歧",
            disagreement=True,
            **details,
        )
    return _result(
        "legacy_55_45",
        [float(joint["valuation_" + k]) for k in ("lower", "mid", "upper")],
        **details,
    )


def _utility(years, profile):
    """A covered common dividend is the only payout proxy for regulated utilities."""
    series = years[-4:]
    if len(series) < 4 or not all(_positive(y.get("dps")) for y in series):
        return _result("dividend", reason="缺连续四年普通股股息")
    if not all(_positive(y.get("eps")) and y["eps"] > y["dps"] for y in series[-2:]):
        return _result("dividend", reason="最近两年稀释盈利未持续覆盖股息")
    base = series[-1]["dps"]
    g = min(profile["growth"][-1], (base / series[0]["dps"]) ** (1 / 3) - 1)
    rate = profile["return"]
    prices = [
        cash_pv(base, g, rate + shift, TERMINAL_GROWTH)
        for shift in (RATE_SHIFT, 0, -RATE_SHIFT)
    ]
    return _result("dividend", prices, growth=g, rate=rate, dps=base)


def _new(symbol, years):
    """Rebuild operating drivers only from consecutive published fiscal years."""
    profile = PROFILES[symbol]
    basis = profile["basis"]
    if basis == "utility":
        return _utility(years, profile)
    if symbol == "COIN.US":
        return _result("cycle", reason="客户托管与自有现金流未拆分")
    cycle = basis == "cycle"
    method = "cycle" if cycle else "operating_equity"
    count = 5 if cycle else 4
    if len(years) < count:
        return _result(method, reason=f"缺连续{count}年经营数据")
    sample = years[-count:]
    for y in sample:
        if not all(_positive(y.get(k)) for k in ("shares", "revenue")):
            return _result(method, reason="缺连续收入或稀释股数")
        if not all(
            _number(y.get(k))
            for k in ("eps", "operating_income", "fcf", "capex", "cfo")
        ):
            return _result(method, reason="缺经营利润、盈利、经营现金流或资本开支")
        if y["capex"] < 0 or not math.isclose(
            y["cfo"] - y["capex"], y["fcf"], abs_tol=0.01
        ):
            return _result(method, reason="经营现金流与资本开支不勾稽")
    last = sample[-1]
    if last["cfo"] <= 0:
        return _result(method, reason="最近经营现金流非正，复核回款及融资")
    if cycle:
        # Retain every loss year. Do not extrapolate the last cycle peak.
        sales = mean(y["revenue"] for y in sample)
        cash = mean(y["fcf"] for y in sample) / sales
        earnings = (
            min(
                mean(y["operating_income"] for y in sample) * 0.8,
                mean(y["eps"] * y["shares"] for y in sample),
            )
            / sales
        )
        near = normal = min(cash, earnings)
        growth = 0.0
    else:
        sales = last["revenue"]
        growth = max(-0.20, min(0.20, (sales / sample[0]["revenue"]) ** (1 / 3) - 1))
        recent = sample[-3:]
        earned = [
            min(y["operating_income"] * 0.8, y["eps"] * y["shares"]) / y["revenue"]
            for y in recent
        ]
        fcf = [y["fcf"] / y["revenue"] for y in recent]
        earnings = median(earned)
        normal = min(earnings, median(fcf))
        near = min(earned[-1], fcf[-1])
        if earned[-1] <= 0:
            return _result(method, reason="最新年度营业利润或稀释盈利非正")
        if near <= 0:
            prior = sample[-2]
            expansion = (
                basis == "platform"
                and last["cfo"] >= prior["cfo"] > 0
                and sales >= prior["revenue"]
                and last["capex"] > prior["capex"]
            )
            if not expansion:
                return _result(method, reason="现金流非正，未证实为扩张投入")
    if normal <= 0:
        return _result(
            method,
            reason="五年含亏损均值非正" if cycle else "三年经营盈利或现金率中位数非正",
        )

    # No new debt or payout of excess assets. Historical CFO already includes
    # interest. Retention is a ceiling on mature payouts, not a second charge.
    mature = min(normal, earnings * (1 - TERMINAL_GROWTH / TERMINAL_RETURN))
    base = sales / last["shares"]
    projected = []
    for year in range(1, 11):
        growth_fade = max(0, year - 2) / 8
        base *= 1 + (1 - growth_fade) * growth + growth_fade * TERMINAL_GROWTH
        if year <= 5:
            margin = near + (normal - near) * max(0, year - 2) / 3
        else:
            margin = normal + (mature - normal) * (year - 5) / 5
        projected.append(base * margin)
    assumptions = get_config("value_trap", "wacc_params", default={})
    rate = assumptions.get("risk_free_rate", 0.05) + assumptions.get(
        "market_risk_premium", 0.06
    )
    if rate - RATE_SHIFT <= TERMINAL_GROWTH:
        return _result(method, reason="股权成本未超过永续增长")

    def terminal_pv(r):
        terminal = projected[-1] * (1 + TERMINAL_GROWTH) / (r - TERMINAL_GROWTH)
        return terminal / (1 + r) ** 10

    def value(r):
        return sum(c / (1 + r) ** t for t, c in enumerate(projected, 1)) + terminal_pv(
            r
        )

    band = [value(rate + shift) for shift in (RATE_SHIFT, 0, -RATE_SHIFT)]
    return _result(
        method,
        band,
        growth=growth,
        rate=rate,
        initial_margin=near,
        normal_margin=normal,
        mature_margin=mature,
        cash_per_share_y1_y5_y10=[projected[i] for i in (0, 4, 9)],
        terminal_fraction=terminal_pv(rate) / band[1] if band[1] > 0 else None,
    )


def _comparable(cape, key):
    n = cape.get(key)
    return cape.get("stable") is True and isinstance(n, int) and 36 <= n <= 60


def combine(new, cape):
    """Intersect a cash model and a validated same-day, same-stock CAPE band.

    The caller supplying a forecast directly must pair the correct fiscal and
    price units. Neither the current CAPE ratio nor the current quote is used.
    """
    if not _valid_band(new.get("band")):
        return _result(
            "intersection", reason=(new.get("reasons") or ["缺有效现金流区间"])[0]
        )
    cape = cape or {}
    b = cape.get("band")
    if not _valid_band(b) or not _comparable(cape, "good_n"):
        return _result("intersection", reason="缺稳定可比 CAPE，保留单模型研究")
    low, mid, high = new["band"]
    if material_valuation_disagreement([mid, b[1]]):
        return _result("intersection", reason="现金流与 CAPE 中枢差距过大")
    lo, hi = max(low, b[0]), min(high, b[2])
    if lo > hi:
        return _result("intersection", reason="两个研究区间无交集")
    if not lo <= mid <= hi:
        return _result("intersection", reason="现金流中枢在交集之外")
    return _result("intersection", [lo, mid, hi])


def compare(row, cape):
    """Compare annual research methods with CAPE vintages for the same day and stock."""
    cape = cape or {}
    legacy_defaults = {
        "dcf_band": None,
        "cape_missing": cape.get("raw_band") is None,
        "disagreement": False,
        "cycle_sensitive": False,
    }
    reason = _check(row)
    if reason:
        return {
            "old": _result("dcf", reason=reason, **legacy_defaults),
            "new": _result("unavailable", reason=reason),
            "combined": _result("intersection", reason=reason),
        }
    symbol, years = row["symbol"], row["years"]
    if (
        cape.get("symbol", symbol) != symbol
        or cape.get("day", row["day"]) != row["day"]
    ):
        raise ValueError("CAPE symbol or valuation date mismatch")
    if len(years) != 10 or not all(_number(y.get("eps")) for y in years):
        # A stale or foreign CAPE must never promote an insufficient history.
        cape = {}
        legacy_defaults["cape_missing"] = True
    old = {**legacy_defaults, **_legacy(symbol, years, cape)}
    new = _new(symbol, years)
    return {"old": old, "new": new, "combined": combine(new, cape)}
