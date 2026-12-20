"""Current research only. Compare two supplied closes without writing state."""

import json
from datetime import date, datetime
from pathlib import Path

from analysis.opportunity_map import enumerate_nodes

BOOK = json.loads(
    (
        Path(__file__).resolve().parents[1] / "references/investment-theses.json"
    ).read_text(encoding="utf-8")
)
LABELS = {
    "capex": "客户资本开支",
    "raise": "同财期指引修订",
    "outlook": "下一季指引环比",
    "bookings": "新增签约",
    "backlog": "在手订单",
    "rpo": "剩余履约义务",
}


def _stamp(value):
    if value.endswith("Z"):  # Python 3.9 on macOS
        value = value[:-1] + "+00:00"
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("收盘和证据采集时间需要时区")
    return t


def _row(snapshot, key, symbol, field="rows"):
    rows = snapshot.get(key, {}).get(field, [])
    match = [r for r in rows if r["symbol"] == symbol]
    if len(match) > 1:
        raise ValueError(f"{symbol} 的 {key} 有重复记录")
    return match[0] if match else {}


def _changes(row, old):
    if row["day"] < old["day"] or _stamp(row["as_of"]) < _stamp(old["as_of"]):
        raise ValueError("不能用以后的快照解释较早的收盘")
    notices = []
    if row["watch_only"] and old["watch_only"]:
        if row["day"] != old["day"] and row["price"] != old["price"]:
            notices.append(f"观察收盘点位 {old['price']} → {row['price']}")
        return notices
    if row["watch_only"] != old["watch_only"]:
        return ["观察用途变化，重核研究口径"]
    if row["shares_outstanding"] != old["shares_outstanding"]:
        notices.append("行情股本变化，核对公司行动与摊薄口径")
    if row["period"] != old["period"]:
        notices.append(f"财报期 {old['period'] or '缺失'} → {row['period'] or '缺失'}")
    a, b = old["facts"], row["facts"]
    prior, target = old.get("target"), row.get("target")
    if prior and prior["period"] == row["period"] and b.get("currency") == "USD":
        actual = b.get("revenue")
        if actual is not None and prior["revenue_bn"] > 0:
            delta = actual / 1e9 / prior["revenue_bn"] - 1
            notices.append(f"本季收入相对上次留档预测 {delta:+.1%}")
    if prior and target and prior["period"] == target["period"] and target != prior:
        if target["source"] != prior["source"]:
            notices.append("同季收入预测来源变化，需重核口径")
        elif prior["revenue_bn"] > 0:
            delta = target["revenue_bn"] / prior["revenue_bn"] - 1
            notices.append(f"{target['period']} 收入预测调整 {delta:+.1%}")
    if a != b:
        if a and b and a["currency"] == b["currency"]:
            for key, title in (("margin", "营业利润率"), ("revenue_yoy", "收入同比")):
                if a[key] != b[key] and None not in (a[key], b[key]):
                    notices.append(f"{title} {a[key]:.1%} → {b[key]:.1%}")
            if a["fcf"] != b["fcf"] and None not in (a["fcf"], b["fcf"]):
                notices.append(
                    f"季度自由现金流 {a['fcf'] / 1e8:.2f} → {b['fcf'] / 1e8:.2f} 亿 {b['currency']}"
                )
        if row["period"] == old["period"]:
            notices.append("同财期经营数据变化，复核口径")
    for key, msg in (
        ("nodes", "产业链覆盖变化"),
        ("driver", "盈利假设变化"),
        ("invalidate", "证伪条件变化"),
        ("state", "估值复核状态变化"),
        ("review_reason", "复核事项变化"),
        ("events", "已核实待复核事件变化"),
        ("review_required", "事件或复核期限状态变化"),
        ("scheduled", "财报日历变化"),
        ("last_split", "拆股记录变化，复核历史价格和每股数据"),
        ("review_by", "经营假设复核期限变化"),
        ("gaps", "证据缺口变化"),
    ):
        if row[key] != old[key]:
            notices.append(msg)
    for k in sorted(set(row["leading"]) | set(old["leading"])):
        current = row["leading"].get(k)
        if current != old["leading"].get(k):
            notices.append(k + ("证据更新" if current else "证据不再覆盖，待核实"))
    return notices


