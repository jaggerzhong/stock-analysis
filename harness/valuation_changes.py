"""Compare archived close reports under each record's own pricing policy.

The price band is always the engine's own three points. Research assumptions,
candidate estimates and hypothetical discounts are never substituted for it.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from analysis.engine import material_valuation_disagreement
from analysis.longbridge_data import MARKET_CURRENCIES
from analysis.sessions import SESSIONS
from analysis.valuation_policy import (
    RISK_ONLY,
    VERSION,
    uses_current_policy,
    verified_pricing,
)
from harness.strategy_rules import BUY_ACTIONS
from harness.valuation_continuity import pct, positive
from harness.valuation_history import MARKET_TIME

WITHHELD = {
    "model_disagreement": "模型分歧过大",
    "insufficient_data": "估值输入不足",
    "issuer_unverified": "证券身份未确认",
    "nonpositive_cash_flow": "自由现金流非正",
    "unstable_growth_base": "现金流增长基数不稳定",
    "cycle_sensitive": "周期现金流情景分歧",
    "value_trap": "价值陷阱待复核",
    "data_warning": "数据质量待复核",
    "data_error": "取数失败",
}
BUY_STATUSES = {"below_range", "near_lower_bound", "undervalued"}


def _capture(report):
    try:
        source = report["assessment_date"].replace("Z", "+00:00")  # Python 3.9
        stamp = datetime.fromisoformat(source)
        if (
            stamp.tzinfo
            and stamp.astimezone(MARKET_TIME).date().isoformat() == report["date"]
        ):
            return stamp
    except (AttributeError, KeyError, TypeError, ValueError):
        pass
    return None


def _close(report, row):
    stamp = _capture(report)
    inputs = row.get("inputs") or {}
    market = row["symbol"].rsplit(".", 1)[-1]
    if (
        not stamp
        or market not in SESSIONS
        or inputs.get("price_warning")
        or inputs.get("price_source") != "regular_session_close"
        or not positive(row.get("current_price"))
        or row.get("price_date") != report.get("price_date")
    ):
        return None
    try:
        day = date.fromisoformat(row["price_date"])
    except (KeyError, ValueError, TypeError):
        return None
    local = stamp.astimezone(ZoneInfo(SESSIONS[market][0]))
    # The calendar is checked when acquiring quotes. Reject obviously premature captures.
    if day < local.date() or (
        day == local.date() and local.hour * 100 + local.minute >= SESSIONS[market][3]
    ):
        return day
    return None


def _band(row, close, reasons, report):
    review = row.get("valuation_review") or {}
    inputs = row.get("inputs") or {}
    continuity = row.get("continuity") or {}
    market = row["symbol"].rsplit(".", 1)[-1]
    # A later event review cannot retroactively unlock an archived signal.
    if "research_gate" in row:
        gate = row["research_gate"] or {}
        if gate.get("state") != "available" or gate.get("pending"):
            reasons.append("归档时价带已冻结或仍有待核事件")
    if not close:
        reasons.append("收盘价或时点未核实")
    if (review.get("issuer_check") or {}).get("matched") is not True:
        reasons.append("证券身份未确认")
    if (
        market not in MARKET_CURRENCIES
        or inputs.get("statement_currency") != MARKET_CURRENCIES[market]
    ):
        reasons.append("报表与行情币种未对齐")
    if (
        row.get("data_quality_clean") is not True
        or row.get("data_quality_warnings")
        or not row.get("financial_period")
    ):
        reasons.append("数据质量待复核")
    if continuity.get("state") not in ("tracking", "unassigned"):
        reasons.extend(continuity.get("review_reasons") or ["研究基准待复核或不可比"])
    status = review.get("hold_reason") or row.get("status")
    if status in WITHHELD or review.get("hold_reason"):
        reasons.append(WITHHELD.get(status, "模型暂停估值"))
    families = row.get("independent_pricing_families")
    models = row.get("pricing_models")
    candidates = row.get("candidate_values") or {}
    if uses_current_policy(report, row):
        # An older report can contain CAPE in candidates. It must not enter the
        # disagreement test when the newer policy applies.
        candidates = {k: candidates.get(k) for k in ("dcf", "multiple") if k in candidates}
        check = row.get("earnings_check") or {}
        if row.get("valuation_policy") == VERSION:
            candidates = {k: v for k, v in candidates.items() if k == "dcf"}
            if check.get("verified"):
                candidates["reported"] = check.get("value")
        if not verified_pricing(row, report.get("engine_version")):
            if check.get("reason"):
                reasons.append(check["reason"])
            elif not (status in WITHHELD or review.get("hold_reason")):
                reasons.append("缺少可复算的现金流与盈利交叉验证")
        elif row.get("action") in BUY_ACTIONS and row["current_price"] >= row["earnings_check"]["value"]:
            reasons.append("当前价格未低于已报盈利参照")
    elif (
        not isinstance(families, list)
        or not all(f in families for f in ("cash_flow", "earnings"))
        or not isinstance(models, list)
        or not all(m in models and m in candidates for m in ("dcf", "cape"))
    ):
        # In v5.4 a PE multiple alongside DCF is only a cross-check.
        reasons.append("缺少独立现金流与盈利定价")
    if not all(map(positive, candidates.values())):
        reasons.append("候选估值无效")
    elif material_valuation_disagreement(candidates.values()):
        reasons.append(WITHHELD["model_disagreement"])
    band = row.get("valuation_range") or {}
    values = [band.get("valuation_" + key) for key in ("lower", "mid", "upper")]
    if (not all(map(positive, values)) or values != sorted(values)) and not reasons:
        reasons.append("模型区间缺失或顺序异常")
    return None if reasons else values


def _position(row, band):
    if not band:
        return None, "暂停使用价带"
    low, mid, high = band
    price = row["current_price"]
    if price > high:
        return "高于上沿", "持仓复核减仓条件"
    if price >= mid:
        return "中枢至上沿", "观察"
    zone = "低于下沿" if price < low else "下沿至中枢"
    if row.get("action") in BUY_ACTIONS and row.get("status") in BUY_STATUSES:
        return zone, "复核买入条件"
    return zone, "等待确认"


def _basis_issue(old, row, start, end):
    """Return a comparison gap and whether it also invalidates today's pricing."""
    if any(
        ((r.get("valuation_review") or {}).get("issuer_check") or {}).get("matched")
        is not True
        for r in (old, row)
    ):
        return "证券身份未确认", False
    before, after = (r.get("continuity") or {} for r in (old, row))
    if "incomparable" in (
        before.get("state"),
        after.get("state"),
        after.get("revision_status"),
    ) or (old.get("inputs") or {}).get("statement_currency") != (
        row.get("inputs") or {}
    ).get("statement_currency"):
        return "研究口径不可比", False
    previous, latest = (c.get("reference") or {} for c in (before, after))
    if previous and latest and previous.get("share_basis") != latest.get("share_basis"):
        return "每股口径变化", False
    if start == end:
        if old["current_price"] != row["current_price"]:
            return "同一收盘价被修订", True
        return None, False
    dates = after.get("split_dates")
    if dates is None:
        actions = (row.get("research_evidence") or {}).get("stock_splits")
        if not isinstance(actions, list):
            return "缺拆股记录，暂停跨日每股比较", False
        dates = [event.get("date") for event in actions if isinstance(event, dict)]
        if len(dates) != len(actions):
            return "拆股日期无效", True
    if not isinstance(dates, list):
        return "拆股日期无效", True
    for raw in dates:
        try:
            split = datetime.strptime(str(raw).replace("-", ""), "%Y%m%d").date()
        except ValueError:
            return "拆股日期无效", True
        if start < split <= end:
            return "期间拆股，需重建每股口径", True
    return None, False


