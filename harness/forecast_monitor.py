"""Measure frozen US operating forecasts against later archived financial statements.

Read-only reconstruction. Only aggregate dollars and margins are scored, so a
stock split never rescales a forecast. No quote, account or trading data needed.
"""

import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, time
from pathlib import Path
from statistics import mean

from analysis.ai_cash_flow import reconciles
from harness.valuation_continuity import positive
from harness.valuation_history import HISTORY, MARKET_TIME, write_json

ROOT = HISTORY.parent / "research" / "US" / "close"
ERRORS = (KeyError, IndexError, ValueError, TypeError, AttributeError, ArithmeticError)
BILLION = 10**9


def _stamp(raw):
    value = (
        raw
        if isinstance(raw, datetime)
        else datetime.fromisoformat(raw.replace("Z", "+00:00"))  # noqa: FURB162 - Python 3.9
    )
    if value.tzinfo is None:
        raise ValueError("Timestamp requires a time zone")
    return value.astimezone(MARKET_TIME)


def _cutoff(as_of):
    if isinstance(as_of, str) and len(as_of) == 10:
        as_of = date.fromisoformat(as_of)
    if type(as_of) is date:
        return datetime.combine(as_of, time.max, MARKET_TIME)
    return _stamp(as_of)


def _quarter(period):
    match = re.fullmatch(r"Q([1-4]) ([0-9]{4})", period)
    if not match:
        raise ValueError("Invalid fiscal label")
    return 4 * int(match[2]) + int(match[1]) - 1


def _actual(row):
    """The latest reported fiscal quarter and its TTM window, never an estimate."""
    data = row["inputs"]
    window = data["cash_windows"]
    q = window["quarter"]
    if not (
        row["data_quality_clean"] is True
        and row["data_quality_warnings"] == []
        and row.get("status") != "data_error"
        and data["eps_basis"] == "four reported quarters"
        and window["period"] == row["financial_period"]
        and data["statement_currency"] == window["currency"] == "USD"
        and reconciles(q)
        and positive(q["revenue"])
    ):
        raise ValueError("财报、币种或现金流口径待核")
    actual = {"revenue_bn": q["revenue"] / BILLION}
    ttm = window.get("current")
    if (
        reconciles(ttm)
        and positive(data.get("revenue"))
        and math.isclose(ttm["revenue"], data["revenue"])
    ):
        actual["ttm_revenue_bn"] = ttm["revenue"] / BILLION
        ebit = data.get("operating_income")
        if type(ebit) in (int, float) and math.isfinite(ebit):
            actual["ttm_margin"] = ebit / ttm["revenue"]
    return actual


def _forecast(op, row, scan, close):
    """Lock after verification. An after-close forecast cannot explain that close."""
    known = _stamp(op["available_at"])
    version = op["version"]
    fiscal = _quarter(row["financial_period"])
    if not (
        op["symbol"] == row["symbol"]
        and op["execution"] is False
        and isinstance(version, str)
        and version.strip()
        and op["period"] == row["financial_period"]
        and known.date() == date.fromisoformat(op["effective"])
        and (
            known.date() <= close.date()
            or (op.get("verified_close") and _stamp(op["verified_close"]) == close < known)
        )
        and known <= scan
        and date.fromisoformat(op["as_of"])
        == scan.date()
        < date.fromisoformat(op["review_by"])
        and len(op["quarters"]) == 4
        and all(
            _quarter(q["period"]) == fiscal + i
            and positive(q["revenue_bn"])
            and q["source"]
            for i, q in enumerate(op["quarters"], 1)
        )
    ):
        raise ValueError("预测版本、财期或锁定时点无效")
    first = op["years"][0]
    if not (
        first["year"] == 1
        and math.isclose(first["revenue"], sum(q["revenue_bn"] for q in op["quarters"]))
        and positive(first["margin"])
        and all(
            type(first[k]) in (int, float) and math.isfinite(first[k])
            for k in ("capex", "fcff")
        )
        and first["margin"] < 1
    ):
        raise ValueError("首年经营预测与季度收入不一致")
    return {
        "symbol": row["symbol"],
        "version": version,
        "base": op["period"],
        "effective": op["effective"],
        "available_at": op["available_at"],
        "review_by": op["review_by"],
        "quarters": op["quarters"],
        "ttm_revenue_bn": first["revenue"],
        "ttm_margin": first["margin"],
        "fcff_bn": first["fcff"],
        "capex_bn": first["capex"],
    }


