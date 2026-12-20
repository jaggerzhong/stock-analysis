"""Render only the evidence captured with the research run."""

from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from analysis.sector_models import describe
from harness.ab_review import describe as describe_ab
from harness.duration_review import describe as describe_duration
from harness.forecast_monitor import describe as describe_forecasts
from harness.forward_review import describe as describe_forward
from harness.inflection_review import describe as describe_inflection
from harness.leading_monitor import describe as describe_leading
from harness.valuation_changes import render_changes
from harness.valuation_coverage import describe as describe_coverage
from harness.valuation_lab import describe as describe_lab


def text(value):
    return (
        escape(" ".join(str(value).split()), quote=False)
        .replace("|", "／")
        .replace("[", "［")
        .replace("]", "］")
    )


def _market(result):
    env = result.get("environment", {})
    if result["market"] == "HK":
        return ["港股独立核对本地收盘。当前未接港股市场仓位模型，暂停仓位推导。"]
    assessment = env.get("assessment") or {}
    cap = assessment.get("position_cap")
    parts = []
    for symbol in ("SPY.US", "QQQ.US", ".VIX.US"):
        quote = (env.get("market_quotes") or {}).get(symbol) or {}
        change = quote.get("change_percentage")
        parts.append(
            f"{symbol} {quote.get('last', '—')}"
            + (f" ({change:+.2f}%)" if change is not None else "")
        )
    cap_text = (
        f"{cap:.0%}" if cap is not None and not result["market_gaps"] else "暂停引用"
    )
    return [
        "，".join(parts) + "。",
        (
            f"采集时市场温度 {(env.get('market_temp') or {}).get('temperature', '—')}，"
            f"环境 {assessment.get('environment', '—')}，总仓位上限 {cap_text}。上限仅约束风险，不决定估值或目标仓位。"
        ),
        *[f"- 市场提示 {text(w)}" for w in assessment.get("warnings", [])],
    ]


def _events(scan, weekly):
    lines = [
        "## 行业和业绩",
        "",
        "新闻及公告标题仅为核验线索。日期按交易所当地时间，公告时间保留偏移量。",
        "",
    ]
    if scan.get("previous_scan"):
        lines += [
            f"与同类扫描 {scan['previous_scan']} 比较。新增按来源编号去重，可能含延迟收录。",
            "",
        ]
    for theme in scan["themes"]:
        names = [s for s in scan["symbols"] if s in theme["symbols"]]
        leads = {lead["id"] for s in names for lead in scan["symbols"][s]["leads"]}
        new = {key for s in names for key in scan["symbols"][s].get("new_ids", [])}
        delta = f"，其中新增 {len(new)} 条" if scan.get("previous_scan") else ""
        lines.append(
            f"- **{text(theme['id'])}** · {', '.join(names)} · {len(leads)} 条窗口内线索{delta}。{text(theme['question'])}"
        )
        if weekly:
            lines += [
                f"  - 指标包括{'、'.join(map(text, theme['indicators']))}。",
                f"  - {text(theme['verify'])}",
                f"  - {text(theme['falsifier'])}",
            ]
    lines.extend(["", "### 公司复核清单", ""])
    for symbol, item in scan["symbols"].items():
        pending = item["pending"]
        leads = item["leads"]
        reminders = item["earnings_calendar"]
        gaps = item["gaps"]
        lines.append(
            f"- **{symbol}** · {'暂停，等待核验' if pending else '未发现待办' if not gaps else '覆盖不完整'}"
            f" · {len(leads)} 条线索" + (f" · 缺口 {', '.join(gaps)}" if gaps else "")
        )
        for event in pending:
            description = event.get("summary") or event.get("title")
            lines.append(
                f"  - 待复核 {text(event.get('published_at') or event.get('date'))} "
                f"{text(description)} {text(event.get('impact', ''))} "
                f"{text(event['id'])} {text(event.get('source', 'Longbridge 财报日历'))}"
            )
        for row in reminders:
            if row["status"] == "scheduled":
                lines.append(
                    f"  - 日历计划 {row['date']} {text(row.get('timing', ''))} {text(row['title'])}，需核对公司公告"
                )
        relevant = [
            r
            for r in leads
            if not r["periodic_filing"]
            and ("new_ids" not in item or r["id"] in item["new_ids"])
        ]
        relevant.sort(key=lambda lead: lead["kind"] == "industry")
        # Keep normal news out of the earnings queue. Preserve every lead in JSON.
        for lead in relevant[: 3 if weekly else 1]:
            lines.append(
                f"  - 待核实 {text(lead['published_at'])} {text(lead['title'])} "
                f"{text(lead['id'])} {text(lead['source'])}"
            )
    return lines