def _drivers(old, row, comparable):
    """Use operating inputs only. A moving quote also changes market cap and PE."""
    reasons = []
    before, after = (r.get("inputs") or {} for r in (old, row))
    if old.get("financial_period") != row.get("financial_period"):
        reasons.append(
            f"财报期 {old.get('financial_period') or '缺失'} → {row.get('financial_period') or '缺失'}"
        )
    cape_gap = before.get("cape_input_gap") or after.get("cape_input_gap")
    risk_only = row.get("valuation_policy") in RISK_ONLY
    if not risk_only and before.get("cape_input_gap") != after.get("cape_input_gap"):
        reasons.append("CAPE 输入缺失，暂停实际盈利比较" if after.get("cape_input_gap") else "CAPE 输入恢复")
    for key, label in (
        ("revenue", "营收"),
        ("free_cash_flow", "自由现金流"),
        ("shares_outstanding", "股本"),
        ("estimated_growth", "增长假设"),
        ("annual_fcf_history", "年度现金流"),
        ("real_eps_history", "实际盈利序列"),
        ("cape_observations", "CAPE 样本"),
    ):
        if risk_only and key in ("real_eps_history", "cape_observations"):
            continue
        if key == "real_eps_history" and cape_gap:
            continue
        if before.get(key) != after.get(key):
            delta = ""
            if comparable and positive(before.get(key)) and positive(after.get(key)):
                change = pct(after[key], before[key])
                if abs(change) < 0.005:
                    continue
                delta = f" {change:+.2f}%"
            reasons.append(label + "变化" + delta)
    if before.get("eps") != after.get("eps"):
        reasons.append("已报 EPS 变化")
    if (before.get("cash_components") or {}).get("capex") != (
        after.get("cash_components") or {}
    ).get("capex"):
        reasons.append("资本开支变化")
    reviews = [r.get("valuation_review") or {} for r in (old, row)]
    if reviews[0].get("cost_of_equity") != reviews[1].get("cost_of_equity"):
        reasons.append("折现率变化")
    forecasts = [r.get("earnings_bridge") or {} for r in reviews]
    prior, current = forecasts
    if prior.get("forecast_period") != current.get("forecast_period"):
        reasons.append("预期财季变更或缺失")
    elif (
        comparable
        and current.get("currency") == after.get("statement_currency")
        and all(
            prior.get(k) and prior[k] == current.get(k)
            for k in ("currency", "forecast_period", "basis")
        )
    ):
        eps = [f.get("next_normalized_eps") for f in forecasts]
        if all(map(positive, eps)) and abs(pct(eps[1], eps[0])) >= 0.005:
            reasons.append(
                f"{current['forecast_period']} 调整后 EPS 预期 {pct(eps[1], eps[0]):+.2f}%"
            )
    return reasons


