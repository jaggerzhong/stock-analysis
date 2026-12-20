"""Standalone V2.10 research report. Rendering reads no files or live quotes."""

from html import escape

from harness import v29_report as report
from harness.v29_report import _pct, _points, _table

BASE = {"v1": "V1", "v29": "V2.9 基线", "watchlist": "满仓等权", "v210": "V2.10"}
VARIANTS = {
    "v29": "V2.9 基线",
    "data_only": "仅补资料",
    "timing_only": "仅改第二档日期",
    "v210": "V2.10",
    "matched_equal": "同日加仓的等权组",
    "reserve": "仅月初调仓",
    "first_only": "只加第一档",
    "wait": "第二档只增加等待",
    "rising": "第二档只增加均线上行",
}
FIELDS = {
    "four": "连续四季",
    "shares": "股本（排除年度代理）",
    "debt": "净债务",
    "fcf": "自由现金流金额",
    "cash_sign": "现金流正负可判",
    "valued": "可估值",
    "active": "符合主动条件",
    "ranked": "参与排名",
    "tilted": "偏离等权",
}


def _comparison(models, names):
    html = report._comparison(models, names)
    return html.replace("<tr><td>V2.10</td>", '<tr class="focus"><td>V2.10</td>')


def _labels(html):
    # Translate both visible slot names and the corresponding SVG/CSS IDs.
    return (
        html.replace("V2.9", "V2.10")
        .replace("V2.8", "V2.9")
        .replace("v29", "v210")
        .replace("v28", "v29")
    )


def _views(result):
    """Map presentation slots on local copies only. Never mutate the controls."""
    daily = [
        {
            "day": d["day"],
            "watchlist": d["watchlist"],
            "v1": d["v1"],
            "v28": d["v29"],
            "v29": d["v210"],
        }
        for d in result["daily"]
    ]
    chart, css = report._chart(daily)
    s = result["stability"]
    slots = {"v1": s["v1"], "v28": s["v29"], "v29": s["v210"]}
    stress = {
        k: {
            **test,
            "models": {
                "watchlist": test["models"]["watchlist"],
                "v29": test["models"]["v210"],
            },
        }
        for k, test in result["tests"].items()
    }
    return (
        _labels(chart),
        _labels(css),
        _labels(report._annual(slots)),
        _labels(report._rolling(slots)),
        _labels(report._stress(stress)),
        report._checks(stress, s["v210"]),
    )


def _coverage(rows):
    comparable = [r for r in rows if r["months"]]
    total = sum(r["months"] for r in comparable)
    summary, changes = [], []
    for field, label in FIELDS.items():
        old = sum(r["prior_" + field] for r in comparable)
        new = sum(r[field] for r in comparable)
        summary.append(
            [label, old, new, f"{new - old:+d}", _pct(new / total if total else None)]
        )
    for r in comparable:
        changes.append(
            [
                r["symbol"],
                r["months"],
                *[
                    f"{r['prior_' + k]} → {r[k]}"
                    if r["prior_" + k] != r[k]
                    else str(r[k])
                    for k in FIELDS
                ],
            ]
        )
    bounded = sum(x.get("bounded", 0) for x in comparable if x["symbol"] == "ANET.US")
    return (
        f"<p>观察表共 {len(rows)} 项。{len(comparable)} 家曾进入美元可比池，合计 {total:,} 个公司月。每家公司在一个月末出现一次计一条，以下各项可以重叠。</p>"
        + _table(["指标", "V2.9", "V2.10", "净变化", "占公司月比例"], summary)
        + f'<p class="hint">ANET 有 {bounded} 个公司月只能由年报和前九个月报表确认现金流方向。该证据不当作精确金额。偏离等权包含上调和下调。</p>'
        + "<details><summary>逐股查看各指标可用月数，箭头从旧版指向新版</summary>"
        + _table(["公司", "入池月数", *FIELDS.values()], changes)
        + "</details>"
    )