def _actions(assessment, row, cutoff, today):
    """Provider share counts are for change detection, never for per-share estimates."""
    evidence = assessment.get("research_evidence") or {}
    shares = evidence.get("reported_share_basis") or {}
    if shares and shares["price_date"] != row["day"]:
        raise ValueError("行情股本与收盘日期不一致")
    row["shares_outstanding"] = shares.get("shares_outstanding")
    actions = evidence.get("corporate_actions") or {}
    if actions.get("status") != "available":
        row["gaps"].append("缺公司行动记录")
        return
    if _stamp(actions["captured_at"]) > cutoff:
        raise ValueError("公司行动晚于本次扫描")
    reports, splits = [], []
    for item in actions["data"]["items"]:
        if item.get("action") != "ReportDate" and item.get("act_type") != "Stock Split":
            continue
        day = datetime.strptime(item["date"], "%Y%m%d").date()
        if item.get("act_type") == "Stock Split" and day.isoformat() <= row["day"]:
            splits.append((day.isoformat(), item["act_desc"]))
        elif (
            item.get("action") == "ReportDate"
            and day.isoformat() >= today
            and day.strftime("%m.%d") == item.get("date_str")
            and not item.get("is_delay")
        ):
            reports.append(day.isoformat())
    if splits:
        day, title = max(splits)
        row["last_split"] = {"ex_date": day, "description": title}
    if reports:
        row["scheduled"] = min(reports)


def _evidence(snap, s, row, cutoff):
    day, gaps = row["day"], row["gaps"]
    today = snap["valuation"].get("date", day)
    assessment = _row(snap, "valuation", s, "watchlist_assessments")
    coverage = _row(snap, "valuation_coverage", s)
    op = _row(snap, "valuation_lab", s).get("operating") or {}
    row["state"] = coverage.get("state", "missing")
    row["review_reason"] = coverage.get("reason")
    row["period"] = assessment.get("financial_period")
    _actions(assessment, row, cutoff, today)
    if not row["period"]:
        gaps.append("缺财报期")
    inputs = assessment.get("inputs") or {}
    windows = inputs.get("cash_windows") or {}
    metrics = windows.get("growth_inputs") or {}
    if (
        metrics
        and row["period"]
        and windows.get("period") == row["period"]
        and windows.get("currency")
    ):
        if metrics["end"] > day:
            raise ValueError(f"{s} 季度数据晚于收盘")
        row["facts"] = {
            "currency": windows["currency"],
            "revenue": (windows.get("quarter") or {}).get("revenue"),
            **{k: metrics.get(k) for k in ("end", "revenue_yoy", "margin", "fcf")},
        }
    else:
        gaps.append("缺同口径季度经营数据")
    listing = coverage.get("listing") or {}
    sources = list(listing.get("sources", []))
    sec = inputs.get("sec_reconciliation") or {}
    if sec and sec.get("period") == row["period"] and sec["verified_on"] <= today:
        sources.extend(
            sec[k] for k in ("annual_source", "interim_source") if sec.get(k)
        )
    if op.get("status") == "ok":
        if op["period"] != row["period"] or _stamp(op["available_at"]) > cutoff:
            raise ValueError(f"{s} 经营假设时点不符")
        sources.extend(op["sources"])
        row["review_by"] = op["review_by"]
        if op.get("quarters"):
            row["target"] = {
                k: op["quarters"][0][k] for k in ("period", "revenue_bn", "source")
            }
    forward = _row(snap, "forward_review", s)
    if forward.get("day") == day and all(t <= day for t in forward.get("dates", [])):
        sources.extend(forward.get("source") or [])
    signal = _row(snap, "leading_signals", s)
    for e in signal.get("evidence", []):
        src = e["source"]
        if signal["day"] != day or src["symbol"] != s or src["day"] >= day:
            raise ValueError(f"{s} 领先证据时点或归属不符")
        label = LABELS[e["signal"]] + (src.get("customer") or src.get("target") or "")
        row["leading"][label] = {
            "day": src["day"],
            "change": e["change"],
            "hit": e["hit"],
            "url": src["url"],
            "link_url": src.get("link_url"),
        }
        sources.append(src["url"])
    row["leading_unknown"] = signal.get("unknown", [])
    if not row["leading"]:
        gaps.append("缺领先证据")
    mon = snap["monitor"]["symbols"].get(s, {})
    if not mon or mon.get("status") != "ok":
        gaps.append("事件扫描不完整")
    gaps.extend(mon.get("gaps", []))
    # Unverified news and calendar titles never establish operating facts.
    for event in mon.get("verified", []):
        if s not in event["symbols"] or not (
            _stamp(event["published_at"]) <= _stamp(event["verified_at"]) <= cutoff
        ):
            raise ValueError(f"{s} 事件时点或归属不符")
        row["events"][event["id"]] = {
            k: event[k]
            for k in (
                "kind",
                "summary",
                "impact",
                "published_at",
                "verified_at",
                "source",
            )
        }
        sources.append(event["source"])
    row["sources"] = sorted(set(sources))
    if not sources:
        gaps.append("缺当期一手来源链接")
    calendar = mon.get("earnings_calendar", [])
    row["scheduled"] = min(
        (
            e["date"]
            for e in calendar
            if e["status"] == "scheduled" and e["date"] >= today
        ),
        default=row["scheduled"],
    )
    due = row["review_by"] and row["review_by"] <= today
    row["review_required"] = bool(
        due
        or row["events"]
        or mon.get("review_required")
        or mon.get("pause_execution")
        or any(e["status"] == "reported_unverified" for e in calendar)
    )
    if row["review_required"]:
        return "立即复核到期假设" if due else "立即核实公告与事件影响"
    if row["scheduled"] and (
        not row["review_by"] or row["scheduled"] <= row["review_by"]
    ):
        return f"{row['scheduled']} 预计披露时复核"
    if row["review_by"]:
        return f"新公告或 {row['review_by']} 到期时复核，以先到为准"
    return "下次业绩或重大公告时复核"


