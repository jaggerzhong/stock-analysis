"""Offline Chinese comparison of stock selection and matched timing."""

from harness import v29_report as fmt
from harness.v29_report import _pct, _points, _table

NAMES = {
    "v1": "V1",
    "v210": "V2.10",
    "v211": "V2.11",
    "watchlist": "满仓等权",
    "matched_equal": "同日加仓等权",
}
TRIALS = {
    "v210": "V2.10",
    "revision": "仅模型盈利修订",
    "delivery": "仅增长兑现",
    "analyst": "仅分析师修订",
    "v211": "V2.11",
    "both_eps": "V2.11 加分析师修订",
    "agreement": "两项均支持原方向",
    "half": "主动偏离幅度减半",
}
POST = {
    "less_growth": "仅降低旧增长权重",
    "less_execution": "仅降低旧执行权重",
    "neutral_pair": "同时降低两项权重",
    "neutral_eps": "V2.11 加持平 EPS 对照",
}
CASES = {
    "main": "原可比股票池",
    "no_sndk": "剔除 SNDK",
    "no_leaders": "剔除 SNDK、NVDA、SMCI",
    "no_sndk_20bp": "剔除 SNDK，单边 0.20%",
    "no_sndk_early": "剔除 SNDK，2022 至 2024",
    "no_sndk_late": "剔除 SNDK，2025 至 2026.11",
}


def _compare(models, names):
    return fmt._comparison(models, names).replace(
        "<tr><td>V2.11</td>", '<tr class="focus"><td>V2.11</td>'
    )


def _view(r, daily, case):
    m = r["tests"][case]["models"]
    s = r["stability"][case]
    v = m["v211"]
    p = s["v211"]["paired"]
    slot = {"v1": "v1", "v28": "v210", "v29": "v211"}
    ss = {k: s[name] for k, name in slot.items()}
    nav = [
        {
            "day": x["day"],
            "watchlist": x["watchlist"],
            **{k: x[name] for k, name in slot.items()},
        }
        for x in daily
    ]
    chart, css = fmt._chart(nav)

    def label(text):
        return (
            text.replace("V2.8", "V2.10")
            .replace("V2.9", "V2.11")
            .replace("show-", case + "-show-")
            .replace("line-", case + "-line-")
        )

    content = f"""<article class="{case}">
<section><h2>{CASES[case]} · {r["coverage"][case]["issuers"]} 家曾经入池</h2>
{_compare(m, NAMES)}
<p class="hint">差值相对于满仓等权，单位为百分点，正值有利。收益含交易费。每一组按照自身的净值独立交易。</p>
{label(chart)}<p>同日加仓等权与满仓等权的年化差为 {_points(m["matched_equal"]["excess"])} 个百分点。
同一加仓日历下，V2.11 选股相对等权的年化差为 {_points(v["vs_matched"])} 个百分点，
最大回撤改善 {_points(v["mdd"] - m["matched_equal"]["mdd"])} 个百分点。</p>
<p class="hint">V2.11 从 {v["peak"]} 至 {v["trough"]} 出现最大回撤，{v["recovered"] or "截至期末未"} 恢复至前高。
权重限额在调仓时计算，持有中最高收盘权重为 {_pct(v["close_max"])}（{v["max_symbol"]}）。</p></section>
<section><h2>逐年和滚动表现</h2>{label(fmt._annual(ss))}{label(fmt._rolling(ss))}
<p>连续净值的年收益差和滚动年化差均以百分点表示。最后一年只计已覆盖月份。滚动窗口相互重叠。</p>
<p class="note">按三个月为一块，配对重抽样 5,000 次，V2.11 相对满仓等权的年化差第 5 至 95 百分位为
{_points(p["p05"])} 至 {_points(p["p95"])} 个百分点。</p></section></article>"""
    return content, label(css)