def _fundamentals(result):
    diagnostics = {
        "requires ten consecutive real annual EPS": "缺连续十年实际 EPS",
        "earnings regime changed across five-year halves": "前后五年盈利不可比",
        "requires 36 prior monthly same-stock CAPE observations within five years": "五年内有效月份不足",
        "nonpositive normalized EPS": "正常化 EPS 非正",
    }
    lines = [
        "## 财务输入与独立研究假设",
        "",
        (
            "自由现金流单位为百万。CAPE 定价至少需要 36 个过往月度观测，还需通过盈利稳定性检查。"
            "研究假设只用于追踪，冻结期间不得据此生成交易价格。"
        ),
        "",
        "| 标的 | 最新财期 | 币种 | TTM 自由现金流 | CAPE 月数及限制 | 研究假设及登记日 |",
        "|---|---|---|---:|---:|---|",
    ]
    for row in result["valuation"]["watchlist_assessments"]:
        inputs = row.get("inputs") or {}
        fcf = inputs.get("free_cash_flow")
        amount = f"{fcf / 1e6:,.1f}" if fcf is not None else "—"
        continuity = row.get("continuity") or {}
        ref = continuity.get("reference")
        label = "未登记"
        if ref:
            state = {"tracking": "追踪中", "review_due": "待复核"}.get(
                continuity.get("state"), "待确认"
            )
            label = f"{ref['currency']} {ref['range'][0]}–{ref['range'][1]} · {ref['as_of']} · {state}"
            if continuity.get("revision_status") == "revised":
                label += " · 已修订 " + text(
                    continuity.get("revision_reason", "核对新版本")
                )
            if continuity.get("state") == "incomparable":
                label = "口径不可比"
        cape = (row.get("model_diagnostics") or {}).get("cape") or {}
        months = cape.get(
            "calibration_months",
            len(inputs.get("cape_observations") or {}) if inputs else "—",
        )
        if inputs.get("cape_input_gap"):
            months = f"{months} · CAPE 输入缺口（{text(inputs['cape_input_gap'])}）"
        elif cape.get("reason"):
            months = (
                f"{months} · {text(diagnostics.get(cape['reason'], cape['reason']))}"
            )
        lines.append(
            f"| {row['symbol']} | {text(row.get('financial_period') or '—')} | "
            f"{text(inputs.get('statement_currency') or '—')} | {amount} | {months} | {label} |"
        )
    return lines


def render(result):
    mode, scan = result["mode"], result["monitor"]
    name = {"events": "事件扫描", "weekly": "行业周检", "close": "收盘研究"}[mode]
    cutoff = datetime.fromisoformat(scan["as_of"]).astimezone(ZoneInfo("Asia/Shanghai"))
    pending = [s for s, item in scan["symbols"].items() if item["pending"]]
    lines = [
        f"# {result['market']} {name} · {cutoff:%Y-%m-%d}",
        "",
        f"扫描完成于北京时间 {cutoff:%Y-%m-%d %H:%M}。待复核公司 {', '.join(pending) or '无记录'}。",
        "仅供研究，未读取账户、变更观察表或下单。",
        "",
    ]
    if result["issues"]:
        lines += [
            "**数据不完整，需复查。** " + "，".join(map(text, result["issues"])),
            "",
        ]
    if mode == "close":
        changes = result["changes"]
        totals = changes["summary"]
        lines += [
            f"交易所收盘 {result['close']}，估值采集 {changes['assessment_date']}。",
            (
                f"原交易模型共 {totals['total']} 项，可展示模型区间 {totals['available']}，"
                f"冻结 {totals['frozen']}，仅行情 {totals['skipped']}。"
            ),
            "",
            *_market(result),
            "",
        ]
        tracking = [r["symbol"] for r in changes["rows"] if r["state"] == "skipped"]
        if tracking:
            lines.append(
                "仅跟踪的收盘价包括"
                + "、".join(
                    f"{s} {result['quotes'].get(s, {}).get('last', '—')}"
                    for s in tracking
                )
                + "。"
            )
        if result.get("v28_research"):
            from harness.v28_daily import describe as describe_v28

            lines += describe_v28(result["v28_research"])
        if result.get("v27_research"):
            from harness.v27_daily import describe as describe_v27

            lines += describe_v27(result["v27_research"])
        if result.get("valuation_coverage"):
            lines += describe_coverage(result["valuation_coverage"])
        lines += ["", render_changes(changes), *_fundamentals(result), ""]
        if result.get("sector_scenarios"):
            lines += describe(result["sector_scenarios"])
        if result.get("valuation_lab"):
            lines += describe_lab(result["valuation_lab"])
        if result.get("forecast_monitor"):
            lines += describe_forecasts(result["forecast_monitor"])
        if result.get("leading_signals"):
            lines += describe_leading(result["leading_signals"])
        if result.get("ab_review"):
            lines += describe_ab(result["ab_review"])
        if result.get("inflection_review"):
            lines += describe_inflection(result["inflection_review"])
        if result.get("forward_review"):
            lines += describe_forward(result["forward_review"])
        if result.get("duration_review"):
            lines += describe_duration(result["duration_review"])
    lines += _events(scan, mode == "weekly")
    lines += ["", "## 下一步", ""]
    if mode != "close":
        lines.append(
            "本次只更新事件。出现新财报或重大变化时，暂停沿用旧结论，核对新报表与指引后手动重跑收盘研究。"
        )
    if mode == "weekly":
        lines.append(
            "逐项记录本周实测值、上次值、来源、反证及复核日期。核实买方、交付、毛利、回款后再提议增删观察名单。"
        )
    if mode == "close" and not result["changes"]["summary"]["available"]:
        lines.append("原交易模型没有通过复核的区间。条件上车区仅用于重新研究，不能触发下单或期权策略。")
    lines.append(
        "冻结项先查公告、财期、拆股与模型分歧。交易前再查实时价格、市场风险、可用现金和已有义务。"
    )
    return "\n".join(lines) + "\n"
