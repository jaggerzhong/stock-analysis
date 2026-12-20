"""Offline V2 research alongside a frozen V1 close. No account or network I/O.

The price date, statement cutoff, archive capture and later event check are
distinct. Only the first two are used in a replay. Live-only inputs keep
their capture time and never acquire a synthetic filing date.
"""

import argparse
import json
from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from math import isclose
from pathlib import Path

from analysis.ai_cash_flow import (
    _period,
    quarterly_windows,
    reconciles,
    reported_quarters,
)
from analysis.filing_balance import _matches
from analysis.forward_earnings import REF, interval, midpoint
from analysis.growth_regime import numeric
from analysis.operating_forecast import _stamp, _vintage
from analysis.v2_model import BALANCES, POLICY, evaluate
from harness.forward_backtest import FOCUS
from harness.forward_inputs import augment, disclosed
from harness.historical_valuation import ISSUERS
from harness.inflection_review import _price_row, _quarters, _reconcile
from harness.v2_history import QUARTER_FIELDS, History
from harness.valuation_continuity import positive, split_dates
from harness.valuation_history import write_json

GUIDES = json.loads((REF / "v2-guides.json").read_bytes())


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _raw_reports(folder):
    reports = {}
    for path in sorted(folder.glob("financial-report_*.json")):
        entry = json.loads(path.read_bytes())
        args = entry["args"]
        if args[1:2] != ["financial-report"] or "qf" not in args:
            continue
        symbol = args[2]
        payload = json.loads(entry["out"])
        _require(
            symbol not in reports
            and payload["report"] == "qf"
            and payload.get("symbol") in (None, "", symbol),
            "单季财报标的不匹配或同一证券有多个版本",
        )
        accounts = [
            a
            for statement in payload["list"].values()
            for group in statement["indicators"]
            for a in group["accounts"]
        ]
        reports[symbol] = (entry["ts"], accounts, path.name)
    return reports


def _filing_inputs(history, row, day):
    s = row["symbol"]
    if history is not None and s in history.symbols:
        return history.disclosures(s, day)
    qs, shares = [], None
    ctx = {"metrics": {}, "dates": [], "sources": [], "net_debt": None}
    if s in FOCUS:
        reports = _quarters(s, day)
        shares = _reconcile(row, reports, day)
        qs, shares, ctx = augment(
            s, day, [], shares, ctx, reports, disclosed(s, day, "forward")
        )
        ctx["quarter_sources"] = [q["source"] for q in qs]
        ctx["share_basis"] = "release_diluted"
        ctx["share_split_factor"] = shares / qs[0]["diluted_shares"]
    return {
        "symbol": s,
        "day": day,
        "qs": [{k: q[k] for k in QUARTER_FIELDS} for q in qs],
        "shares": shares,
        "context": ctx,
    }


