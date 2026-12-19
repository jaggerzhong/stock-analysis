"""Read-only issuer reconciliation on the dated US close. No trade permissions."""

from copy import deepcopy
from math import isclose

from analysis.forward_earnings import POLICY, mature, project
from analysis.growth_regime import numeric
from harness.forward_inputs import augment, disclosed
from harness.inflection_review import _price_row


def focus(snapshot, s, d, row):
    (checked,) = [r for r in snapshot["inflection_review"]["rows"] if r["symbol"] == s]
    if not checked.get("timeline") or checked["day"] != d or not checked.get("shares"):
        raise ValueError("收盘或拆股待核")
    reports = disclosed(s, d, "inflection")
    evidence = disclosed(s, d, "forward")
    latest = reports[-1]
    if (
        not evidence
        or latest["end"] != checked["end"]
        or evidence[-1]["end"] != latest["end"]
    ):
        raise ValueError("新季度经营信息待补")
    x = row["inputs"]
    if not numeric(x.get("cash")) or not numeric(x.get("total_debt")):
        raise ValueError("资产负债表缺失")
    ctx = {
        "metrics": {},
        "sources": [],
        "dates": [],
        "net_debt": (x["total_debt"] - x["cash"]) / 1e6,
    }
    qs, count, ctx = augment(
        s, d, reports[-4:][::-1], checked["shares"], ctx, reports, evidence
    )
    if not ctx["metrics"] or not isclose(checked["shares"], count, rel_tol=0.20):
        raise ValueError("缺有效公告或股数口径冲突")
    r = project(s, d, qs, count, ctx)
    r.update(
        price=row["current_price"],
        source_primary=latest["source"],
        evidence_note=evidence[-1]["note"],
    )
    if not r.get("band"):
        return r
    if (
        s == "BE.US"
        and latest["end"].endswith("-09-30")
        and ctx["metrics"].get("fy_nongaap_op_usdm")
    ):
        ytd = {
            i["end"]: i["metrics"]["quarter_nongaap_op_usdm"]
            for i in evidence
            if i["end"][:4] == latest["end"][:4]
            and "quarter_nongaap_op_usdm" in i["metrics"]
        }
        if set(ytd) == {a["end"] for a in qs[:3]}:
            r["adjusted_q4"] = [
                v - sum(ytd.values()) for v in ctx["metrics"]["fy_nongaap_op_usdm"]
            ]
    tests = {}
    for title, fields in {
        "no_contract_cover": ["rpo_12m_usdm", "backlog"],
        "no_annual_outlook": ["fy2028_revenue_floor_usdm"],
        "no_plant_expansion": ["target_capacity_mw"],
    }.items():
        proof = deepcopy(ctx)
        if not any(k in proof or k in proof["metrics"] for k in fields):
            continue
        for k in fields:
            proof.pop(k, None)
            proof["metrics"].pop(k, None)
        tests[title] = project(s, d, qs, count, proof).get("band")
    r["sensitivity"] = tests
    return r


def review(snapshot):
    rows = []
    symbols = {x["symbol"] for x in snapshot["valuation"]["watchlist_assessments"]}
    for s in [*POLICY["focus"], *POLICY["routes"]["mature"]]:
        if s not in symbols:
            continue
        try:
            d = snapshot["valuation"]["price_date"]
            row = _price_row(snapshot, s, d)
            if s in POLICY["focus"]:
                item = focus(snapshot, s, d, row)
            else:
                x = row["inputs"]
                window = x["cash_windows"]
                v = window["current"]
                if window["currency"] != "USD" or not isclose(
                    v["cfo"] - v["capex"], v["fcf"], abs_tol=1
                ):
                    raise ValueError("现金流口径有误")
                result = mature(s, v["revenue"], v["fcf"], x["shares_outstanding"])
                if not result:
                    raise ValueError("缺正现金流")
                item = dict(
                    symbol=s,
                    day=d,
                    route="mature",
                    price=row["current_price"],
                    **result,
                )
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            OSError,
            ArithmeticError,
            AttributeError,
        ):
            item = {
                "symbol": s,
                "execution": False,
                "reason": "公告、股数、现金流或期末日期待更新",
            }
        rows.append(item)
    return {"version": POLICY["version"], "execution": False, "rows": rows}


def describe(result):
    def fmt(v):
        return " / ".join(f"{x:.2f}" for x in v) if v else "—"

    lines = [
        "",
        "## 订单与产能的前瞻检验",
        "",
        "研究情景不改变主流程上车区。金额为百万美元，估值为每股美元。下季利润为 GAAP 推算或贡献利润率假设，未来四季按订单覆盖、交付约束及再投资估计。",
        "",
        "|代码|下季营业利润中枢|未来四季收入|营业利润|再投资后现金|前瞻估值低 / 中 / 高|",
        "|---|---|---|---|---|---|",
    ]
    extra = []
    for r in result["rows"]:
        name = r["symbol"]
        if r.get("cash_only"):
            extra.append(
                f"- {name} 在现有自由现金流基础上的压力情景为 {fmt(r['cash_only'])}。主估值仍采用原流程。"
            )
        elif r.get("band"):
            op = r.get("next_op")
            next_mid = f"{op[1]:.1f}" if op else "—"
            lines.append(
                f"|[{name}]({r['source_primary']})|{next_mid}|{r['first_sales']:.1f}|{r['first_op']:.1f}|{r['first_fcff']:.1f}|{fmt(r['band'])}|"
            )
            extra.append(f"- {name} {r['evidence_note']}")
        else:
            extra.append(f"- {name} {r['reason']}")
    return lines + ["", *extra]
