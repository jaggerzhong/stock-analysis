"""Render the frozen V2.9 comparison as a standalone, offline HTML document."""

from html import escape
from math import ceil
from statistics import median

MODELS = {
    "v1": ("V1", "#91502c"),
    "v28": ("V2.8", "#7756ad"),
    "watchlist": ("满仓等权", "#19509a"),
    "v29": ("V2.9", "#00785f"),
}
STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f2f5f4;color:#16303a;
font:16px/1.65 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
main{max-width:1120px;margin:auto;padding:clamp(10px,3vw,28px)}
header,section{background:white;border:1px solid #d5e1de;border-radius:14px;
padding:clamp(15px,3vw,34px);margin-bottom:16px}header{background:#113d42;color:white}
h1{font-size:clamp(25px,4vw,38px);line-height:1.3;margin:12px 0}h2{font-size:23px;margin:0}
header small,header a{color:#b5f6db}nav{display:flex;gap:6px 18px;flex-wrap:wrap;margin-top:16px}
small,nav,.hint{font-size:14px}p{margin:12px 0}.hint,small{color:#48606a}
.note{padding:10px 15px;background:#f8f4eb;border-left:4px solid #b4772a}
.scroll{overflow:auto;margin:14px 0}table{border-collapse:collapse;width:100%;
font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap;font-size:14px}
th,td{padding:9px 12px;border-bottom:1px solid #d5e1de}th{background:#edf3f2;color:#415861}
td:first-child,th:first-child{text-align:left;position:sticky;left:0;background:#f3f7f6;font-weight:600}
tr.focus td{background:#e1f4ee;font-weight:600}label{margin-right:12px;cursor:pointer;font-weight:600}
input{vertical-align:middle}svg{display:block;width:100%;margin:10px 0}
@media print{body{background:white}header{color:black}header small{color:black}nav{display:none}
.scroll{overflow:visible}table{font-size:10px}th,td{padding:4px}svg,table{break-inside:avoid}}
"""


def _pct(value):
    return "—" if value is None else f"{value:.2%}"


def _points(value):
    return "—" if value is None else f"{100 * value:+.2f}"


def _wins(row):
    return (
        f"{row['wins']}/{row['count']} · {row['win_rate']:.0%}" if row["count"] else "—"
    )


def _table(head, rows):
    def cells(tag, values):
        return "".join(f"<{tag}>{escape(str(v))}</{tag}>" for v in values)

    body = "".join(
        ('<tr class="focus">' if row[0] == "V2.9" else "<tr>")
        + cells("td", row)
        + "</tr>"
        for row in rows
    )
    return (
        '<div class="scroll"><table><thead><tr>'
        + cells("th", head)
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
    )


def _chart(daily):
    # Sibling selectors keep the legend interactive without scripts or a network.
    rules, legend, lines = [], [], []
    top = ceil(max(float(row[k]) for row in daily for k in MODELS))
    for k, (name, color) in MODELS.items():
        rules.append(f"#show-{k}:not(:checked) ~ svg #line-{k}{{display:none}}")
        legend.append(
            f'<input id="show-{k}" type="checkbox" checked style="accent-color:{color}">'
            f'<label for="show-{k}" style="color:{color}">{name}</label>'
        )
        points = " ".join(
            f"{45 + 870 * i / max(1, len(daily) - 1):.2f},{264 - 245 * float(row[k]) / top:.2f}"
            for i, row in enumerate(daily)
        )
        dash = ' stroke-dasharray="6 4"' if k == "v28" else ""
        lines.append(
            f'<polyline id="line-{k}" points="{points}" fill="none" stroke="{color}" '
            f'stroke-width="2.3"{dash}/>'
        )
    grid = []
    for n in range(0, top + 1, max(1, ceil(top / 8))):
        y = 264 - 245 * n / top
        grid.append(
            f'<path d="M45 {y} H915" stroke="#d6e3e1"/><text x="8" y="{y + 5}">{n}</text>'
        )
    for i in range(6):
        day = escape(daily[round(i * (len(daily) - 1) / 5)]["day"][:7])
        grid.append(
            f'<text x="{45 + i * 174}" y="290" text-anchor="middle">{day}</text>'
        )
    return (
        "<h3>每投入 1 美元的模拟净值</h3><div>"
        + "".join(legend)
        + '<svg viewBox="0 0 960 300" fill="#4c606b" role="img" aria-label="每日收盘净值曲线">'
        + "".join(grid + lines)
        + "</svg></div><small>勾选图例可切换曲线。虚线表示 V2.8。</small>",
        "".join(rules),
    )


def _comparison(models, names):
    return _table(
        [
            "组合",
            "累计收益",
            "复合年化",
            "最大回撤",
            "年化差",
            "回撤改善",
            "年交易额 / 净值",
        ],
        [
            [
                label,
                _pct(m["total"]),
                _pct(m["cagr"]),
                _pct(m["mdd"]),
                _points(m["excess"]) if key != "watchlist" else "—",
                _points(m["dd_improved"]) if key != "watchlist" else "—",
                f"{m['annual_gross_notional']:.2f} 倍",
            ]
            for key, label in names.items()
            for m in [models[key]]
        ],
    )


def _annual(stability):
    yearly = {k: {x["year"]: x for x in s["annual"]} for k, s in stability.items()}
    return _table(
        ["年份", "V1", "V2.8", "V2.9", "满仓等权", "V2.9 收益差"],
        [
            [
                y if row["complete"] else f"{y} · {row['months']} 个月",
                *[_pct(yearly[k][y]["model_return"]) for k in ("v1", "v28", "v29")],
                _pct(row["benchmark_return"]),
                _points(row["excess"]),
            ]
            for y, row in yearly["v29"].items()
        ],
    )


def _rolling(stability):
    rows = []
    for name, key in (
        ("完整自然年", None),
        ("逐月", "1"),
        ("滚动 12 个月", "12"),
        ("滚动 24 个月", "24"),
        ("滚动 36 个月", "36"),
    ):
        parts = [
            stability[k]["full_years"] if key is None else stability[k]["rolling"][key]
            for k in ("v1", "v28", "v29")
        ]
        # Display one-month gains directly to avoid annualizing a single rebound.
        if key == "1":
            diffs = [x["excess"] for x in parts[-1]["windows"]]
            mid, low = median(diffs), min(diffs)
        else:
            mid, low = parts[-1]["median"], parts[-1]["worst"]
        rows.append([name, *map(_wins, parts), _points(mid), _points(low)])
    return _table(
        ["区间", "V1 胜率", "V2.8 胜率", "V2.9 胜率", "V2.9 中位差", "最差"], rows
    )


def _stress(tests):
    names = {
        "20bp": "单边成本 0.20%",
        "no_sndk": "剔除 SNDK",
        "no_leaders": "剔除 SNDK、NVDA、SMCI",
        "first": "主期前段",
        "last": "主期后段",
        "early": "更早区间",
    }
    rows = []
    for k, name in names.items():
        section = tests[k]
        v, b = (section["models"][m] for m in ("v29", "watchlist"))
        rows.append(
            [
                name,
                section["start"][:7] + " 至 " + section["end"][:7],
                _pct(v["cagr"]),
                _pct(b["cagr"]),
                _points(v["excess"]),
                _pct(v["mdd"]),
                _points(v["dd_improved"]),
            ]
        )
    return _table(
        ["情形", "时间", "V2.9 年化", "等权年化", "年化差", "V2.9 回撤", "回撤改善"],
        rows,
    )


def _checks(tests, stability):
    """Explain each stability condition separately from the main objective."""
    windows = stability["rolling"]
    tests_by_name = {
        "完整年度胜率过半": (stability["full_years"]["win_rate"] or 0) > 0.5,
        **{
            f"{k} 个月胜率过半": (windows[k]["win_rate"] or 0) > 0.5
            for k in ("12", "24", "36")
        },
        "重抽样下界为正": (stability["paired"]["p05"] or 0) > 0,
    }
    for k, label in (
        ("20bp", "高费用"),
        ("no_sndk", "剔除 SNDK"),
        ("no_leaders", "同时剔除三家公司"),
    ):
        v = tests[k]["models"]["v29"]
        tests_by_name[label] = v["excess"] > 1e-10 and v["dd_improved"] > 1e-10
    failed = [k for k, passed in tests_by_name.items() if not passed]
    if not failed:
        return "附加稳定性条件均已满足。"
    return "未通过的附加条件包括" + "、".join(failed) + "。"


def _valuation(summary):
    rows, counts = [], []
    for h in ("12", "24", "36"):
        x = summary[h]
        counts.append(
            [
                h + " 个月",
                x["months"],
                x["pending"],
                x["pool_n"],
                x["valued_n"],
                x["active_n"],
                x["anchored_n"],
            ]
        )
        for group, label in (("all", "可估值"), ("active", "符合主动条件")):
            g = x[group]
            ic = g["rank_ic"]
            rows.append(
                [
                    h + " 个月",
                    label,
                    g["eligible_months"],
                    "—" if ic is None else f"{ic:+.3f}",
                    _pct(g["positive_ic_share"]),
                    _points(g["spread"]),
                    _points(g["cheap_excess"]),
                ]
            )
    return (
        _table(
            [
                "持有期",
                "范围",
                "分组月数",
                "平均秩相关",
                "相关为正占比",
                "相对便宜组减昂贵组",
                "相对便宜组减全池",
            ],
            rows,
        )
        + "<details><summary>查看各持有期的估值覆盖</summary>"
        + _table(
            [
                "持有期",
                "到期月",
                "未到期月",
                "公司月",
                "可估值",
                "符合主动条件",
                "年报校准",
            ],
            counts,
        )
        + "<small>公司月统计已到期的观察记录。年报校准与主动条件可能重合。</small></details>"
    )


def _episodes(result):
    data = result["episodes"]
    m = result["tests"]["main"]["models"]
    stage = result["first_only"]
    return (
        "<h3>把两次加仓拆开看</h3>"
        + _table(
            ["同一套选股", "年化收益", "最大回撤"],
            [
                [label, _pct(model["cagr"]), _pct(model["mdd"])]
                for label, model in (
                    ("只在月初调仓", m["selection_only"]),
                    ("只执行第一档", stage),
                    ("两档都执行", m["v29"]),
                )
            ],
        )
        + "<p class='hint'>只执行第一档是事后拆解。以下各月从本月首次调仓前的开盘算至下一月调仓前的开盘，最后一月截至清仓。差值按百分点计，包含成本和上一月持仓差异带来的换手影响。</p>"
        + "<details><summary>查看每个防御月的成交日期和收益变化</summary>"
        + _table(
            [
                "建仓或调仓",
                "首次加仓",
                "第二次加仓",
                "未加仓收益",
                "第一档增量",
                "第二档增量",
                "两档总增量",
            ],
            [
                [
                    x["entry"],
                    x["first"] or "—",
                    x["second"] or "—",
                    _pct(x["without_add"]),
                    _points(x["first_effect"]),
                    _points(x["second_effect"]),
                    _points(x["difference"]),
                ]
                for x in data
            ],
        )
        + "</details>"
    )


def _coverage(result):
    rows = result["coverage"]
    d = result["diagnostics"]
    x = result["tests"]["main"]["models"]["v29"]
    return (
        f"<p>{len(rows)} 项中有 {len(d['pool'])} 家进入过组合，{len(d['ranked'])} 家参与过排序。"
        f"月初单股目标最高 {_pct(x['target_max'])}，持有期间 {x['max_symbol']} 权重曾升至 {_pct(x['close_max'])}。"
        f"有 {d['inherited']} 个月仍存在从等权底仓继承的单股方差贡献超限。</p>"
        + "<details><summary>查看完整观察表和覆盖缺口</summary>"
        + _table(
            [
                "观察项",
                "首次入池",
                "持有月数",
                "可排序月数",
                "偏离等权月数",
                "未纳入原因",
            ],
            [
                [
                    r["symbol"],
                    r["first"] or "—",
                    r["months"],
                    r["ranked"],
                    r["tilted"],
                    "历史行情窗口缺失"
                    if (r["reason"] or "").startswith("Missing cache")
                    else r["reason"] or "—",
                ]
                for r in rows
            ],
        )
        + "</details>"
    )


def render(result):
    """Render a completed research run without reading or changing its inputs."""
    tests, s, d = (result[k] for k in ("tests", "stability", "diagnostics"))
    main = tests["main"]
    m, p = main["models"], s["v29"]["paired"]
    v = m["v29"]
    chart, css = _chart(result["daily"])
    verdict = result["assessment"]
    if verdict["stable"]:
        title = "V2.9 通过本次历史稳定性检验"
    elif verdict["main_pass"]:
        title = "V2.9 在主期收益更高、回撤更浅，稳定性仍待验证"
    else:
        title = "V2.9 未能同时提高收益和降低回撤"
    split = {
        "v28": "V2.8",
        "selection_only": "只改选股",
        "timing_only": "只改加仓",
        "equal_reentry": "等权组合按相同日期加仓",
        "full_selection": "新选股满仓",
        "no_value": "去掉 DCF 折价排名项",
        "v29": "V2.9",
    }
    selection = v["cagr"] - m["equal_reentry"]["cagr"]
    timing = v["cagr"] - m["selection_only"]["cagr"]
    drawdown = "缩小" if v["dd_improved"] >= 0 else "扩大"
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>V2.9 观察列表回测</title><style>{STYLE}{css}</style></head><body><main>
<header><small>观察列表回测　 /　 {escape(main["start"])} 至 {escape(main["end"])}　 /　 {main["months"]} 个月</small>
<h1>{title}</h1><p>相对同池满仓等权，年化收益差为 {_points(v["excess"])} 个百分点，最大回撤{drawdown} {abs(100 * v["dd_improved"]):.2f} 个百分点。
滚动三年跑赢等权的窗口占 {_pct(s["v29"]["rolling"]["36"]["win_rate"])}。</p>
<nav><a href="#nav">收益和回撤</a><a href="#before">选股与加仓</a><a href="#years">逐年表现</a>
<a href="#pressure">压力测试</a><a href="#value">估值检验</a><a href="#notes">局限</a></nav></header>
<section id="nav"><h2>同一观察池的四组结果</h2>
{_comparison(m, {k: pair[0] for k, pair in MODELS.items()})}
<p class="hint">除特别说明，收益差和回撤改善均以满仓等权为参照，单位为百分点，正值有利。差值使用未舍入数。交易额合计买入与卖出。</p>{chart}</section>
<section id="before"><h2>选股和加仓各带来多少变化</h2>
<p class="note">保持加仓日期一致，V2.9 相对等权选股的年化差为 {_points(selection)} 个百分点。
保持新选股规则一致，月内加仓带来的年化差为 {_points(timing)} 个百分点。两项对照基准不同，不能相加。</p>
{_comparison(m, split)}
<p>V2.8 和 V2.9 分别有 {d["flat28"]} 和 {d["flat29"]} 个月保持等权分配。相对同仓位等权，平均主动份额由 {_pct(d["active_share28"])} 变为 {_pct(d["active_share29"])}。</p>
<p>共 {d["defensive"]} 个防御月，首次加仓 {d["first_add"]} 次，第二次加仓 {d["second_add"]} 次。防御月中有 {d["improved_months"]} 个月，加仓后的收益高于只改选股的组合。</p>
{_episodes(result)}
<details><summary>查看选股权重与加仓条件</summary>
<p>至少四家合格时，按五年模型增长、兑现能力、中期动量和 DCF 折价的相对排名，分别赋权 35%、25%、30% 和 10%。动量使用 126 日与 252 日两个区间，跳过最近 21 个交易日。保留原有兑现和风险限制，单股相对等权偏离最多 45%。</p>
<p>月末 SPY 低于 63 日均线且站上各自均线的成熟股票不足 40% 时留出 10% 现金。SPY 连续两天站上 10 日均线且每天至少一半成熟股票也达标，投入一半现金。第二档要求连续两天站上 20 日均线，比例提高至 60%，投入余款。每日最多推进一档，下一开盘按比例增持，月末重新评估。</p></details></section>
<section id="years"><h2>逐年收益与滚动胜率</h2>{_annual(s)}
<p class="hint">逐年收益按连续持仓计算。未满一年的部分列实际收益，不计入完整自然年胜率。</p>
{_rolling(s)}
<p class="hint">逐月展示当月差值，其他窗口使用年化差。相邻窗口重叠，不能当作独立试验。</p>
<p>按 3 个月为一块配对重抽样 5,000 次，V2.9 年化差的第 5 至 95 百分位为 {_points(p["p05"])} 至 {_points(p["p95"])} 个百分点。</p></section>
<section id="pressure"><h2>压力测试与不同起点</h2>{_stress(tests)}
<p>主期要求年化收益高于等权、最大回撤更浅。通过稳定性检验还需三个滚动期限及完整年度的胜率均过半，重抽样年化差第 5 百分位为正，且表中前三项均同时提升收益、降低回撤。后三项用于分段复核。</p>
<p class="note">{_checks(tests, s["v29"])}</p></section>
<section id="value"><h2>估值折价能否预示后续回报</h2>
<p>在每个月末按 V2.8 基准 DCF 价值除以收盘价再减一排序，观察下次开盘买入并持有至到期月末的结果。秩相关为正意味着模型给出的上涨空间越大，后续收益排名往往越高。</p>
{_valuation(result["valuation"])}
<p>保留高于上行情景时正向增配减半的限制，去掉 10% 的 DCF 折价分位项，其他信号不加权补足。年化收益从 {_pct(v["cagr"])} 变为 {_pct(m["no_value"]["cagr"])}。这项检查在看到估值标签后增加，仅供诊断。</p>
<p class="hint">按 DCF 价值与现价的比值分组，至少四家才分组。相对便宜组和昂贵组各约占三分之一，即使在相对便宜组里，股价也可能高于估值。表中收益差为各月累计持有收益差的平均值，单位为百分点。全池在起始日等权买入并持有至到期。各持有期有重叠，未来收益仅用于检验。</p></section>
<section id="notes"><h2>回测边界</h2><p>沿用 V2.8 冻结资料及 V1 扩容规则。每月收盘后确定目标，下一交易日开盘调仓。主期按单边 0.05% 扣费，现金零利息，期末清仓，按每日收盘净值计算回撤。</p>
{_coverage(result)}
<p>现有观察表为事后选取，可比公司随数据覆盖变化。样本有幸存者偏差，历史区间已经多次用于研究。结果只描述模拟表现，仍需独立期间验证。默认估值与实际交易规则保持不变。</p></section>
</main></body></html>"""
