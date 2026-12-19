"""Offline audit of one annual cash-flow quality hypothesis, not a trading strategy."""

import argparse
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path
from statistics import median

from analysis.ai_cash_flow import classify
from analysis.sector_models import AI_CASH, BOOK
from harness.historical_valuation import (
    ISSUERS,
    month,
    read_series,
    validate_adjustment,
)
from harness.sector_history import annual_records, annual_years, month_ends, outcome
from watchlist_utils import load_valuation_watchlist


def _snapshot(annual):
    fields = (
        "accession",
        "end",
        "filed",
        "revenue",
        "revenue_tag",
        "cfo",
        "capex",
        "fcf",
        "supplement_url",
    )
    return {k: annual.get(k) for k in fields} if annual else None


def _signals(symbol, records, dates, previous_closes):
    """Claim a fiscal end once, even if its first opportunity has missing evidence."""
    first_filed = {}
    for report in records:
        first_filed.setdefault(report["end"], report["filed"])
    seen = set()
    for m, day in dates.items():
        years = annual_years(symbol, records, day)
        if not years or years[-1]["end"] in seen:
            continue
        current = years[-1]
        fiscal = current["end"]
        seen.add(fiscal)
        event = {
            "symbol": symbol,
            "day": day,
            "fiscal_end": fiscal,
            "first_filed": first_filed[fiscal],
            "filed": current["filed"],
            "accession": current["accession"],
        }
        # A report filed on a month-end session has no reliable time-of-day.
        # Its first eligible close is next month. An old amendment never resets this clock.
        previous = previous_closes.get(m - 1)
        if (previous and event["first_filed"] < previous) or (
            not previous and month(event["first_filed"]) < m
        ):
            yield dict(event, reason="left_censored")
            continue
        prior = years[-2] if len(years) > 1 else None
        quality = classify(current, prior, margin=AI_CASH["margin"])
        event.update(
            current=_snapshot(current),
            prior=_snapshot(prior),
            bonus=quality["bonus"],
            state=quality["state"],
            margin=quality.get("margin"),
        )
        if quality["bonus"] is None:
            event["reason"] = "incomplete_cash_flow"
        yield event


def _label(event, dates, following, raw, adjusted, spy):
    """Append outcome data after classification. No opening-price or valuation filter."""
    day = event["day"]
    entry = following.get(day)
    target = dates.get(month(day) + 12)
    result = dict(event, entry_day=entry, exit_day=target)
    if "reason" in event:
        return result
    if day not in raw:
        return dict(result, reason="missing_signal_close")
    if not target:
        return dict(result, reason="not_mature")
    if entry not in adjusted:
        return dict(result, reason="missing_entry_open")
    if target not in adjusted:
        return dict(result, reason="missing_exit_close")
    stock = outcome(adjusted, entry, target)
    benchmark = outcome(spy, entry, target)
    return dict(result, stock=stock, benchmark=benchmark, excess=stock - benchmark)


def _compare(rows):
    stats = {}
    for key, bonus in (("bonus", 1), ("no_bonus", 0)):
        subset = [r for r in rows if r["bonus"] == bonus]
        stats[key] = {
            "n": len(subset),
            "median_excess": median(r["excess"] for r in subset) if subset else None,
            "wins": sum(r["excess"] > 0 for r in subset),
            "symbols": sorted({r["symbol"] for r in subset}),
        }
    a, b = stats["bonus"]["median_excess"], stats["no_bonus"]["median_excess"]
    stats["median_excess_gap"] = a - b if a is not None and b is not None else None
    return stats


def _checks(rows):
    groups = _compare(rows)
    common = set(groups["bonus"]["symbols"]) & set(groups["no_bonus"]["symbols"])
    by_issuer = {
        symbol: _compare([r for r in rows if r["symbol"] == symbol])
        for symbol in sorted(common)
    }
    gaps = [g["median_excess_gap"] for g in by_issuer.values()]
    winner = max(rows, key=lambda r: r["excess"], default=None)
    winner_symbol = winner["symbol"] if winner else None
    return {
        "groups": groups,
        "top_winner": {k: winner[k] for k in ("symbol", "day", "excess", "bonus")}
        if winner
        else None,
        "without_top_winner": _compare([r for r in rows if r is not winner]),
        "without_top_issuer": _compare(
            [r for r in rows if r["symbol"] != winner_symbol]
        ),
        "same_issuers": _compare([r for r in rows if r["symbol"] in common]),
        "within_issuer": {
            "by_symbol": by_issuer,
            "median_gap": median(gaps) if gaps else None,
            "positive_gaps": sum(gap > 0 for gap in gaps),
        },
    }


