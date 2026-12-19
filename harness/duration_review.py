"""Independent research view. Never release an order or overwrite a prior valuation."""

from analysis.forward_earnings import POLICY
from analysis.growth_duration import RULES, evaluate, watch
from harness.forward_inputs import disclosed


def review(snapshot):
    result = []
    d = snapshot["valuation"]["price_date"]
    for row in snapshot.get("forward_review", {}).get("rows", []):
        s = row["symbol"]
        if s not in POLICY["focus"]:
            continue
        try:
            if (
                row.get("day") != d
                or row.get("execution") is not False
                or row["price"] != snapshot["quotes"][s]["last"]
                or not row.get("band")
            ):
                raise ValueError("Missing verified forecast")
            qs = disclosed(s, d, "inflection")[::-1]
            if not qs or qs[0]["end"] != row["end"]:
                raise ValueError("Evidence superseded")
            analysis = evaluate(row, qs)
            analysis.update(price=row["price"], early=watch(s, d))
        except (ValueError, TypeError, ArithmeticError, KeyError, IndexError, OSError):
            analysis = {
                "symbol": s,
                "execution": False,
                "reason": "需要重新核对前瞻估值或公告",
                "band": None,
            }
        result.append(analysis)
    return {"execution": False, "version": RULES["version"], "rows": result}


def describe(result):
    lines = [
        "",
        "## 增长持续期检验",
        "",
        "仅限情景研究。1、3、5 年指超出行业常态的增长可延续多久，5 年仅供压力测试。周期公司保持原有回归假设。价格为每股美元，年度收入以亿美元计。",
        "",
        "|代码|研究年限|第 3 / 5 年营收|1 / 3 / 5 年假设下的中枢|低 / 中 / 高|依据|",
        "|---|---|---|---|---|---|",
    ]

    def fmt(xs):
        return " / ".join(f"{v:.2f}" for v in xs)

    for a in result["rows"]:
        s = a["symbol"]
        if not a.get("band"):
            lines.append(f"|{s}|—|—|—|—|{a['reason']}|")
            continue
        prices = fmt(a["scenarios"][str(n)]["prices"][1] for n in RULES["horizons"])
        why = "，".join(a["reasons"]) or "收入与利润率达标，现金或供给与订单相互印证"
        sales = fmt(a["sales"][k] / 100 for k in (2, 4))
        lines.append(f"|{s}|{a['years']}|{sales}|{prices}|{fmt(a['band'])}|{why}|")
    return lines
