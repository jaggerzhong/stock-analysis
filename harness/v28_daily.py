"""Side-by-side US research using one V2.7 close. No price or account requests."""

import json
from math import fsum, isclose, isfinite

from harness.v27_daily import ERRORS, GUIDES, explain

VERSION = "2.8"
RETAINED = {
    "incomplete_history": "历史数据不全",
    "return_below_cost": "增量资本回报未超资本成本",
    "no_annual_anchor": "缺连续可比年报",
    "annual_mismatch": "同一年度年报与四季合计不符",
    "no_comparable_margins": "缺可比利润率",
    "unfunded_scenario": "新情景未通过再投资复核",
}


def _blocked(symbol, day, price, reason):
    return {
        "symbol": symbol,
        "day": day,
        "version": VERSION,
        "price": price if type(price) in (int, float) and isfinite(price) else None,
        "status": reason,
        "reading": reason,
        "active": False,
        "execution": False,
        "actionable": False,
        "entry": None,
    }


def _cases(row):
    """Keep sales in USD millions and derive margins from the corresponding year."""
    cases = {}
    for key in ("base", "upper"):
        path = row[key]
        values = {"value": path["value"]}
        for year in ("3", "5"):
            sales = path["sales" + year]
            if sales <= 0:
                raise ValueError("预计营收非正")
            values["sales" + year] = sales
            values["margin" + year] = path["op" + year] / sales
        if not all(isfinite(x) for x in values.values()):
            raise ValueError("情景估值或经营假设无效")
        cases[key] = values
    return cases


def _one(snapshot, old, data, gaps, guides, study):
    s, day = old["symbol"], snapshot["valuation"]["price_date"]
    price = (snapshot["quotes"].get(s) or {}).get("last")
    if s in gaps:
        return _blocked(s, day, price, gaps[s])
    if old["status"] != "ok":
        return _blocked(s, day, price, old["reading"])
    try:
        x = data[s]
        event = snapshot["monitor"]["symbols"][s]
        if (
            event["status"] != "ok"
            or event["review_required"] is not False
            or event["pause_execution"] is not False
            or event["pending"] != []
            or event["gaps"] != []
        ):
            return _blocked(s, day, price, "事件待核验")
        if (
            old["price"] != price
            or old["shares"] != x["shares"]
            or old["fiscal_end"] != x["qs"][0]["end"]
        ):
            return _blocked(s, day, price, "对照收盘价、股本或财期不符")
        item = study(x, price, guides, allow_live=True)
        if item["status"] != "ok":
            return _blocked(s, day, price, explain(item))
        if any(
            item[k] != old[k]
            for k in ("symbol", "day", "price", "shares", "fiscal_end", "debt")
        ):
            return _blocked(s, day, price, "两版研究的标的、收盘或财报口径不一致")
        item = dict(
            item,
            v27=_cases(old),
            reading=explain(item),
            version=VERSION,
            execution=False,
            actionable=False,
            entry=None,
        )
        mode = (item.get("drivers") or {}).get("mode")
        if mode in RETAINED:
            item["reading"] = f"{RETAINED[mode]}，沿用 V2.7。{item['reading']}"
        for key, values in _cases(item).items():
            item[key] = {**item[key], **values}
        json.dumps(item, allow_nan=False)
        return item
    except ERRORS as exc:
        return _blocked(s, day, price, f"模型输入待核验（{type(exc).__name__}）")


def _signals(snapshot, prior):
    report = snapshot["valuation"]
    names = report["requested_symbols"]
    rows = report["watchlist_assessments"]
    if (
        snapshot["market"] != "US"
        or snapshot["mode"] != "close"
        or snapshot["issues"] != []
        or snapshot["market_gaps"] != []
    ):
        raise ValueError("仅接受已核验且无市场缺口的美股收盘")
    if (
        prior["version"] != "2.7"
        or prior["day"] != report["price_date"]
        or prior["execution"] is not False
        or prior["actionable"] is not False
        or len(set(names)) != len(names)
        or len({r["symbol"] for r in rows}) != len(rows)
        or {r["symbol"] for r in rows} != set(names) - set(report["skipped_symbols"])
        or [r["symbol"] for r in prior["rows"]] != names
        or any(r["day"] != prior["day"] for r in prior["rows"])
    ):
        raise ValueError("缺少同日、同一观察列表的 V2.7 研究对照")
    if prior["status"] != "research" and any(
        r["status"] == "ok" for r in prior["rows"]
    ):
        raise ValueError("V2.7 对照未通过收盘复核")
    from analysis.v28_model import study
    from harness.v27_inputs import collect

    data, gaps = collect(snapshot)
    guides = json.loads(GUIDES.read_bytes())
    return [_one(snapshot, old, data, gaps, guides, study) for old in prior["rows"]]


