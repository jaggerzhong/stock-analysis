"""Standalone Chinese reports. No network assets or browser state required."""

from html import escape
from urllib.parse import urlsplit

from harness.v2_backtest import _csv
from harness.v29_report import STYLE
from harness.v29_report import _pct as pct
from harness.v29_report import _table as table
from harness.v212_current import STATES
from harness.v212_replay import FOCUS

CSS = (
    STYLE
    + """
main{max-width:1280px}header{background:#103c45}nav a,header small{color:#bcf6e9}
h1{font-weight:625}h2{margin-bottom:12px}h3{margin-top:24px}
details{border-top:1px solid #dfebea;padding:10px 0}summary{cursor:pointer;color:#125d5b;font-weight:600}
a{color:#116960}input,select{background:#fff;color:inherit;border:1px solid #9eb9b6;padding:10px;border-radius:6px;max-width:100%;font-size:14px}
tbody tr:hover td{background:#e9f5f1}#watch td:last-child,#chain td:last-child{white-space:normal;min-width:250px;text-align:left}
#watch .scroll{max-height:76vh}#watch th{position:sticky;top:0;z-index:1}#watch th:first-child{z-index:2}
small{overflow-wrap:anywhere}.cards{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(180px,1fr))}
.cards div{padding:12px;background:#20505a;border-radius:10px}.cards b{display:block;color:#abf3dd;font-size:23px}
@media print{#watch .scroll{max-height:none}#watch td:last-child,#chain td:last-child{min-width:90px}table{break-inside:auto}tr{break-inside:avoid}input,select{display:none}.cards b{color:black}}
"""
)
FILTER = """<script>
const rows=Array.from(document.querySelector('#watch tbody').rows), q=document.getElementById('query'), state=document.getElementById('state');
function update(){let n=0;for(const r of rows){r.hidden=!(r.cells[0].textContent.toLowerCase().includes(q.value.toLowerCase().trim())&&(!state.value||r.cells[6].textContent===state.value));if(!r.hidden)n++}document.getElementById('matches').textContent=n+' / '+rows.length+' 项'}
q.addEventListener('input',update);state.addEventListener('change',update);update();
</script>"""


def _money(x):
    return f"{x:,.2f}" if x is not None else "—"


def _range(x):
    return f"{_money(x[0])}–{_money(x[-1])}" if x else "—"


def _code(s):
    return s.removesuffix(".US")


def _head(title, sub, cards, links):
    tiles = "".join(
        f"<div><small>{escape(label)}</small><b>{escape(value)}</b></div>"
        for label, value in cards
    )
    nav = "".join(f'<a href="#{key}">{label}</a>' for key, label in links.items())
    return f'<header><small>投资研究　/　冻结基线 V2.11　/　仅研究</small><h1>{escape(title)}</h1><p>{escape(sub)}</p><div class="cards">{tiles}</div><nav>{nav}</nav></header>'


def _link(url, index):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return ""
    return f'<a href="{escape(url)}">{index} · {escape(p.hostname)}</a>'


Z_ZONE_LABELS = {
    "buy_zone": "买区",
    "undervalued": "偏低",
    "fair": "合理",
    "overvalued": "偏高",
    "sell_zone": "卖区",
}


def _z_label(z):
    if not z or not z.get("z_prudent_mid"):
        return "—"
    zone = Z_ZONE_LABELS.get(z.get("z_prudent_zone"), z.get("z_prudent_zone") or "—")
    return f"{zone} ({_money(z['z_prudent_mid'])})"


