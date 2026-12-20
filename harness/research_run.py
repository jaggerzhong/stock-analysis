"""Market-specific close research, event scans and weekly industry review."""

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

from analysis.filing_balance import supplement
from analysis.sector_models import live as sector_live
from harness.ab_review import review as review_ab
from harness.close_session import latest_close
from harness.duration_review import review as review_duration
from harness.forecast_monitor import monitor as monitor_forecasts
from harness.forward_review import review as review_forward
from harness.inflection_review import review as review_inflection
from harness.leading_monitor import monitor as monitor_leading
from harness.research_capture import capture
from harness.research_digest import render
from harness.research_monitor import monitor
from harness.valuation_changes import compare_valuations
from harness.valuation_coverage import evaluate as valuation_coverage
from harness.valuation_history import (
    HISTORY,
    MARKET_TIME,
    annotate_revisions,
    write_json,
)
from harness.valuation_lab import evaluate as evaluate_lab
from watchlist_utils import load_valuation_disabled_symbols, load_watchlist

BEIJING = ZoneInfo("Asia/Shanghai")
ROOT = HISTORY.parent / "research"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def previous_report(history, report):
    """Skip spot/ad-hoc subsets. Use a single earlier close, never splice issuers."""
    symbols = set(report["requested_symbols"]) - set(report["skipped_symbols"])
    captured = datetime.fromisoformat(report["assessment_date"])
    previous = None
    for path in sorted(history.glob("*/*.json"), reverse=True):
        if previous and path.parent.name < previous["price_date"]:
            break
        old = read(path)
        day = old.get("price_date")
        if (
            not day
            or day >= report["price_date"]
            or (previous and day <= previous["price_date"])
        ):
            continue
        if datetime.fromisoformat(old["assessment_date"]) >= captured:
            continue
        rows = old["watchlist_assessments"]
        names = {r["symbol"] for r in rows}
        complete = (
            old.get("market") == report["market"]
            and names.intersection(symbols)
            and set(old["requested_symbols"]) - set(old["skipped_symbols"]) == names
            and all("research_gate" in row for row in rows)
        )
        if (complete or symbols.issubset(names)) and not any(
            r.get("status") == "data_error"
            or not r["symbol"].endswith("." + report["market"])
            for r in rows
        ):
            previous = old
    return previous


def detect_period_changes(scan, report, previous):
    """A data provider may refresh the statement without surfacing an earnings event."""
    old = {
        r["symbol"]: r.get("financial_period")
        for r in (previous or {}).get("watchlist_assessments", [])
    }
    for row in report["watchlist_assessments"]:
        symbol = row["symbol"]
        before, after = old.get(symbol), row.get("financial_period")
        if before and after and before != after:
            item = scan["symbols"][symbol]
            key = f"period:{symbol}:{str(after).replace(' ', '-')}"
            if key not in item["reviewed_ids"]:
                item["period_changes"] = [
                    {
                        "id": key,
                        "date": report["assessment_date"],
                        "title": f"报表期 {before} → {after}，核对业绩与指引",
                        "source": "Longbridge 财务数据，时间为采集时刻",
                    }
                ]


def remember_pending(folder, scan):
    """Keep unresolved filings across windows, outages and restarts until a sourced review."""
    for symbol, info in scan["symbols"].items():
        directory = folder / "pending" / symbol
        events = [
            *info["verified"],
            *info.get("period_changes", []),
            *(lead for lead in info["leads"] if lead["periodic_filing"]),
            *(
                e
                for e in info["earnings_calendar"]
                if e["status"] == "reported_unverified"
            ),
        ]
        for item in events:
            key = hashlib.sha256(item["id"].encode()).hexdigest()
            path = directory / f"{key}.json"
            try:
                write_json(
                    path, {"noticed": scan["as_of"], "event": item}, immutable=True
                )
            except FileExistsError:
                pass
        pending = {}
        for path in sorted(directory.glob("*.json")):
            saved = read(path)
            if datetime.fromisoformat(saved["noticed"]) <= datetime.fromisoformat(
                scan["as_of"]
            ):
                item = saved["event"]
                if item["id"] not in info["reviewed_ids"]:
                    pending[item["id"]] = item
        pending.update({e["id"]: e for e in events})
        info["pending"] = list(pending.values())
        info["pause_execution"] = bool(pending) or info["pause_execution"]