def _portfolio(snapshot, prior, rows):
    if not prior.get("price_evidence"):
        raise ValueError("V2.7 未归档可核验的日线，不重新采价")
    from analysis.v26_risk import SECTOR
    from analysis.v28_risk import budget
    from harness.v27_prices import unpack_prices

    tapes, sessions = unpack_prices(snapshot, prior["price_evidence"])
    pool = [r for r in rows if r["symbol"] in SECTOR]
    weights, info = budget(pool, tapes, sessions, prior["day"])
    gross = info["gross"]
    if (
        not pool
        or set(weights) != {r["symbol"] for r in pool}
        or not 0 <= gross <= 1
        or not isclose(fsum(weights.values()), gross, abs_tol=1e-9)
        or any(w < 0 for w in weights.values())
        or any(
            weights[r["symbol"]] > gross / len(pool) + 1e-9
            for r in pool
            if not r["active"]
        )
    ):
        raise ValueError("模拟权重、总仓位或缺数标的上限未通过复核")
    if not (
        isinstance(info["defensive"], bool)
        and all(
            isfinite(info[k])
            for k in ("tracking_error", "active_share", "max_variance_share")
        )
        and set(info["inherited"]) <= set(weights)
    ):
        raise ValueError("模拟风险指标不完整")
    portfolio = {"status": "simulation", "weights": weights, "risk": info}
    json.dumps(portfolio, allow_nan=False)
    return portfolio


def _risk_summary(info):
    regime = "防御" if info["defensive"] else "常规"
    inherited = "、".join(info["inherited"])
    note = (
        f"等权底仓中 {inherited} 超过风险上限。"
        if inherited
        else "等权底仓无遗留超限。"
    )
    return (
        f"{regime}情景下模拟股票仓位 {info['gross']:.1%}，"
        f"现金 {1 - info['gross']:.1%}。相对同仓位等权组合，"
        f"主动份额 {info['active_share']:.2%}，年化跟踪误差 {info['tracking_error']:.2%}。"
        f"最大单股方差贡献 {info['max_variance_share']:.2%}。"
        f"{note}缺少估值的标的最多保留同仓位等权份额。"
    )


def review(snapshot, prior):
    """Build a replayable section without editing the close or its earlier models."""
    result = {
        "version": VERSION,
        "day": (snapshot.get("valuation") or {}).get("price_date"),
        "execution": False,
        "actionable": False,
        "status": "fallback",
        "rows": [],
        "priced": 0,
        "anchored": 0,
        "eligible": 0,
        "portfolio": {"status": "blocked", "reason": "缺少可核验的公司情景"},
    }
    try:
        rows = _signals(snapshot, prior)
        result.update(
            rows=rows,
            priced=sum(x["status"] == "ok" for x in rows),
            anchored=sum(
                (x.get("drivers") or {}).get("mode") == "anchored" for x in rows
            ),
            eligible=sum(x["active"] for x in rows),
        )
        if result["priced"]:
            result["status"] = "research"
            result["portfolio"] = _portfolio(snapshot, prior, rows)
    except ERRORS as exc:
        result["portfolio"] = {
            "status": "blocked",
            "reason": str(exc)[:220] or type(exc).__name__,
        }
    return result


def describe(section):
    """Render just the stored research section, without accessing current inputs."""
    p = section["portfolio"]
    lines = [
        "",
        f"## V{section['version']} · 盈利情景对照（只读研究）",
        "",
        (
            f"可估 {section['priced']} 家，其中 {section['anchored']} 家应用年报校准。"
            f"具备相对比较条件 {section['eligible']} 家。"
            "箭头从 V2.7 指向 V2.8。营收和营业利润率取基准情景，营收单位为十亿美元，"
            "收盘与 DCF 为每股美元。模拟权重仅供研究，原有交易复核保持不变。"
        ),
        "",
    ]
    if p["status"] == "simulation":
        lines.extend([_risk_summary(p["risk"]), ""])
    else:
        lines.extend([f"组合暂停。{p['reason']}", ""])
    if not section["rows"]:
        return lines
    lines.extend(
        [
            "| 标的 | 收盘 | 第3年营收 | 第3年营业利润率 | 第5年营收 | 第5年营业利润率 | 基准 DCF | 上行 DCF | 模拟权重 | 复核 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    for r in section["rows"]:
        symbol, price = r["symbol"], r["price"]
        cells = [symbol, "—" if price is None else f"{price:.2f}"]
        if r["status"] == "ok":
            for year in ("3", "5"):
                pair = [r["v27"]["base"], r["base"]]
                cells.append(
                    " → ".join(f"{x['sales' + year] / 1000:.2f}" for x in pair)
                )
                cells.append(" → ".join(f"{x['margin' + year]:.1%}" for x in pair))
            for key in ("base", "upper"):
                cells.append(f"{r['v27'][key]['value']:.2f} → {r[key]['value']:.2f}")
        else:
            cells.extend(["—"] * 6)
        weight = p.get("weights", {}).get(symbol)
        cells.extend(["—" if weight is None else f"{weight:.2%}", r["reading"]])
        lines.append(
            "| "
            + " | ".join(x.replace("|", "／").replace("\n", " ") for x in cells)
            + " |"
        )
    return [*lines, ""]
