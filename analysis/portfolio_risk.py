"""Quantitative portfolio risk decomposition, cash reconciliation, and stress testing.

Pure-stdlib covariance, Euler risk contribution, historical VaR/CVaR, and
broker account balance reconciliation designed for ``analysis/analyze.py --portfolio``.
Strictly read-only; never places orders or mutates positions.
"""

from __future__ import annotations

import math
from typing import Any

from analysis.longbridge_data import number, parse_cli_json


def _safe_float(value: Any) -> float | None:
    parsed = number(value)
    return float(parsed) if parsed is not None else None


def reconcile_account_balance(
    portfolio_payload: dict[str, Any] | None,
    assets_payload: list[dict[str, Any]] | dict[str, Any] | None,
    stocks: list[dict[str, Any]],
    options: list[dict[str, Any]],
) -> dict[str, Any]:
    """Reconcile cash, net assets, margin status, and OPRA-unpriced option marks."""
    overview = (portfolio_payload or {}).get("overview") or {}
    if isinstance(assets_payload, list):
        asset_row = assets_payload[0] if assets_payload else {}
    elif isinstance(assets_payload, dict):
        asset_row = assets_payload
    else:
        asset_row = {}

    nav = _safe_float(overview.get("total_asset")) or _safe_float(asset_row.get("net_assets"))
    market_cap = _safe_float(overview.get("market_cap"))
    total_cash = _safe_float(overview.get("total_cash"))
    if total_cash is None:
        total_cash = _safe_float(asset_row.get("total_cash"))

    cash_infos = asset_row.get("cash_infos") or (portfolio_payload or {}).get("cash_balances") or []
    usd_info = next((c for c in cash_infos if c.get("currency") == "USD"), {})
    available_cash = _safe_float(usd_info.get("available_cash")) or _safe_float(usd_info.get("balance"))
    frozen_cash = _safe_float(usd_info.get("frozen_cash")) or 0.0
    settling_cash = _safe_float(usd_info.get("settling_cash")) or 0.0
    withdraw_cash = _safe_float(usd_info.get("withdraw_cash"))

    # Infer unpriced option mark from broker total market_cap when OPRA is unavailable
    priced_stock_mv = sum(
        (s.get("position_details") or {}).get("market_value_usd")
        or (s.get("position_details") or {}).get("market_value")
        or 0.0
        for s in stocks
    )
    unpriced_opts = [o for o in options if o.get("market_value") is None]
    inferred_options: list[dict[str, Any]] = []
    if market_cap is not None and len(unpriced_opts) == 1:
        residual = round(market_cap - priced_stock_mv, 2)
        if residual >= 0:
            opt = unpriced_opts[0]
            qty = _safe_float(opt.get("contracts")) or _safe_float(opt.get("quantity")) or 1.0
            mult = _safe_float(opt.get("multiplier")) or 100.0
            cost_ps = _safe_float(opt.get("cost_price"))
            est_pnl = (
                round(residual - cost_ps * qty * mult, 2)
                if cost_ps is not None
                else None
            )
            opt["inferred_market_value_usd"] = residual
            opt["inferred_mark_per_share"] = round(residual / max(qty * mult, 1.0), 4)
            opt["inferred_pnl_usd"] = est_pnl
            opt["valuation_basis"] = "inferred_from_account_nav"
            inferred_options.append(
                {
                    "symbol": opt.get("symbol"),
                    "inferred_market_value_usd": residual,
                    "inferred_pnl_usd": est_pnl,
                }
            )

    cash_weight = round(total_cash / nav, 4) if (nav and nav > 0 and total_cash is not None) else None
    invested_weight = round(market_cap / nav, 4) if (nav and nav > 0 and market_cap is not None) else None

    return {
        "currency": overview.get("currency") or asset_row.get("currency") or "USD",
        "net_assets_usd": nav,
        "market_cap_usd": market_cap,
        "total_cash_usd": total_cash,
        "available_cash_usd": available_cash,
        "frozen_cash_usd": frozen_cash,
        "settling_cash_usd": settling_cash,
        "withdraw_cash_usd": withdraw_cash,
        "cash_weight": cash_weight,
        "invested_weight": invested_weight,
        "margin_call": _safe_float(overview.get("margin_call")) or _safe_float(asset_row.get("margin_call")) or 0.0,
        "risk_level": asset_row.get("risk_level") or overview.get("risk_level"),
        "buy_power_usd": _safe_float(asset_row.get("buy_power")),
        "leverage_ratio": _safe_float(overview.get("leverage_ratio")) or 0.0,
        "inferred_options": inferred_options,
    }


def _close_returns(bars: list[dict[str, Any]]) -> dict[str, float]:
    by_day: dict[str, float] = {}
    for row in bars:
        ts = str(row.get("time") or row.get("date") or "")[:10]
        close = _safe_float(row.get("close"))
        if len(ts) == 10 and close is not None and close > 0:
            by_day[ts] = close
    dates = sorted(by_day)
    return {
        dates[i]: by_day[dates[i]] / by_day[dates[i - 1]] - 1.0
        for i in range(1, len(dates))
    }


