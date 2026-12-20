"""US research view. No broker calls, no write access to the V1 decision path."""

import json
from pathlib import Path

GUIDES = Path(__file__).resolve().parents[1] / "references" / "v25-guidance.json"
ERRORS = (
    ValueError,
    TypeError,
    ArithmeticError,
    KeyError,
    AttributeError,
    IndexError,
    OSError,
    RuntimeError,
    ImportError,
)
REASONS = {
    "low_incremental_return": "增量回报不足以反推增长",
    "not_monotone": "反推路径不单调",
    "outside_search_range": "隐含增长超出搜索范围",
    "inconsistent_scenarios": "情景估值次序异常",
    "nonpositive_equity_value": "股权价值非正",
    "nonpositive_normalized_margin": "正常化利润率非正",
    "expansion_destroys_value": "再投资无法支撑扩张",
    "missing_net_debt": "净债未核实",
    "missing_shares": "缺少可核对的股本",
    "pending_8k": "最新公告待核实",
}


def explain(row):
    status = row["status"]
    if status != "ok":
        return REASONS.get(status, status)
    if row["quality"] != "full":
        return "证据不全，仅看情景"
    if row["gap"] is None:
        return REASONS.get(row["implied_status"], "无法反推增长")
    if row["price"] > row["upper"]["value"]:
        return "高于上行情景"
    if row["price"] > row["base"]["value"]:
        return "需兑现上行假设"
    if row["execution_score"] <= 0:
        return "兑现证据偏弱"
    return "基准内，复核假设"


def _signals(snapshot):
    # Loading the current model reads versioned financial references. A replay
    # must render the saved section even if those references have been retired.
    from analysis.v27_model import study, unavailable
    from harness.v27_inputs import collect

    v = snapshot["valuation"]
    day = v["price_date"]
    names = v["requested_symbols"]
    rows = v["watchlist_assessments"]
    if (
        len(set(names)) != len(names)
        or len({x["symbol"] for x in rows}) != len(rows)
        or {x["symbol"] for x in rows} != set(names) - set(v["skipped_symbols"])
    ):
        raise ValueError("观察表重复或收盘记录与观察表不一致")
    data, gaps = collect(snapshot)
    guides = json.loads(GUIDES.read_bytes())
    items = []
    for s in names:
        price = snapshot["quotes"].get(s, {}).get("last")
        reason = gaps.get(s)
        events = snapshot["monitor"]["symbols"].get(s, {})
        if not reason and (
            events.get("pause_execution") is not False
            or events.get("pending") != []
            or events.get("gaps") != []
        ):
            reason = "事件待核验"
        if not reason:
            try:
                item = study(data[s], price, guides, allow_live=True)
            except ERRORS as exc:
                reason = f"模型输入待核验（{type(exc).__name__}）"
        if reason:
            item = unavailable(s, day, price, reason)
        item.update(reading=explain(item), entry=None, actionable=False)
        items.append(item)
    return items


def _portfolio(snapshot, result, risk_capture):
    # Keep NumPy optional for valuation and the existing review / rollback path.
    from analysis.v27_model import scores
    from analysis.v27_risk import SECTOR, budget
    from harness.v27_prices import capture_prices, unpack_prices

    pool = [r for r in result["rows"] if r["symbol"] in SECTOR]
    if len(pool) < 10 or sum(r["active"] for r in pool) < 4:
        raise ValueError("可用截面不足，暂停组合试算")
    table = scores(pool)
    for row in pool:
        if row["active"]:
            row["relative_score"] = table[row["symbol"]]["combined"]
    prices = (risk_capture or capture_prices)(snapshot)
    result["price_evidence"] = prices
    tapes, sessions = unpack_prices(snapshot, prices)
    weights, controls = budget(pool, tapes, sessions, result["day"])
    return {"status": "simulation", "weights": weights, "risk": controls}


def review(snapshot, *, risk_capture=None):
    """Return a self-contained archive section. Never patch V1 even on fallback."""
    result = {
        "version": "2.7",
        "day": snapshot["valuation"]["price_date"],
        "execution": False,
        "actionable": False,
        "status": "fallback",
        "rows": [],
        "priced": 0,
        "eligible": 0,
        "portfolio": {"status": "blocked", "reason": "缺少可核验的公司情景"},
    }
    try:
        if snapshot["market"] != "US" or snapshot["mode"] != "close":
            raise ValueError("仅接受美股收盘")
        if snapshot["issues"] or snapshot["market_gaps"]:
            raise ValueError("收盘或市场数据缺失，暂停新版推演")
        rows = _signals(snapshot)
        result.update(
            rows=rows,
            priced=sum(x["status"] == "ok" for x in rows),
            eligible=sum(x["active"] for x in rows),
        )
        if result["priced"]:
            result["status"] = "research"
            result["portfolio"] = _portfolio(snapshot, result, risk_capture)
    except ERRORS as exc:
        result["portfolio"] = {
            "status": "blocked",
            "reason": str(exc)[:220] or type(exc).__name__,
        }
    return result


def describe(section):
    def fmt(v):
        return "—" if v is None else f"{v:.2f}"

    def eps(row, key):
        return " / ".join(map(fmt, row.get(key, [None])))

    def pct(v):
        return "—" if v is None else f"{v:.1%}"

    p = section["portfolio"]
    lines = [
        "",
        f"## V{section['version']} · 美股经营与预期",
        "",
        (
            f"可估 {section['priced']} 家，具备相对比较条件 {section['eligible']} 家。"
            "EPS 列依次为基准和上行情景，单位为美元。压力情景单列，上行情景取决于增长与利润率假设。"
            "模拟权重含等权底仓，不能用作买点或实际仓位。"
        ),
        "",
    ]
    if p["status"] == "simulation":
        c = p["risk"]
        lines += [
            (
                f"研究池 {len(p['weights'])} 家，主动份额 {c['active_share']:.2%}，"
                f"预估年化跟踪误差 {c['tracking_error']:.2%}，"
                f"最大单股方差贡献 {c['max_variance_share']:.2%}。"
                f"等权底仓带来的超限标的为 {'、'.join(c['inherited']) or '无'}。"
            ),
            "",
        ]
    else:
        lines += [f"组合暂停。{p['reason']}", ""]
    if section["rows"]:
        lines += [
            "| 标的 | 收盘 | 第3年 EPS | 第5年 EPS | 压力 | 基准 | 上行 | 五年营收年增速 | 现价隐含 | 兑现分 | 指引样本 | 模拟权重 | 复核 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
        for r in section["rows"]:
            s = r["symbol"]
            values = [
                s,
                fmt(r["price"]),
                eps(r, "eps3"),
                eps(r, "eps5"),
                *[fmt(r.get(k, {}).get("value")) for k in ("stress", "base", "upper")],
                pct(r.get("base", {}).get("growth")),
                pct(r.get("implied_growth")),
                fmt(r.get("execution_score")),
                r.get("guide_count", "—"),
                pct(p.get("weights", {}).get(s)),
                r["reading"],
            ]
            lines.append(
                "| "
                + " | ".join(
                    str(v).replace("|", "／").replace("\n", " ") for v in values
                )
                + " |"
            )
    else:
        lines += ["新版输入不可用，保留下方原有复核。"]
    return [
        *lines,
        "",
        "## V1 · 条件区间与交易复核",
        "",
        "新版研究不会解除冻结。以下条件仍需通过事件和市场复核。",
        "",
    ]