def _company(r, c):
    v = r["estimate"]
    restriction = "、".join(r["legacy_reasons"]) or "须另核账户与市场额度"
    paragraphs = [
        f"盈利假设　{c['driver']}",
        f"证伪条件　{c['invalidate']}",
        f"下次核实　{c['next_check']}",
        f"执行限制　{restriction}。{r['decision']['next']}",
    ]
    if c.get("target"):
        a = c["target"]
        paragraphs.append(
            f"留档预测　{a['period']} 收入 {a['revenue_bn']} 十亿美元，来源 {a['source']}"
        )
    if v:
        a = v["base"]
        imp_note = (
            f"，反向 DCF 隐含五年营收增速 {pct(r['implied_growth_5y'])}"
            if r.get("implied_growth_5y") is not None
            else ""
        )
        paragraphs.append(
            f"基准情景　首年增长 {pct(a['growth1'])}，第三年收入 {a['sales3'] / 1000:,.2f}、第五年收入 {a['sales5'] / 1000:,.2f} 十亿美元，第五年营业利润率 {pct(a['margin5'])}，折现率 {pct(a['rate'])}，终值占比 {pct(a['terminal_share'])}。行业倍数交叉估值 {_money(v['check'])} 美元，分歧 {v['spread']:.2f} 倍{imp_note}。"
        )
    if r.get("z_hybrid_ref"):
        z = r["z_hybrid_ref"]
        paragraphs.append(
            f"Z-Hybrid 赔率参考（仅研究）　Z-Prudent 中枢 {_money(z.get('z_prudent_mid'))}、买区 {_range(z.get('z_prudent_buy'))}、定位 {Z_ZONE_LABELS.get(z.get('z_prudent_zone'), '—')}；Z-Authentic 中枢 {_money(z.get('z_authentic_mid'))}、定位 {Z_ZONE_LABELS.get(z.get('z_authentic_zone'), '—')}。"
        )
    if r.get("cape_risk"):
        a = r["cape_risk"]
        paragraphs.append(
            "席勒风险参考　"
            + (
                "、".join(a.get("flags") or [])
                or str(a.get("rank") if a.get("rank") is not None else "缺可比分位")
            )
        )
    for label, items in (
        ("本期变化", c["changes"]),
        ("缺口", c.get("gaps", []) + c.get("later_gaps", [])),
    ):
        if items:
            paragraphs.append(label + "　" + "。".join(items))
    sources = list(
        dict.fromkeys(c["sources"] + [e["source"] for e in c.get("later_events", [])])
    )
    urls = "　".join(_link(u, i) for i, u in enumerate(sources, 1))
    return (
        "<details><summary>"
        + escape(_code(r["symbol"]) + " " + r["name"] + " · " + r["decision"]["action"])
        + "</summary>"
        + "".join("<p>" + escape(x) + "</p>" for x in paragraphs)
        + "<small>"
        + urls
        + "</small></details>"
    )


