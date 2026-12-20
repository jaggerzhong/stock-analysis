"""Point-in-time quarterly operating evidence from frozen SEC Companyfacts.

All amounts are consolidated USD, never per-share amounts. Income comparisons
require the comparative column in the same accession. Q4 uses annual less 9M
for both fiscal years. Optional cash flows are differences of matching YTDs.
Only the latest eligible filing is considered, even if it is incomplete.
"""

import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from harness.issuer_history import (
    CONTINUING_CFO,
    PRODUCTIVE_CAPEX,
    operating_facts,
    quarterly_facts,
)
from harness.sector_history import (
    CAPEX,
    CASH_TAGS,
    CFO,
    CONTINUING,
    ISSUERS,
    PRODUCTIVE,
    REVENUE_TAGS,
)

INCOME = "OperatingIncomeLoss"
SPANS = {"Q1": (80, 102), "Q2": (170, 195), "Q3": (258, 288), "FY": (345, 380)}
TAGS = (*REVENUE_TAGS, INCOME, *CASH_TAGS, "NetIncomeLoss", "Assets")


def _days(later, earlier):
    return (date.fromisoformat(later) - date.fromisoformat(earlier)).days


def _date(day, offset):
    return (date.fromisoformat(day) + timedelta(days=offset)).isoformat()


def _filings(cache, symbol):
    result = []
    for cik in ISSUERS[symbol]["ciks"]:
        facts = operating_facts(symbol, quarterly_facts(cache, ISSUERS[symbol], cik))
        filings = {}
        for tag in TAGS:
            units = facts.get(tag, {}).get("units", {})
            for unit, r in ((unit, r) for unit, items in units.items() for r in items):
                if r["form"] not in ("10-Q", "10-K", "10-Q/A", "10-K/A"):
                    continue
                key = r["accn"]
                if key not in filings:
                    filings[key] = {
                        "cik": cik,
                        "accession": key,
                        "filed": r["filed"],
                        "end": r["end"],
                        "form": r["form"],
                        "fp": r.get("fp"),
                        "facts": defaultdict(lambda: defaultdict(set)),
                    }
                doc = filings[key]
                if any(doc[k] != r.get(k) for k in ("filed", "form", "fp")):
                    raise ValueError(f"Inconsistent filing metadata {key}")
                # An incomplete new report must supersede the preceding quarter.
                doc["end"] = max(doc["end"], r["end"])
                # A new non-USD filing still supersedes the old one; never
                # treat its numbers as dollars, or silently reuse old USD data.
                if unit == "USD" and r.get("start"):
                    doc["facts"][r["start"], r["end"]][tag].add(r.get("val"))
        result.extend(filings.values())
    return sorted(
        result, key=lambda x: (x["filed"], x["form"].endswith("/A"), x["accession"])
    )


def _number(values, tag):
    candidates = values.get(tag, set())
    if len(candidates) == 1:
        n = next(iter(candidates))
        if isinstance(n, (float, int)) and not isinstance(n, bool) and math.isfinite(n):
            return n
    raise ValueError(f"{tag} 缺失、无效或数值冲突")


def _period(doc, span, prior=False):
    """A fiscal quarter and a half-year often have the exact same end date."""
    lo, hi = SPANS[span]
    rows = []
    for (start, end), facts in doc["facts"].items():
        if not (345 <= _days(doc["end"], end) <= 380 if prior else end == doc["end"]):
            continue
        if lo <= _days(end, start) + 1 <= hi:
            rows.append((start, end, facts))
    if len(rows) != 1:
        raise ValueError("财期缺失或重复")
    return rows[0]


def _operation(period):
    data = period[2]
    tag = next((k for k in REVENUE_TAGS if k in data), None)
    if tag is None:
        raise ValueError("缺合并营业收入")
    return tag, _number(data, tag), _number(data, INCOME)