def _cofiled(row, data, evidence, audit):
    """Complete a single missing 10-Q only for an already verified group balance."""
    x = row["inputs"]
    doc = x["filing_balance"]
    end, filed = doc["period_end"], doc["filed"]
    old = data["qs"]
    cik = evidence["cik"]
    _require(
        _matches(row, doc)
        and f"/data/{cik}/" in doc["source"]
        and evidence["url"]
        == f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        and evidence["entity"].casefold() == doc["issuer"].casefold()
        and len(old) == 4
        and 80
        <= (date.fromisoformat(end) - date.fromisoformat(old[0]["end"])).days
        <= 102,
        "共同申报的母公司、期间或来源待核",
    )

    def amount(tag, start=None, finish=end, unit="USD"):
        matches = [
            r
            for r in evidence["facts"][tag]
            if r["accn"] == doc["accession"]
            and r["filed"] == filed
            and r["form"] == "10-Q"
            and r.get("start") == start
            and r["end"] == finish
            and r["unit"] == unit
        ]
        _require(len(matches) == 1 and numeric(matches[0]["val"]), "共同申报标签冲突")
        return matches[0]["val"] / 1e6

    start = date.fromisoformat(old[0]["end"]) + timedelta(days=1)
    prior_start = start.replace(year=start.year - 1).isoformat()
    w = x["cash_windows"]
    _require(
        amount("Revenues", prior_start, old[-1]["end"]) == old[-1]["revenue"]
        and amount("OperatingIncomeLoss", prior_start, old[-1]["end"])
        == old[-1]["operating"]
        and amount("CashAndCashEquivalentsAtCarryingValue") == x["cash"] / 1e6
        and sum(
            amount(k)
            for k in (
                "LongTermDebtCurrent",
                "LongTermDebtNoncurrent",
                "ShortTermBorrowings",
            )
        )
        == x["total_debt"] / 1e6
        and reconciles(w["quarter"]),
        "共同申报同比、现金或借款与冻结数据冲突",
    )
    q = {
        "end": end,
        "filed": filed,
        "revenue": amount("Revenues", start.isoformat()),
        "operating": amount("OperatingIncomeLoss", start.isoformat()),
        "prior_revenue": old[-1]["revenue"],
        "prior_operating": old[-1]["operating"],
        "fcf": w["quarter"]["fcf"] / 1e6,
    }
    ctx = data["context"]
    minority = amount("MinorityInterest")
    new_doc = {
        "end": end,
        "filed": filed,
        "accession": doc["accession"],
        "source": doc["source"],
    }
    data.update(
        qs=[q, *old[:3]],
        shares=amount(
            "WeightedAverageNumberOfDilutedSharesOutstanding",
            start.isoformat(),
            unit="shares",
        ),
        context={
            "net_debt": x["net_debt"] / 1e6 + minority,
            "share_basis": "quarter",
            "share_split_factor": 1,
            "metrics": {},
            "dates": [filed],
            "sources": [doc["source"]],
            "quarter_sources": [new_doc, *ctx["quarter_sources"][:3]],
            "annual_eps": ctx["annual_eps"],
        },
    )
    audit.update(
        source="cofiling",
        captured_at=evidence["retrieved_at"],
        cofiling=evidence["url"],
        noncontrolling=minority,
    )


def _current_quarters(snapshot, row, raw, data, audit):
    x = row["inputs"]
    w = x.get("cash_windows") or {}
    end = (w.get("growth_inputs") or {}).get("end")
    qs = data["qs"]
    _require(end, "本期缺季度营业利润，无法核对财报截止日")
    _require(
        x["statement_currency"] == w["currency"] == "USD"
        and w["period"] == row["financial_period"]
        and reconciles(w["current"])
        and reconciles(w["quarter"])
        and isclose(x["revenue"], w["current"]["revenue"], abs_tol=1)
        and isclose(x["free_cash_flow"], w["current"]["fcf"], abs_tol=1),
        "财报期间、币种或自由现金流待核",
    )
    if (
        qs
        and qs[0]["end"] == end
        and len(qs) == 4
        and all(numeric(q["fcf"]) for q in qs)
    ):
        audit["source"] = "filings"
        return
    live = x.get("v2_quarters")
    stamp = snapshot["valuation"]["assessment_date"]
    filename = "close"
    if raw:
        stamp, accounts, filename = raw
        _require(
            _stamp(snapshot["close"])
            <= _stamp(stamp)
            <= _stamp(snapshot["monitor"]["as_of"]),
            "季度报表采集时点与收盘复核不符",
        )
        _require(
            quarterly_windows(accounts, accounts, row["financial_period"], "USD") == w,
            "独立季度报表与收盘快照不符",
        )
        live = reported_quarters(accounts, row["financial_period"])
    _require(
        live
        and len(live) == 4
        and live[0]["end"] == end
        and all(
            q["filed"] is None and all(numeric(q[k]) for k in QUARTER_FIELDS[2:])
            for q in live
        ),
        "缺本期连续四季及上年同期财报，未沿用旧季度",
    )
    _require(
        isclose(
            sum(q["operating"] for q in live), x["operating_income"] / 1e6, abs_tol=1e-6
        ),
        "四季营业利润与收盘快照不符",
    )
    if qs and qs[0]["end"] == end:
        # A missing quarterly cash flow may be filled only after proving both
        # sets of income rows and every overlapping cash flow match.
        for q, candidate in zip(qs, live):
            _require(
                q["end"] == candidate["end"]
                and all(
                    isclose(q[k], candidate[k], abs_tol=1e-6)
                    for k in QUARTER_FIELDS[2:]
                    if q[k] is not None
                ),
                "申报与现金流补充表口径冲突",
            )
    else:
        _require(not qs or qs[0]["end"] < end, "快照晚于所用财报或财报尚未更新")
        # Do not carry an earlier quarter's denominator, guide or balance.
        data.update(
            shares=None,
            context={
                "metrics": {},
                "dates": [],
                "sources": [],
                "annual_eps": data["context"].get("annual_eps", []),
            },
        )
    data["context"]["verified_live"] = True
    data["qs"] = deepcopy(live)
    audit.update(source="longbridge_qf", captured_at=stamp, file=filename)