def _compare(symbol, report, row, previous, old, review):
    reasons = ["有未关闭的研究事件"] if review else []
    now, then = _capture(report), _capture(previous)
    close = _close(report, row)
    prior_close = _close(previous, old) if old else None
    notes, drivers = [], []
    if previous and (
        not now
        or not then
        or now <= then
        or (close and prior_close and close < prior_close)
    ):
        reasons.append("快照时间或收盘日顺序异常")
        old = None
    elif not old:
        notes.append("首次记录" if not previous else "上次快照无该股")
    elif not close or not prior_close:
        notes.append("缺可比收盘")
        old = None
    price_change = previous_band = previous_zone = previous_condition = None
    aligned = False
    if old:
        issue, requires_review = _basis_issue(old, row, prior_close, close)
        drivers = _drivers(old, row, not issue)
        if requires_review:
            reasons.append(issue)
        elif issue:
            notes.append(issue)
        else:
            price_change = pct(row["current_price"], old["current_price"])
            if not report.get("engine_version") or report[
                "engine_version"
            ] != previous.get("engine_version"):
                notes.append("估值引擎版本不可比")
            else:
                aligned = True
                previous_band = _band(old, prior_close, [], previous)
                if previous_band:
                    previous_zone, previous_condition = _position(old, previous_band)
    band = _band(row, close, reasons, report)
    if row.get("valuation_policy") in RISK_ONLY:
        cape = (row.get("model_diagnostics") or {}).get("cape") or {}
        risk = {
            "regime_change": "跨期盈利结构变化",
            "above_q3": "高于历史上四分位",
            "below_q1": "低于历史下四分位",
            "interquartile": "位于历史四分位区间",
        }.get(cape.get("risk"), "缺少可比观察")
        notes.append("CAPE 仅供风险参考，" + risk)
    zone, condition = _position(row, band)
    comparable = bool(band and previous_band)
    if aligned and bool(band) != bool(previous_band):
        notes.append("本次恢复展示价带" if band else "本次暂停展示价带")
    if comparable and not drivers:
        if band != previous_band:
            notes.append("模型区间变化，需核对参数与数据来源")
        elif price_change:
            notes.append("价格变化，模型区间不变")
    return {
        "symbol": symbol,
        "state": "available" if band else "frozen",
        "currency": MARKET_CURRENCIES.get(symbol.rsplit(".", 1)[-1]),
        "price": row["current_price"] if close else None,
        "price_change_pct": price_change,
        "band": band,
        "previous_band": previous_band if comparable else None,
        "band_changed": band != previous_band if comparable else None,
        "midpoint_change_pct": pct(band[1], previous_band[1]) if comparable else None,
        "zone": zone,
        "previous_zone": previous_zone if comparable else None,
        "zone_changed": zone != previous_zone if comparable else None,
        "condition": condition,
        "previous_condition": previous_condition if comparable else None,
        "condition_changed": condition != previous_condition if comparable else None,
        "review_reasons": list(dict.fromkeys(reasons)),
        "recalculation_reasons": drivers,
        "reasons": list(dict.fromkeys(reasons + drivers + notes)),
    }