def _window_stats(
    weights: dict[str, float],
    nav_usd: float,
    returns_map: dict[str, dict[str, float]],
    bench_symbol: str,
    window_dates: list[str],
) -> dict[str, Any]:
    n = len(window_dates)
    syms = sorted(weights)
    all_syms = syms + ([bench_symbol] if bench_symbol in returns_map and bench_symbol not in syms else [])
    means = {
        s: sum(returns_map[s][d] for d in window_dates) / n
        for s in all_syms
    }
    cov: dict[tuple[str, str], float] = {}
    denom = max(1, n - 1)
    for a in all_syms:
        for b in all_syms:
            cov[(a, b)] = (
                sum((returns_map[a][d] - means[a]) * (returns_map[b][d] - means[b]) for d in window_dates)
                / denom
            )

    vols = {s: math.sqrt(max(0.0, cov[(s, s)]) * 252.0) for s in all_syms}
    bench_var = cov.get((bench_symbol, bench_symbol), 0.0)
    betas = {
        s: (cov[(s, bench_symbol)] / bench_var) if bench_var > 0 else None
        for s in syms
    }

    p_var = sum(weights[a] * weights[b] * cov[(a, b)] for a in syms for b in syms)
    p_vol = math.sqrt(max(0.0, p_var) * 252.0)
    p_beta = (
        sum(weights[s] * betas[s] for s in syms if betas[s] is not None)
        if all(betas[s] is not None for s in syms)
        else None
    )

    risk_contrib: dict[str, float] = {}
    if p_var > 0:
        for s in syms:
            mc = sum(weights[b] * cov[(s, b)] for b in syms)
            risk_contrib[s] = round((weights[s] * mc) / p_var, 4)
    else:
        risk_contrib = {s: 0.0 for s in syms}

    correlations: dict[str, dict[str, float]] = {}
    for a in syms:
        row: dict[str, float] = {}
        for b in all_syms:
            den = math.sqrt(max(0.0, cov[(a, a)] * cov[(b, b)]))
            row[b] = round(cov[(a, b)] / den, 3) if den > 0 else 0.0
        correlations[a] = row

    p_rets = [sum(weights[s] * returns_map[s][d] for s in syms) for d in window_dates]
    sorted_rets = sorted(p_rets)
    k = max(1, int(0.05 * n))
    var95 = sorted_rets[min(k, n - 1)]
    cvar95 = sum(sorted_rets[:k]) / k
    worst_day = sorted_rets[0]

    eq = pk = 1.0
    mdd = 0.0
    for r in p_rets:
        eq *= 1.0 + r
        if eq > pk:
            pk = eq
        dd = eq / pk - 1.0
        if dd < mdd:
            mdd = dd

    return {
        "trading_days": n,
        "start_date": window_dates[0],
        "end_date": window_dates[-1],
        "portfolio_annualized_vol": round(p_vol, 4),
        "benchmark_annualized_vol": round(vols[bench_symbol], 4) if bench_symbol in vols else None,
        "portfolio_beta": round(p_beta, 3) if p_beta is not None else None,
        "holding_annualized_vol": {s: round(vols[s], 4) for s in syms},
        "holding_beta": {s: round(betas[s], 3) if betas[s] is not None else None for s in syms},
        "capital_weights": {s: round(weights[s], 4) for s in syms},
        "risk_contribution": risk_contrib,
        "correlations": correlations,
        "daily_var_95_pct": round(var95, 4),
        "daily_var_95_usd": round(var95 * nav_usd, 2),
        "daily_cvar_95_pct": round(cvar95, 4),
        "daily_cvar_95_usd": round(cvar95 * nav_usd, 2),
        "worst_day_pct": round(worst_day, 4),
        "worst_day_usd": round(worst_day * nav_usd, 2),
        "static_window_mdd": round(mdd, 4),
    }


