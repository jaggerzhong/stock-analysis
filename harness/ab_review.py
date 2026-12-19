"""Capture A+B research priorities on a US close without changing valuation gates."""

from analysis.ab_confirmation import VERSION, classify
from analysis.ab_risk import RULES
from analysis.growth_regime import numeric
from analysis.leading_signals import select

LABELS = {
    "valuation": "未过估值筛选",
    "growth": "季度成长确认",
    "no_signal": "缺成长或领先证据",
    "missing": "缺可比季度",
    "conflict": "增速和利润率同时走弱",
    "direct": "直接需求证据",
    "corroborated": "经营支持间接证据",
    "unconfirmed": "需求待确认",
}


def review(snapshot, *, exclusions=()):
    day = snapshot["valuation"]["price_date"]
    changes = (snapshot.get("changes") or {}).get("rows", [])
    frozen = {r["symbol"] for r in changes if r["state"] == "frozen"}
    result = {
        "as_of": day,
        "version": RULES["version"],
        "confirmation": VERSION,
        "strict": True,
        "exclusions": sorted(exclusions),
        "frozen": sorted(frozen),
        "execution": False,
        "priorities": [],
        "pool": [],
    }
    lab = snapshot.get("valuation_lab") or {}
    book = snapshot.get("leading_signals") or {}
    groups = [
        changes,
        lab.get("rows", []),
        book.get("rows", []),
        snapshot["valuation"].get("watchlist_assessments", []),
    ]
    if any(len({r["symbol"] for r in group}) != len(group) for group in groups):
        return {**result, "issue": "收盘记录重复"}
    if (
        snapshot.get("issues")
        or snapshot.get("market_gaps")
        or lab.get("price_date") != day
        or book.get("as_of") != day
        or book.get("issue")
    ):
        return {**result, "issue": "收盘信息不完整或日期不一致"}
    lead = {e["symbol"]: e for e in book["rows"]}
    stocks = {r["symbol"]: r for r in snapshot["valuation"]["watchlist_assessments"]}
    available = {r["symbol"] for r in changes if r["state"] == "available"}
    pool = []
    for obs in lab["rows"]:
        symbol = obs["symbol"]
        if (
            symbol in exclusions
            or obs.get("gate_state") != "available"
            or symbol not in available
        ):
            continue
        g = obs.get("growth")
        ev = lead.get(symbol)
        row = stocks.get(symbol, {})
        band = ((obs.get("annual") or {}).get("new") or {}).get("band")
        price = row.get("current_price")
        if not (
            band
            and len(band) == 3
            and numeric(band[1])
            and band[1] > 0
            and numeric(price)
            and price > 0
            and row.get("price_date") == day
            and ev
            and ev["day"] == day
            and g
        ):
            continue
        pool.append(
            {
                "symbol": symbol,
                "new": band[1],
                "price": price,
                "growth": g,
                "leading": ev,
            }
        )
    result["pool"] = sorted(r["symbol"] for r in pool)
    if len(set(result["pool"])) != len(pool) or len(pool) < RULES["min_names"]:
        return {**result, "issue": "可复核公司不足三家或记录重复"}
    pair = select(pool, "reserve")
    lookup = {r["symbol"]: r for r in pool}
    for i, symbol in enumerate(pair):
        r = lookup[symbol]
        source = (
            "估值排序"
            if i == 0
            else "季度成长"
            if r["growth"]["eligible"]
            else "领先证据补位"
            if r["leading"]["families"]
            else "估值递补"
        )
        result["priorities"].append(
            {
                "symbol": symbol,
                "reason": source,
                "confirmation": classify(r, strict=True),
            }
        )
    return result


def describe(result):
    line = "**A+B 研究顺序**　"
    if result.get("issue"):
        line += result["issue"] + "，暂不排序。"
    else:
        line += (
            "、".join(
                x["symbol"]
                + "（"
                + x["reason"]
                + ("，" + LABELS[x["confirmation"]] if "confirmation" in x else "")
                + "）"
                for x in result["priorities"]
            )
            + "。"
        )
    return ["", line + "仅作收盘复核，回测权重不用于实盘。"]
