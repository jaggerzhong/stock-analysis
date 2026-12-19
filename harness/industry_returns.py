"""Offline adjusted price outcomes for fixed research dates and today's watchlist."""

import argparse
import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from harness.valuation_history import write_json
from watchlist_utils import load_valuation_watchlist, load_watchlist_full

CUTOFFS = (date(2022, 11, 29), date(2020, 12, 31))
END = date(2025, 12, 31)
PERIODS = ("12m", "24m", "36m", "2025")
SPY = "SPY.US"
ISSUERS = Path(__file__).resolve().parents[1] / "references" / "history-issuers.json"
OUTPUT = Path(__file__).resolve().parent / "data" / "sector-study" / "industry"
LISTINGS = {
    "COIN.US": (
        "2021-04-14",
        "https://investor.coinbase.com/news/news-details/2021/Coinbase-Announces-Effectiveness-of-Registration-Statement-and-Anticipated-Listing-Date-of-its-Class-A-Common-Stock-on-the-Nasdaq-Global-Select-Market/default.aspx",
    ),
    "2513.HK": (
        "2026-01-08",
        "https://www.hkexnews.hk/listedco/listconews/sehk/2026/0331/2026033101992_c.pdf#page=1",
    ),
}


def prices(cache, symbol, hashes):
    """Read the provider's adjusted series only. Never silently use unadjusted prices."""
    zone = ZoneInfo("Asia/Hong_Kong" if symbol.endswith(".HK") else "America/New_York")
    bars = {}
    for path in sorted(cache.glob(f"{symbol}_forward_*.json")):
        payload = path.read_bytes()
        hashes[path.name] = hashlib.sha256(payload).hexdigest()
        for row in json.loads(payload):
            stamp = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))
            if not stamp.tzinfo:
                raise ValueError(f"{symbol} 缺行情时区")
            day = stamp.astimezone(zone).date()
            if day < min(CUTOFFS) or day > END:
                continue
            values = []
            for field in ("open", "close"):
                try:
                    value = float(row[field])
                except (ValueError, TypeError, KeyError):
                    value = None
                values.append(
                    value if value and math.isfinite(value) and value > 0 else None
                )
            bar = tuple(values)
            if day in bars and bars[day] != bar:
                raise ValueError(f"{symbol} {day} 复权数据冲突")
            bars[day] = bar
    return bars