def _current_guide(row, data, now, audit):
    """Pinned post-close checks. Neither history nor the model imports this file."""
    g = deepcopy(GUIDES["companies"].get(row["symbol"]))
    if not (
        g
        and data["day"] == row["price_date"] == GUIDES["price_date"]
        and now.date().isoformat() == GUIDES["close_reviewed_on"]
        and audit.get("balance_basis") == "reviewed"
    ):
        return
    ctx = data["context"]
    released = g["published"]
    _require(
        GUIDES["scope"] == "current_only"
        and GUIDES["basis"] == "US GAAP"
        and GUIDES["unit"] == "USDm"
        and data["symbol"] == row["symbol"]
        and g["period"] == row["financial_period"]
        and _period(g["target"]) == _period(g["period"]) + 1
        and data["qs"][0]["end"] == g["period_end"] < released < data["day"]
        and g["url"] in audit["sources"]
        and isclose(midpoint(ctx["next_sales"]), midpoint(g["revenue"])),
        "本季合并指引的财季、披露时点、来源或收入与已核版本冲突",
    )
    # The valuation consumes only the midpoint. Use dollar COGS when given,
    # preserving the disclosed ranges separately for independent review.
    gross = g.get("gross_margin")
    if "cogs" in g:
        gross = 1 - midpoint(g["cogs"]) / midpoint(g["revenue"])
    _require(interval(gross)[1] <= 1, "指引毛利率单位错误")
    ctx["next_sales"] = interval(g["revenue"])
    ctx["gross"] = interval(gross)
    ctx["metrics"]["next_gaap_opex_usdm"] = interval(g["opex"])
    ctx["sources"].append(g["url"])
    ctx["dates"].append(released)
    audit["current_guide"] = {**g, "verified_at": GUIDES["guides_verified_at"]}