def build(watchlist, us, hk, previous=None):
    """Use a separate information cutoff and close date for each exchange."""
    symbols = [x["symbol"] for x in watchlist]
    if len(set(symbols)) != len(symbols):
        raise ValueError("观察列表有重复代码")
    nodes = enumerate_nodes("ai", symbols)
    companies = {}
    for item in watchlist:
        s = item["symbol"]
        market = s.rsplit(".", 1)[1]
        snap = {"US": us, "HK": hk}[market]
        day = snap["valuation"]["price_date"]
        as_of = snap["monitor"]["as_of"]
        cutoff = _stamp(as_of)
        quote = snap["quotes"][s]
        if (
            snap["market"] != market
            or snap["mode"] != "close"
            or _stamp(snap["close"]) > cutoff
            or date.fromisoformat(day) != _stamp(snap["close"]).date()
            or quote["price_date"] != day
            or quote["symbol"] != s
        ):
            raise ValueError(f"{s} 收盘或市场不一致")
        roles = [n for n in nodes if s in n["tracked"]]
        watch = s in snap["valuation"]["skipped_symbols"]
        driver, invalidate = BOOK["hypotheses"].get(
            s, (item.get("description") or "待补盈利假设", "待补证伪条件")
        )
        row = {
            "day": day,
            "as_of": as_of,
            "price": quote["last"],
            "watch_only": watch,
            "nodes": [n["id"] for n in roles],
            "driver": driver,
            "invalidate": invalidate,
            "state": "tracking",
            "period": None,
            "facts": {},
            "sources": [],
            "gaps": [],
            "review_required": False,
            "review_by": None,
            "scheduled": None,
            "last_split": None,
            "events": {},
            "leading": {},
            "changes": [],
        }
        if watch:
            row["next_check"] = "下次收盘复核与跟踪基准的偏离"
        else:
            when = _evidence(snap, s, row, cutoff)
            question = roles[0]["next_check"] if roles else row["review_reason"]
            row["next_check"] = when + ("。" + question if question else "")
        if previous is not None:
            old = previous["companies"].get(s)
            row["changes"] = _changes(row, old) if old else ["新加入观察列表"]
        companies[s] = row
    for node in nodes:
        node["changed_symbols"] = [
            s for s in node["tracked"] if companies[s]["changes"]
        ]
    tracked = {s for n in nodes for s in n["tracked"]}
    return {
        "execution": False,
        "basis": BOOK["basis"],
        "note": BOOK["kind"]
        + "。客户开支是需求线索，不能视作供应商收入。仅限当期研究。",
        "industry": {
            "theme": "ai",
            "nodes": nodes,
            "tracked": sorted(tracked),
            "missing": sorted({s for n in nodes for s in n["missing"]}),
            "outside_map": sorted(set(symbols) - tracked),
            "uncovered_nodes": [n["id"] for n in nodes if not n["tracked"]],
            "changed_nodes": [n["id"] for n in nodes if n["changed_symbols"]],
        },
        "companies": companies,
    }
