"""Standalone white-box Z-Hybrid valuation engine (DCF + Shiller/Cycle + Cash Quality).

Reverse-engineered and white-boxed from the 6-point valuation framework:
  - Fair band: [6/7, 8/7] * V_mid  (exact 3:4 width)
  - Buy zone:  0.50 * fair band    (50% margin of safety)
  - Sell zone: k_moat * fair band  (1.40x standard, 1.50x ultra-moat)

Strict invariants:
  1. Intrinsic value (v_mid, fair, buy, sell) is strictly independent of market price.
  2. Point-in-time safe: callers pass only financials disclosed strictly prior to as_of.
  3. Research-only: always emits execution=False; never authorizes automated orders.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

# Pure sector economic parameters (zero per-stock magic numbers)
LIGHT_ECON = {"r": 0.090, "gt": 0.030, "inc_roic": 0.50, "term_roic": 0.22}
HEAVY_ECON = {"r": 0.095, "gt": 0.030, "inc_roic": 0.30, "term_roic": 0.18}
LOWM_ECON = {"r": 0.110, "gt": 0.025, "inc_roic": 0.20, "term_roic": 0.14}

# Authentic Z-先生 calibration (low-friction Owner Earnings DCF + 50% buy zone)
LIGHT_AUTH = {"r": 0.082, "gt": 0.0325, "inc_roic": 0.80, "term_roic": 0.35}
HEAVY_AUTH = {"r": 0.088, "gt": 0.0325, "inc_roic": 0.50, "term_roic": 0.25}
LOWM_AUTH = {"r": 0.105, "gt": 0.025, "inc_roic": 0.25, "term_roic": 0.16}

CALIBRATIONS: dict[str, dict[str, Any]] = {
    "default": {
        "econ_map": {"light": LIGHT_ECON, "heavy": HEAVY_ECON, "lowm": LOWM_ECON},
        "buy_discount": 0.50,
    },
    "z_authentic": {
        "econ_map": {"light": LIGHT_AUTH, "heavy": HEAVY_AUTH, "lowm": LOWM_AUTH},
        "buy_discount": 0.50,
    },
    "z_prudent": {
        "econ_map": {"light": LIGHT_ECON, "heavy": HEAVY_ECON, "lowm": LOWM_ECON},
        "buy_discount": 0.75,
    },
}

# Clean business-model classification for the watchlist
PROFILES: dict[str, dict[str, Any]] = {
    # A. Mature compounders (two-stage Owner Earnings DCF)
    "MSFT.US": {"archetype": "mature", "econ": LIGHT_ECON, "k_moat": 1.40, "g_cap": 0.15},
    "GOOGL.US": {"archetype": "mature", "econ": LIGHT_ECON, "k_moat": 1.40, "g_cap": 0.15},
    "AAPL.US": {"archetype": "mature", "econ": LIGHT_ECON, "k_moat": 1.50, "g_cap": 0.12},
    "TSM.US": {"archetype": "mature", "econ": HEAVY_ECON, "k_moat": 1.50, "g_cap": 0.16},
    "AVGO.US": {"archetype": "mature", "econ": LIGHT_ECON, "k_moat": 1.40, "g_cap": 0.16},
    "ASML.US": {"archetype": "mature", "econ": HEAVY_ECON, "k_moat": 1.50, "g_cap": 0.16},
    "ETN.US": {"archetype": "mature", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.14},
    # B. AI expansion (4-pillar duration-gated two-stage DCF, d in {1, 2})
    "NVDA.US": {"archetype": "expansion", "econ": LIGHT_ECON, "k_moat": 1.50, "g_cap": 0.25},
    "ANET.US": {"archetype": "expansion", "econ": LIGHT_ECON, "k_moat": 1.40, "g_cap": 0.25},
    "VRT.US": {"archetype": "expansion", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.25},
    "FIX.US": {"archetype": "expansion", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.25},
    "MRVL.US": {"archetype": "expansion", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.25},
    "BE.US": {"archetype": "expansion", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.30},
    "COHR.US": {"archetype": "expansion", "econ": HEAVY_ECON, "k_moat": 1.40, "g_cap": 0.25},
    "SMCI.US": {"archetype": "expansion", "econ": LOWM_ECON, "k_moat": 1.40, "g_cap": 0.15},
    # C. Cyclical memory & resources (dual-cap: min(runrate*10.5x, midcycle_norm*m_norm))
    "MU.US": {"archetype": "cyclical", "k_moat": 1.40, "mid_opm": 0.25, "m_norm": 18.0, "cycle_mult": 10.5},
    "SNDK.US": {"archetype": "cyclical", "k_moat": 1.40, "mid_opm": 0.22, "m_norm": 16.0, "cycle_mult": 10.5},
    "SBSW.US": {"archetype": "cyclical", "k_moat": 1.40, "mid_opm": 0.15, "m_norm": 12.0, "cycle_mult": 10.0},
    # D. Regulated utilities, nuclear, midstream infrastructure
    "DUK.US": {"archetype": "utility", "k_moat": 1.40, "mult": 16.0, "fcf_exempt": True},
    "CEG.US": {"archetype": "utility", "k_moat": 1.40, "mult": 20.0, "fcf_exempt": False},
    "WMB.US": {"archetype": "utility", "k_moat": 1.40, "mult": 16.0, "fcf_exempt": False},
    # E. Special scenario / SOTP / missing
    "BABA.US": {"archetype": "special", "k_moat": 1.40, "mult": 15.0, "note": "电商现金流与云投入待验证"},
    "TSLA.US": {"archetype": "special", "k_moat": 1.40, "mult": 25.0, "note": "仅汽车+储能基础锚，不含FSD/机器人SOTP"},
    "COIN.US": {"archetype": "special", "k_moat": 1.40, "mult": 22.0, "note": "需剔除客户托管资金重算自有现金流"},
    "SPCX.US": {"archetype": "missing", "k_moat": 1.40, "note": "缺分部现金流、卫星替换成本与完全摊薄股本"},
    "2513.HK": {"archetype": "missing", "k_moat": 1.40, "note": "缺推理单位成本、现金跑道与可转债摊薄口径"},
}

TAX_RATE = 0.20


@dataclass(frozen=True)
class FundamentalInput:
    """Strictly point-in-time company fundamentals (per-share in quote currency)."""

    symbol: str
    as_of: str
    eps_ttm: float | None = None
    eps_fwd: float | None = None
    op_eps_run: float | None = None
    fcf_per_share: float | None = None
    revenue_per_share: float | None = None
    revenue_yoy: float | None = None
    operating_margin: float | None = None
    fcf_conversion: float | None = None
    demand_confirmed: bool = False
    breadth_positive: bool = False
    cape_rank: float | None = None  # Diagnostic only; never alters intrinsic value


def _finite_pos(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x) and x > 0


def _finite(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and isfinite(x)


def dcf_multiple(
    g_hot: float,
    d_hot: int,
    g_norm: float,
    *,
    r: float,
    gt: float = 0.03,
    inc_roic: float = 0.40,
    term_roic: float = 0.20,
) -> float:
    """10-year two-stage Owner Earnings DCF present value per $1 of base earnings."""
    if not (0 < gt < r < 1 and inc_roic > 0 and term_roic > gt):
        raise ValueError("Invalid DCF economic parameters")
    pv = 0.0
    earnings = 1.0
    for year in range(1, 11):
        if year <= d_hot:
            g = g_hot
        elif year <= 5:
            g = g_hot + (g_norm - g_hot) * (year - d_hot) / max(1, 5 - d_hot)
        else:
            g = g_norm + (gt - g_norm) * (year - 5) / 5
        earnings *= 1.0 + g
        payout = max(0.30, 1.0 - max(0.0, g) / inc_roic)
        pv += (earnings * payout) / ((1.0 + r) ** year)
    term_payout = 1.0 - gt / term_roic
    tv = earnings * (1.0 + gt) * term_payout / (r - gt) / ((1.0 + r) ** 10)
    return pv + tv


def implied_growth_5y(
    price: float | None,
    base_eps: float | None,
    econ: dict[str, float],
) -> float | None:
    """Solve 5-year earnings CAGR priced into market price (with 5-yr fade to gt)."""
    if not (_finite_pos(price) and _finite_pos(base_eps)):
        return None
    target = float(price) / float(base_eps)
    lo, hi = -0.35, 1.50
    for _ in range(52):
        mid = (lo + hi) / 2.0
        val = dcf_multiple(mid, 5, mid, **econ)
        if val < target:
            lo = mid
        else:
            hi = mid
    if mid <= -0.34 or mid >= 1.45:
        return None
    return round(mid, 4)


def cash_quality_factor(
    fcf_per_share: float | None,
    fcf_conversion: float | None,
    *,
    fcf_exempt: bool = False,
) -> float:
    """Explicit cash-flow conversion multiplier in [0.75, 1.00]."""
    if fcf_exempt:
        return 1.00
    if _finite(fcf_per_share) and float(fcf_per_share) < 0:
        return 0.75
    if _finite(fcf_conversion):
        conv = float(fcf_conversion)
        if conv >= 0.70:
            return 1.00
        if conv >= 0.30:
            return 0.90
        return 0.85
    return 0.90


def six_point_grid(
    v_mid: float, k_moat: float = 1.40, *, buy_discount: float = 0.50
) -> dict[str, list[float]]:
    """Map single intrinsic midpoint V_mid to Z-style 6-point odds grid."""
    if not _finite_pos(v_mid):
        raise ValueError("v_mid must be positive and finite")
    fair_lo = round(v_mid * 6.0 / 7.0, 2)
    fair_hi = round(v_mid * 8.0 / 7.0, 2)
    buy_lo = round(fair_lo * buy_discount, 2)
    buy_hi = round(fair_hi * buy_discount, 2)
    sell_lo = round(fair_lo * k_moat, 2)
    sell_hi = round(fair_hi * k_moat, 2)
    return {
        "buy": [buy_lo, buy_hi],
        "fair": [fair_lo, fair_hi],
        "sell": [sell_lo, sell_hi],
    }


def classify_price(price: float | None, grid: dict[str, list[float]] | None) -> str:
    """Locate current price on the 6-point valuation grid."""
    if not (_finite_pos(price) and grid):
        return "unpriced"
    p = float(price)
    if p <= grid["buy"][1]:
        return "buy_zone"
    if p <= grid["fair"][0]:
        return "undervalued"
    if p <= grid["fair"][1]:
        return "fair"
    if p < grid["sell"][0]:
        return "overvalued"
    return "sell_zone"


def _select_base_eps(inp: FundamentalInput, archetype: str) -> float | None:
    """Choose operating-anchored base EPS without letting one-off gains inflate value."""
    ttm = inp.eps_ttm if _finite_pos(inp.eps_ttm) else None
    fwd = inp.eps_fwd if _finite_pos(inp.eps_fwd) else None
    op = inp.op_eps_run if _finite_pos(inp.op_eps_run) else None

    if archetype == "mature":
        # Guard against non-operating investment gain spikes (e.g. TTM >> operating EPS)
        if ttm and op and ttm > 1.35 * op:
            return fwd if (fwd and fwd <= 1.35 * op) else op
        if ttm and fwd:
            return 0.5 * ttm + 0.5 * fwd if fwd > ttm else min(ttm, fwd)
        return fwd or ttm or op

    if archetype == "expansion":
        if ttm and fwd:
            return 0.5 * ttm + 0.5 * fwd
        if op and fwd:
            return 0.5 * op + 0.5 * fwd
        return fwd or ttm or op

    # Utility / special
    return fwd or ttm or op


def _resolve_econ(econ: dict[str, float], calibration: str) -> dict[str, float]:
    cmap = CALIBRATIONS[calibration]["econ_map"]
    if econ is LIGHT_ECON:
        return cmap["light"]
    if econ is HEAVY_ECON:
        return cmap["heavy"]
    if econ is LOWM_ECON:
        return cmap["lowm"]
    return econ


def evaluate(
    inp: FundamentalInput,
    price: float | None = None,
    *,
    profile_override: dict[str, Any] | None = None,
    calibration: str = "default",
) -> dict[str, Any]:
    """Compute price-independent Z-Hybrid valuation and optional price diagnostics."""
    if calibration not in CALIBRATIONS:
        raise ValueError(f"Unknown calibration: {calibration}")
    buy_discount = float(CALIBRATIONS[calibration]["buy_discount"])
    profile = profile_override or PROFILES.get(inp.symbol)
    base_out: dict[str, Any] = {
        "symbol": inp.symbol,
        "as_of": inp.as_of,
        "execution": False,
        "archetype": profile["archetype"] if profile else "unknown",
        "status": "missing",
        "quality_pass": False,
        "base_eps": None,
        "v_mid": None,
        "buy": None,
        "fair": None,
        "sell": None,
        "multiple": None,
        "k_cash": None,
        "k_moat": profile.get("k_moat", 1.40) if profile else 1.40,
        "duration_years": None,
        "implied_g5": None,
        "price": float(price) if _finite_pos(price) else None,
        "zone": "unpriced",
        "dist_buy_hi": None,
        "upside_fair_mid": None,
        "cape_rank": inp.cape_rank,
        "notes": [],
    }
    if not profile or profile["archetype"] == "missing":
        base_out["notes"].append((profile or {}).get("note", "未配置行业原型或资料不足"))
        return base_out

    arch = profile["archetype"]
    k_moat = float(profile.get("k_moat", 1.40))
    fcf_exempt = bool(profile.get("fcf_exempt", False))

    # Derive fcf_conversion when missing
    conv = inp.fcf_conversion
    if conv is None and _finite(inp.fcf_per_share) and _finite_pos(inp.eps_ttm):
        conv = float(inp.fcf_per_share) / float(inp.eps_ttm)
    k_cash = cash_quality_factor(inp.fcf_per_share, conv, fcf_exempt=fcf_exempt)

    v_mid: float | None = None
    base_eps: float | None = None
    mult: float | None = None
    duration: int | None = None
    ig5: float | None = None
    notes: list[str] = []

    if arch == "mature":
        econ = _resolve_econ(profile["econ"], calibration)
        base_eps = _select_base_eps(inp, arch)
        if not _finite_pos(base_eps):
            base_out["notes"].append("缺少正盈利基数")
            return base_out
        yoy = float(inp.revenue_yoy) if _finite(inp.revenue_yoy) else 0.12
        g5 = max(0.08, min(float(profile["g_cap"]), yoy * 0.50))
        mult = dcf_multiple(g5, 5, g5, **econ)
        v_mid = float(base_eps) * mult * k_cash
        duration = 5
        ig5 = implied_growth_5y(price, base_eps, econ)
        notes.append(f"成熟DCF g5={g5:.1%} M={mult:.1f}x k_cash={k_cash:.2f}")

    elif arch == "expansion":
        econ = _resolve_econ(profile["econ"], calibration)
        base_eps = _select_base_eps(inp, arch)
        if not _finite_pos(base_eps):
            base_out["notes"].append("缺少正盈利基数")
            return base_out
        opm = float(inp.operating_margin) if _finite(inp.operating_margin) else 0.0
        yoy = float(inp.revenue_yoy) if _finite(inp.revenue_yoy) else 0.15
        low_margin = profile["econ"] is LOWM_ECON or opm < 0.12
        eff_econ = _resolve_econ(LOWM_ECON, calibration) if low_margin else econ

        # 4-pillar duration gate: d_hot=2 requires margin, growth, positive FCF & conversion >= 0.50
        cash_ok = (
            _finite_pos(inp.fcf_per_share)
            and (_finite(conv) and float(conv) >= 0.50)
        )
        corroborated = bool(inp.demand_confirmed or inp.breadth_positive)
        if not low_margin and opm >= 0.15 and yoy >= 0.20 and cash_ok and corroborated:
            duration = 2
        else:
            duration = 1
        g_cap = 0.15 if low_margin else float(profile["g_cap"])
        g_hot = max(0.12, min(g_cap, yoy * 0.45))
        g_norm = 0.06 if low_margin else 0.10
        mult = dcf_multiple(g_hot, duration, g_norm, **eff_econ)
        v_mid = float(base_eps) * mult * k_cash
        ig5 = implied_growth_5y(price, base_eps, eff_econ)
        notes.append(
            f"扩产DCF d={duration}y g={g_hot:.1%} M={mult:.1f}x k_cash={k_cash:.2f}"
        )

    elif arch == "cyclical":
        mid_opm = float(profile["mid_opm"])
        m_norm = float(profile["m_norm"])
        c_mult = float(profile["cycle_mult"])

        # Mid-cycle normalized earnings from revenue * mid_opm * (1 - TAX)
        e_norm: float | None = None
        if _finite_pos(inp.revenue_per_share):
            e_norm = float(inp.revenue_per_share) * mid_opm * (1.0 - TAX_RATE)
        elif _finite_pos(inp.op_eps_run) and _finite_pos(inp.operating_margin):
            e_norm = float(inp.op_eps_run) * (mid_opm / float(inp.operating_margin))

        # Run-rate earnings
        e_run_parts = [x for x in (inp.eps_ttm, inp.eps_fwd) if _finite_pos(x)]
        e_run = sum(e_run_parts) / len(e_run_parts) if e_run_parts else None

        candidates: list[float] = []
        if _finite_pos(e_run):
            candidates.append(float(e_run) * c_mult)
        if _finite_pos(e_norm):
            # In a cyclical trough (no positive run-rate EPS), discount mid-cycle anchor by 20%
            trough_discount = 0.80 if not _finite_pos(e_run) else 1.00
            candidates.append(float(e_norm) * m_norm * trough_discount)

        if not candidates:
            base_out["notes"].append("周期盈利与归一化营收均缺失")
            return base_out

        v_raw = min(candidates)
        v_mid = v_raw * k_cash
        base_eps = e_norm or e_run
        mult = v_mid / float(base_eps) if _finite_pos(base_eps) else None
        notes.append(
            f"周期双锚取低: v_raw={v_raw:.1f} k_cash={k_cash:.2f}"
        )

    elif arch == "utility":
        base_eps = _select_base_eps(inp, arch)
        if not _finite_pos(base_eps):
            base_out["notes"].append("缺少公用事业前瞻/已报盈利")
            return base_out
        mult = float(profile["mult"])
        v_mid = float(base_eps) * mult * k_cash
        notes.append(f"公用/基建锚 {mult:.0f}x k_cash={k_cash:.2f}")

    elif arch == "special":
        base_eps = _select_base_eps(inp, arch)
        if not _finite_pos(base_eps):
            base_out["notes"].append(profile.get("note", "特殊情景缺正盈利基数"))
            return base_out
        mult = float(profile["mult"])
        v_mid = float(base_eps) * mult * min(k_cash, 0.90)
        notes.append(profile.get("note", "单项情景参考"))

    if not _finite_pos(v_mid):
        return base_out

    grid = six_point_grid(v_mid, k_moat=k_moat, buy_discount=buy_discount)
    opm_ok = (
        arch in ("utility", "cyclical")
        or (inp.operating_margin is None)
        or (float(inp.operating_margin) >= 0.12)
    )
    fcf_ok = fcf_exempt or (_finite_pos(inp.fcf_per_share))
    quality_pass = bool(arch in ("mature", "expansion", "cyclical", "utility") and opm_ok and fcf_ok)
    status = "scenario" if arch == "special" else "ok"

    zone = classify_price(price, grid)
    dist_buy_hi = (
        round((float(price) - grid["buy"][1]) / float(price), 4)
        if _finite_pos(price)
        else None
    )
    upside_mid = (
        round(v_mid / float(price) - 1.0, 4)
        if _finite_pos(price)
        else None
    )

    return {
        **base_out,
        "status": status,
        "quality_pass": quality_pass,
        "base_eps": round(float(base_eps), 3) if _finite_pos(base_eps) else None,
        "v_mid": round(float(v_mid), 2),
        "buy": grid["buy"],
        "fair": grid["fair"],
        "sell": grid["sell"],
        "multiple": round(float(mult), 2) if _finite_pos(mult) else None,
        "k_cash": k_cash,
        "duration_years": duration,
        "implied_g5": ig5,
        "zone": zone,
        "dist_buy_hi": dist_buy_hi,
        "upside_fair_mid": upside_mid,
        "notes": notes,
    }


def allocate_month(
    valuations: dict[str, dict[str, Any]],
    *,
    max_weight: float = 0.15,
    spy_bear: bool = False,
) -> dict[str, dict[str, float]]:
    """Compute monthly portfolio weights under two transparent Z-Hybrid policies.

    - z_tilt: 100% invested valuation-tilt portfolio (pure stock-selection test).
    - z_cash: Dynamic cash discipline (trim above sell zone + bear-trend reserve,
      while preserving full conviction on quality stocks inside the 50% buy zone).
    """
    symbols = sorted(valuations)
    if not symbols:
        return {"z_tilt": {}, "z_cash": {}}

    # 1. Raw relative valuation tilt multipliers
    tilt_scores: dict[str, float] = {}
    for s in symbols:
        v = valuations[s]
        zone = v.get("zone", "unpriced")
        q = bool(v.get("quality_pass"))
        if v.get("status") != "ok" or not v.get("fair"):
            tilt_scores[s] = 0.50
        elif not q:
            # Never overweight a value trap (negative FCF or collapsing margins)
            tilt_scores[s] = 0.50 if zone != "sell_zone" else 0.30
        elif zone == "buy_zone":
            tilt_scores[s] = 1.50
        elif zone == "undervalued":
            tilt_scores[s] = 1.25
        elif zone == "fair":
            tilt_scores[s] = 1.00
        elif zone == "overvalued":
            tilt_scores[s] = 0.75
        else:  # sell_zone
            tilt_scores[s] = 0.45

    # Normalize z_tilt to 1.0 with iterative single-stock cap
    z_tilt = _capped_normalize(tilt_scores, total=1.0, cap=max_weight)

    # 2. z_cash: apply per-stock sell-zone trim and macro bear-trend gate without
    # recycling withheld cash into overvalued names.
    z_cash: dict[str, float] = {}
    for s in symbols:
        v = valuations[s]
        w = z_tilt[s]
        zone = v.get("zone", "unpriced")
        price = v.get("price")
        sell = v.get("sell")
        q = bool(v.get("quality_pass"))

        # Trim euphoria above sell_low / sell_high into cash
        if sell and _finite_pos(price):
            if float(price) >= sell[1]:
                w *= 0.45
            elif float(price) >= sell[0]:
                w *= 0.65

        # Macro bear-market reserve (SPY < 200d SMA), exempting quality stocks in 5-折 buy zone
        if spy_bear and not (q and zone == "buy_zone"):
            w *= 0.70

        z_cash[s] = w

    return {"z_tilt": z_tilt, "z_cash": z_cash}


def _capped_normalize(
    raw: dict[str, float], *, total: float, cap: float
) -> dict[str, float]:
    """Proportional normalization with iterative upper-bound cap."""
    n = len(raw)
    if n == 0:
        return {}
    eff_cap = max(cap, total / n + 1e-12)
    weights = {s: max(0.0, float(v)) for s, v in raw.items()}
    s_sum = sum(weights.values())
    if s_sum <= 0:
        return {s: total / n for s in raw}
    weights = {s: v * total / s_sum for s, v in weights.items()}
    for _ in range(n + 2):
        over = {s for s, w in weights.items() if w > eff_cap + 1e-12}
        if not over:
            break
        fixed = eff_cap * len(over)
        rem_total = max(0.0, total - fixed)
        under = [s for s in weights if s not in over]
        u_sum = sum(weights[s] for s in under)
        for s in over:
            weights[s] = eff_cap
        if under and u_sum > 0:
            for s in under:
                weights[s] = weights[s] * rem_total / u_sum
    return weights