def _previous(doc, by_end, start):
    previous = by_end.get(_date(start, -1))
    expected = {"Q1": "FY", "Q2": "Q1", "Q3": "Q2", "FY": "Q3"}
    if (
        not previous
        or previous["fp"] != expected.get(doc["fp"])
        or previous["cik"] != doc["cik"]
        or previous["filed"] > doc["filed"]
    ):
        raise ValueError("相邻季缺失、财期不连续或发行人变更")
    return previous


def _pair(doc, by_end, sources):
    """Always build a quarterly flow and prior-year comparator on one basis."""
    fp = doc["fp"]
    if (
        fp not in SPANS
        or (fp == "FY") != doc["form"].startswith("10-K")
        or doc["end"] >= doc["filed"]
    ):
        raise ValueError("申报表格、日期或财期异常")
    sources[doc["accession"]] = doc
    third = None
    if fp == "FY":
        # Determine Q3 by fiscal start and a single 13/14-week residual.
        fy_start = _period(doc, "FY")[0]
        q3 = [v for v in by_end.values() if 80 <= _days(doc["end"], v["end"]) <= 102]
        if (
            len(q3) != 1
            or q3[0]["fp"] != "Q3"
            or not q3[0]["form"].startswith("10-Q")
            or q3[0]["cik"] != doc["cik"]
            or not q3[0]["end"] < q3[0]["filed"] <= doc["filed"]
        ):
            raise ValueError("第四季缺可比九个月报表")
        third = q3[0]
        if _period(third, "Q3")[0] != fy_start:
            raise ValueError("全年与前九个月起点不同")
        sources[third["accession"]] = third

    def single(prior):
        period = _period(doc, "FY" if third else "Q1", prior)
        start, end, _ = period
        tag, revenue, income = _operation(period)
        if third:
            nine = _period(third, "Q3", prior)
            t, r, i = _operation(nine)
            if start != nine[0] or not 80 <= _days(end, nine[1]) <= 102:
                raise ValueError("全年与前九个月营收口径或期间不匹配")
            start = _date(nine[1], 1)
            revenue -= r
            income -= i
            # If the 10-K also gives quarterly data, reject a conflicting residual.
            direct = doc["facts"].get((start, end), {})
            # MU FY2018 changed the XBRL label for net sales. Its 10-K table
            # R117 gives both quarters directly. Require both line items and
            # reconcile to the residual for each year before accepting either.
            if t != tag and not (
                doc["accession"] == "0000723125-18-000092"
                and third["accession"] == "0000723125-18-000065"
                and t == "SalesRevenueNet"
                and tag == "Revenues"
                and tag in direct
                and INCOME in direct
            ):
                raise ValueError("全年与前九个月营收口径或期间不匹配")
            for key, difference in ((tag, revenue), (INCOME, income)):
                if key in direct and _number(direct, key) != difference:
                    raise ValueError("年报单季与差分冲突，核对重述")
        if revenue <= 0:
            raise ValueError("当季或同期营收非正")
        return start, end, tag, revenue, income

    start, end, tag, rev, inc = single(False)
    prior_start, prior_end, prior_tag, old_rev, old_inc = single(True)
    if tag != prior_tag or abs(_days(end, start) - _days(prior_end, prior_start)) > 7:
        raise ValueError("同比财季时长或营收口径不可比")
    return {
        "start": start,
        "end": end,
        "prior_start": prior_start,
        "prior_end": prior_end,
        "revenue_tag": tag,
        "revenue": rev,
        "operating_income": inc,
        "prior_revenue": old_rev,
        "prior_operating_income": old_inc,
        "revenue_yoy": rev / old_rev - 1,
        "operating_income_yoy": inc / old_inc - 1 if old_inc > 0 else None,
        "margin": inc / rev,
        "prior_margin": old_inc / old_rev,
    }