def mark_changes(folder, scan):
    """Compare source IDs with the latest complete report of this cadence."""
    before = None
    for day in sorted(folder.glob("????-??-??"), reverse=True):
        for path in day.glob("*.json"):
            if path.name.startswith("partial-"):
                continue
            old = read(path)["monitor"]
            # monitor emits UTC timestamps for every scan.
            if old["as_of"] < scan["as_of"] and (
                not before or before["as_of"] < old["as_of"]
            ):
                before = old
        if before:
            break
    scan["previous_scan"] = before["as_of"] if before else None
    for symbol, item in scan["symbols"].items():
        prior = before["symbols"].get(symbol) if before else None
        if prior:
            known = {lead["id"] for lead in prior["leads"]}
            item["new_ids"] = [
                lead["id"] for lead in item["leads"] if lead["id"] not in known
            ]


def market_gaps(env, price_date):
    quotes = env.get("market_quotes") or {}
    gaps = [
        s
        for s in ("SPY.US", "QQQ.US", ".VIX.US")
        if not (quotes.get(s) or {}).get("last")
        or quotes[s].get("price_date") != price_date
    ]
    for key in ("temperature", "sentiment", "valuation"):
        if (env.get("market_temp") or {}).get(key) is None:
            gaps.append(key)
    inputs = env.get("inputs") or {}
    if (inputs.get("breadth_source") or {}).get("complete") is not True:
        gaps.append("市场宽度")
    trend = inputs.get("trend_data") or {}
    for name in ("spy", "qqq"):
        if any(trend.get(f"{name}_above_{n}") is None for n in (50, 200)):
            gaps.append(f"{name.upper()} 趋势")
    if (
        env.get("price_date") != price_date
        or (env.get("assessment") or {}).get("position_cap") is None
    ):
        gaps.append("市场仓位上限")
    return gaps


def assemble(mode, market, scan, data, history, previous=None):
    issues = list(data.get("issues", []))
    result = {**data, "market": market, "mode": mode, "monitor": scan, "issues": issues}
    paused = set()
    for symbol, item in scan["symbols"].items():
        if item["pause_execution"] or any(
            g.startswith(("filing:", "calendar:")) for g in item["gaps"]
        ):
            paused.add(symbol)
        if any(g.endswith((":unavailable", ":invalid_row")) for g in item["gaps"]):
            issues.append(f"{symbol} 事件源异常")
    if mode != "close":
        return result
    report = data["valuation"]
    report["watchlist_assessments"] = [
        supplement(row) for row in report["watchlist_assessments"]
    ]
    report["reviewed_at"] = scan["as_of"]
    if report["price_date"] != datetime.fromisoformat(data["close"]).date().isoformat():
        raise ValueError("收盘日与估值日不符")
    if datetime.fromisoformat(report["assessment_date"]) > datetime.fromisoformat(
        scan["as_of"]
    ):
        raise ValueError("请在估值采集后扫描事件")
    annotate_revisions(report, history)
    changes = compare_valuations(report, previous, review_symbols=paused)
    result["changes"] = changes
    gaps = (
        market_gaps(data["environment"], report["price_date"])
        if market == "US"
        else ["港股市场模型未接入"]
    )
    result["market_gaps"] = gaps
    if market == "US" and gaps:
        issues.append("市场数据缺失 " + ", ".join(gaps))
    states = {r["symbol"]: r["state"] for r in changes["rows"]}
    for row in report["watchlist_assessments"]:
        symbol = row["symbol"]
        if row.get("status") == "data_error":
            issues.append(f"{symbol} 估值取数失败")
        item = scan["symbols"][symbol]
        # Retain the raw model output for diagnostics. Downstream consumers must check the overlay.
        row["research_gate"] = {
            "as_of": scan["as_of"],
            "state": states[symbol],
            "pending": [e["id"] for e in item["pending"]],
            "gaps": gaps + item["gaps"],
        }
    result["sector_scenarios"] = [sector_live(row) for row in report["watchlist_assessments"]]
    if market == "US":
        result["valuation_lab"] = evaluate_lab(result)
        # Once a company-specific review applies, display at most one paper discount.
        # Keep the sector cash and earnings scenarios available for comparison.
        by_symbol = {x["symbol"]: x for x in result["valuation_lab"]["rows"]}
        for scenario in result["sector_scenarios"]:
            check = by_symbol.get(scenario["symbol"], {})
            if scenario.get("zone") and (check.get("operating") or check.get("gate_state") != "available"):
                scenario.update(zone=None, signal="暂停")
                scenario["reasons"].append("行业折价暂停，参见经营预测和主模型复核")
    result["valuation_coverage"] = valuation_coverage(result)
    return result


def publish(path, result, history):
    """A single immutable JSON wins a scheduled slot. Repair derived files on retries."""
    if result is not None:
        try:
            write_json(path, result, immutable=True)
        except FileExistsError:
            if path.name != "completed.json":
                raise
    saved = read(path)
    if saved["mode"] == "close" and not saved["issues"]:
        report = saved["valuation"]
        stamp = datetime.fromisoformat(report["assessment_date"]).astimezone(
            MARKET_TIME
        )
        archive = history / report["date"] / stamp.strftime("%H%M%S-%f.json")
        try:
            write_json(archive, report, immutable=True)
        except FileExistsError:
            if read(archive) != report:
                raise ValueError("估值历史版本冲突")
    md = path.with_suffix(".md")
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as tmp:
        try:
            tmp.write(render(saved))
            tmp.flush()
            os.replace(tmp.name, md)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return md, saved


