"""Read-only reconciliation of as-published quarter evidence with a US close."""

import json
from datetime import date, timedelta
from math import isclose
from urllib.parse import urlsplit

from analysis.growth_regime import numeric
from analysis.inflection import POLICY, REF, assess, sensitivity
from harness.historical_valuation import split_factor
from harness.valuation_continuity import split_dates
from harness.valuation_lab import _check_cutoff

RISKS = {
    "SNDK.US": "存储涨价可能逆转，核实预收款、合资厂投入和正常化利润率",
    "MRVL.US": "核实客户集中度、定制芯片量产和并购带来的股本稀释",
    "BE.US": "核实项目验收、回款、扩产支出和可转债稀释",
}
CASH = ("revenue", "cfo", "capex", "fcf")


class _Mismatch(ValueError):
    """A safe, issuer-specific explanation for the digest."""


def _quarters(symbol, day):
    book = json.loads((REF / f"inflection-{symbol.split('.')[0]}.json").read_bytes())
    if book["symbol"] != symbol:
        raise _Mismatch("公告与证券不符")
    public = []
    for q in book["rows"]:
        filed = date.fromisoformat(q["filed"])
        if filed >= date.fromisoformat(day):
            continue
        end = date.fromisoformat(q["end"])
        source = urlsplit(q["source"])
        if not (
            end < filed
            and source.scheme == "https"
            and source.hostname
            and (
                not public
                or (
                    public[-1]["filed"] < q["filed"]
                    and 80 <= (end - date.fromisoformat(public[-1]["end"])).days <= 102
                )
            )
        ):
            raise _Mismatch("公告来源、顺序或财季日期异常")
        if not (
            all(
                numeric(q[k])
                for k in (*CASH, "operating", "prior_revenue", "prior_operating")
            )
            and min(q["revenue"], q["prior_revenue"]) > 0
            and q["capex"] >= 0
            and isclose(q["cfo"] - q["capex"], q["fcf"], abs_tol=1e-6)
        ):
            raise _Mismatch("季度损益或现金流不符")
        public.append(q)
    if len(public) < 4:
        raise _Mismatch("缺四季已公开的原文数据")
    return public


def _price_row(snapshot, symbol, day):
    report = snapshot["valuation"]
    (row,) = [r for r in report["watchlist_assessments"] if r["symbol"] == symbol]
    quote = snapshot["quotes"][symbol]
    data = row["inputs"]
    gate = row["research_gate"]
    item = snapshot["monitor"]["symbols"][symbol]
    if not (
        snapshot["market"] == "US"
        and snapshot["issues"] == []
        and item["status"] == "ok"
        and item["review_required"] is False
        and (_check_cutoff(snapshot, row) is not None or report["date"] == day)
        and day == quote["price_date"] == row["price_date"]
        and quote["symbol"] == symbol
        and quote["price_source"] == data["price_source"] == "regular_session_close"
        and numeric(quote["last"])
        and quote["last"] > 0
        and quote["last"] == row["current_price"] == float(quote["close"])
        and not quote.get("warning")
        and not data.get("price_warning")
        and row["valuation_review"]["issuer_check"]["matched"] is True
        and row["data_quality_clean"] is True
        and row["data_quality_warnings"] == gate["pending"] == gate["gaps"] == []
        and gate["state"] in ("frozen", "available")
    ):
        raise _Mismatch("收盘日期、报价或数据质量待核")
    return row


def _reconcile(row, public, day):
    data = row["inputs"]
    window = data["cash_windows"]
    latest = public[-1]
    if not (
        window["currency"] == data["statement_currency"] == "USD"
        and window["period"] == row["financial_period"]
        and window["growth_inputs"]["end"] == latest["end"]
        and (date.fromisoformat(day) - date.fromisoformat(latest["end"])).days
        <= POLICY["max_age_days"]
    ):
        raise _Mismatch("财务期末、币种或数据时效不符，需更新公告")
    # Releases use USD millions. The live data stores unscaled USD.
    for key in CASH:
        total = sum(q[key] for q in public[-4:]) * 1e6
        if not (
            isclose(window["current"][key], total, abs_tol=1)
            and isclose(window["quarter"][key], latest[key] * 1e6, abs_tol=1)
        ):
            raise _Mismatch("单季或近四季收入、现金流与原文不符")
    if (
        data["revenue"] != window["current"]["revenue"]
        or data["free_cash_flow"] != window["current"]["fcf"]
    ):
        raise _Mismatch("主模型收入或现金流不符")
    evidence = row["research_evidence"]
    basis = evidence["reported_share_basis"]
    actions = evidence["corporate_actions"]
    events = split_dates(actions["data"])
    if actions["status"] != "available" or events is None:
        raise _Mismatch("拆股记录待核")
    public_dates = [
        str(item["date"]).replace("-", "")
        for item in actions["data"]["items"]
        if item["action"] == "FinancialReport"
        and str(item["date"]).replace("-", "") < day.replace("-", "")
    ]
    if not public_dates or max(public_dates) != latest["filed"].replace("-", ""):
        raise _Mismatch("最新财报公告日期与原文不符，需更新季度数据")
    symbol = row["symbol"]
    factor = split_factor(symbol, latest["filed"], day)
    relevant = [d for d in events if latest["filed"] < d <= day]
    if (factor != 1) != bool(relevant) or any(
        split_factor(symbol, (date.fromisoformat(d) - timedelta(days=1)).isoformat(), d)
        == 1
        for d in relevant
    ):
        raise _Mismatch("拆股日期与历史记录不符")
    # Period-weighted diluted and spot basic shares differ. Use the latter
    # only to catch incompatible units or material changes needing review.
    diluted = latest["diluted_shares"]
    spot = data["shares_outstanding"]
    if not (
        numeric(diluted)
        and diluted > 0
        and numeric(spot)
        and spot > 0
        and basis["price_date"] == day
        and basis["shares_outstanding"] == spot
        and abs(diluted * factor * 1e6 / spot - 1) <= 0.20
    ):
        raise _Mismatch("稀释股数、流通在外股数或拆股单位待核")
    return diluted * factor