def _stress(r):
    data = []
    for k, label in CASES.items():
        t = r["tests"][k]["models"]
        v = t["v211"]
        data.append(
            [
                label,
                *[_pct(t[n]["cagr"]) for n in ("v1", "v210", "v211", "watchlist")],
                _points(v["excess"]),
                _pct(v["mdd"]),
                _points(v["dd_improved"]),
            ]
        )
    return _table(
        [
            "情形",
            "V1 年化",
            "V2.10 年化",
            "V2.11 年化",
            "等权年化",
            "年化差",
            "V2.11 回撤",
            "回撤改善",
        ],
        data,
    )


def _other_names(r):
    rows = sorted(r["omissions"], key=lambda a: a["v211_excess"])
    return _table(
        [
            "另行剔除",
            "V2.10 年化",
            "V2.11 年化",
            "等权年化",
            "年化差",
            "V2.11 回撤",
            "等权回撤",
            "双达标",
        ],
        [
            [
                x["also_removed"],
                *[_pct(x[k + "_cagr"]) for k in ("v210", "v211", "watchlist")],
                _points(x["v211_excess"]),
                _pct(x["v211_mdd"]),
                _pct(x["watchlist_mdd"]),
                "是" if x["v211_pass"] else "否",
            ]
            for x in rows
        ],
    )


def _pnl(r):
    rows = sorted(r["contributions"]["no_sndk"], key=lambda a: -a["vs_v210"])
    return _table(
        ["股票", "V2.11 损益", "相对 V2.10", "相对同日加仓等权", "相对满仓等权"],
        [
            [
                x["symbol"] if x["symbol"] != "fees" else "费用",
                *[
                    _points(x[k])
                    for k in ("v211", "vs_v210", "vs_matched_equal", "vs_watchlist")
                ],
            ]
            for x in rows
        ],
    )


def render(r, daily):
    a, css1 = _view(r, daily["no_sndk"], "no_sndk")
    b, css2 = _view(r, daily["main"], "main")
    m = r["tests"]["no_sndk"]["models"]
    v = m["v211"]
    c = r["coverage"]["no_sndk"]
    f = r["forecasts"]["no_sndk"]
    ok = r["assessment"]["v211"]
    results = "达到" if ok["primary"] else "未达到"
    stable = "通过" if ok["stable"] else "未通过"
    count = sum(x["v211_pass"] for x in r["omissions"])
    signal_names = {
        "revision": "单看模型修订",
        "delivery": "单看兑现",
        "score_v210": "V2.10 综合",
        "score_v211": "V2.11 综合",
    }
    ic = _table(
        ["评分", "平均秩相关", "正相关月份", "前后两组月均收益差"],
        [
            [label, f"{x['ic']:+.4f}", f"{x['wins']}/{x['n']}", _points(x["spread"])]
            for k, label in signal_names.items()
            for x in [r["ranks"]["no_sndk"][k]]
        ],
    )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>V2.11｜盈利修订与增长兑现</title>