def _bridge(snapshot, row, data, audit, risks, *, include_current_guide=True):
    """Use only reviewed balance and share inputs, never the V1 market forecasts."""
    s = row["symbol"]
    x = row["inputs"]
    qs, ctx = data["qs"], data["context"]
    end = qs[0]["end"]
    day = data["day"]
    now = _stamp(snapshot["monitor"]["as_of"])
    w = x["cash_windows"]
    actions = row["research_evidence"]["corporate_actions"]
    events = split_dates(actions["data"])
    _require(actions["status"] == "available" and events is not None, "拆股记录待核")
    splits = {
        d: n for d, n in ISSUERS.get(s, {}).get("splits", {}).items() if end < d <= day
    }
    _require(
        {d for d in events if end < d <= day} == set(splits), "拆股日期与历史口径不符"
    )
    audit.update(
        history_net_debt=ctx.get("net_debt"),
        history_shares=data["shares"],
        provider_net_debt=x["net_debt"] / 1e6 if numeric(x.get("net_debt")) else None,
        splits=splits,
    )
    lab = next(
        (
            a.get("operating")
            for a in snapshot.get("valuation_lab", {}).get("rows", [])
            if a["symbol"] == s
        ),
        None,
    )
    if lab and lab.get("status") == "ok":
        book = _vintage(s, now.date())
        _require(
            book
            and book["available_at"] == lab["available_at"]
            and _stamp(book["available_at"]) <= now
            and book["currency"] == "USD"
            and book["amount_scale"] == 1e9,
            "经营复核版本、币种或时点不符",
        )
        a = book["companies"][s]
        _require(
            not splits
            and a["period_end"] == end
            and a["period"] == row["financial_period"]
            and now.date().isoformat() < a["review_by"]
            and isclose(a["ttm_revenue_bn"], x["revenue"] / 1e9, abs_tol=0.0005)
            and isclose(
                a["quarter_revenue_bn"], w["quarter"]["revenue"] / 1e9, abs_tol=0.0005
            )
            and a["diluted_bn"] == lab["diluted_bn"],
            "经营复核与本期财报、拆股或稀释股数不符",
        )
        claims = {
            k: a.get(k, 0) * 1000
            for k in ("financial_debt", "liquid", "preferred", "noncontrolling")
        }
        ctx["net_debt"] = (
            claims["financial_debt"]
            - claims["liquid"]
            + claims["preferred"]
            + claims["noncontrolling"]
        )
        data["shares"] = a["diluted_bn"] * 1000
        ctx.update(share_basis="reviewed_diluted", share_split_factor=1)
        if positive(a.get("first_guidance")):
            ctx["next_sales"] = [a["first_guidance"] * 1000] * 2
        audit.update(
            bridge=claims,
            available_at=book["available_at"],
            sources=a["sources"],
            guidance_midpoint_usdm=(
                a["first_guidance"] * 1000
                if positive(a.get("first_guidance"))
                else None
            ),
            balance_basis="reviewed",
        )
        risks.extend(a["risks"])
    elif not numeric(ctx.get("net_debt")) and end not in BALANCES.get(s, {}):
        _require(
            all(numeric(x.get(k)) and x[k] >= 0 for k in ("total_debt", "cash")),
            "缺少可核对的债务或现金",
        )
        ctx["net_debt"] = (x["total_debt"] - x["cash"]) / 1e6
        audit["balance_basis"] = "close_debt_less_cash"
    else:
        audit["balance_basis"] = (
            "filings" if numeric(ctx.get("net_debt")) else "model_review"
        )
    spot = x["shares_outstanding"]
    _require(
        positive(spot)
        and positive(data["shares"])
        and abs(data["shares"] * 1e6 / spot - 1) <= 0.20,
        "缺少稀释股数或与发行股数单位不符",
    )
    totals = {k: sum(q[k] for q in qs) for k in QUARTER_FIELDS[2:]}
    audit["ttm"] = totals
    sales_ok = isclose(totals["revenue"], x["revenue"] / 1e6, abs_tol=1e-6)
    cash_ok = isclose(totals["fcf"], x["free_cash_flow"] / 1e6, abs_tol=1e-6)
    if not (
        sales_ok
        and cash_ok
        and isclose(qs[0]["revenue"], w["quarter"]["revenue"] / 1e6, abs_tol=1e-6)
    ):
        _require(
            s == "WMB.US"
            and audit.get("bridge")
            and audit["source"] == "filings"
            and ctx["quarter_sources"][0]["accession"]
            in ISSUERS[s]["cofiled_quarters"],
            "申报与快照的收入或现金流冲突",
        )
        risks.append("WMB 商品衍生品及资本开支口径有差异，统一采用申报表。")
    audit["provider_ttm"] = {
        "revenue": x["revenue"] / 1e6,
        "fcf": x["free_cash_flow"] / 1e6,
        "operating": x["operating_income"] / 1e6
        if numeric(x.get("operating_income"))
        else None,
    }
    if include_current_guide:
        _current_guide(row, data, now, audit)
    audit.update(deepcopy(data))