def _fingerprint(data):
    frozen = json.dumps(
        data, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()
    return hashlib.sha256(frozen).hexdigest()


def audit_history(cache: Path, start="2016-01-01", end="2026-12-17") -> dict:
    """Reconstruct filing availability using the last complete SPY month before each signal."""
    if date.fromisoformat(start) > date.fromisoformat(end):
        raise ValueError("Start after end")
    cache = Path(cache)
    spy = read_series(cache, "SPY.US", "forward", end, start)
    dates = month_ends(spy, start, end)
    sessions = sorted(spy)
    previous_closes = {month(day): day for day in sessions}
    following = {prev: sessions[i] for i, prev in enumerate(sessions[:-1], 1)}
    enabled = set(load_valuation_watchlist())
    pool = sorted(set(AI_CASH["symbols"]))
    inputs = {"SPY.US": _fingerprint(spy)}
    observations, excluded, by_symbol = [], [], {}
    for symbol in pool:
        issuer = ISSUERS.get(symbol, {})
        reason = issuer.get("exclude_facts")
        if symbol not in enabled:
            reason = "not_on_valuation_watchlist"
        elif not issuer.get("ciks") and not reason:
            reason = "issuer_unmapped"
        if reason:
            by_symbol[symbol] = {"n": 0, "reason": reason}
            continue
        try:
            records = [r for r in annual_records(cache, symbol) if r["filed"] <= end]
        except FileNotFoundError:
            by_symbol[symbol] = {"n": 0, "reason": "missing_filing_cache"}
            continue
        raw = read_series(cache, symbol, "none", end)
        adjusted = read_series(cache, symbol, "forward", end)
        # Reject an inconsistent calendar instead of silently entering a session late.
        absent = sorted(
            day
            for day in raw.keys() | adjusted.keys()
            if start <= day <= end and day not in spy
        )
        if absent:
            raise ValueError(f"SPY calendar conflict with {symbol} on {absent[0]}")
        shared = raw.keys() & adjusted.keys()
        validate_adjustment(
            symbol, {d: adjusted[d] for d in shared}, {d: raw[d] for d in shared}
        )
        inputs[symbol] = _fingerprint([records, raw, adjusted])
        events = list(_signals(symbol, records, dates, previous_closes))
        reasons = Counter()
        for event in events:
            row = _label(event, dates, following, raw, adjusted, spy)
            if "reason" in row:
                reasons[row["reason"]] += 1
                excluded.append(row)
            else:
                observations.append(row)
        by_symbol[symbol] = {
            "events": len(events),
            "n": len(events) - sum(reasons.values()),
            "excluded": dict(reasons),
            "reason": None if events else "no_eligible_annual_report",
        }
    observations.sort(key=lambda x: (x["day"], x["symbol"]))
    return {
        "start": start,
        "end": end,
        "hypothesis": "现金流质量加分组未来十二个月相对 SPY 的超额收益中位数更高",
        "method": {
            "model": BOOK["version"],
            "margin": AI_CASH["margin"],
            "rule": (
                f"本期自由现金流率至少 {AI_CASH['margin']:.1%}，连续两年自由现金流为正，"
                "经营现金流和收入均未下降。缺可比信息时排除。"
            ),
            "horizon_months": 12,
            "signal": "每个财年首次披露日之后的第一个完整月末收盘，修订不重启时钟",
            "entry": "下一 SPY 交易日复权开盘，不按开盘价格筛选",
            "exit": "信号月末十二个月后的月末复权收盘",
            "metric": "个股与同期 SPY 累计收益之差，小数制。组间差为加分减未加分",
            "top_winner": "剔除全体超额收益最高的一条记录，另列剔除该公司的结果",
            "within_issuer": "同一公司内计算两组中位数差，再按公司取中位数",
        },
        "input_sha256": inputs,
        **_checks(observations),
        "coverage": {
            "months": len(dates),
            "events": len(observations) + len(excluded),
            "n": len(observations),
            "issuers": len({r["symbol"] for r in observations}),
            "by_symbol": by_symbol,
            "exclusions": dict(Counter(r["reason"] for r in excluded)),
        },
        "observations": observations,
        "excluded": excluded,
        "limitations": [
            "采用当前观察名单和现金流规则回看，存在选股和幸存者偏差，未做独立样本外检验。",
            "按冻结数据中的申报日重建信息时间，缺少当时的实时快照和单季预警。",
            "公司年窗口可能重叠，共同公司组也未匹配年份和公司权重。",
            "复权价格未另计交易成本或税费。只检验年度现金流分组，不评估实际组合、期权或完整策略。",
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--start", default="2016-01-01")
    parser.add_argument("--end", default="2026-12-17")
    args = parser.parse_args()
    print(
        json.dumps(
            audit_history(args.cache, args.start, args.end),
            ensure_ascii=False,
            allow_nan=False,
            indent=2,
        )
    )
