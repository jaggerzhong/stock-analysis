"""Monthly V2.11 exposure overlay and separate daily research checks.

A caller supplies one month of risk-constrained targets and its previous result.
Steps are per-symbol fractions of the current target. Never normalize, borrow,
or recycle a valuation reserve into a different name. The overlay bounds
absolute exposures, not covariance-based risk contributions or tracking error.
"""

from math import fsum

from analysis.v25_delivery import valid

MULTIPLIERS = (1.0, 0.9, 0.8)
REVIEW = {
    "review": ("估值待复核", "核实估值分歧、每股口径与最新财报"),
    "scenario": ("仅作情景分析", "补齐可验证的经营预测与独立估值"),
    "tracking": ("只跟踪行情", "等待启用公司估值"),
    "missing": ("资料不足", "补齐财报、股本及收盘行情"),
}
BUDGET = (
    "同一板块共享额度。先留现金底线，扣除挂单、担保、潜在指派和费用。"
    "每档最多占核准单股目标的10%，两档合计不超过20%。"
    "实际额度取该档上限、已结算余款、单股与板块余量、市场余量及风险预算的最小值。"
    "缺持仓、可承受损失或相关性复核时不计算股数。"
)


def _complete(row):
    price, band, entry = (row.get(k) for k in ("price", "band", "entry"))
    return (
        valid(price)
        and price > 0
        and isinstance(band, (list, tuple))
        and len(band) == 3
        and isinstance(entry, (list, tuple))
        and len(entry) == 2
        and all(valid(x) for x in (*band, *entry))
        and 0 <= band[0] < band[1] < band[2]
        and 0 < entry[0] < entry[1] <= band[1]
        and type(row.get("quality")) is bool
    )


def _step(row, prior):
    # Historical rows only provide point-in-time prices and operating quality.
    # When supplied, contemporaneous daily review gates can only veto changes.
    if (
        row.get("state", "conditional") != "conditional"
        or row.get("legacy_state", "available") != "available"
        or not _complete(row)
    ):
        policy = "沿用上月仓位比例上限" if prior else "沿用基线"
        return prior, "缺有效条件区或复核未通过，" + policy
    price, (_, mid, high), (lo, hi) = row["price"], row["band"], row["entry"]
    if not row["quality"] or price > high:
        reason = "经营质量未通过" if not row["quality"] else "超过乐观估值"
        return min(2, prior + 1), reason + (
            "，保留核心" if prior == 2 else "，收回一档"
        )
    if price < lo:
        return prior, "跌破条件区，暂停恢复并复核"
    if price <= hi:
        return max(0, prior - 1), "进入条件区，恢复一档" if prior else "区内已达基线"
    if price <= mid and prior == 2:
        return 1, "回到中枢，先恢复一档"
    return prior, "维持当前档位"


def portfolio(weights, rows, previous=None):
    """Calculate each month once from its original baseline and prior month."""
    if (
        any(
            not isinstance(s, str) or not s or not valid(w) or not 0 <= w <= 1
            for s, w in weights.items()
        )
        or fsum(weights.values()) > 1 + 1e-12
    ):
        raise ValueError("Expected fully funded long-only baseline weights")
    prior = {} if previous is None else previous.get("steps")
    if not isinstance(prior, dict) or any(
        type(k) is not int or k not in range(len(MULTIPLIERS)) for k in prior.values()
    ):
        raise ValueError("Invalid previous monthly steps")
    targets, states, steps, factors = {}, {}, {}, {}
    for symbol in sorted(weights):
        row = rows.get(symbol, {})
        if row.get("symbol", symbol) != symbol:
            raise ValueError("Mismatched policy symbol")
        steps[symbol], states[symbol] = _step(row, prior.get(symbol, 0))
        factors[symbol] = MULTIPLIERS[steps[symbol]]
        targets[symbol] = weights[symbol] * factors[symbol]
    gross = fsum(targets.values())
    return {
        "weights": targets,
        "states": states,
        "steps": steps,
        "multipliers": factors,
        "gross": gross,
        "cash": max(0.0, 1 - gross),
        "withheld": fsum(weights[s] - w for s, w in targets.items()),
    }


def _blocked(row):
    if row.get("state") != "conditional":
        return REVIEW.get(row.get("state"), REVIEW["missing"])
    if row.get("legacy_state") == "frozen":
        return "交易冻结", "先核实并解除原有冻结原因"
    if row.get("legacy_state") != "available":
        return "原交易状态待核", "补齐交易资格与事件复核"
    symbol, currency = row["symbol"], row["currency"]
    if (
        not symbol
        or currency not in ("USD", "HKD")
        or (symbol.endswith(".US") and currency != "USD")
        or (symbol.endswith(".HK") and currency != "HKD")
    ):
        return "报价单位待核", "核实交易市场、每股单位和资金币种"
    if not _complete(row):
        return "条件不完整", "重核价格、每股估值、条件区及经营质量"
    if not row["quality"]:
        return "经营质量待核", "检查收入兑现、利润率和现金回收，暂停新增"
    return None


def decision(row, *, capital=None):
    """Return research conditions. Capital is a shared sector cap in quote currency.

    The caller has no verified account, current position or remaining risk
    budget. A zero cash limit blocks additions, None means capacity is unknown.
    """
    if capital is not None and (not valid(capital) or capital < 0):
        raise ValueError("Invalid sector limit")
    result = {
        "symbol": row["symbol"],
        "currency": row["currency"],
        "execution": False,
        "actionable": False,
        "trial": None,
        "add": None,
        "trim": None,
        "invalid": "业绩指引下修、交付或回款恶化、重大公告或股本变化时暂停并重估",
        "budget": {
            "sector_limit": capital,
            "cash_limit": 0,
            "shares": None,
            "rule": BUDGET,
        },
    }
    blocked = _blocked(row)
    if blocked:
        return {**result, "action": blocked[0], "next": blocked[1]}
    price, upper = row["price"], row["band"][2]
    lo, hi = row["entry"]
    if price < lo:
        return {
            **result,
            "action": "跌破条件区",
            "next": "暂停新增，核实下跌原因和经营假设，重估后再复核",
        }
    if price > upper:
        action, check = "减仓观察", "核实盈利上限与已有敞口，复核可收回的机动仓"
    elif capital == 0:
        action, check = "无新增额度", "先复核板块已用资金和未结义务"
    elif price > hi:
        action, check = "等待入区", "关注回落时的业绩、公告与市场风险变化"
    else:
        action, check = "试仓复核", "核实可用现金、持仓及风险上限，次日开盘出区则暂停"
        result["budget"]["cash_limit"] = None
    if capital != 0:
        result["trial"] = f"月末落在 {lo:.2f}～{hi:.2f} 且次日开盘仍在区内，复核第一档"
        result["add"] = (
            "已有第一档，下一月末仍在区内且经营质量通过，开盘仍在区内再复核第二档"
        )
    result["trim"] = f"月末高于 {upper:.2f} 或经营质量未通过，每月复核收回一档"
    return {**result, "action": action, "next": check}