def _episodes(rows):
    def count(key):
        return sum(bool(r.get(key)) for r in rows)

    changed = [r for r in rows if r.get("new_second") != r.get("old_second")]
    wins = sum(r["timing_effect"] > 1e-10 for r in changed)
    losses = sum(r["timing_effect"] < -1e-10 for r in changed)
    dates = ["entry", "first", "old_second", "new_second"]
    return (
        f'<p class="note">共 {len(rows)} 个防御月，第一档成交 {count("first")} 次。第二档由 {count("old_second")} 次变为 {count("new_second")} 次。'
        f"第二档成交日或是否成交发生变化的 {len(changed)} 个月中，收益改善 {wins} 次，降低 {losses} 次。</p>"
        + _table(
            [
                "月初入场",
                "第一档",
                "原第二档",
                "新第二档",
                "V2.10",
                "改期增量",
                "第二档增量",
            ],
            [
                [
                    *[r.get(k) or "—" for k in dates],
                    _pct(r["v210"]),
                    _points(r["timing_effect"]),
                    _points(r["second_effect"]),
                ]
                for r in rows
            ],
        )
        + '<p class="hint">日期为开盘成交日，横线表示该档未成交。计入手续费，从本月入场开盘算到下月调仓前开盘，最后一月截至清仓。改期增量相对仅补资料，第二档增量相对只加第一档。两组均用补齐后的资料。</p>'
        + "<details><summary>查看单项过滤条件的成交日与收益</summary>"
        + _table(
            [
                "月初入场",
                "只加第一档",
                "仅等待组成交日",
                "等待组收益",
                "仅上行组成交日",
                "上行组收益",
            ],
            [
                [
                    r["entry"],
                    _pct(r["first_only"]),
                    r.get("wait_date") or "—",
                    _pct(r["wait"]),
                    r.get("rising_date") or "—",
                    _pct(r["rising"]),
                ]
                for r in rows
            ],
        )
        + "</details>"
    )


def _latest(latest, coverage):
    def amount(x):
        return "—" if x is None else f"{x:,.3f}".rstrip("0").rstrip(".")

    by_symbol = {r["symbol"]: r for r in latest}
    exclusions = {
        "SPCX.US": "新上市证券，历史行情覆盖不足",
        "2513.HK": "港股单列，经营报表以人民币计",
    }
    limits = {
        "ok": None,
        "pending_8k": "公告待核",
        "missing_or_invalid_quarters": "季度数据不足",
        "missing_net_debt": "缺净债务",
        "missing_shares": "缺股本",
        "low_incremental_return": "增量回报未过门槛",
        "outside_search_range": "市场隐含增速超出求解范围",
        "not_monotone": "无法唯一反推增速",
        "incomplete_financials": "经营数据不完整",
        "stale_quarter": "季度数据过旧",
        "nonpositive_normalized_margin": "正常化利润率非正",
        "nonpositive_equity_value": "模型股权价值非正",
        "expansion_destroys_value": "扩张降低估值",
    }
    rows = []
    for c in coverage:
        r = by_symbol[c["symbol"]]
        basis = r.get("basis")
        basis = {
            "incomplete": "资料不全",
            "non_company": "行情观察",
            "TTM": "近四季",
            "TTM_reference": "近四季（仅展示）",
            "ttm": "近四季",
            "Q": "单季",
            "9M": "前九月",
            "H1": "上半年",
            "FY": "全年",
        }.get(basis, basis)
        if r.get("preliminary"):
            basis = f"{basis}初值"
        reason = exclusions.get(c["symbol"], c.get("reason"))
        detail = r.get("reason")
        if c["months"]:
            reason = limits.get(detail, "估值需复核" if detail else None)
            if c["symbol"] in ("DUK.US", "COIN.US"):
                reason = (
                    "需单独建模监管资本回收"
                    if c["symbol"] == "DUK.US"
                    else "客户托管资金待剥离"
                )
        elif detail and detail != reason:
            reason = "，".join(filter(None, [reason, detail]))
        rows.append(
            [
                r["symbol"],
                r.get("asof") or "—",
                r.get("end") or "—",
                r.get("filed") or "—",
                basis or "—",
                r.get("currency") or "—",
                amount(r.get("revenue")),
                amount(r.get("operating")),
                reason or "—",
            ]
        )
    return _table(
        [
            "观察项",
            "观察日",
            "报告期末",
            "该期披露日",
            "口径",
            "币种",
            "收入",
            "经营利润",
            "限制或未入池原因",
        ],
        rows,
    )