def compare_valuations(current, previous=None, review_symbols=()):
    """Compare complete reports, retaining any event holds stored at capture time."""
    previous = previous or {}
    review = (
        {review_symbols} if isinstance(review_symbols, str) else set(review_symbols)
    )
    latest = current.get("watchlist_assessments") or []
    earlier = previous.get("watchlist_assessments") or []
    by_symbol = {r["symbol"]: r for r in latest}
    prior = {r["symbol"]: r for r in earlier}
    if len(by_symbol) != len(latest) or len(prior) != len(earlier):
        raise ValueError("Duplicate symbol in valuation report")
    skipped = set(current.get("skipped_symbols") or [])
    requested = current.get("requested_symbols") or []
    symbols = dict.fromkeys([*requested, *by_symbol, *sorted(skipped)])
    rows = []
    for symbol in symbols:
        if symbol in skipped or symbol not in by_symbol:
            disabled = symbol in skipped and symbol not in by_symbol
            rows.append(
                {
                    "symbol": symbol,
                    "state": "skipped" if disabled else "frozen",
                    "band": None,
                    "condition": "仅跟踪" if disabled else "暂停使用价带",
                    "reasons": ["停用估值" if disabled else "估值记录缺失或冲突"],
                }
            )
            continue
        rows.append(
            _compare(
                symbol,
                current,
                by_symbol[symbol],
                previous,
                prior.get(symbol),
                symbol in review,
            )
        )
    counts = {
        key: sum(r["state"] == key for r in rows)
        for key in ("available", "frozen", "skipped")
    }
    return {
        "assessment_date": current.get("assessment_date"),
        "price_date": current.get("price_date"),
        "previous_price_date": previous.get("price_date"),
        "rows": rows,
        "summary": dict(total=len(rows), **counts),
    }


def render_changes(changes):
    """Render the guarded result only. Never read live assumptions during replay."""

    def percent(value):
        return "—" if value is None else f"{value:+.2f}%"

    def band_text(values):
        return " / ".join(f"{v:.2f}" for v in values)

    def transition(before, after):
        return f"{before} → {after}" if before and before != after else after or "—"

    lines = [
        "## 收盘估值与条件变化",
        "",
        (
            f"收盘日 {changes.get('previous_price_date') or '—'} → {changes.get('price_date') or '—'}。"
            "价格与中枢变化相对上次可比快照。模型下沿、中枢、上沿仅用于研究，买卖条件仍需核实公司、市场与账户。"
        ),
        "",
        "| 标的 | 收盘价及变化 | 每股模型区间 | 中枢变化 | 价格位置 | 条件 | 复算与复核依据 |",
        "|---|---|---|---|---|---|---|",
    ]
    for row in changes["rows"]:
        price = (
            f"{row['currency']} {row['price']:.2f} ({percent(row['price_change_pct'])})"
            if row.get("price")
            else "—"
        )
        values = [
            band_text(row[k]) if row.get(k) else None for k in ("previous_band", "band")
        ]
        cells = [
            row["symbol"],
            price,
            transition(*values),
            percent(row.get("midpoint_change_pct")),
            transition(row.get("previous_zone"), row.get("zone")),
            transition(row.get("previous_condition"), row["condition"]),
            "，".join(
                reason
                for reason in row["reasons"]
                if not reason.endswith((" +0.00%", " -0.00%"))
            )
            or "无已识别变化",
        ]
        lines.append(
            "| "
            + " | ".join(v.replace("|", "\\|").replace("\n", " ") for v in cells)
            + " |"
        )
    return "\n".join(lines) + "\n"
