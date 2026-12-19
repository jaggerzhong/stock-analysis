"""Join archived close diagnostics, an explicitly dated sector study and an industry screen."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from analysis.analyze import LongbridgeDataFetcher
from analysis.sector_models import describe, live
from harness.valuation_history import write_json


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def scenarios(snapshot, supplement=None):
    """New closes persist their own cases. A dated reanalysis never rewrites a vintage."""
    if snapshot.get("mode") != "close" or snapshot.get("issues"):
        raise ValueError("Supply a complete close snapshot")
    if supplement is None:
        return snapshot["sector_scenarios"]
    rows = []
    for row in snapshot["valuation"]["watchlist_assessments"]:
        s = row["symbol"]
        raw = [read(supplement / f"{s}.{kind}.json") for kind in ("qf", "af")]
        inputs = row.get("inputs") or {}
        if any(
            d.get("symbol") not in ("", s) or d.get("report") != kind
            for d, kind in zip(raw, ("qf", "af"))
        ):
            raise ValueError(f"{s} unexpected issuer or statement kind")
        fin = LongbridgeDataFetcher._extract_financial_data(
            *raw, currency=inputs["statement_currency"]
        )
        if fin["latest_period"] != row["financial_period"]:
            raise ValueError(f"{s} period changed. Refresh the entire close")
        # Longbridge can return an empty symbol. Require independently archived
        # statement fingerprints before accepting any new fields.
        if not raw[0]["symbol"] and (
            not inputs.get("revenue")
            or inputs.get("eps") is None
            or any(inputs[k] != fin["ttm_data"][k] for k in ("revenue", "eps"))
        ):
            rows.append(live(row))
            continue
        annual = inputs.get("annual_eps_observations", [])
        if raw[1]["symbol"] or (
            fin["annual_fcf"] and fin["annual_fcf"] == inputs["annual_fcf_history"]
        ):
            annual = fin["annual_eps"]
        extended = {
            **inputs,
            "operating_income": fin["ttm_data"].get("operating_income"),
            "sector_annual_eps": annual[:5],
            "cash_windows": fin.get("cash_windows"),
        }
        rows.append(live({**row, "inputs": extended}))
    return rows


def joined(industry, prices):
    before = industry["cutoff"]
    by_symbol = {r["symbol"]: r for r in prices["rows"] if r["cutoff"] == before}
    rows = []
    for company in industry["rows"]:
        observation = by_symbol[company["symbol"]]
        if company.get("filed", before) > before or (
            observation.get("entry_date") and observation["entry_date"] <= before
        ):
            raise ValueError("Inconsistent industry screen or market cutoff")
        rows.append({**company, "periods": observation["periods"]})
    summary = {}
    for status in ("selected", "excluded"):
        group = [x for x in rows if x["status"] == status]
        summary[status] = {}
        for horizon in ("12m", "24m", "36m"):
            samples = [
                x["periods"][horizon] for x in group if x["periods"].get(horizon)
            ]
            if samples:
                summary[status][horizon] = {
                    "n": len(samples),
                    "wins": sum(x["excess_pp"] > 0 for x in samples),
                    "median_return": median(x["return_pct"] for x in samples),
                    "spy": samples[0]["spy_pct"],
                    "median_excess": median(x["excess_pp"] for x in samples),
                }
    return {"cutoff": before, "summary": summary, "rows": rows}


def compare(data):
    lines = [
        "## 产业线索与后续结果",
        "",
        (
            f"按 {data['cutoff']} 前已公开的年报，手工核查是否有对外销售、已商业化的 AI 计算、互连、服务器或机器学习云业务。"
            "筛选证据不使用后来业绩。题材和股票池来自今天，不能外推全市场命中率。"
            "经营结果从各家当时最新年报到 FY2025，财年结束日不同。价格结果从 2022 年 11 月 30 日开盘到相应月末附近的周年交易日，均为复权价格变化。"
        ),
        "",
        "| 分组 | 持有 | 公司 | 收益中位数 | SPY | 超额中位数（百分点） | 跑赢 |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for k, name in (("selected", "直接供应"), ("excluded", "未入选")):
        for term, stats in data["summary"][k].items():
            lines.append(
                f"| {name} | {term} | {stats['n']} | {stats['median_return']:+.1f}% | {stats['spy']:+.1f}% | {stats['median_excess']:+.1f} | {stats['wins']} |"
            )
    lines += [
        "",
        "| 标的 | 截止日归类 | 营收累计 | 营收年化 | 经营现金流 | 营业利润 | 36 月股价 | 最大回撤 |",
        "|---|---|---:|---:|---|---|---:|---:|",
    ]

    def change(x, field):
        first = x["base"].get(field)
        last = x["outcome"].get(field)
        if first is None or last is None:
            return "—"
        if first <= 0 < last:
            return "转正"
        if first < 0 and last < first:
            return "负值扩大"
        return "增加" if last > first else "下降" if last < first else "持平"

    for x in sorted(
        data["rows"],
        key=lambda r: ("selected", "excluded", "unavailable").index(r["status"]),
    ):
        key = f"[{x['symbol']}]({x['source']})" if x.get("source") else x["symbol"]
        if x["status"] == "unavailable":
            lines.append(f"| {key} | 不可评估 | — | — | — | — | — | — |")
            continue
        period = x["periods"].get("36m")
        prices = (
            f"{period['return_pct']:+.1f}% | {period['max_drawdown_pct']:.1f}%"
            if period
            else "— | —"
        )
        group = x.get("role") or "未入选"
        lines.append(
            f"| {key} | {group} | {x['growth_pct']:+.1f}% | {x['cagr_pct']:+.1f}% | {change(x, 'cfo')} | {change(x, 'operating_income')} | {prices} |"
        )
    return lines + [
        "",
        "[截止日原始判据与 FY2025 年报](industry/industry.md) · [逐股随访与起点敏感性](industry/returns.md)",
        "",
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("snapshots", type=Path, nargs="+")
    parser.add_argument(
        "--supplement",
        type=Path,
        help="Only for a new study of pre-sector snapshots with matching statements",
    )
    args = parser.parse_args()
    path = args.folder
    result = {"as_of": datetime.now(timezone.utc).isoformat(), "archives": {}}
    lines = [
        "# 分行业估值与 AI 产业回看",
        "",
        (
            "以下为独立研究情景。未通过主模型复核的标的不产生交易指令。金额为美元，港股为港元。"
            " [月末估值回测与样本清单](backtest.md) · [模型规则与公式](../../../references/sector-models.md)"
        ),
        "",
    ]
    for file in args.snapshots:
        saved = read(file)
        market = saved["market"]
        if market in result["archives"]:
            raise ValueError("Supply one snapshot per market")
        stocks = scenarios(saved, args.supplement)
        raw = saved["valuation"]
        result["archives"][market] = {
            "archive": str(file),
            "day": raw["price_date"],
            "cases": stocks,
        }
        lines += [
            f"## {market} · {raw['price_date']} 收盘",
            "",
            f"行情与财务采集 {raw['assessment_date']}。主模型允许展示 {saved['changes']['summary']['available']} 项，行业模拟带 {sum(bool(r['zone']) for r in stocks)} 项。",
            "",
            *describe(stocks),
        ]
        if raw["skipped_symbols"]:
            lines.append(
                "仅行情 "
                + "、".join(
                    f"{s} {saved['quotes'].get(s, {}).get('last', '—')}"
                    for s in raw["skipped_symbols"]
                )
                + "。"
            )
    if args.supplement:
        lines += [
            "",
            "本次用同财期 Longbridge 报表补充营业利润和年度 EPS。补充数据为本次研究时重新取得，不回填原始历史快照。",
            "",
        ]
    result["industry"] = joined(
        read(path / "industry/industry.json"), read(path / "industry/returns.json")
    )
    lines += compare(result["industry"])
    write_json(path / "study.json", result)
    (path / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(path / "report.md")


if __name__ == "__main__":
    main()
