"""Evaluate fixed sector scenarios on archived annual disclosures, without parameter fitting."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from analysis.ai_cash_flow import classify
from analysis.sector_models import AI_CASH, BOOK, historical
from harness.historical_valuation import month, read_series, split_factor
from harness.sector_history import build_panel
from harness.valuation_history import write_json


def label(price, estimate):
    if not estimate["zone"]:
        return "unavailable"
    lo, hi = estimate["zone"]
    if price < lo:
        return "review"
    if price <= hi:
        return "zone"
    if price <= estimate["band"][1]:
        return "discount"
    return "above"


def forward(rows, horizon):
    pairs = [
        (r["returns"][horizon], r["benchmark"][horizon])
        for r in rows
        if r["returns"][horizon] is not None and r["benchmark"][horizon] is not None
    ]
    if not pairs:
        return {"n": 0}
    deltas = [v - b for v, b in pairs]
    return {
        "n": len(pairs),
        "median": median(x for x, _ in pairs),
        "median_excess": median(deltas),
        "wins": sum(x > 0 for x in deltas),
        "worst": min(x for x, _ in pairs),
    }


def paper(rows, prices, months=12, cost=0.001):
    """One non-overlapping position per name. The benchmark receives identical notional and dates."""
    exits = {}
    events = []
    for r in sorted(rows, key=lambda r: (r["day"], r["symbol"])):
        if r["label"] != "zone":
            continue
        s, day, entry = r["symbol"], r["day"], r["entry_day"]
        lo, hi = r["zone"]
        order = {"symbol": s, "signal": day, "entry": entry, "zone": r["zone"]}
        events.append(order)
        if month(day) < exits.get(s, 0):
            order["status"] = "已有观察仓"
            continue
        if not entry or entry not in prices[s]:
            order["status"] = "次日行情缺失"
            continue
        opened = prices[s][entry][0]
        order["open"] = opened
        if split_factor(s, day, entry) != 1 or not lo <= opened <= hi:
            order["status"] = "开盘不在区间或拆股"
            continue
        exits[s] = month(day) + months
        key = str(months // 12)
        ret, spy = r["returns"][key], r["benchmark"][key]
        order["exit"] = r["target_dates"][key]
        if ret is None or spy is None:
            order["status"] = "未到期或价格缺失"
            continue

        def net(gross):
            return (1 + gross) * (1 - cost) / (1 + cost) - 1

        order.update(
            status="到期", stock=net(ret), spy=net(spy), excess=net(ret) - net(spy)
        )
    return events


def quality_study(records):
    """Sample the first eligible month per issuer and fiscal period before reading forward returns."""
    seen = set()
    sample = []
    for r in sorted(records, key=lambda x: x["day"]):
        if r["symbol"] not in AI_CASH["symbols"]:
            continue
        key = (r["symbol"], r["fiscal_end"])
        if key not in seen:
            sample.append(r)
            seen.add(key)
    results = []
    for threshold in sorted({0.05, AI_CASH["margin"], 0.15}):
        groups = {1: [], 0: []}
        for r in sample:
            q = r.get("cash_quality") or {}
            rating = classify(q.get("current"), q.get("prior"), margin=threshold)
            if rating["bonus"] is not None:
                groups[rating["bonus"]].append(r)
        common = set.intersection(
            *[
                {
                    r["symbol"]
                    for r in rows
                    if r["returns"]["1"] is not None and r["benchmark"]["1"] is not None
                }
                for rows in groups.values()
            ]
        )
        for bonus, group in groups.items():
            results.append(
                {
                    "threshold": threshold,
                    "bonus": bonus,
                    "count": len(group),
                    "symbols": sorted({r["symbol"] for r in group}),
                    "common": sorted(common),
                    "same_names": forward(
                        [r for r in group if r["symbol"] in common], "1"
                    ),
                    "year": forward(group, "1"),
                }
            )
    return {"total": len(sample), "samples": results}


def backtest(panel, cache):
    records = []
    for r in panel["rows"]:
        if any(y["filed"] >= r["day"] for y in r["years"]):
            raise ValueError("Unreleased information in historical panel")
        case = historical(r)
        records.append(
            {
                **{k: v for k, v in r.items() if k != "years"},
                "source": r["years"][-1]["accession"],
                "filed": r["years"][-1]["filed"],
                "fiscal_end": r["years"][-1]["end"],
                "label": label(r["price"], case),
                **{k: v for k, v in case.items() if k != "profile"},
            }
        )
    prices = {
        s: read_series(cache, s, "none", panel["end"], panel["start"])
        for s in {r["symbol"] for r in records if r["label"] == "zone"}
    }
    groups = defaultdict(list)
    for r in records:
        groups[r["label"]].append(r)
    horizons = {
        k: {n: forward(group, n) for n in ("1", "2", "3")}
        for k, group in groups.items()
    }
    counts = []
    for c in panel["coverage"]:
        subset = [r for r in records if r["symbol"] == c["symbol"]]
        group = Counter(r["label"] for r in subset)
        counts.append(
            {**c, "valid": len(subset) - group["unavailable"], "counts": dict(group)}
        )
    return {
        "model": BOOK,
        "quality_study": quality_study(records),
        "start": panel["start"],
        "end": panel["end"],
        "months": len(panel["months"]),
        "method": panel["method"],
        "coverage": counts,
        "forward": horizons,
        "observations": records,
        "paper": {n: paper(records, prices, 12 * int(n)) for n in ("1", "2", "3")},
    }


def pct(value):
    return "—" if value is None else f"{value * 100:+.1f}%"


def render(study):
    records = study["observations"]
    lines = [
        "# 分行业估值历史检验",
        "",
        (
            f"数据窗口 {study['start']} 至 {study['end']}。共 {study['months']} 个完整月末，"
            f"{len(records)} 条公司月末记录，{sum(bool(r['band']) for r in records)} 条形成综合情景。"
            "按当前名单回看，包含事后选股与幸存者偏差。模型假设为本次研究制定，未做样本外验证。"
        ),
        "",
        "## AI 产业链现金流加分检验",
        "",
        (
            "每家公司每个财年只取第一次观察。只使用年报，无法检查最新单季转弱。缺可比现金流的记录不入组。"
            "用次日开盘到十二个月后月末的复权价格与 SPY 比较。分组并未控制公司、行业和年度差异，不能证明加分能产生超额收益。"
        ),
        "",
        "| 自由现金流率门槛 | 组别 | 公司年 | 到期样本 | 12 个月涨幅中位数 | 超额中位数（百分点） | 共同公司样本数 | 共同公司超额中位数（百分点） |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for item in study["quality_study"]["samples"]:
        result = item["year"]
        excess = f"{result['median_excess'] * 100:+.1f}" if result["n"] else "—"
        common = item["same_names"]
        same = f"{common['median_excess'] * 100:+.1f}" if common["n"] else "—"
        lines.append(
            f"| {item['threshold']:.0%} | {'加分' if item['bonus'] else '未加分'} | {item['count']} | {result['n']} | {pct(result.get('median'))} | {excess} | {common['n']} | {same} |"
        )
    lines += [
        "",
        "共同公司仅保留该门槛下两组都出现过且有到期收益的标的。该对照用于检查样本构成影响，年份和公司权重仍未匹配。",
        "",
        "## 模拟入场与对照",
        "",
        (
            "月末收盘位于观察带才纳入。下个交易日开盘仍在区间才计入，跳过拆股和数据缺失。"
            "这是假设可按开盘价成交的条件模拟。每家公司同期限内只持有一笔，期满月末收盘退出。"
            "买卖两侧各计 0.1% 成本，SPY 用相同买卖时间与名义金额。收益为复权价格累计变化，未确认含分红再投资。"
        ),
        "",
        "| 持有 | 标的 | 信号 | 次日 | 开盘 | 结果 | 退出 | 个股 | SPY | 超额百分点 |",
        "|---|---|---|---|---:|---|---|---:|---:|---:|",
    ]
    for horizon, trades in study["paper"].items():
        for t in trades:
            excess = f"{t['excess'] * 100:+.1f}" if "excess" in t else "—"
            lines.append(
                f"| {horizon} 年 | {t['symbol']} | {t['signal']} | {t['entry'] or '—'} | {t.get('open', '—')} | {t['status']} | {t.get('exit') or '—'} | {pct(t.get('stock'))} | {pct(t.get('spy'))} | {excess} |"
            )
    lines += [
        "",
        "同一笔机会在不同期限分别模拟，不能合计为独立交易。没有资金组合持续满仓的假设。",
        "",
        "## 所有观察窗口",
        "",
        "每个公司月末均计一条，窗口重叠。下表仅衡量信号后表现，不要求次日仍在区间，未扣费。超额为逐笔减同期 SPY 后取中位数。",
        "",
        "| 价格位置 | 月数 | 到期样本 | 个股中位数 | 超额中位数（百分点） | 跑赢次数 | 最差 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for group, title in (
        ("zone", "折价观察带"),
        ("review", "更低，需复核"),
        ("discount", "观察带上方至中枢"),
        ("above", "高于中枢"),
        ("unavailable", "无综合情景"),
    ):
        for n, data in study["forward"].get(group, {}).items():
            if data["n"]:
                lines.append(
                    f"| {title} | {int(n) * 12} | {data['n']} | {pct(data['median'])} | {data['median_excess'] * 100:+.1f} | {data['wins']} | {pct(data['worst'])} |"
                )
    lines += [
        "",
        "## 逐股覆盖",
        "",
        "| 标的 | 月末记录 | 综合情景 | 观察带 | 更低待核 | 最早记录 | 说明 |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for c in study["coverage"]:
        lines.append(
            f"| {c['symbol']} | {c['rows']} | {c['valid']} | {c['counts'].get('zone', 0)} | {c['counts'].get('review', 0)} | {c['first'] or '—'} | {c['reason'] or '按可用财年与行情'} |"
        )
    lines += [
        "",
        "历史只使用信号日前已提交的 SEC 年报，保留修订版本可见性并校正拆股。当前研究使用滚动四季及已披露年度数据。两套输入频率不同。真实历史荐股、期权和市场仓位过滤均未在此模拟。",
    ]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--start", default="2016-01-01")
    parser.add_argument("--end", default="2026-12-17")
    args = parser.parse_args()
    result = backtest(build_panel(args.cache, args.start, args.end), args.cache)
    write_json(args.out / "backtest.json", result)
    (args.out / "backtest.md").write_text(render(result), encoding="utf-8")
    print(args.out / "backtest.md")


if __name__ == "__main__":
    main()