def _blank(s, day, state, reason):
    return {
        "symbol": s,
        "day": day,
        "alert": False,
        "eligible": False,
        "band": None,
        "buy": None,
        "sell": None,
        "state": state,
        "reasons": [reason],
        "score": 0,
        "execution": False,
    }


def _events(snapshot, events, s):
    if events is None:
        return
    check = events["monitor"]
    _require(
        events["market"] == snapshot["market"]
        and events["mode"] == "events"
        and events["issues"] == []
        and _stamp(check["as_of"]) >= _stamp(snapshot["monitor"]["as_of"]),
        "补充事件扫描时点、市场或数据不完整",
    )
    item = check["symbols"][s]
    _require(
        item["status"] == "ok"
        and item["review_required"] is False
        and item["pause_execution"] is False
        and item["pending"] == item["gaps"] == [],
        "补充事件扫描有待核事项",
    )


def _verified_inputs(
    snapshot,
    row,
    history,
    raw,
    events,
    audit,
    risks,
    cofiling,
    *,
    include_current_guide=True,
):
    s = row["symbol"]
    day = snapshot["valuation"]["price_date"]
    _events(snapshot, events, s)
    _require(
        snapshot["market"] == "US" and s.endswith(".US"), "港元报价与美元模型不能合并"
    )
    if s in {"BABA.US", "SBSW.US"}:
        _require(
            (row["inputs"].get("cash_windows") or {}).get("growth_inputs")
            and row["data_quality_clean"],
            "缺可比季度美元报表，盈利及稀释存托股数待核",
        )
        _require(
            s != "SBSW.US"
            or (
                date.fromisoformat(day)
                - date.fromisoformat(
                    row["inputs"]["cash_windows"]["growth_inputs"]["end"]
                )
            ).days
            <= POLICY["max_period_age"],
            "半年报已超时，缺独立季度数据与稀释存托股数",
        )
    _require(s != "DUK.US", "受监管公用事业保留 V1 专用路径")
    _require(s != "SPCX.US", "上市后不足四季，缺可比上年同期及完全稀释股数")
    _require(
        s != "COIN.US" or numeric(row["inputs"].get("free_cash_flow")),
        "缺可分离的公司自由现金流，须核实客户托管资金",
    )
    _require(_price_row(snapshot, s, day) == row, "收盘快照标的不匹配")
    data = _filing_inputs(history, row, day)
    _require(data["symbol"] == s and data["day"] == day, "历史财报标的或截止日不符")
    if cofiling and row["inputs"].get("filing_balance"):
        _cofiled(row, data, cofiling, audit)
        risks.append("并购后合并范围变化，披露同比包含并表影响。")
    else:
        _current_quarters(snapshot, row, raw, data, audit)
    _bridge(
        snapshot, row, data, audit, risks, include_current_guide=include_current_guide
    )
    return data


def close_inputs(snapshot, row):
    """Keep the archived close independent of subsequent manual guide reviews."""
    return _verified_inputs(
        snapshot,
        row,
        history=None,
        raw=None,
        events=None,
        audit={},
        risks=[],
        cofiling=None,
        include_current_guide=False,
    )


def _evaluate(snapshot, row, history, raw, events, audit, risks, cofiling):
    data = _verified_inputs(snapshot, row, history, raw, events, audit, risks, cofiling)
    return evaluate(**data)


