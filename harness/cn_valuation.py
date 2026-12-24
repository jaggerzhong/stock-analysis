"""A-share (CN) AI watchlist white-box valuation & ongoing tracking pipeline.

Maintained alongside the US/HK workflow without altering US/HK baselines.
Reuses strictly price-independent math from ``analysis.z_hybrid`` and live
regular-session market data from Longbridge CLI (or an offline snapshot JSON
for deterministic replay/testing).

Usage:
    python3 -m harness.cn_valuation close --out harness/data/cn-close/2026-12-23
    python3 -m harness.cn_valuation close --out harness/data/cn-close/2026-12-24 \\
        --previous harness/data/cn-close/2026-12-23
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from analysis.longbridge_data import parse_cli_json
from analysis.z_hybrid import dcf_multiple, implied_growth_5y, six_point_grid

ROOT = Path(__file__).resolve().parent.parent
WATCHLIST_CN_PATH = ROOT / "references" / "watchlist-cn.json"
FORMAT = "cn-valuation-close-1"
TAX_RATE = 0.20
CN_TZ = ZoneInfo("Asia/Shanghai")
MAX_PERIOD_AGE_DAYS = 180


def load_cn_watchlist(path: Path = WATCHLIST_CN_PATH) -> dict[str, Any]:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def _run_longbridge_json(cmd: list[str]) -> list[dict[str, Any]]:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Longbridge CLI failed ({' '.join(cmd)}): {proc.stderr.strip() or proc.stdout.strip()}")
    parsed = parse_cli_json(proc.stdout)
    if not isinstance(parsed, list):
        raise ValueError(f"Unexpected non-list Longbridge output for {' '.join(cmd)}")
    return parsed


def _is_cn_intraday(now_cn: datetime) -> bool:
    """Return True if Shanghai local time falls inside A-share regular auction/trading hours."""
    if now_cn.weekday() >= 5:
        return False
    hhmm = now_cn.hour * 100 + now_cn.minute
    return 915 <= hhmm < 1505


def _period_end_date(period: str) -> date | None:
    """Map compact Chinese/standard report labels (e.g. '2026Q3', '2026H1', '2025FY') to quarter end."""
    m = re.match(r"^\s*(20\d{2})\s*(Q[1-4]|H1|FY)\b", str(period or ""), re.IGNORECASE)
    if not m:
        return None
    year = int(m.group(1))
    tag = m.group(2).upper()
    month_day = {"Q1": (3, 31), "Q2": (6, 30), "H1": (6, 30), "Q3": (9, 30), "Q4": (12, 31), "FY": (12, 31)}[tag]
    return date(year, month_day[0], month_day[1])


def fetch_cn_market_snapshot(symbols: list[str], *, allow_intraday: bool = False) -> dict[str, Any]:
    """Fetch live quotes, static shares/EPS/BPS, and calc-index multiples via Longbridge CLI."""
    now_utc = datetime.now(timezone.utc)
    now_cn = now_utc.astimezone(CN_TZ)
    intraday = _is_cn_intraday(now_cn)
    if intraday and not allow_intraday:
        raise ValueError(
            "A 股当前处于常规盘中交易时段（09:15–15:05 CST），请在 15:05 收盘后采集常规收盘快照，或显式传 --allow-intraday 仅作盘中参考"
        )
    quotes = {x["symbol"]: x for x in _run_longbridge_json(["longbridge", "quote", *symbols, "--format", "json"])}
    statics = {x["symbol"]: x for x in _run_longbridge_json(["longbridge", "static", *symbols, "--format", "json"])}
    calcs = {x["symbol"]: x for x in _run_longbridge_json(["longbridge", "calc-index", *symbols, "--format", "json"])}
    captured_at = now_utc.isoformat()
    shanghai_day = now_cn.strftime("%Y-%m-%d")
    items: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        q = quotes.get(sym) or {}
        s = statics.get(sym) or {}
        c = calcs.get(sym) or {}
        price = float(q["last"]) if q.get("last") not in (None, "", "-") else None
        shares_raw = float(s["total_shares"]) if s.get("total_shares") not in (None, "", "-") else None
        circ_raw = float(s["circ._shares"]) if s.get("circ._shares") not in (None, "", "-") else None
        mktcap_raw = float(c["mktcap"]) if c.get("mktcap") not in (None, "", "-") else None
        items[sym] = {
            "price": price,
            "change_pct": float(q["change_percentage"]) if q.get("change_percentage") not in (None, "", "-") else None,
            "total_shares_yi": round(shares_raw / 1e8, 4) if shares_raw else None,
            "circ_shares_yi": round(circ_raw / 1e8, 4) if circ_raw else None,
            "mktcap_yi": round(mktcap_raw / 1e8, 2) if mktcap_raw else None,
            "eps_ttm_reported": float(s["eps_ttm"]) if s.get("eps_ttm") not in (None, "", "-") else None,
            "bps": float(s["bps"]) if s.get("bps") not in (None, "", "-") else None,
            "pe_ttm_reported": float(c["pe"]) if c.get("pe") not in (None, "", "-") else None,
            "pb": float(c["pb"]) if c.get("pb") not in (None, "", "-") else None,
            "status": q.get("status"),
        }
    return {
        "market": "CN",
        "currency": "CNY",
        "price_date": shanghai_day,
        "captured_at": captured_at,
        "session_type": "intraday_research" if intraday else "regular_close",
        "source": "longbridge-cli",
        "symbols": items,
    }


def _cash_quality(f: dict[str, Any]) -> tuple[float, float, float]:
    """Compute (fcf_9m_yi, cfo_to_core_ni, k_cash) from 9M audited cash bridge."""
    cfo = float(f["cfo_9m_yi"])
    capex = float(f["capex_9m_yi"])
    core_ni = float(f["core_ni_9m_yi"])
    fcf = cfo - capex
    cfo_ratio = (cfo / core_ni) if core_ni > 0 else -1.0
    if cfo <= 0:
        k_cash = 0.70
    elif fcf < 0:
        if cfo_ratio < 0.25:
            k_cash = 0.65
        elif abs(fcf) > max(core_ni, 1.0):
            k_cash = 0.70
        else:
            k_cash = 0.75
    elif cfo_ratio >= 0.80:
        k_cash = 1.00
    else:
        k_cash = 0.90
    return round(fcf, 2), round(cfo_ratio, 3), k_cash


def _classify_state(
    item: dict[str, Any], fcf_9m: float, cfo_ratio: float, *, price_date: str | None = None
) -> tuple[str, list[str]]:
    """Assign governance state ('conditional', 'review', 'scenario') strictly from fundamentals."""
    f = item["fundamentals"]
    archetype = item["archetype"]
    reasons: list[str] = []

    if archetype == "cyclical_dram":
        reasons.append("存储强周期顶点（Q3毛利率高企、上市周期短）")
        if (f.get("float_ratio") or 1.0) < 0.15:
            reasons.append(f"流通盘仅{f['float_ratio']*100:.1f}%，存在首发限售股天量解禁压力")
        return "scenario", reasons

    if price_date:
        p_end = _period_end_date(f.get("period", ""))
        try:
            as_of_d = date.fromisoformat(price_date)
        except ValueError:
            as_of_d = None
        if p_end and as_of_d and (as_of_d - p_end).days > MAX_PERIOD_AGE_DAYS:
            reasons.append(f"财报基期({f.get('period')})距收盘日已超{MAX_PERIOD_AGE_DAYS}天，需更新最新定期报告")

    if float(f["cfo_9m_yi"]) <= 0:
        reasons.append(f"9M经营现金流为负({f['cfo_9m_yi']:.2f}亿)")
    if fcf_9m < 0:
        reasons.append(f"9M自由现金流为负({fcf_9m:.2f}亿，CapEx {f['capex_9m_yi']:.2f}亿)")
    if 0 < cfo_ratio < 0.25:
        reasons.append(f"现金转化偏低(CFO/扣非仅{cfo_ratio*100:.1f}%)")
    if f.get("non_op_flag"):
        reasons.append(f.get("non_op_note") or "存在大额非经常性损益干扰，需按扣非重核")

    if float(f["cfo_9m_yi"]) <= 0 or (fcf_9m < 0 and abs(fcf_9m) > float(f["core_ni_9m_yi"])):
        return "scenario", reasons
    if reasons:
        return "review", reasons
    return "conditional", ["正自由现金流且扣非盈利清晰；触及观察区前仍需核对最新财报与毛利率"]


def evaluate_cn_item(
    item: dict[str, Any], market_row: dict[str, Any], *, price_date: str | None = None
) -> dict[str, Any]:
    """Strictly price-independent white-box valuation + market price comparison."""
    f = item["fundamentals"]
    price = market_row.get("price")
    shares_yi = market_row.get("total_shares_yi")
    if not shares_yi or shares_yi <= 0:
        raise ValueError(f"{item['symbol']}: missing total_shares_yi")

    fcf_9m, cfo_ratio, k_cash = _cash_quality(f)
    state, reasons = _classify_state(item, fcf_9m, cfo_ratio, price_date=price_date)
    archetype = item["archetype"]
    k_moat = float(item.get("k_moat", 1.40))
    core_ni_ttm = float(f["core_ni_ttm_yi"])
    ni_2026e = float(f["ni_2026e_yi"])
    ni_2027e = float(f["ni_2027e_yi"])

    if archetype == "cyclical_dram":
        cyc = item["cyclical"]
        eps_ttm = core_ni_ttm / shares_yi
        eps_26e = ni_2026e / shares_yi
        rev_26e_ps = float(f["revenue_2026e_yi"]) / shares_yi
        e_run = 0.5 * eps_ttm + 0.5 * eps_26e
        v_cap1 = e_run * float(cyc["cycle_mult"])
        v_bear = (rev_26e_ps * 0.65 * 0.20 * (1.0 - TAX_RATE)) * 15.0
        v_base = min(
            v_cap1,
            (rev_26e_ps * float(cyc["mid_rev_haircut"]) * float(cyc["mid_opm"]) * (1.0 - TAX_RATE))
            * float(cyc["m_norm"]),
        )
        v_bull = min(
            eps_26e * (float(cyc["cycle_mult"]) + 1.0),
            (rev_26e_ps * 1.00 * (float(cyc["mid_opm"]) + 0.03) * (1.0 - TAX_RATE)) * float(cyc["m_norm"]),
        )
        m_base = round(v_base / max(e_run, 1e-6), 2)
        imp_g5 = None
        val_method = "强周期双封顶(min(峰值×10.5x, 中周期×18x))"
    else:
        econ = item["econ"]
        g_cfg = item["growth"]
        g2, d_hot, gn = float(g_cfg["g_hot"]), int(g_cfg["d_hot"]), float(g_cfg["g_norm"])
        r, gt, ir, tr = float(econ["r"]), float(econ["gt"]), float(econ["inc_roic"]), float(econ["term_roic"])
        e0_blend_ni = 0.60 * core_ni_ttm + 0.40 * min(ni_2026e, 1.30 * core_ni_ttm)
        e0_ps = e0_blend_ni / shares_yi
        m_bear = dcf_multiple(max(0.05, g2 - 0.05), 1, max(0.04, gn - 0.02), r=r + 0.010, gt=gt, inc_roic=ir, term_roic=tr) * (k_cash * 0.92)
        m_base_raw = dcf_multiple(g2, d_hot, gn, r=r, gt=gt, inc_roic=ir, term_roic=tr) * k_cash
        m_bull = dcf_multiple(g2 + 0.05, d_hot, gn + 0.02, r=r - 0.008, gt=gt, inc_roic=ir, term_roic=tr) * min(1.0, k_cash + 0.05)
        v_bear, v_base, v_bull = e0_ps * m_bear, e0_ps * m_base_raw, e0_ps * m_bull
        m_base = round(m_base_raw, 2)
        imp_g5 = implied_growth_5y(price, core_ni_ttm / shares_yi, econ=econ) if price else None
        val_method = f"白盒两阶段DCF(d={d_hot}y, WACC={r*100:.1f}%, k_cash={k_cash:.2f})"

    band = [round(v_bear, 2), round(v_base, 2), round(v_bull, 2)]
    zp = six_point_grid(v_base, k_moat=k_moat, buy_discount=0.75)
    za = six_point_grid(v_base, k_moat=k_moat, buy_discount=0.50)

    # Only conditional stocks get an explicit conditional research entry zone
    entry = [round(zp["buy"][0], 2), round(zp["buy"][1], 2)] if state == "conditional" else None

    prem_pct = round((price / v_base - 1.0) * 100.0, 1) if (price and v_base > 0) else None
    core_pe = round((price * shares_yi) / core_ni_ttm, 1) if (price and core_ni_ttm > 0) else None
    pe_2027e = round((price * shares_yi) / ni_2027e, 1) if (price and ni_2027e > 0) else None

    if price is None:
        z_zone = "missing_price"
    elif price <= zp["buy"][1]:
        z_zone = "buy_zone"
    elif price <= zp["fair"][1]:
        z_zone = "fair"
    elif price < zp["sell"][0]:
        z_zone = "overvalued"
    else:
        z_zone = "sell_zone"

    if state == "scenario":
        action = "仅作情景分析"
    elif state == "review":
        action = "估值待复核"
    elif price is not None and entry and price <= entry[1]:
        action = "进入条件观察区（核查后分批）"
    elif price is not None and price <= v_base * 1.05:
        action = "贴近中枢观察"
    elif price is not None and price >= zp["sell"][0]:
        action = "高估减仓观察"
    else:
        action = "等待回调观察"

    return {
        "symbol": item["symbol"],
        "name": item["name"],
        "layer": item["layer"],
        "priority": item["priority"],
        "currency": "CNY",
        "price": price,
        "change_pct": market_row.get("change_pct"),
        "mktcap_yi": market_row.get("mktcap_yi"),
        "total_shares_yi": shares_yi,
        "pb": market_row.get("pb"),
        "pe_ttm_reported": market_row.get("pe_ttm_reported"),
        "core_pe": core_pe,
        "pe_2027e": pe_2027e,
        "period": f["period"],
        "cfo_9m_yi": f["cfo_9m_yi"],
        "capex_9m_yi": f["capex_9m_yi"],
        "fcf_9m_yi": fcf_9m,
        "cfo_to_core_ni": cfo_ratio,
        "k_cash": k_cash,
        "state": state,
        "action": action,
        "execution": False,
        "method": val_method,
        "band": band,
        "v_mid": band[1],
        "prem_pct": prem_pct,
        "entry": entry,
        "zp_buy": zp["buy"],
        "zp_fair": zp["fair"],
        "zp_sell": zp["sell"],
        "za_buy": za["buy"],
        "z_zone": z_zone,
        "m_base": m_base,
        "implied_growth_5y": round(imp_g5, 4) if imp_g5 is not None else None,
        "reasons": reasons,
        "thesis": item["thesis"],
    }


def build_report(
    watchlist_cfg: dict[str, Any],
    snapshot: dict[str, Any],
    previous: dict[str, Any] | None = None,
) -> dict[str, Any]:
    price_date = snapshot["price_date"]
    if previous is not None:
        prev_day = previous.get("price_date")
        prev_cap = previous.get("captured_at")
        if (prev_day and prev_day > price_date) or (
            prev_cap and snapshot.get("captured_at") and prev_cap > snapshot["captured_at"]
        ):
            raise ValueError("不得向前一期带入未来信息")

    rows = [
        evaluate_cn_item(item, snapshot["symbols"][item["symbol"]], price_date=price_date)
        for item in watchlist_cfg["watchlist"]
    ]
    # Sort by: conditional first, then review, then scenario; within each by prem_pct ascending
    order = {"conditional": 0, "review": 1, "scenario": 2}
    rows.sort(key=lambda r: (order.get(r["state"], 9), r["prem_pct"] if r["prem_pct"] is not None else 9999))

    changes = _diff_previous(rows, previous, current_date=price_date) if previous else None
    return {
        "format": FORMAT,
        "market": "CN",
        "currency": "CNY",
        "price_date": price_date,
        "captured_at": snapshot["captured_at"],
        "session_type": snapshot.get("session_type", "regular_close"),
        "source": snapshot["source"],
        "execution": False,
        "count": len(rows),
        "rows": rows,
        "changes": changes,
    }


def _diff_previous(
    rows: list[dict[str, Any]], previous: dict[str, Any], *, current_date: str | None = None
) -> dict[str, Any]:
    prev_by = {r["symbol"]: r for r in previous.get("rows", [])}
    items = []
    for r in rows:
        p = prev_by.get(r["symbol"])
        if not p:
            items.append({"symbol": r["symbol"], "name": r["name"], "status": "新增标的", "price_chg_pct": None, "mid_chg_pct": None, "state_change": f"— -> {r['state']}"})
            continue
        p_chg = round((r["price"] / p["price"] - 1.0) * 100.0, 2) if (r.get("price") and p.get("price")) else None
        m_chg = round((r["v_mid"] / p["v_mid"] - 1.0) * 100.0, 2) if (r.get("v_mid") and p.get("v_mid")) else None
        st_chg = "未变" if r["state"] == p["state"] else f"{p['state']} -> {r['state']}"
        act_chg = "未变" if r["action"] == p["action"] else f"{p['action']} -> {r['action']}"
        items.append({
            "symbol": r["symbol"],
            "name": r["name"],
            "prev_price": p.get("price"),
            "price": r.get("price"),
            "price_chg_pct": p_chg,
            "prev_mid": p.get("v_mid"),
            "v_mid": r.get("v_mid"),
            "mid_chg_pct": m_chg,
            "state_change": st_chg,
            "action_change": act_chg,
        })
    return {
        "previous_date": previous.get("price_date"),
        "current_date": current_date,
        "items": items,
    }


def write_outputs(report: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "current.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # current.csv
    csv_fields = [
        "symbol", "name", "layer", "price", "change_pct", "mktcap_yi", "core_pe", "pe_2027e", "pb",
        "period", "cfo_9m_yi", "capex_9m_yi", "fcf_9m_yi", "cfo_to_core_ni", "state", "action",
        "band_low", "band_mid", "band_high", "prem_pct", "entry_low", "entry_high",
        "zp_buy_low", "zp_buy_high", "implied_growth_5y", "z_zone", "reasons",
    ]
    with (out_dir / "current.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=csv_fields)
        w.writeheader()
        for r in report["rows"]:
            w.writerow({
                "symbol": r["symbol"],
                "name": r["name"],
                "layer": r["layer"],
                "price": r["price"],
                "change_pct": r["change_pct"],
                "mktcap_yi": r["mktcap_yi"],
                "core_pe": r["core_pe"],
                "pe_2027e": r["pe_2027e"],
                "pb": r["pb"],
                "period": r["period"],
                "cfo_9m_yi": r["cfo_9m_yi"],
                "capex_9m_yi": r["capex_9m_yi"],
                "fcf_9m_yi": r["fcf_9m_yi"],
                "cfo_to_core_ni": r["cfo_to_core_ni"],
                "state": r["state"],
                "action": r["action"],
                "band_low": r["band"][0],
                "band_mid": r["band"][1],
                "band_high": r["band"][2],
                "prem_pct": r["prem_pct"],
                "entry_low": r["entry"][0] if r["entry"] else "",
                "entry_high": r["entry"][1] if r["entry"] else "",
                "zp_buy_low": r["zp_buy"][0],
                "zp_buy_high": r["zp_buy"][1],
                "implied_growth_5y": f"{r['implied_growth_5y']*100:.1f}%" if r["implied_growth_5y"] is not None else "",
                "z_zone": r["z_zone"],
                "reasons": "；".join(r["reasons"]),
            })

    # report.md
    lines = [
        f"# A 股 AI 观察表收盘估值归档（{report['price_date']}，CNY）",
        "",
        f"- **数据采集时点**：`{report['captured_at']}`（来源：`{report['source']}`，`execution=False`）",
        f"- **覆盖标的**：{report['count']} 家（严格独立于美/港股 `watchlist.json`）",
        "",
        "| 代码 | 名称 | 赛道 | 收盘(元) | 核心PE/27E | 9M FCF(亿) | 白盒区间 [低, 中, 高] | 偏离中枢 | 隐含5年盈利增速 | 条件观察区 | 状态与建议 |",
        "|---|---|---|---:|---:|---:|---|---:|---:|---|---|",
    ]
    for r in report["rows"]:
        b = r["band"]
        ent = f"[{r['entry'][0]:.1f}, {r['entry'][1]:.1f}]" if r["entry"] else "—"
        imp = f"{r['implied_growth_5y']*100:+.1f}%" if r["implied_growth_5y"] is not None else "—"
        prem = f"{r['prem_pct']:+.1f}%" if r["prem_pct"] is not None else "—"
        lines.append(
            f"| `{r['symbol']}` | {r['name']} | {r['layer']} | {r['price']:.2f} | "
            f"{r['core_pe']}x / {r['pe_2027e']}x | {r['fcf_9m_yi']:+.1f} | "
            f"[{b[0]:.1f}, **{b[1]:.1f}**, {b[2]:.1f}] | {prem} | {imp} | {ent} | `{r['state']}` · {r['action']} |"
        )
    lines.extend(["", "## 逐公司假设、阻碍与下一次核查", ""])
    for r in report["rows"]:
        th = r["thesis"]
        lines.append(f"- **`{r['symbol']}` {r['name']}**（`{r['state']}`，{r['method']}）：{'；'.join(r['reasons'])}。")
        lines.append(f"  - 核心假设：{th['hypothesis']}")
        lines.append(f"  - 证伪条件：{th['falsifier']}")
        lines.append(f"  - 下次核查：{th['next_check']}")
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    if report.get("changes"):
        chg_lines = [
            f"# A 股观察表变化对比（对比基准：{report['changes']['previous_date']} → {report['price_date']}）",
            "",
            "| 代码 | 名称 | 上期收盘 | 本期收盘 | 股价变动 | 上期中枢 | 本期中枢 | 中枢变动 | 状态变动 | 动作变动 |",
            "|---|---|---:|---:|---:|---:|---:|---:|---|---|",
        ]
        for c in report["changes"]["items"]:
            p_chg = f"{c['price_chg_pct']:+.2f}%" if c.get("price_chg_pct") is not None else "—"
            m_chg = f"{c['mid_chg_pct']:+.2f}%" if c.get("mid_chg_pct") is not None else "—"
            chg_lines.append(
                f"| `{c['symbol']}` | {c['name']} | {c.get('prev_price', '—')} | {c.get('price', '—')} | {p_chg} | "
                f"{c.get('prev_mid', '—')} | {c.get('v_mid', '—')} | {m_chg} | {c.get('state_change', '—')} | {c.get('action_change', '—')} |"
            )
        (out_dir / "changes.md").write_text("\n".join(chg_lines) + "\n", encoding="utf-8")

    return out_dir / "report.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A-share AI watchlist valuation & tracking")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_close = sub.add_parser("close", help="Run A-share close valuation and archive outputs")
    p_close.add_argument("--out", required=True, help="Output directory for archived report")
    p_close.add_argument("--watchlist", default=str(WATCHLIST_CN_PATH), help="Path to watchlist-cn.json")
    p_close.add_argument("--previous", default=None, help="Previous archive directory for diff")
    p_close.add_argument("--offline-snapshot", default=None, help="Offline market snapshot JSON for replay")
    p_close.add_argument("--allow-intraday", action="store_true", help="Explicitly allow intraday A-share snapshot for research only")

    args = parser.parse_args(argv)
    cfg = load_cn_watchlist(Path(args.watchlist))
    symbols = [x["symbol"] for x in cfg["watchlist"]]
    if args.offline_snapshot:
        snapshot = json.loads(Path(args.offline_snapshot).read_text(encoding="utf-8"))
    else:
        snapshot = fetch_cn_market_snapshot(symbols, allow_intraday=args.allow_intraday)
    previous = None
    if args.previous:
        prev_json = Path(args.previous) / "current.json"
        if prev_json.exists():
            previous = json.loads(prev_json.read_text(encoding="utf-8"))
    report = build_report(cfg, snapshot, previous=previous)
    out_path = write_outputs(report, Path(args.out))
    print(str(out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