def _frames(snapshot, cutoff, gaps):
    if (
        snapshot.get("market") != "US"
        or snapshot.get("mode") != "close"
        or snapshot["issues"] != []
    ):
        return []
    report = snapshot["valuation"]
    scan = _stamp(report["reviewed_at"])
    if scan > cutoff:
        return []
    close = _stamp(snapshot["close"])
    assessed = _stamp(report["assessment_date"])
    if not (
        close <= assessed <= scan
        and _stamp(snapshot["monitor"]["as_of"]) == scan
        and assessed.date().isoformat() == report["date"]
        and close.date().isoformat() == report["price_date"]
    ):
        raise ValueError("快照时点冲突")
    lab = snapshot.get("valuation_lab") or {}
    plans = defaultdict(list)
    for item in lab.get("rows", []):
        op = item.get("operating")
        if op and op.get("status") == "ok":
            plans[item["symbol"]].append(op)
    frames = []
    for row in report["watchlist_assessments"]:
        symbol = row["symbol"]
        try:
            if (
                row["valuation_review"]["issuer_check"]["matched"] is not True
                or _stamp(row["research_gate"]["as_of"]) != scan
                or row["price_date"] != report["price_date"]
            ):
                continue
            index = _quarter(row["financial_period"])
        except ERRORS:
            continue
        frame = {
            "symbol": symbol,
            "period": index,
            "scan": scan,
            "close": close,
            "assessed": assessed,
            "actual": None,
        }
        frames.append(frame)
        try:
            frame["actual"] = _actual(row)
            if symbol in plans:
                gate = row["research_gate"]
                if (
                    len(plans[symbol]) != 1
                    or lab["price_date"] != report["price_date"]
                    or lab["execution"] is not False
                    or gate["pending"] != []
                    or gate["gaps"] != []
                    or gate["state"] not in {"frozen", "available"}
                ):
                    raise ValueError("重复或错日预测")
                frame["forecast"] = _forecast(plans[symbol][0], row, scan, close)
        except ERRORS:
            if symbol in plans:
                gaps.add(
                    f"{symbol} {scan.isoformat()} 的预测版本、财期或输入异常，未锁定"
                )
    return frames


def _score(plan, frames, cutoff):
    model = plan["forecast"]
    key = {
        k: model[k]
        for k in ("symbol", "version", "base", "effective", "available_at", "review_by")
    }
    key.update(
        locked_at=plan["scan"].isoformat(), after_close=plan["scan"] > plan["close"]
    )
    for horizon, q in enumerate(model["quarters"], 1):
        target = _quarter(q["period"])
        values = [f for f in frames if f["period"] == target and f["actual"]]
        passed = any(f["period"] >= target for f in frames)
        due = horizon == 1 and cutoff.date() >= date.fromisoformat(model["review_by"])
        status = "missing" if passed else ("awaiting" if due else "pending")
        obs = {
            **key,
            "period": q["period"],
            "source": q["source"],
            "horizon": horizon,
            "forecast_bn": q["revenue_bn"],
            "status": status,
            "actual_bn": None,
            "surprise": None,
            "forecast_error": None,
            "revisions": [],
        }
        if values:
            basis = values[0]["actual"]["revenue_bn"]
            obs.update(
                status="matched",
                first_seen=values[0]["scan"].isoformat(),
                actual_bn=basis,
                surprise=basis / q["revenue_bn"] - 1,
                forecast_error=q["revenue_bn"] / basis - 1,
            )
            previous = basis
            for change in values[1:]:
                value = change["actual"]["revenue_bn"]
                if not math.isclose(value, previous):
                    obs["revisions"].append(
                        {"seen": change["scan"].isoformat(), "actual_bn": value}
                    )
                    previous = value
        if horizon == 4:
            # A first-year forecast covers the next four quarters, not an arbitrary calendar year.
            aligned = next((v for v in values if "ttm_revenue_bn" in v["actual"]), None)
            ttm = aligned["actual"] if aligned else {}
            obs["year1"] = {
                "period_end": q["period"],
                "forecast_bn": model["ttm_revenue_bn"],
                "actual_bn": ttm.get("ttm_revenue_bn"),
                "forecast_margin": model["ttm_margin"],
                "actual_margin": ttm.get("ttm_margin"),
                "first_seen": aligned["scan"].isoformat() if aligned else None,
                "forecast_error": model["ttm_revenue_bn"] / ttm["ttm_revenue_bn"] - 1
                if aligned
                else None,
                "margin_error_pp": 100 * (model["ttm_margin"] - ttm["ttm_margin"])
                if "ttm_margin" in ttm
                else None,
                "forecast_capex_bn": model["capex_bn"],
                "forecast_fcff_bn": model["fcff_bn"],
                "cash_status": "缺同口径融资租赁、税后经营利润和再投资数据，现金资本开支及股东现金流不能替代",
            }
        yield obs