def _close(d):
    rows = d["rows"]
    t = d["thesis"]
    a = t["industry"]
    n = sum(bool(r["estimate"]) for r in rows)
    eligible = [r for r in rows if r["entry"]]
    inside = sum(r["entry"][0] <= r["price"] <= r["entry"][1] for r in eligible)
    parts = [
        _head(
            "观察列表与条件复核",
            "　".join(m + " 收盘 " + meta["day"] for m, meta in d["markets"].items()),
            [
                ("观察项", str(len(rows))),
                ("重算估值", str(n)),
                ("原条件区", str(len(eligible))),
                ("收盘在区间", str(inside)),
            ],
            {
                "watch": "完整清单",
                "assume": "公司依据与复查",
                "chain": "产业覆盖",
                "cut": "信息时点",
            },
        )
    ]
    put = parts.append
    put(
        '<section id="watch"><h2>估值与上车条件</h2><p>研究估值展示分行业情景。条件区沿用原日常复核办法，来自原复核列，不能用新估值直接打折。原交易冻结继续有效。缺少有效买点时显示横线。</p>'
    )
    put(
        '<input type="search" id="query" aria-label="代码或名称" placeholder="输入代码或名称"> <select id="state" aria-label="状态"><option value="">全部状态</option>'
        + "".join(
            "<option>" + escape(s) + "</option>"
            for s in sorted({STATES[r["state"]] for r in rows})
        )
        + '</select> <small id="matches"></small>'
    )
    order = ("conditional", "review", "scenario", "missing", "tracking")
    put(
        table(
            [
                "公司",
                "收盘",
                "研究区间",
                "研究中枢",
                "原复核区间",
                "条件上车区",
                "状态",
                "路径",
                "隐含5年增速",
                "Z-Prudent参考",
                "当前检查",
            ],
            [
                [
                    _code(r["symbol"]) + " " + r["name"],
                    _money(r["price"]) + " " + r["currency"],
                    _range(r["band"]),
                    _money(r["band"][1] if r["band"] else None),
                    _range(r["review_band"]),
                    _range(r["entry"]),
                    STATES[r["state"]],
                    r["source"],
                    pct(r["implied_growth_5y"]) if r.get("implied_growth_5y") is not None else "—",
                    _z_label(r.get("z_hybrid_ref")),
                    r["decision"]["action"] + "。" + r["reason"],
                ]
                for r in sorted(
                    rows, key=lambda x: (order.index(x["state"]), x["symbol"])
                )
            ],
        )
    )
    put(
        '<p class="note">区间是条件情景，股价可跌破下沿。零代表悲观情景扣除净债务后股权估算不为正。现有业务外的新产品、政策与结构性变化需要另核。减仓观察只适用于已持有股票的研究。</p></section>'
    )
    put(
        '<section id="assume"><h2>公司依据与复查</h2><p>客户和付费场景为待验证的盈利假设。展开查看来源、失效条件和下一项核查。缺少披露日期时按事件复核。</p>'
    )
    for r in sorted(rows, key=lambda r: r["symbol"] not in FOCUS):
        put(_company(r, t["companies"][r["symbol"]]))
    put('</section><section id="chain"><h2>AI 产业覆盖</h2>')
    put(
        f"<p>{len(a['nodes'])} 个环节，{len(a['tracked'])} 家已跟踪、{len(a['missing'])} 家表外线索，{len(a['uncovered_nodes'])} 个环节暂无观察公司。候选关系须核实，未自动扩表。</p>"
    )
    put(
        table(
            ["链路", "环节", "观察公司", "待研究", "验证问题"],
            [
                [
                    n["branch"],
                    n["role"],
                    "、".join(map(_code, n["tracked"])) or "—",
                    "、".join(map(_code, n["missing"])) or "—",
                    n["question"],
                ]
                for n in sorted(a["nodes"], key=lambda n: bool(n["tracked"]))
            ],
        )
    )
    put('</section><section id="cut"><h2>信息时点</h2>')
    for m, meta in d["markets"].items():
        env = meta["environment"] or {}
        msg = (
            "、".join(meta["gaps"])
            or f"市场环境 {env.get('environment', '—')}，原模型权益上限参考 {pct(env.get('position_cap'))}"
        )
        put(
            "<p>"
            + escape(
                f"{m}　常规收盘 {meta['day']}，财务研究采集 {meta['as_of']}，事件核对至 {meta['events_through']}。{msg}"
            )
            + "</p>"
        )
    put(
        "<p>收盘后信息用于本次复核。行情来自长桥常规交易时段，时点按各交易所列示。程序未访问账户或提交订单。</p></section>"
        + FILTER
    )
    return "".join(parts)


def _chart(rows):
    series = [
        ("v211", "#1d558b", "V2.11"),
        ("watchlist", "#ad6a25", "满仓等权"),
        ("candidate", "#008467", "新仓位方案"),
    ]
    high = max(float(r[k]) for k, _, _ in series for r in rows) * 1.05
    svg = [
        '<svg viewBox="0 0 960 282" role="img" aria-label="剔除闪迪的每日净值，以一为起点">'
    ]
    for tick in range(int(high) + 1):
        y = 246 - 210 * tick / high
        svg.append(
            f'<path d="M36 {y}H938" stroke="#deebe8"/><text x="8" y="{y + 4}" font-size="12">{tick}</text>'
        )
    years = set()
    for i, r in enumerate(rows):
        year = r["day"][:4]
        if year not in years:
            svg.append(
                f'<text x="{36 + 902 * i / len(rows):.1f}" y="267" font-size="14">{year}</text>'
            )
            years.add(year)
    for j, (k, color, label) in enumerate(series):
        path = " ".join(
            f"{36 + 902 * i / len(rows):.1f},{246 - 210 * float(r[k]) / high:.2f}"
            for i, r in enumerate(rows)
        )
        svg.append(
            f'<text x="{38 + 150 * j}" y="18" font-size="16" fill="{color}">● {label}</text><polyline fill="none" stroke="{color}" stroke-width="1.7" points="{path}"/>'
        )
    return "".join(svg) + "</svg>"