def run(
    market,
    mode="close",
    scheduled=False,
    *,
    root=ROOT,
    history=HISTORY,
    now=None,
    collector=None,
    scanner=None,
    research_model="v28",
    risk_capture=None,
):
    if research_model not in ("v28", "v27", "v1"):
        raise ValueError("未知研究版本")
    now = now or datetime.now(BEIJING)
    today = now.astimezone(BEIJING).date()
    close = latest_close(now, market) if mode == "close" else None
    if close and scheduled and close.astimezone(BEIJING).date() != today:
        return None
    folder = root / market
    day = close.date() if close else today
    directory = folder / mode / day.isoformat()
    slot = directory / "completed.json"
    if scheduled and slot.exists():
        return publish(slot, None, history)
    symbols = [s for s in load_watchlist() if s.endswith("." + market)]
    disabled = load_valuation_disabled_symbols()
    equities = [s for s in symbols if s not in disabled]
    if not equities:
        raise ValueError(f"{market} 无可研究公司")
    data = (collector or capture)(symbols, close, market) if close else {}
    if close and (
        datetime.fromisoformat(data["close"]) != close
        or data["valuation"]["requested_symbols"] != symbols
    ):
        raise ValueError("行情采集与本次收盘或观察表不匹配")
    # The scan also covers earnings announced *after* the price cutoff.
    scan = (scanner or monitor)(equities)
    previous = None
    if close:
        # The exchange calendar was checked at capture and is checked again
        # before publication. Keep that evidence for offline weekend reviews.
        data["session_check"] = {
            "market": market, "close": close.isoformat(), "verified_at": scan["as_of"]
        }
        data["valuation"]["market"] = market
        previous = previous_report(history, data["valuation"])
        detect_period_changes(scan, data["valuation"], previous)
    remember_pending(folder, scan)
    mark_changes(folder / mode, scan)
    result = assemble(mode, market, scan, data, history, previous)
    if close and market=="US":
        result["forecast_monitor"]=monitor_forecasts(folder / mode,scan["as_of"],current=result)
        result["leading_signals"] = monitor_leading(
            close.astimezone(MARKET_TIME).date().isoformat(), equities
        )
        result["ab_review"] = review_ab(result)
        if mode == "close":
            result["inflection_review"] = review_inflection(result)
            result["forward_review"] = review_forward(result)
            result["duration_review"] = review_duration(result)
            if research_model in ("v27", "v28"):
                from harness.v27_daily import review

                result["v27_research"] = review(result, risk_capture=risk_capture)
                if research_model == "v28":
                    from harness.v28_daily import review as compare_growth

                    result["v28_research"] = compare_growth(result, result["v27_research"])
    if close and latest_close(market=market) != close:
        raise ValueError("采集期间已进入新的收盘日，请重新运行")
    stamp = datetime.fromisoformat(scan["as_of"]).astimezone(BEIJING)
    filename = ("partial-" if result["issues"] else "manual-") + stamp.strftime(
        "%Y%m%d-%H%M%S-%f.json"
    )
    path = slot if scheduled and not result["issues"] else directory / filename
    return publish(path, result, history)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=("US", "HK"), default="US")
    parser.add_argument(
        "--research-model", choices=("v28", "v27", "v1"),
        default=os.environ.get("STOCK_ANALYSIS_RESEARCH_MODEL", "v28"),
        help="US close research. V2.8 adds a parallel comparison to V2.7. V1 retains the original decision gates.",
    )
    parser.add_argument(
        "--mode", choices=("close", "events", "weekly"), default="close"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--scheduled",
        action="store_true",
        help="Once per eligible slot, skip exchange holidays for closes",
    )
    group.add_argument("--replay", type=Path, help="Read an archived run JSON offline")
    args = parser.parse_args()
    try:
        if args.replay:
            sys.stdout.write(render(read(args.replay)))
            return 0
        output = run(args.market, args.mode, args.scheduled, research_model=args.research_model)
        if not output:
            print("今日没有新完成的交易日，跳过收盘研究。")
            return 0
        path, saved = output
        print(f"报告 {path}\n快照 {path.with_suffix('.json')}")
        if saved["issues"]:
            print("数据不完整，请复查并重试。", file=sys.stderr)
            return 1
        return 0
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.exit(1, f"研究未完成，保留已有版本。{exc}\n")


if __name__ == "__main__":
    sys.exit(main())