def monitor(history_root, as_of, current=None):
    """Reconstruct each vintage from immutable US closes known by the New York cutoff."""
    cutoff = _cutoff(as_of)
    root = Path(history_root)
    frames = []
    gaps = set()
    for file in sorted(root.glob("????-??-??/*.json")):
        if (
            file.name.startswith("partial-")
            or file.parent.name > cutoff.date().isoformat()
        ):
            continue
        try:
            frames.extend(_frames(json.loads(file.read_bytes()), cutoff, gaps))
        except (OSError, *ERRORS):
            gaps.add(f"跳过损坏或时点异常的收盘快照 {file.parent.name}/{file.name}")
    if current is not None:
        try:
            frames.extend(_frames(current, cutoff, gaps))
        except ERRORS:
            gaps.add("本次快照无法用于预测复核")
    # A retry can include a just-published close twice. Conflicting records
    # at the same information time must not be ordered by filename.
    unique = {}
    for f in frames:
        token = (f["scan"], f["symbol"])
        if unique.setdefault(token, f) != f:
            gaps.add(
                f"{f['symbol']} {f['scan'].isoformat()} 存在冲突快照，暂停采用该时点"
            )
            unique[token] = None
    plans = {}
    observations = defaultdict(list)
    for token in sorted(unique):
        frame = unique[token]
        if frame is None:
            continue
        symbol = frame["symbol"]
        observations[symbol].append(frame)
        if "forecast" not in frame:
            continue
        plan = frame["forecast"]
        key = (symbol, plan["version"], plan["effective"])
        if any(o["period"] > frame["period"] for o in observations[symbol]):
            gaps.add(f"{symbol} 的目标财报已经公开，拒绝倒填预测")
            continue
        original = plans.setdefault(key, frame)
        if original["forecast"] != plan:
            gaps.add(f"{symbol} {plan['version']} 同一版本预测变动，保留首次锁定值")
    rows = []
    for start in plans.values():
        later = [
            x
            for x in observations[start["symbol"]]
            if x["close"] > start["scan"] and x["assessed"] > start["scan"]
        ]
        rows.extend(_score(start, later, cutoff))
    counts = Counter(row["status"] for row in rows)
    errors = [r["forecast_error"] for r in rows if r["status"] == "matched"]
    summary = {
        "symbols": len({r["symbol"] for r in rows}),
        "forecasts": len(rows),
        **{k: counts[k] for k in ("matched", "pending", "awaiting", "missing")},
        "revised": sum(bool(r["revisions"]) for r in rows),
        "bias": mean(errors) if errors else None,
        "mape": mean(map(abs, errors)) if errors else None,
    }
    return {
        "as_of": cutoff.isoformat(),
        "execution": False,
        "version": "forecast-monitor-1",
        "summary": summary,
        "gaps": sorted(gaps),
        "rows": rows,
    }


def describe(result):
    s = result["summary"]
    lines = [
        "",
        "## 经营预测偏差追踪",
        "",
        (
            f"共 {s['symbols']} 家、{s['forecasts']} 项季度收入预测。已核 {s['matched']} 项，未到期 {s['pending']} 项，"
            f"到复核日待实报 {s['awaiting']} 项，缺同口径数据 {s['missing']} 项，后续修订 {s['revised']} 项。"
        ),
    ]
    if s["matched"]:
        lines.append(
            f"季度收入平均绝对百分比误差 {s['mape']:.2%}，有符号平均误差 {s['bias']:+.2%}。"
            "按首次可核实报计算（预测减实报，再除以实报）。同财季不同版本可能重叠。"
        )
    elif s["forecasts"]:
        lines.append("尚无可比实报，暂不能评价预测准确性。")
    if s["forecasts"]:
        # Keep the daily digest short. The archive retains all forecast versions.
        latest = {}
        for row in result["rows"]:
            if row["horizon"] == 1:
                latest[row["symbol"]] = row
        status = {
            "pending": "未到期",
            "awaiting": "待实报",
            "missing": "口径待核",
            "matched": "已核",
        }
        lines.extend(
            [
                "",
                "各公司最新版本的首季收入以十亿美元计，复核日按纽约日期，实报用首次可核值。",
                "",
                "| 公司 | 财季 | 预测 | 实报 | 预测误差 | 复核日 | 状态 |",
                "|---|---|---:|---:|---:|---|---|",
            ]
        )
        for symbol, r in sorted(latest.items()):
            actual, error = "—", "—"
            if r["status"] == "matched":
                actual = f"{r['actual_bn']:.2f}"
                error = f"{r['forecast_error']:+.2%}"
            lines.append(
                f"| {symbol} | {r['period']} | {r['forecast_bn']:.2f} | {actual} | {error} | "
                f"{r['review_by']} | {status[r['status']]} |"
            )
    lines.extend(result["gaps"])
    return lines + [""]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history-root", type=Path, default=ROOT)
    parser.add_argument("--as-of", required=True, help="纽约日期或带时区的 ISO 时间")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.history_root.is_dir():
        parser.error("收盘快照目录不存在")
    if args.output.exists():
        parser.error("请使用新文件名，保留历史证据")
    report = monitor(args.history_root, args.as_of)
    write_json(args.output, report, immutable=True)
    print("\n".join(describe(report)))