def _history(d, folder):
    primary = d["tests"]["no_sndk"]
    result = d["decision"]
    cards = [
        (label, "通过" if result[k]["pass"] else "未通过")
        for k, label in (
            ("valuation", "估值研究"),
            ("entry", "上车条件"),
            ("portfolio", "仓位替换"),
        )
    ]
    p = [
        _head(
            "验收与历史回放",
            f"{primary['start']} 至 {primary['end']}　·　{primary['months']} 个月　·　保留 V2.11 基线",
            cards,
            {
                "portfolio": "净值与风险",
                "timing": "买点",
                "valuation": "预测核验",
                "limits": "样本边界",
            },
        )
    ]
    put = p.append
    put('<section id="portfolio"><h2>剔除闪迪后的净值</h2>')
    put(_chart(_csv(folder / "nav_no_sndk.csv")))
    put(
        f"<p>单元格为年化收益 / 最大回撤。月末按 V2.11 的单股目标保留 80%～100%，次日开盘换仓。新方案月初平均额外留存 {pct(primary['mean_withheld'])}，市场储备按原日历释放。等现金对照按比例缩放 V2.11，匹配月初现金与月中释放额度。权重随价格漂移。</p>"
    )
    groups = {
        "no_sndk": "剔除 SNDK",
        "main": "原可比池",
        "no_leaders": "再剔除 NVDA、SMCI",
        "no_sndk_20bp": "去闪迪 · 20 基点",
        "no_sndk_early": "去闪迪 · 2022–24",
        "no_sndk_late": "去闪迪 · 2025–26.11",
    }
    put(
        table(
            ["场景", "新仓位方案", "V2.11", "满仓等权", "等现金 V2.11", "V2.12", "V1"],
            [
                [
                    title,
                    *[
                        pct(x["cagr"]) + " / " + pct(x["mdd"])
                        for m in (
                            "candidate",
                            "v211",
                            "watchlist",
                            "risk_matched",
                            "v212",
                            "v1",
                        )
                        for x in [d["tests"][k]["models"][m]]
                    ],
                ]
                for k, title in groups.items()
            ],
        )
    )
    put("<h3>主池滚动年化收益胜出次数</h3>")
    put(
        table(
            ["对照", "12 个月", "24 个月", "36 个月", "配对重抽 5% 至 95%"],
            [
                [
                    title,
                    *[
                        f"{v['wins']}/{v['count']}"
                        for h in ("12", "24", "36")
                        for v in [a["rolling"][h]]
                    ],
                    pct(a["paired"]["p05"]) + " 至 " + pct(a["paired"]["p95"]),
                ]
                for m, title in (("watchlist", "满仓等权"), ("v211", "V2.11"))
                for a in [d["stability"]["no_sndk"][m]]
            ],
        )
    )
    put(
        "<p>滚动期相互重叠。三个月分块配对重抽 5,000 次。后段沿用前段信号档位，重新以单位净值计算。默认单边 5 基点、现金无息，未计税费及额外滑点。</p></section>"
    )
    put(
        '<section id="timing"><h2>区间首次触及</h2><p>原日常区间没有完整逐月存档。旧区间用当时增长中枢和行业折扣重建。逐股月末连续在区只计首次，比较次日开盘仍在区间的 6 个月子样本，按拆股校正。此处只看入区后的表现，组合另按月末价格与质量分档，历史未重建全部交易冻结。</p>'
    )
    put(
        table(
            [
                "样本",
                "首次",
                "开盘越界",
                "未满期",
                "满期",
                "公司",
                "均值",
                "中位数",
                "同期等权",
                "跑赢率",
                "平均最大回撤",
            ],
            [
                [
                    title,
                    e["triggers"],
                    e["gapped"],
                    a["pending"],
                    a["n"],
                    len(e["issuers6"]),
                    *[
                        pct(a[k])
                        for k in ("mean", "median", "equal", "win_rate", "mean_mdd")
                    ],
                ]
                for pool, m, title in (
                    ("no_sndk", "old", "旧重建"),
                    ("no_sndk", "value", "V2.12"),
                    ("no_sndk", "new", "新研究区"),
                    ("no_leaders", "new", "新研究区 · 去三股"),
                )
                for e in [d["entries"][pool][m]]
                for a in [e["horizons"]["6"]["filled"]]
            ],
        )
    )
    put(
        table(
            ["公司", "信号日", "开盘日", "质量通过", "收益", "同期等权", "最大回撤"],
            [
                [
                    _code(x["symbol"]),
                    x["asof"],
                    x["entry"],
                    "是" if x["quality"] == "True" else "否",
                    *[pct(float(x[k])) for k in ("return", "equal", "mdd")],
                ]
                for x in _csv(folder / "events_no_sndk.csv")
                if x["model"] == "new"
                and x["months"] == "6"
                and x["filled"] == "True"
                and x["status"] == "complete"
            ],
        )
    )
    put(
        "<p>最低要求 20 个成熟样本且覆盖 5 家公司。开盘条件属于价格筛选，实际成交存在不确定性。事件样本可能重叠，同期等权为该信号日的组合等额买入持有。</p></section>"
    )
    g = d["divergence"]["main"]
    put(
        f'<section id="valuation"><h2>三年经营预测核验</h2><p>{g["total"]} 个公司月中，{g["companies"]} 家有 {g["n"]} 组成对估值。相对行业倍数估算的高低比中位数从 {g["old_spread"]["median"]:.2f} 降至 {g["spread"]["median"]:.2f}。两法共享部分假设，不能用分歧代替误差。有 {g["comparable_zones"]} 个公司月两版均有研究区，其中 {g["higher_ceiling"]} 个提高了上沿。以下按首次有效预测与三年后首次可比四季数据计算，收入用绝对百分比误差中位数，营业利润率用绝对百分点误差中位数。</p>'
    )
    all_ = d["realized"]["all"]
    cols = ("old_sales", "new_sales", "old_margin", "new_margin")
    overall = {"symbol": "全部", "n": all_["n"], **{k: all_[k]["medae"] for k in cols}}
    put(
        table(
            [
                "公司",
                "财季",
                "旧收入误差",
                "新收入误差",
                "旧利润率误差",
                "新利润率误差",
            ],
            [
                [
                    _code(a["symbol"]),
                    a["n"],
                    pct(a["old_sales"]),
                    pct(a["new_sales"]),
                    _money(100 * a["old_margin"]),
                    _money(100 * a["new_margin"]),
                ]
                for a in [overall, *d["issuers"]]
            ],
        )
    )
    put('</section><section id="limits"><h2>样本边界</h2>')
    put(
        "<p>"
        + escape(
            f"历史可比池共 {len(d['pool'])} 家，按当时可交易日期进入，包括 "
            + "、".join(map(_code, d["pool"]))
        )
        + "。</p>"
    )
    put(
        f"<p>只有估值、区间和质量输入齐全才调整目标。价格过高或质量承压但区间缺失的 {g['missing_zone_holds']} 个公司月沿用前月折减档位。月中沿原股数比例恢复市场储备，80%～100% 仅约束月初。</p>"
    )
    put(
        "<p>研究使用当前名单回看，存在事后选择偏差。数据曾用于多次分析，分段不构成独立样本外验证。产业图、实时新闻、账户持仓、期权和日常原交易许可未纳入历史收益。历史模拟不代表未来收益。</p></section>"
    )
    return "".join(p)


def render(mode, data, path):
    content = _close(data) if mode == "close" else _history(data, path.parent)
    path.write_text(
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>投资研究 · 观察与验收</title><style>'
        + CSS
        + "</style><main>"
        + content
        + "</main></html>",
        encoding="utf-8",
    )
