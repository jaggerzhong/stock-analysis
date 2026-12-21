"""Point-in-time 2022–2026 backtest & event study for the standalone Z-Hybrid model.

Uses the frozen split-aligned SEC panel (harness/data/valuation-lab/panel.json) and
daily forward-adjusted OHLCV tapes. Signals form strictly on month-end closes using
filings disclosed before as_of, and execute at the next trading day's open.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from bisect import bisect_left
from calendar import monthrange
from datetime import date
from pathlib import Path
from statistics import mean, median
from typing import Any

from analysis.z_hybrid import FundamentalInput, allocate_month, evaluate
from harness.quarterly_history import _cash, _filings, _pair, _previous
from harness.sector_history import ISSUERS

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PANEL = ROOT / "harness/data/valuation-lab/panel.json"
DEFAULT_BASELINE = ROOT / "references/v211-baseline.json"
DEFAULT_GUIDES = ROOT / "references/v2-historical-guides.json"

BEGIN = "2021-12-31"
CUT = "2024-12-31"
END = "2026-11-30"
SPY = "SPY.US"

CASES: dict[str, set[str]] = {
    "no_sndk": {"SNDK.US"},
    "full": set(),
    "no_leaders": {"SNDK.US", "NVDA.US", "SMCI.US"},
}


def _finite_pos(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def _extract_quarter_series(cache: Path, symbol: str) -> list[dict[str, Any]]:
    """Build point-in-time single-quarter records from SEC companyfacts.

    Each record is keyed by (end, filed) and strictly uses only filings with
    filed <= record['filed'] to reconstruct Q4 = FY - 9M and single-quarter FCF.
    """
    cfg = ISSUERS.get(symbol) or {}
    if not cfg.get("ciks") or cfg.get("exclude_facts"):
        return []
    try:
        filings = _filings(cache, symbol)
    except FileNotFoundError:
        return []
    out: list[dict[str, Any]] = []
    by_end: dict[str, dict[str, Any]] = {}
    for doc in filings:
        by_end[doc["end"]] = doc
        sources = {doc["accession"]: doc}
        try:
            q = _pair(doc, by_end, sources)
        except ValueError:
            continue
        prev = None
        try:
            prev = _previous(doc, by_end, q["start"])
        except ValueError:
            prev = None
        cash_res = {"cfo": None, "capex": None, "fcf": None, "cash_gaps": []}
        _cash(symbol, doc, prev, cash_res)
        out.append(
            {
                "end": doc["end"],
                "filed": doc["filed"],
                "start": q["start"],
                "revenue": q["revenue"],
                "operating_income": q["operating_income"],
                "revenue_yoy": q["revenue_yoy"],
                "margin": q["margin"],
                "fcf": cash_res["fcf"],
            }
        )
    return out


def _quarterly_ttm_at(
    q_records: list[dict[str, Any]], as_of: str
) -> dict[str, Any] | None:
    """Strictly point-in-time 4-quarter TTM & latest-quarter run-rate at as_of."""
    if not q_records:
        return None
    # Keep latest revision for each quarter end strictly filed before as_of
    by_end: dict[str, dict[str, Any]] = {}
    for rec in q_records:
        if rec["filed"] < as_of:
            by_end[rec["end"]] = rec
    if not by_end:
        return None
    ordered = [by_end[k] for k in sorted(by_end)]
    latest = ordered[-1]
    if (date.fromisoformat(as_of) - date.fromisoformat(latest["end"])).days > 180:
        return None
    # Take up to 4 most recent consecutive quarters (~80-105d spacing)
    window = [latest]
    for prev in reversed(ordered[:-1]):
        gap = (date.fromisoformat(window[-1]["end"]) - date.fromisoformat(prev["end"])).days
        if 75 <= gap <= 108:
            window.append(prev)
            if len(window) == 4:
                break
        elif gap > 108:
            break
    if len(window) < 4:
        return None
    ttm_rev = sum(q["revenue"] for q in window)
    ttm_op = sum(q["operating_income"] for q in window)
    fcfs = [q["fcf"] for q in window if q["fcf"] is not None]
    ttm_fcf = sum(fcfs) if len(fcfs) == 4 else (sum(fcfs) * 4.0 / len(fcfs) if len(fcfs) >= 2 else None)
    pos_yoy = sum(1 for q in window if (q.get("revenue_yoy") or 0) > 0)
    return {
        "end": latest["end"],
        "filed": latest["filed"],
        "ttm_rev": ttm_rev,
        "ttm_op": ttm_op,
        "ttm_fcf": ttm_fcf,
        "q_rev": latest["revenue"],
        "q_op": latest["operating_income"],
        "q_rev_yoy": latest["revenue_yoy"],
        "q_margin": latest["margin"],
        "breadth_positive": pos_yoy >= 3 and ttm_op > 0,
    }


def _build_fundamental_input(
    row: dict[str, Any],
    guides: list[dict[str, Any]],
    q_records: list[dict[str, Any]] | None = None,
) -> FundamentalInput:
    """Construct strictly point-in-time FundamentalInput from SEC quarterly TTM + 10-K."""
    symbol = row["symbol"]
    as_of = row["day"]
    # Defensive PIT filter: retain only years strictly filed before as_of
    years = sorted(
        (y for y in (row.get("years") or []) if (y.get("filed") or "") < as_of),
        key=lambda y: y["end"],
    )
    if not years:
        return FundamentalInput(symbol=symbol, as_of=as_of)

    latest = years[-1]
    prev = years[-2] if len(years) >= 2 else None
    shares = latest.get("shares")
    eps_ttm = latest.get("eps")
    fcf = latest.get("fcf")
    rev = latest.get("revenue")
    op_inc = latest.get("operating_income")

    rev_yoy: float | None = None
    if prev and _finite_pos(rev) and _finite_pos(prev.get("revenue")):
        rev_yoy = rev / prev["revenue"] - 1.0

    # Check multi-year operating breadth (positive sales & operating margin stability)
    breadth = False
    if len(years) >= 3:
        revs = [y.get("revenue") for y in years[-3:]]
        ops = [y.get("operating_income") for y in years[-3:]]
        if all(_finite_pos(x) for x in revs) and all(
            x is not None and x > 0 for x in ops
        ):
            breadth = revs[-1] > revs[-2] > revs[-3]

    # Overlay strictly point-in-time quarterly TTM (eliminates 10-K reporting lag)
    op_eps: float | None = None
    q_ttm = _quarterly_ttm_at(q_records or [], as_of)
    if q_ttm and _finite_pos(shares) and q_ttm["end"] >= latest["end"]:
        rev = q_ttm["ttm_rev"]
        op_inc = q_ttm["ttm_op"]
        if q_ttm["ttm_fcf"] is not None:
            fcf = q_ttm["ttm_fcf"]
        # Operating after-tax TTM EPS (20% normalized tax) & latest-quarter run-rate
        ttm_op_eps = op_inc * 0.80 / shares
        eps_ttm = ttm_op_eps if op_inc > 0 else eps_ttm
        if q_ttm["q_op"] > 0:
            op_eps = 4.0 * q_ttm["q_op"] * 0.80 / shares
        if q_ttm["q_rev_yoy"] is not None:
            rev_yoy = q_ttm["q_rev_yoy"]
        breadth = bool(q_ttm["breadth_positive"])

    fcf_sh = (fcf / shares) if (fcf is not None and _finite_pos(shares)) else None
    rev_sh = (rev / shares) if (_finite_pos(rev) and _finite_pos(shares)) else None
    opm = (op_inc / rev) if (op_inc is not None and _finite_pos(rev)) else None
    if op_eps is None and op_inc is not None and op_inc > 0 and _finite_pos(shares):
        op_eps = op_inc * 0.80 / shares

    # Optional point-in-time guidance supplement (strictly published < as_of, within 120d)
    eps_fwd: float | None = None
    demand_confirmed = False
    asof_d = date.fromisoformat(as_of)
    valid_guides = [
        g
        for g in guides
        if g.get("symbol") == symbol
        and (g.get("published") or "") < as_of
        and 0 < (asof_d - date.fromisoformat(g["published"])).days <= 120
    ]
    if valid_guides:
        g = max(valid_guides, key=lambda x: x["published"])
        demand_confirmed = True
        if g.get("eps") and len(g["eps"]) == 2:
            eps_fwd = 4.0 * sum(g["eps"]) / 2.0
        elif g.get("adjusted_fy") and len(g["adjusted_fy"]) == 2:
            eps_fwd = sum(g["adjusted_fy"]) / 2.0
        elif g.get("sales") and g.get("gross") and g.get("gaap_opex") and _finite_pos(shares):
            q_sales = sum(g["sales"]) / 2.0 * 1e6
            gm = sum(g["gross"]) / 2.0
            opex = sum(g["gaap_opex"]) / 2.0 * 1e6
            tax = float(g.get("tax", 0.20))
            q_ni = (q_sales * gm - opex) * (1.0 - tax)
            if q_ni > 0:
                eps_fwd = 4.0 * q_ni / shares
    elif op_eps is not None and _finite_pos(eps_ttm) and op_eps > float(eps_ttm):
        # When quarterly run-rate accelerates above TTM (e.g. AI ramp), reflect run-rate as forward proxy
        eps_fwd = op_eps

    conv: float | None = None
    if fcf_sh is not None and op_eps and op_eps > 0:
        conv = fcf_sh / op_eps
    elif fcf_sh is not None and _finite_pos(eps_ttm):
        conv = fcf_sh / float(eps_ttm)

    return FundamentalInput(
        symbol=symbol,
        as_of=as_of,
        eps_ttm=eps_ttm,
        eps_fwd=eps_fwd,
        op_eps_run=op_eps,
        fcf_per_share=fcf_sh,
        revenue_per_share=rev_sh,
        revenue_yoy=rev_yoy,
        operating_margin=opm,
        fcf_conversion=conv,
        demand_confirmed=demand_confirmed,
        breadth_positive=breadth,
    )


def _spy_bear(tapes: dict[str, dict[str, list[float]]], as_of: str) -> bool:
    """Return True if SPY close on/before as_of is strictly below its 200-day SMA."""
    spy = tapes.get(SPY, {})
    days = [d for d in sorted(spy) if d <= as_of]
    if len(days) < 200:
        return False
    closes = [spy[d][1] for d in days[-200:]]
    return closes[-1] < (sum(closes) / 200.0)


def _simulate_daily(
    plans: list[dict[str, Any]],
    tapes: dict[str, dict[str, list[float]]],
    end: str,
    fee: float,
    model_names: tuple[str, ...],
) -> tuple[dict[str, dict[str, float]], list[dict[str, Any]]]:
    """Simulate daily NAV with next-trading-day open execution and zero-interest cash."""
    sessions = sorted(d for d in tapes[SPY] if plans[0]["entry"] <= d <= end)
    by_entry = {p["entry"]: p for p in plans}

    nav_rows: list[dict[str, Any]] = []
    state: dict[str, dict[str, Any]] = {}
    for m in model_names:
        state[m] = {
            "cash": 1.0,
            "shares": {},
            "peak": 1.0,
            "mdd": 0.0,
            "gross_turnover": 0.0,
            "cash_sum": 0.0,
            "rebal_count": 0,
            "navs": [],
        }

    for day in sessions:
        plan = by_entry.get(day)
        row_out: dict[str, Any] = {"day": day}
        for m in model_names:
            st = state[m]
            # Execute rebalance at open of entry day
            if plan is not None:
                targets = plan["weights"][m]
                # Mark current portfolio at open prices
                equity_open = 0.0
                for s, qty in list(st["shares"].items()):
                    px_open = _price_at(tapes, s, day, 0)
                    equity_open += qty * px_open
                total_open = st["cash"] + equity_open

                # Desired dollar values
                desired = {s: total_open * w for s, w in targets.items() if w > 0}
                all_syms = set(st["shares"]) | set(desired)
                turnover = 0.0
                new_shares: dict[str, float] = {}
                cash = st["cash"]
                # First sell / trim, then buy
                for s in sorted(all_syms):
                    px_open = _price_at(tapes, s, day, 0)
                    cur_val = st["shares"].get(s, 0.0) * px_open
                    tgt_val = desired.get(s, 0.0)
                    diff = tgt_val - cur_val
                    if abs(diff) <= 1e-12:
                        if tgt_val > 0:
                            new_shares[s] = st["shares"].get(s, 0.0)
                        continue
                    turnover += abs(diff) / total_open if total_open > 0 else 0.0
                    if diff < 0:
                        proceeds = (-diff) * (1.0 - fee)
                        cash += proceeds
                        if tgt_val > 0:
                            new_shares[s] = tgt_val / px_open
                    else:
                        # Buy later after all sells
                        pass
                # Now execute buys (scale proportionally if fee slightly exceeds cash)
                buys = {}
                buy_need = 0.0
                for s in sorted(all_syms):
                    px_open = _price_at(tapes, s, day, 0)
                    cur_val = st["shares"].get(s, 0.0) * px_open
                    tgt_val = desired.get(s, 0.0)
                    if tgt_val > cur_val + 1e-12:
                        need = (tgt_val - cur_val) * (1.0 + fee)
                        buys[s] = (cur_val, tgt_val - cur_val, px_open)
                        buy_need += need
                scale = min(1.0, cash / buy_need) if buy_need > 0 else 1.0
                for s, (cur_val, delta, px_open) in buys.items():
                    spent_net = delta * scale
                    cash -= spent_net * (1.0 + fee)
                    new_shares[s] = (cur_val + spent_net) / px_open

                st["cash"] = max(0.0, cash)
                st["shares"] = new_shares
                st["gross_turnover"] += turnover
                st["cash_sum"] += st["cash"] / total_open if total_open > 0 else 0.0
                st["rebal_count"] += 1

            # Mark-to-market at daily close
            nav = st["cash"]
            for s, qty in st["shares"].items():
                nav += qty * _price_at(tapes, s, day, 1)
            st["peak"] = max(st["peak"], nav)
            st["mdd"] = min(st["mdd"], nav / st["peak"] - 1.0)
            st["navs"].append(nav)
            row_out[m] = round(nav, 8)
        nav_rows.append(row_out)

    years = len(sessions) / 252.0
    stats: dict[str, dict[str, float]] = {}
    for m in model_names:
        st = state[m]
        navs = st["navs"]
        final = navs[-1]
        cagr = final ** (1.0 / years) - 1.0 if years > 0 else 0.0
        rets = [navs[i] / navs[i - 1] - 1.0 for i in range(1, len(navs))]
        vol = (
            math.sqrt(sum((x - mean(rets)) ** 2 for x in rets) / max(1, len(rets) - 1))
            * math.sqrt(252.0)
            if len(rets) > 1
            else 0.0
        )
        sharpe = cagr / vol if vol > 0 else 0.0
        calmar = cagr / abs(st["mdd"]) if st["mdd"] < 0 else 0.0
        stats[m] = {
            "final": round(final, 6),
            "total": round(final - 1.0, 6),
            "cagr": round(cagr, 6),
            "mdd": round(st["mdd"], 6),
            "vol": round(vol, 6),
            "sharpe": round(sharpe, 4),
            "calmar": round(calmar, 4),
            "avg_cash": round(st["cash_sum"] / max(1, st["rebal_count"]), 4),
            "annual_turnover": round(st["gross_turnover"] / years, 4) if years > 0 else 0.0,
        }
    return stats, nav_rows


def _price_at(
    tapes: dict[str, dict[str, list[float]]], symbol: str, day: str, idx: int
) -> float:
    series = tapes[symbol]
    if day in series:
        return series[day][idx]
    # Fallback to most recent prior trading day if a symbol had a holiday/halt
    prior = [d for d in series if d <= day]
    if not prior:
        raise KeyError(f"No price for {symbol} on or before {day}")
    return series[max(prior)][idx]


def _bootstrap_spread(
    nav_rows: list[dict[str, Any]],
    cand: str,
    bench: str,
    *,
    block_days: int = 63,
    draws: int = 2000,
    seed: int = 42,
) -> dict[str, Any]:
    """3-month block paired bootstrap for CAGR spread + full-year win rate."""
    # Annual win rates
    by_year: dict[str, list[dict[str, Any]]] = {}
    for r in nav_rows:
        by_year.setdefault(r["day"][:4], []).append(r)
    annual = {}
    wins = 0
    for yr, rows in sorted(by_year.items()):
        c_ret = rows[-1][cand] / rows[0][cand] - 1.0
        b_ret = rows[-1][bench] / rows[0][bench] - 1.0
        annual[yr] = {"cand": round(c_ret, 4), "bench": round(b_ret, 4), "diff": round(c_ret - b_ret, 4)}
        if c_ret > b_ret:
            wins += 1

    # Daily log-return blocks
    c_lr = [
        math.log(nav_rows[i][cand] / nav_rows[i - 1][cand])
        for i in range(1, len(nav_rows))
    ]
    b_lr = [
        math.log(nav_rows[i][bench] / nav_rows[i - 1][bench])
        for i in range(1, len(nav_rows))
    ]
    n = len(c_lr)
    rng = random.Random(seed)
    n_blocks = max(1, (n + block_days - 1) // block_days)
    diffs = []
    for _ in range(draws):
        cs, bs, count = 0.0, 0.0, 0
        for _ in range(n_blocks):
            start = rng.randrange(0, max(1, n - block_days + 1))
            end_i = min(n, start + block_days)
            take = min(end_i - start, n - count)
            cs += sum(c_lr[start : start + take])
            bs += sum(b_lr[start : start + take])
            count += take
            if count >= n:
                break
        yrs = count / 252.0
        diffs.append(math.exp(cs / yrs) - math.exp(bs / yrs))
    diffs.sort()
    return {
        "annual": annual,
        "year_win_rate": round(wins / max(1, len(annual)), 4),
        "p05": round(diffs[int(0.05 * draws)], 4),
        "p50": round(diffs[int(0.50 * draws)], 4),
        "p95": round(diffs[int(0.95 * draws)], 4),
    }


def _event_study(
    logs: list[dict[str, Any]],
    tapes: dict[str, dict[str, list[float]]],
    end: str,
    fee: float,
) -> dict[str, Any]:
    """Forward 3/6/12-month non-overlapping event study on buy_zone, undervalued, sell_zone."""
    sessions = sorted(d for d in tapes[SPY] if d <= end)
    buckets = {
        "buy_zone_quality": lambda r: r["quality_pass"] and r["zone"] == "buy_zone",
        "below_fair_quality": lambda r: r["quality_pass"] and r["zone"] in ("buy_zone", "undervalued"),
        "sell_zone": lambda r: r["zone"] == "sell_zone",
    }
    out: dict[str, Any] = {}
    for bname, pred in buckets.items():
        matched = sorted((r for r in logs if pred(r)), key=lambda x: (x["entry"], x["symbol"]))
        horizons: dict[str, Any] = {}
        for months in (3, 6, 12):
            completed = []
            last_exit: dict[str, str] = {}
            for r in matched:
                s, entry = r["symbol"], r["entry"]
                if entry <= last_exit.get(s, ""):
                    continue
                d = date.fromisoformat(entry)
                yr, m0 = divmod(d.year * 12 + d.month - 1 + months, 12)
                m = m0 + 1
                target = date(yr, m, min(d.day, monthrange(yr, m)[1])).isoformat()
                j = bisect_left(sessions, target)
                if j >= len(sessions):
                    continue
                i0 = bisect_left(sessions, entry)
                days = sessions[i0 : j + 1]
                if not days or days[0] != entry:
                    continue
                start_px = _price_at(tapes, s, entry, 0) * (1.0 + fee)
                spy_start = _price_at(tapes, SPY, entry, 0) * (1.0 + fee)
                peak, mdd = 1.0, 0.0
                for day in days:
                    px = _price_at(tapes, s, day, 1) * (1.0 - fee if day == days[-1] else 1.0)
                    nav = px / start_px
                    peak = max(peak, nav)
                    mdd = min(mdd, nav / peak - 1.0)
                ret = nav - 1.0
                spy_ret = (_price_at(tapes, SPY, days[-1], 1) * (1.0 - fee)) / spy_start - 1.0
                last_exit[s] = days[-1]
                completed.append(
                    {
                        "symbol": s,
                        "entry": entry,
                        "exit": days[-1],
                        "ret": ret,
                        "spy": spy_ret,
                        "excess": ret - spy_ret,
                        "mdd": mdd,
                    }
                )
            if completed:
                horizons[f"{months}m"] = {
                    "n": len(completed),
                    "issuers": len({x["symbol"] for x in completed}),
                    "win_rate_vs_spy": round(
                        sum(x["excess"] > 0 for x in completed) / len(completed), 4
                    ),
                    "pos_rate": round(
                        sum(x["ret"] > 0 for x in completed) / len(completed), 4
                    ),
                    "median_ret": round(median(x["ret"] for x in completed), 4),
                    "mean_ret": round(mean(x["ret"] for x in completed), 4),
                    "median_excess": round(median(x["excess"] for x in completed), 4),
                    "median_mdd": round(median(x["mdd"] for x in completed), 4),
                    "worst_mdd": round(min(x["mdd"] for x in completed), 4),
                }
            else:
                horizons[f"{months}m"] = {"n": 0}
        out[bname] = horizons
    return out


def run_replay(
    panel_path: Path,
    tapes_path: Path,
    *,
    guides_path: Path = DEFAULT_GUIDES,
    sec_cache: Path | None = None,
    calibration: str = "default",
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute full 2022–2026 Z-Hybrid point-in-time backtest & benchmark comparison."""
    panel_rows = json.loads(panel_path.read_text(encoding="utf-8"))["rows"]
    tapes = json.loads(tapes_path.read_text(encoding="utf-8"))
    guides = json.loads(guides_path.read_text(encoding="utf-8")) if guides_path.exists() else []
    sessions = sorted(tapes[SPY])

    # Pre-load quarterly SEC series when sec_cache is provided
    q_store: dict[str, list[dict[str, Any]]] = {}
    if sec_cache is not None and sec_cache.exists():
        for s in sorted({r["symbol"] for r in panel_rows}):
            q_store[s] = _extract_quarter_series(sec_cache, s)

    # Index panel rows by month-end asof within [BEGIN, END)
    by_month: dict[str, dict[str, dict[str, Any]]] = {}
    for r in panel_rows:
        d = r["day"]
        if BEGIN <= d < END:
            by_month.setdefault(d, {})[r["symbol"]] = r

    months = sorted(by_month)
    # Pre-evaluate every (month, symbol) once — strictly PIT
    evaluated: dict[str, dict[str, dict[str, Any]]] = {}
    for d in months:
        evaluated[d] = {}
        for s, row in sorted(by_month[d].items()):
            if s not in tapes or not any(td <= d for td in tapes[s]):
                continue
            inp = _build_fundamental_input(row, guides, q_store.get(s))
            evaluated[d][s] = evaluate(inp, price=row["price"], calibration=calibration)

    # Build monthly plans per pool case
    plans_by_case: dict[str, list[dict[str, Any]]] = {}
    logs_by_case: dict[str, list[dict[str, Any]]] = {}
    for case, drop in CASES.items():
        plans_by_case[case] = []
        logs_by_case[case] = []
        for d in months:
            j = bisect_left(sessions, d)
            # Entry is strictly the next trading day after month-end signal d
            entry_idx = j + 1 if (j < len(sessions) and sessions[j] == d) else j
            if entry_idx >= len(sessions):
                continue
            entry = sessions[entry_idx]
            if entry > END:
                continue
            pool_vals = {
                s: v for s, v in evaluated[d].items() if s not in drop and s in tapes
            }
            if not pool_vals:
                continue
            spy_bear = _spy_bear(tapes, d)
            alloc = allocate_month(pool_vals, max_weight=0.15, spy_bear=spy_bear)
            n = len(pool_vals)
            ew = {s: 1.0 / n for s in sorted(pool_vals)}
            z_cash_gross = sum(alloc["z_cash"].values())
            matched_ew = {s: z_cash_gross / n for s in sorted(pool_vals)}
            plans_by_case[case].append(
                {
                    "asof": d,
                    "entry": entry,
                    "spy_bear": spy_bear,
                    "pool": sorted(pool_vals),
                    "weights": {
                        "watchlist_ew": ew,
                        "z_tilt": alloc["z_tilt"],
                        "z_cash": alloc["z_cash"],
                        "matched_cash_ew": matched_ew,
                    },
                }
            )
            for s, v in sorted(pool_vals.items()):
                logs_by_case[case].append(
                    {
                        "asof": d,
                        "entry": entry,
                        "symbol": s,
                        "price": v["price"],
                        "v_mid": v["v_mid"],
                        "zone": v["zone"],
                        "status": v["status"],
                        "quality_pass": v["quality_pass"],
                        "w_ew": ew[s],
                        "w_z_tilt": alloc["z_tilt"][s],
                        "w_z_cash": alloc["z_cash"][s],
                    }
                )

    models = ("watchlist_ew", "z_tilt", "z_cash", "matched_cash_ew")
    scenarios = (
        ("no_sndk", plans_by_case["no_sndk"], END, 5),
        ("full", plans_by_case["full"], END, 5),
        ("no_leaders", plans_by_case["no_leaders"], END, 5),
        ("no_sndk_20bp", plans_by_case["no_sndk"], END, 20),
        ("no_sndk_early", [p for p in plans_by_case["no_sndk"] if p["asof"] < CUT], CUT, 5),
        ("no_sndk_late", [p for p in plans_by_case["no_sndk"] if p["asof"] >= CUT], END, 5),
    )

    tests: dict[str, Any] = {}
    stability: dict[str, Any] = {}
    for key, plans, end_d, bp in scenarios:
        stats, nav = _simulate_daily(plans, tapes, end_d, bp / 10000.0, models)
        tests[key] = {
            "start": nav[0]["day"],
            "end": nav[-1]["day"],
            "trading_days": len(nav),
            "months": len(plans),
            "fee_bp": bp,
            "models": stats,
        }
        if key in ("no_sndk", "full"):
            stability[key] = {
                "z_tilt_vs_ew": _bootstrap_spread(nav, "z_tilt", "watchlist_ew"),
                "z_cash_vs_ew": _bootstrap_spread(nav, "z_cash", "watchlist_ew"),
                "z_cash_vs_matched_ew": _bootstrap_spread(nav, "z_cash", "matched_cash_ew"),
            }
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            with (out_dir / f"nav_{key}.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["day", *models])
                w.writeheader()
                w.writerows(nav)

    events = {
        case: _event_study(logs_by_case[case], tapes, END, 0.0005)
        for case in ("no_sndk", "full")
    }
    baseline_ref = (
        json.loads(DEFAULT_BASELINE.read_text(encoding="utf-8")).get("reference_metrics")
        if DEFAULT_BASELINE.exists()
        else None
    )

    result = {
        "version": f"z-hybrid-1.0-{calibration}",
        "calibration": calibration,
        "quarterly_ttm": bool(q_store),
        "execution": False,
        "tests": tests,
        "stability": stability,
        "events": events,
        "v211_reference_no_sndk": baseline_ref,
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "results.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--tapes", type=Path, required=True)
    parser.add_argument("--sec-cache", type=Path)
    parser.add_argument(
        "--calibration",
        choices=("default", "z_authentic", "z_prudent"),
        default="default",
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    res = run_replay(
        args.panel,
        args.tapes,
        sec_cache=args.sec_cache,
        calibration=args.calibration,
        out_dir=args.out,
    )
    for key, t in res["tests"].items():
        m = t["models"]
        print(
            f"{key:14s} ({t['start']}..{t['end']}, {t['trading_days']}d) | "
            f"EW {m['watchlist_ew']['cagr']:6.2%}/{m['watchlist_ew']['mdd']:6.2%} | "
            f"Z-Tilt {m['z_tilt']['cagr']:6.2%}/{m['z_tilt']['mdd']:6.2%} | "
            f"Z-Cash {m['z_cash']['cagr']:6.2%}/{m['z_cash']['mdd']:6.2%} (cash {m['z_cash']['avg_cash']:.1%}) | "
            f"MatchEW {m['matched_cash_ew']['cagr']:6.2%}/{m['matched_cash_ew']['mdd']:6.2%}"
        )


if __name__ == "__main__":
    main()