def review(snapshot, source=None, *, quarterlies=None, events=None, cofiling=None):
    """Return diagnostic rows without modifying the close, V1 controls or holdings."""
    report = snapshot["valuation"]
    day = report["price_date"]
    monitor = snapshot["monitor"]
    history = History(source) if isinstance(source, (str, Path)) else source
    companies = {r["symbol"]: r for r in report["watchlist_assessments"]}
    coverage = snapshot.get("valuation_coverage") or {}
    v1 = {
        r["symbol"]: r
        for r in coverage.get("rows", [])
        if coverage.get("price_date") == day
    }
    rows = []
    for s in report.get("requested_symbols", list(companies)):
        row = companies.get(s)
        quote = snapshot["quotes"].get(s) or {}
        price = quote.get("last")
        prior = v1.get(s)
        audit = {}
        risks = list((row or {}).get("data_quality_warnings") or [])
        if prior and prior.get("reason"):
            risks.append(prior["reason"])
        if row is None and s in report.get("skipped_symbols", []):
            result = _blank(s, day, "quote_only", "只跟踪行情")
        elif row is None:
            result = _blank(s, day, "missing", "缺公司收盘快照")
        else:
            try:
                result = _evaluate(
                    snapshot,
                    row,
                    history,
                    (quarterlies or {}).get(s),
                    events,
                    audit,
                    risks,
                    cofiling,
                )
            except ValueError as exc:
                result = _blank(s, day, "missing", str(exc))
            except (
                KeyError,
                TypeError,
                ArithmeticError,
                OSError,
                AttributeError,
                IndexError,
            ):
                result = _blank(s, day, "missing", "季度财报、股本或复核字段不完整")
        if (
            quote.get("price_date") != day
            or quote.get("symbol") != s
            or not positive(price)
        ):
            price = None
            result = _blank(s, day, "missing", "收盘价或报价日期待核")
        rows.append(
            {
                **result,
                "price": price,
                "currency": "points"
                if s.startswith(".")
                else ("HKD" if s.endswith(".HK") else "USD"),
                "financial_period": (row or {}).get("financial_period"),
                "v1": deepcopy(prior),
                "research_gate": deepcopy((row or {}).get("research_gate")),
                "input_audit": audit,
                "risks": list(dict.fromkeys(risks)),
                "execution": False,
                "actionable": False,
            }
        )
    return {
        "version": POLICY["version"],
        "market": snapshot["market"],
        "price_date": day,
        "as_of": monitor["as_of"],
        "event_as_of": events["monitor"]["as_of"] if events else monitor["as_of"],
        "execution": False,
        "actionable": False,
        "rows": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--snapshot-dir", type=Path, required=True)
    p.add_argument(
        "--source", type=Path, help="Frozen cache, inputs and study directory"
    )
    p.add_argument(
        "--quarterly-dir", type=Path, help="Optional frozen Longbridge qf replies"
    )
    p.add_argument("--cofiling", type=Path, help="Optional frozen SEC co-filer facts")
    p.add_argument("--events-dir", type=Path)
    p.add_argument("--event-date")
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if bool(args.events_dir) != bool(args.event_date):
        p.error("--events-dir and --event-date must be supplied together")
    history = History(args.source) if args.source else None
    quarterly = _raw_reports(args.quarterly_dir) if args.quarterly_dir else {}
    cofiling = json.loads(args.cofiling.read_bytes()) if args.cofiling else None
    scans, rows = {}, []
    for market in ("US", "HK"):
        snapshot = json.loads(
            (args.snapshot_dir / f"{market}-result.json").read_bytes()
        )
        _require(snapshot["market"] == market, "市场与文件不符")
        events = None
        if args.events_dir:
            path = (
                args.events_dir / market / "events" / args.event_date / "completed.json"
            )
            events = json.loads(path.read_bytes())
        results = review(
            snapshot, history, quarterlies=quarterly, events=events, cofiling=cofiling
        )
        rows.extend(results.pop("rows"))
        scans[market] = results
    _require(len({r["symbol"] for r in rows}) == len(rows), "收盘快照存在重复标的")
    result = {
        "execution": False,
        "actionable": False,
        "version": POLICY["version"],
        "basis": "金额和稀释股数以百万计，价格按上市单位。V2 含盘后资料，仅供研究。V1 条件复核价见 v1.entry。",
        "scans": scans,
        "states": dict(Counter(r["state"] for r in rows)),
        "rows": rows,
    }
    write_json(args.output / "current.json", result)
    print(result["states"])


if __name__ == "__main__":
    main()