def render(r):
    """Generate one HTML string from the completed V2.10 experiment."""
    test = r["tests"]["main"]
    models = test["models"]
    v, old = models["v210"], models["v29"]
    p = r["stability"]["v210"]["paired"]
    chart, css, annual, rolling, stress, checks = _views(r)
    if r["assessment"]["stable"]:
        title = "V2.10 通过本轮历史稳定性检验"
    elif r["assessment"]["main_pass"]:
        title = "主期收益更高、回撤更浅，尚未通过稳定性检验"
    else:
        title = "V2.10 未能同时跑赢等权并降低回撤"
    data = models["data_only"]["cagr"] - old["cagr"]
    timing = v["cagr"] - models["data_only"]["cagr"]
    alt = r["without_bounds"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>V2.10 观察列表回测</title><style>{report.STYLE}{css}</style></head><body><main>
<header><small>V2.10　/　{escape(test["start"])} 至 {escape(test["end"])}　/　{test["months"]} 个月</small>
<h1>{title}</h1><p>相对同池满仓等权，年化差为 {_points(v["excess"])} 个百分点，最大回撤改善 {_points(v["dd_improved"])} 个百分点。
相对 V2.9，年化差为 {_points(v["cagr"] - old["cagr"])} 个百分点，回撤改善 {_points(v["mdd"] - old["mdd"])} 个百分点。</p>
<nav><a href="#nav">净值</a><a href="#increment">增量</a><a href="#entry">加仓日期</a>
<a href="#data">资料覆盖</a><a href="#checks">稳定性</a><a href="#panel">完整观察表</a></nav></header>
<section id="nav"><h2>同一观察池的扣费表现</h2>{_comparison(models, BASE)}
<p class="hint">除特别说明，差值均相对满仓等权，以百分点表示，正值有利。使用未舍入值计算。交易额含买入与卖出。</p>{chart}</section>
<section id="increment"><h2>补充财报与调整第二档的影响</h2>
<p class="note">从 V2.9 出发，先补充资料，年化变化 {_points(data)} 个百分点。再调整第二档，额外变化 {_points(timing)} 个百分点。
在相同加仓日期下，主动选股相对等权的年化差为 {_points(v["cagr"] - models["matched_equal"]["cagr"])} 个百分点。</p>
{_comparison(models, VARIANTS)}
<p class="hint">仅改日期组沿用旧资料，其余新组合均补齐可核实资料，选股权重和风险上限沿用 V2.9。只等待、只看均线和只加第一档用于拆解，未按结果替换主方案。</p></section>
<section id="entry"><h2>第二档等待确认的收益与代价</h2>
<p>防御月先留 10% 现金。第一档沿用旧规则，投入一半现金。第二档仍要求 SPY 和至少六成成熟股票连续两日站上各自 20 日均线，还要第一档成交后已有五个收盘（含成交日），且 SPY 的 20 日均线高于五个交易日前。每日收盘检查，次日开盘按现有持股比例加仓，月末重置。</p>
{_episodes(r["episodes"])}</section>
<section id="data"><h2>财报覆盖增加了多少</h2>{_coverage(r["coverage"])}
<p>事后追加的敏感性检验保留 ANET，但在只能确认现金流符号的月份将它降为等权，其他股票重新排名。组合年化为 {_pct(alt["cagr"])}，最大回撤为 {_pct(alt["mdd"])}。此项不参与主方案选择。</p>
<p>月初单股目标最高 {_pct(v["target_max"])}。月内按持股比例增持，不重新分配风险预算，持有期间单股收盘权重最高为 {_pct(v["close_max"])}（{v["max_symbol"]}，{v["max_day"]}）。有 {r["diagnostics"]["inherited"]} 个月继承了等权底仓的单股方差贡献超限。</p></section>
<section id="checks"><h2>逐年表现与稳定性</h2>{annual}
<p class="hint">按连续持仓计算自然年收益。最后一年仅计已覆盖月份，不纳入完整年度胜率。</p>{rolling}
<p class="hint">逐月展示当月收益差，其他窗口展示年化差。滚动窗口相互重叠。</p>
<p>按三个月为一块，配对重抽样 5,000 次，年化差第 5 至第 95 百分位为 {_points(p["p05"])} 至 {_points(p["p95"])} 个百分点。</p>
<h3>成本、剔除个股与分段复核</h3>{stress}
<p>稳定性检验要求主期及上表前三项均跑赢等权且最大回撤更浅，三个滚动期限和完整年度胜率均超过一半，重抽样下界为正。后三项另作参考。</p>
<p class="note">{checks}</p></section>
<section id="panel"><h2>完整观察表与各自可用的经营资料</h2>
<p>金额单位为百万，保留各自报表币种。观察日与报告期末分列。季度、半年和近四季金额不可直接横比。未进入美元组合的公司单列，部分期间缺失，横线不代表零。</p>
<p>表中标有“仅展示”的四家公司使用可核验的原始财报补充期末资料，保留估值与公告限制。MRVL 只列截至 8 月的四季合计。11 月末展示数据不参与主期最后一次调仓。</p>
{_latest(r["latest"], r["coverage"])}
<p class="hint">只用信号日前已公开的记录。自由现金流按经营现金流减现金资本支出计算。各次模拟以现金起步，月末决策，下一开盘成交，主期单边费用 0.05%，现金不计息，期末清仓。最大回撤看每日收盘净值。</p>
<p>观察表有事后筛选与幸存者偏差，已多次回看这一段历史。结果仅用于研究，未改变交易控制。</p></section>
</main></body></html>"""