<style>{fmt.STYLE}{css1}{css2}
#ex:checked ~ .main,#all:checked ~ .no_sndk{{display:none}}
article{{margin-top:14px}}details summary{{cursor:pointer;color:#166450}}a{{color:#075761}}h3{{font-size:17px}}
</style><main><header><small>观察列表研究　/　2022-01-03 至 2026-11-30　/　59 个月</small>
<h1>剔除 SNDK 后，V2.11 能稳定跑赢吗？</h1>
<p>年化收益 {_pct(v["cagr"])}，相对满仓等权 {_points(v["excess"])} 个百分点，最大回撤改善 {_points(v["dd_improved"])} 个百分点。
{results}主期双目标，{stable}稳定性检验。</p>
<nav><a href="#test">净值与年度</a><a href="#why">选股信号</a><a href="#variants">方案取舍</a><a href="#stress">压力测试</a><a href="#attribution">逐股损益</a></nav></header>
<div id="test"><input id="ex" name="pool" type="radio" checked><label for="ex">剔除 SNDK</label>
<input id="all" name="pool" type="radio"><label for="all">原可比股票池</label>{a}{b}</div>
<section id="why"><h2>预测和选股分开评价</h2><p class="hint">以下均为剔除 SNDK 的研究，压力测试另标范围。</p>
<p>模型对同一个未来财季预测两次。{f["n"]} 组可核验的公司季中，{f["better"]} 组新预测更接近实际营业利润，{f["tie"]} 组持平。用新版预测收入统一作分母，平均绝对误差从 {_pct(f["mae_before"])} 到 {_pct(f["mae_after"])}，中位数从 {_pct(f["median_before"])} 到 {_pct(f["median_after"])}。原先预测多提前一个季度，二者可用信息量不同。</p>
<p>可排名的 {c["ranked"]} 个公司月中，模型盈利修订覆盖 {c["model_revisions"]} 个，合计 {c["unique_revisions"]} 个不同公司季。兑现分数覆盖 {c["deliveries"]} 个公司月，反映过去四季实际营收和营业利润相对冻结预测的偏差。</p>
{ic}<p class="hint">使用月初开盘至下一月初开盘的个股收益，末月截至清仓收盘。相关性为每月横截面 Spearman 秩相关的均值。
按评分取最高、最低各三分之一，边界并列时按比例分配。收益差为未扣费百分点，未应用仓位限制。</p>
<p>将估计时间、目标财季和实际公告日分开核对。分析师同季 EPS 修订有 {c["analyst_all"]} 个可用公司月，其中可选股 {c["analyst_ranked"]} 个，含本次补查的 {c["analyst_added"]} 个。
实际使用事后核对的公告日限制样本，检索结果存在选择偏差。</p></section>
<section id="variants"><h2>按计划比较的方案</h2>{_compare(m, TRIALS)}
<p>V2.11 在有证据时从原增长与执行权重中分别取出 20、15 个百分点，换成模型修订和兑现排名。分析师修订仅在另列的方案里替代 10 个百分点的动量。</p>
<details open><summary>首轮结果后的归因检查</summary>{_compare(m, POST)}
<p>同样覆盖范围内，仅降低两个旧指标的权重，年化变化 {_points(m["neutral_pair"]["vs_v210"])} 个百分点。再引入新分数，年化变化 {_points(v["cagr"] - m["neutral_pair"]["cagr"])} 个百分点。实际 EPS 修订与同样本持平对照的年化差为 {_points(m["both_eps"]["cagr"] - m["neutral_eps"]["cagr"])} 个百分点。</p></details></section>
<section id="stress"><h2>成本、时间与个股依赖</h2>{_stress(r)}
<p>每段都从现金开始。完整年度与滚动 12、24、36 个月胜率均需超过一半，配对重抽样下界需为正。原池、剔除三只股票及剔除 SNDK 后提高费用的测试均需同时达到更高年化和更浅回撤。</p>
<details open><summary>事后逐一再剔除一家，{count}/{len(r["omissions"])} 组达到双目标</summary>
<p>每次从剔除 SNDK 的股票池再去掉一家，重新计算选股、广度、交易和风控。这些股票池相互高度重叠。</p>{_other_names(r)}</details></section>
<section id="attribution"><h2>每 100 美元初始资金的累计损益</h2>{_pnl(r)}
<p class="hint">按实际模拟股数逐笔计价，含资金规模随复利变化的影响。每列加总为累计损益或累计损益差，单位为美元，尾数存在舍入差异。</p>
<p>观察列表 31 项，20 家进入原美元股票池，其余 6 家公司和 5 个基金或指数未混入。交易采用冻结复权行情，单边费用 0.05%，现金利率为零。每月末决策，下一交易日开盘成交，期末清仓。最大回撤以每日收盘净值计算。</p>
<p class="note">观察列表事后确定，历史已反复用于研究。结果不能据以推断未来超额收益。日常估值和交易规则未切换。</p>
</section></main></html>"""