def windows(spy, cutoff, end=END):
    days = sorted(d for d in spy if cutoff < d <= end)
    if cutoff not in spy or not days or days[-1] != end:
        raise ValueError("缺少 SPY 基准边界行情")
    for before, after in zip([cutoff] + days, days):
        if (after - before).days > 5 or not spy[after][1]:
            raise ValueError(f"SPY 基准行情缺口 {before} 至 {after}")
    entry = days[0]
    if not spy[entry][0]:
        raise ValueError("缺少 SPY 期初开盘价")
    result = {}
    for key in PERIODS:
        limit = (
            end
            if key == "2025"
            else entry.replace(year=entry.year + int(key[:-1]) // 12)
        )
        if limit > end:
            raise ValueError("观察期未到期")
        result[key] = [d for d in days if d <= limit]
    return result


def measure(bars, days):
    opening = (bars.get(days[0]) or (None, None))[0]
    if not opening:
        raise ValueError(f"缺少 {days[0]} 开盘价")
    peak = opening
    drawdown = 0.0
    for day in days:
        close = (bars.get(day) or (None, None))[1]
        if not close:
            raise ValueError(f"缺少 {day} 收盘价")
        peak = max(peak, close)
        drawdown = min(drawdown, close / peak - 1)
    return {
        "end_date": days[-1].isoformat(),
        "end_close": close,
        "sessions": len(days),
        "return_pct": round((close / opening - 1) * 100, 4),
        "max_drawdown_pct": round(drawdown * 100, 4),
    }


def outcome(item, cutoff, bars, schedule, benchmark, enabled, since):
    symbol = item["symbol"]
    entry = schedule["12m"][0]
    row = {
        "symbol": symbol,
        "name": item["name"],
        "cutoff": str(cutoff),
        "entry_date": None,
        "entry_open": None,
        "periods": {},
        "status": "ok",
        "reason": "",
    }
    if not enabled:
        return dict(row, status="reference", reason="ETF 或指数，仅供观察")
    if since and cutoff < date.fromisoformat(since):
        return dict(
            row, status="not_listed", reason=f"当时尚未独立交易，起始日 {since}"
        )
    if not symbol.endswith(".US"):
        return dict(
            row, status="unsupported_market", reason="未换算为美元或对齐交易日历"
        )
    if not bars.get(cutoff, (None, None))[1]:
        return dict(row, status="missing", reason="缺截点收盘价，未确认当时可交易")
    if not bars.get(entry, (None, None))[0]:
        return dict(row, status="missing", reason=f"缺 {entry} 开盘价")
    row.update(entry_date=str(entry), entry_open=bars[entry][0])
    gaps = []
    for key, days in schedule.items():
        try:
            result = measure(bars, days)
        except ValueError as exc:
            gaps.append(str(exc))
            continue
        spy_pct = benchmark[key]["return_pct"]
        row["periods"][key] = dict(
            result, spy_pct=spy_pct, excess_pp=round(result["return_pct"] - spy_pct, 4)
        )
    if gaps:
        row.update(
            status="partial" if row["periods"] else "missing",
            reason="、".join(dict.fromkeys(gaps)),
        )
    return row


def matched(rows):
    """Separate timing sensitivity from changes to the eligible universe."""
    dates = sorted({row["cutoff"] for row in rows})
    common = set.intersection(
        *(
            {r["symbol"] for r in rows if r["cutoff"] == day and r["status"] == "ok"}
            for day in dates
        )
    )
    summary = {}
    for day in dates:
        eligible = [r for r in rows if r["cutoff"] == day and r["symbol"] in common]
        if not eligible:
            continue
        summary[day] = {}
        for period in PERIODS:
            values = [r["periods"][period]["excess_pp"] for r in eligible]
            summary[day][period] = {
                "outperformers": sum(v > 0 for v in values),
                "median_excess_pp": round(median(values), 4),
            }
    return {"symbols": sorted(common), "cutoffs": summary}


def study(cache):
    entries = load_watchlist_full()["watchlist"]
    enabled = set(load_valuation_watchlist())
    issuers = json.loads(ISSUERS.read_text())
    hashes = {}
    data = {s: prices(cache, s, hashes) for s in sorted(enabled | {SPY})}
    rows, benchmarks = [], {}
    for cutoff in CUTOFFS:
        schedule = windows(data[SPY], cutoff)
        benchmark = {k: measure(data[SPY], days) for k, days in schedule.items()}
        benchmarks[str(cutoff)] = {
            "entry_date": str(schedule["12m"][0]),
            "entry_open": data[SPY][schedule["12m"][0]][0],
            "periods": benchmark,
        }
        for item in entries:
            symbol = item["symbol"]
            since = (
                issuers.get(symbol, {}).get("since") or LISTINGS.get(symbol, (None,))[0]
            )
            rows.append(
                outcome(
                    item,
                    cutoff,
                    data.get(symbol, {}),
                    schedule,
                    benchmark,
                    symbol in enabled,
                    since,
                )
            )
    return {
        "rows": rows,
        "matched": matched(rows),
        "benchmark": benchmarks,
        "benchmark_symbol": SPY,
        "price_basis": "Longbridge forward",
        "end": str(END),
        "listing_sources": LISTINGS,
        "sha256": hashes,
    }


def render(result):
    lines = [
        "# 行业研究回看 · 个股价格表现",
        "",
        (
            "主截点为 [ChatGPT 发布](https://openai.com/index/chatgpt/)前一交易日 2022-11-29。"
            "敏感性检验选 2020 年末，按自然年分界，可在截至 2025 年底的同一数据集观察五个完整日历年。"
            "这是事后选取的两个截点，样本来自今天的观察表，窗口重叠，不能证明当年会选中这些公司或由 AI 导致涨跌。"
        ),
        "",
        (
            "使用冻结的长桥前复权日线，按 SPY 交易日历，在截点后首个交易日开盘买入，持有至周年日或此前最近收盘，另算至 2025 年末。"
            "各格依次列累计涨跌幅（%）、相对 SPY 差额（百分点）、最大回撤（%）。回撤以首日开盘和每日收盘计算，忽略日内高低点。"
            "未另计交易费用、税或股息再投资，复权价格与当日实际报价可能不同。"
        ),
        "",
    ]
    common = result["matched"]
    if common["symbols"]:
        lines += [
            f"## 同一批 {len(common['symbols'])} 只股票的敏感性检验",
            "",
            "只保留两个截点都有完整价格路径的公司。每格为跑赢 SPY 的家数与超额涨跌幅中位数（百分点）。按相同月数比较，年末列的持有期长短不同。",
            "",
            "| 截点 | 12 个月 | 24 个月 | 36 个月 | 至 2025 年末 |",
            "|---|---:|---:|---:|---:|",
        ]
        for cutoff, values in common["cutoffs"].items():
            cells = [
                f"{v['outperformers']} 家 / {v['median_excess_pp']:+.1f}"
                for v in values.values()
            ]
            lines.append(f"| {cutoff} | " + " | ".join(cells) + " |")
        lines.append("")
    for cutoff, benchmark in result["benchmark"].items():
        rows = [r for r in result["rows"] if r["cutoff"] == cutoff]
        valid = [r for r in rows if r["status"] == "ok"]
        spy = benchmark["periods"]
        lines += [f"## {cutoff} 截点，{benchmark['entry_date']} 开盘起算", ""]
        if valid:
            gains = [r["periods"]["2025"] for r in valid]
            lines += [
                (
                    f"完整覆盖 {len(valid)}/{len(rows)} 个观察条目。至 2025 年末，"
                    f"个股涨跌幅中位数 {median(g['return_pct'] for g in gains):+.1f}%，"
                    f"{sum(g['excess_pp'] > 0 for g in gains)} 只跑赢 SPY。"
                ),
                "",
            ]
        lines += [
            "| 标的 | 复权开盘 | "
            + " | ".join(f"{k} 至 {spy[k]['end_date']}" for k in PERIODS)
            + " |",
            "|---|---:|---:|---:|---:|---:|",
            f"| SPY.US | {benchmark['entry_open']:.3f} | "
            + " | ".join(
                f"{x['return_pct']:+.1f} / — / {x['max_drawdown_pct']:.1f}"
                for x in spy.values()
            )
            + " |",
        ]
        for row in rows:
            if not row["periods"]:
                continue
            cells = []
            for key in PERIODS:
                x = row["periods"].get(key)
                cells.append(
                    f"{x['return_pct']:+.1f} / {x['excess_pp']:+.1f} / {x['max_drawdown_pct']:.1f}"
                    if x
                    else "缺失"
                )
            lines.append(
                f"| {row['symbol']} {row['name']} | {row['entry_open']:.3f} | "
                + " | ".join(cells)
                + " |"
            )
        lines += ["", "未纳入完整统计的条目", ""]
        for r in rows:
            if r["status"] != "ok":
                code = r["symbol"]
                label = f"[{code}]({LISTINGS[code][1]})" if code in LISTINGS else code
                lines.append(f"- {label} {r['name']}　{r['reason']}")
        lines.append("")
    lines += [
        (
            "其余公司独立交易起始日采用仓库内 `references/history-issuers.json`。"
            "各期终值、日数、缺失状态和输入行情文件校验值见同目录 [returns.json](returns.json)。"
        ),
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args()
    result = study(args.cache)
    write_json(args.out / "returns.json", result)
    (args.out / "returns.md").write_text(render(result), encoding="utf-8")
    print(args.out / "returns.md")


if __name__ == "__main__":
    main()