def compute_risk_decomposition(
    holdings_usd: dict[str, float],
    nav_usd: float,
    kline_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    benchmark_symbol: str = "SPY.US",
    windows: tuple[int, ...] = (60, 252),
    cash_usd: float | None = None,
) -> dict[str, Any]:
    """Compute multi-window covariance, Euler risk contribution, VaR/CVaR, and stress tests."""
    if not nav_usd or nav_usd <= 0 or not holdings_usd:
        return {"status": "insufficient_holdings", "windows": {}, "warnings": []}

    returns_map: dict[str, dict[str, float]] = {}
    missing_history: list[str] = []
    for sym in list(holdings_usd) + [benchmark_symbol]:
        bars = kline_by_symbol.get(sym) or []
        rets = _close_returns(bars)
        if len(rets) >= 20:
            returns_map[sym] = rets
        elif sym in holdings_usd:
            missing_history.append(sym)

    covered = {s: v for s, v in holdings_usd.items() if s in returns_map and v > 0}
    if not covered:
        return {
            "status": "missing_price_history",
            "missing_history": missing_history,
            "windows": {},
            "warnings": [],
        }

    weights = {s: v / nav_usd for s, v in covered.items()}
    common_sets = [set(returns_map[s]) for s in covered]
    if benchmark_symbol in returns_map:
        common_sets.append(set(returns_map[benchmark_symbol]))
    aligned_dates = sorted(set.intersection(*common_sets)) if common_sets else []
    if len(aligned_dates) < 20:
        return {
            "status": "insufficient_overlap",
            "aligned_days": len(aligned_dates),
            "missing_history": missing_history,
            "windows": {},
            "warnings": [],
        }

    window_results: dict[str, Any] = {}
    for w in windows:
        if len(aligned_dates) >= min(w, 20):
            slice_dates = aligned_dates[-w:] if len(aligned_dates) >= w else aligned_dates
            window_results[f"{w}d"] = _window_stats(
                weights, nav_usd, returns_map, benchmark_symbol, slice_dates
            )

    primary = window_results.get("252d") or window_results.get("60d") or next(iter(window_results.values()))
    warnings: list[str] = []
    for s, wt in weights.items():
        if wt > 0.15:
            warnings.append(f"单一标的超限：{s} 资金占比 {wt*100:.1f}% > 15%")
    for s, rc in (primary.get("risk_contribution") or {}).items():
        if rc > 0.50:
            warnings.append(f"风险极度集中：{s} 贡献全组合 {rc*100:.1f}% 风险方差")
    if cash_usd is not None and nav_usd > 0:
        cash_wt = cash_usd / nav_usd
        if cash_wt < 0.05:
            warnings.append(f"现金低于硬底线：{cash_wt*100:.1f}% < 5%")
        elif cash_wt < 0.20 and (primary.get("portfolio_annualized_vol") or 0) > 0.40:
            warnings.append(f"高波动组合现金偏薄：波动率 {primary['portfolio_annualized_vol']*100:.1f}% 但现金仅 {cash_wt*100:.1f}%")
    if (primary.get("portfolio_beta") or 0) > 1.5:
        warnings.append(f"组合隐含高 Beta 杠杆：对 {benchmark_symbol} Beta = {primary['portfolio_beta']:.2f}")

    # Beta-driven scenario stress table
    betas = primary.get("holding_beta") or {}
    effective_cash = cash_usd if cash_usd is not None else max(0.0, nav_usd - sum(holdings_usd.values()))
    stress_cases = [
        ("大盘温和回调 (-10%)", -0.10),
        ("大盘深度回撤 (-20%)", -0.20),
        ("大盘极端冲击 (-30%)", -0.30),
        ("大盘温和反弹 (+15%)", 0.15),
        ("大盘趋势走牛 (+30%)", 0.30),
    ]
    stress_tests = []
    for label, mkt_shock in stress_cases:
        projected_equity = 0.0
        for s, mv in covered.items():
            beta = betas.get(s) if betas.get(s) is not None else 1.0
            shock = max(-0.90, mkt_shock * beta)
            projected_equity += mv * (1.0 + shock)
        uncovered_mv = sum(v for s, v in holdings_usd.items() if s not in covered)
        proj_nav = projected_equity + uncovered_mv * (1.0 + mkt_shock) + effective_cash
        stress_tests.append(
            {
                "scenario": label,
                "market_shock_pct": round(mkt_shock * 100, 1),
                "projected_nav_usd": round(proj_nav, 2),
                "pnl_usd": round(proj_nav - nav_usd, 2),
                "pnl_pct": round((proj_nav / nav_usd - 1.0) * 100, 1),
            }
        )

    return {
        "status": "ok",
        "benchmark": benchmark_symbol,
        "aligned_days": len(aligned_dates),
        "coverage_weight": round(sum(weights.values()), 4),
        "missing_history": missing_history,
        "windows": window_results,
        "stress_tests": stress_tests,
        "warnings": warnings,
    }


def fetch_broker_account_state(fetcher) -> tuple[dict[str, Any] | None, Any]:
    """Read-only fetch of Longbridge portfolio and assets payloads via CLI."""
    portfolio_payload = None
    assets_payload = None
    try:
        raw_p = fetcher.run_command(["longbridge", "portfolio", "--format", "json"])
        if raw_p:
            portfolio_payload = parse_cli_json(raw_p)
    except (ValueError, OSError):
        portfolio_payload = None
    try:
        raw_a = fetcher.run_command(["longbridge", "assets", "--format", "json"])
        if raw_a:
            assets_payload = parse_cli_json(raw_a)
    except (ValueError, OSError):
        assets_payload = None
    return portfolio_payload, assets_payload