def _cash(symbol, doc, previous, result):
    try:
        start, _, ytd = _period(doc, doc["fp"])
        if doc["fp"] == "Q1":
            subtract = None
        else:
            if not previous:
                raise ValueError("缺前季累计现金流")
            old_start, _, subtract = _period(previous, previous["fp"])
            if old_start != start:
                raise ValueError("累计现金流起点不同")
    except ValueError as exc:
        result["cash_gaps"].append(str(exc))
        return
    for key, tag, alt, symbols in (
        ("cfo", CFO, CONTINUING, CONTINUING_CFO),
        ("capex", CAPEX, PRODUCTIVE, PRODUCTIVE_CAPEX),
    ):
        field = alt if tag not in ytd and symbol in symbols else tag
        try:
            value = _number(ytd, field)
            if subtract is not None:
                value -= _number(subtract, field)
            if key == "capex" and value < 0:
                raise ValueError("单季资本开支为负，需复核")
            result[key] = value
            result[key + "_tag"] = field
        except ValueError as exc:
            result["cash_gaps"].append(str(exc))
    if result["cfo"] is not None and result["capex"] is not None:
        result["fcf"] = result["cfo"] - result["capex"]


def _point(symbol, day, filings, gap):
    result = dict.fromkeys(
        (
            "start",
            "end",
            "filed",
            "accession",
            "revenue",
            "operating_income",
            "prior_revenue",
            "prior_operating_income",
            "revenue_yoy",
            "operating_income_yoy",
            "margin",
            "prior_margin",
            "prev_revenue_yoy",
            "prev_margin",
            "prev_prior_margin",
            "cfo",
            "capex",
            "fcf",
        )
    )
    result.update(
        symbol=symbol,
        day=day,
        ok=False,
        reasons=[],
        prev_reasons=[],
        cash_gaps=[],
        currency="USD",
        sources=[],
    )
    if gap:
        result["reasons"].append(gap)
        return result
    by_end = {}
    for item in filings:
        if item["filed"] >= day:
            break
        by_end[item["end"]] = item
    if not by_end or day < ISSUERS[symbol].get("since", ""):
        result["reasons"].append("缺上市后可用的季度申报")
        return result
    doc = by_end[max(by_end)]
    sources = {doc["accession"]: doc}
    result.update(
        filed=doc["filed"], end=doc["end"], accession=doc["accession"], fp=doc["fp"]
    )
    try:
        if _days(day, doc["end"]) > 180:
            raise ValueError("距最近财季末超过 180 天")
        result.update(_pair(doc, by_end, sources))
        result["ok"] = True
        previous = None
        try:
            previous = _previous(doc, by_end, result["start"])
            prior = _pair(previous, by_end, sources)
            if _date(prior["prior_end"], 1) != result["prior_start"]:
                raise ValueError("上年同期的相邻季不连续")
            result.update(
                prev_end=previous["end"],
                prev_revenue_yoy=prior["revenue_yoy"],
                prev_margin=prior["margin"],
                prev_prior_margin=prior["prior_margin"],
            )
        except ValueError as exc:
            result["prev_reasons"].append(str(exc))
        _cash(symbol, doc, previous, result)
    except ValueError as exc:
        result["reasons"].append(str(exc))
    result["sources"] = [
        {k: v for k, v in item.items() if k != "facts"} for item in sources.values()
    ]
    return result


def quarterly_panel(cache: Path, panel: dict) -> dict:
    """Return symbol -> day -> operating evidence without reading any labels or prices."""
    issuers = defaultdict(set)
    for row in panel["rows"]:
        symbol, day = row["symbol"], row["day"]
        if day in issuers[symbol] or date.fromisoformat(day).isoformat() != day:
            raise ValueError(f"Invalid or duplicate date {symbol} {day}")
        issuers[symbol].add(day)
    output = {}
    for symbol, days in issuers.items():
        config = ISSUERS.get(symbol, {})
        gap = config.get("exclude_facts")
        if not config.get("ciks") or not symbol.endswith(".US"):
            gap = gap or "无美股申报映射"
        try:
            documents = [] if gap else _filings(Path(cache), symbol)
        except FileNotFoundError as exc:
            documents = []
            gap = f"缺 SEC 缓存 {Path(exc.filename).name}"
        output[symbol] = {
            day: _point(symbol, day, documents, gap) for day in sorted(days)
        }
    return output