def _guidance(symbol, public):
    latest = public[-1]
    sales = latest.get("next_sales")
    implied = False
    if symbol == "BE.US" and sales is None and latest["end"].endswith("-09-30"):
        year = latest["end"][:4]
        if latest.get("fy_target") != int(year) or [q["end"] for q in public[-3:]] != [
            f"{year}-{end}" for end in ("03-31", "06-30", "09-30")
        ]:
            raise _Mismatch("全年指引与报告期不符")
        ytd = sum(q["revenue"] for q in public[-3:])
        sales = [round(v - ytd, 3) for v in latest["fy_sales"]]
        implied = True
    if sales is None:
        return None, False, None
    if not (len(sales) == 2 and all(map(numeric, sales)) and 0 < sales[0] <= sales[1]):
        raise _Mismatch("下季收入区间待核")
    return sales, implied, sum(sales) / 2 / latest["revenue"] - 1


def _review(snapshot, symbol, day):
    row = _price_row(snapshot, symbol, day)
    public = _quarters(symbol, day)
    shares = _reconcile(row, public, day)
    latest = public[-1]
    sales, implied, change = _guidance(symbol, public)
    timeline = []
    for i, q in enumerate(public):
        available = (date.fromisoformat(q["filed"]) + timedelta(days=1)).isoformat()
        count = q.get("diluted_shares")
        if numeric(count):
            count *= split_factor(symbol, q["filed"], available)
        event = assess(symbol, available, public[max(0, i - 3) : i + 1][::-1], count)
        timeline.append(dict(event, filed=q["filed"], end=q["end"], source=q["source"]))
    result = assess(symbol, day, public[-4:][::-1], shares)
    return dict(
        result,
        price=row["current_price"],
        sensitivity=sensitivity(result, row["current_price"]),
        source=latest["source"],
        execution=False,
        next_sales=sales,
        implied=implied,
        next_seq=change,
        risk=RISKS[symbol],
        timeline=timeline,
    )


def review(snapshot):
    """Keep each broken or stale issuer isolated from other rows and execution."""
    rows = []
    for symbol in POLICY["focus"]:
        day = None
        try:
            day = snapshot["valuation"]["price_date"]
            row = _review(snapshot, symbol, day)
        except (
            KeyError,
            ValueError,
            TypeError,
            OSError,
            AttributeError,
            ArithmeticError,
            IndexError,
        ) as exc:
            reason = (
                str(exc)
                if isinstance(exc, _Mismatch)
                else "收盘快照或公告数据缺失、格式异常"
            )
            row = dict(
                assess(symbol, day, [], None),
                reason=reason,
                price=None,
                sensitivity=None,
                source=None,
                next_sales=None,
                implied=False,
                next_seq=None,
                risk=RISKS.get(symbol, "待核"),
                timeline=[],
            )
        rows.append(row)
    return {"execution": False, "rows": rows}


def describe(result):
    def fmt(values):
        return " / ".join(f"{v:.2f}" for v in values) if values else "—"

    lines = [
        "",
        "## 增长拐点复核",
        "",
        "估值为每股美元低、中、高情景。折价区仅供压力测试，保留主模型风控。下季收入单位为百万美元，环比按区间中值计算。",
        "",
        "|代码|收盘|情景估值|折价压力区|下季收入与环比|风险与复核|",
        "|---|---|---|---|---|---|",
    ]
    for r in result["rows"]:
        name = f"[{r['symbol']}]({r['source']})" if r["source"] else r["symbol"]
        guide = fmt(r["next_sales"])
        if r["next_seq"] is not None:
            guide += f" ({r['next_seq']:+.1%})"
            if r["implied"]:
                guide += "（全年指引减前三季推算）"
        reason = "，".join(filter(None, [r["reason"], r["risk"]]))
        diagnostic = r.get("sensitivity")
        if diagnostic:
            needed = (
                "超过 100%"
                if diagnostic["above_full_margin"]
                else f"{diagnostic['implied_margin']:.1%}"
            )
            reason += f"。其他基准假设不变，现价要求第 5 年营业利润率{needed}，基准为{diagnostic['base_margin']:.1%}"
        lines.append(
            f"|{name}|{r['price'] or '—'}|{fmt(r['band'])}|{fmt(r['discount'])}|{guide}|{reason}|"
        )
    return lines
