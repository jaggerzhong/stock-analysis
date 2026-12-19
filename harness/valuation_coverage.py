"""Route dated research estimates separately from the execution policy."""

import json
from collections import Counter
from datetime import date
from math import isclose
from pathlib import Path

from analysis.engine import material_valuation_disagreement
from analysis.listing_evidence import listing_check
from analysis.longbridge_data import number
from analysis.sector_models import PROFILES
from analysis.sector_models import research_discount as _discount
from analysis.valuation_policy import VERSION, earnings_check
from harness.valuation_changes import WITHHELD
from harness.valuation_continuity import positive
from harness.valuation_lab import _check_cutoff

GUIDES = json.loads(
    (
        Path(__file__).resolve().parents[1] / "references/valuation-crosschecks.json"
    ).read_bytes()
)
LABELS = {
    "conditional": "条件上车区",
    "review": "估值待复核",
    "scenario": "单项情景",
    "missing": "暂不可估",
}
# Dated analyst notes, never eligibility criteria. Outside this review,
# derive the reason from that close's evidence rather than repeating old claims.
NOTES = {
    "COIN.US": "缺可分离的公司现金流，剔除客户托管款后复核",
    "SNDK.US": "分拆后周期短、四季盈利与行情市盈率不一致，核实拆股和中周期价格",
    "SBSW.US": "周期盈利与现金估值分歧，核实矿山成本及维持性投资",
    "BABA.US": "四季现金流为负，核实投资收益及云业务现金支出",
    "SMCI.US": "四季现金流为负，核实应收、库存与供应商融资",
    "SPCX.US": "缺分部现金流、卫星替换成本与完全摊薄股本",
    "2513.HK": "缺推理成本、现金跑道和可转债摊薄口径",
    "MRVL.US": "五年盈利含多个亏损年，复查并购摊销、稀释与订单兑现",
    "BE.US": "现金流基数未稳定，核实最新季度的交付与回款",
    "CEG.US": "缺五年可比盈利，需复核维持性资本开支及电价对冲",
    "TSLA.US": "限现有汽车与储能经营情景，另核自动驾驶与机器人投入产出",
}


def _band(values):
    return (
        isinstance(values, list)
        and len(values) == 3
        and all(map(positive, values))
        and values[0] < values[1] < values[2]
    )


def _guide(row):
    """Dated issuer guidance for sensitivity only. No P/E history substitution."""
    symbol = row["symbol"]
    spec = GUIDES.get(symbol)
    if not spec:
        return None
    day = date.fromisoformat(row["price_date"])
    inputs = row["inputs"]
    if not (
        date.fromisoformat(spec["filed"]) < day <= date.fromisoformat(spec["through"])
        and row["financial_period"] == spec["period"]
        and inputs.get("eps_currency") == inputs.get("statement_currency") == "USD"
        and not row["research_gate"]["pending"]
        and not row["research_gate"]["gaps"]
        and row["data_quality_clean"] is True
        and not row["data_quality_warnings"]
        and (row.get("research_evidence", {}).get("corporate_actions") or {}).get(
            "status"
        )
        == "available"
    ):
        return None
    if any(
        e.get("date", "").replace("-", "") > spec["filed"].replace("-", "")
        for e in row["research_evidence"].get("stock_splits", [])
    ):
        return None
    lo, hi = spec["eps"]
    if spec["basis"] == "adjusted_fy":
        earnings = [lo, (lo + hi) / 2, hi]
    elif spec["basis"] == "next_gaap":
        bridge = row["valuation_review"]["earnings_bridge"]
        raw = row["research_evidence"]["consensus_by_fiscal_period"]["data"]
        if (
            raw["currency"] != "USD"
            or raw["current_period"] != "qf"
            or bridge.get("forecast_period") != spec["target"]
            or bridge.get("eps_gap")
            or inputs.get("eps_basis") != "four reported quarters"
        ):
            return None
        yr = int(spec["period"][-4:])
        last = 4 * yr + int(spec["period"][1]) - 1
        labels = [f"Q{n % 4 + 1} {n // 4}" for n in range(last - 3, last + 2)]
        eps = []
        for period in labels:
            records = [
                x
                for x in raw["list"]
                if f"Q{x['fiscal_period']} {x['fiscal_year']}" == period
            ]
            if len(records) != 1:
                return None
            values = [v for v in records[0]["details"] if v["key"] == "eps"]
            actual = period != labels[-1]
            if len(values) != 1 or values[0].get("is_released") is not actual:
                return None
            value = number(values[0]["actual" if actual else "estimate"])
            if value is None:
                return None
            eps.append(value)
        if (
            labels[-1] != spec["target"]
            or not lo <= eps[-1] <= hi
            or not isclose(sum(eps[:4]), inputs["eps"], rel_tol=0.05, abs_tol=0.02)
        ):
            return None
        earnings = [sum(eps[1:4]) + q for q in (lo, eps[-1], hi)]
    else:
        return None
    profile = PROFILES[symbol]
    band = [
        round(e * pe * ((1 + g) / (1 + profile["return"])) ** 5, 2)
        for e, pe, g in zip(earnings, profile["exit_pe"], profile["growth"])
    ]
    if _band(band):
        return {**spec, "eps_base": earnings, "band": band}
    return None


def _clear(snapshot, row):
    """Require a completed, price-matched US session for any conditional level."""
    gate = row["research_gate"]
    symbol = row["symbol"]
    item = snapshot["monitor"]["symbols"][symbol]
    q = snapshot["quotes"][symbol]
    inputs = row["inputs"]
    check = earnings_check(inputs, row["models"]["multiple"], row["current_price"])
    if not (
        snapshot["market"] == "US"
        and check["verified"]
        and check == row.get("earnings_check")
        and snapshot["session_check"]
        == {
            "market": "US",
            "close": snapshot["close"],
            "verified_at": snapshot["monitor"]["as_of"],
        }
        and snapshot["issues"] == snapshot["market_gaps"] == []
        and snapshot["valuation"]["engine_version"]
        == row.get("valuation_policy")
        == VERSION
        and snapshot["valuation"]["price_date"] == q["price_date"] == row["price_date"]
        and q["last"] == row["current_price"]
        and positive(q["last"])
        and not q.get("warning")
        and inputs["price_source"] == q["price_source"] == "regular_session_close"
        and inputs["eps_basis"] == "four reported quarters"
        and inputs["eps_currency"] == "USD"
        and inputs["statement_currency"] == "USD"
        and not inputs.get("price_warning")
        and row["data_quality_clean"] is True
        and row["data_quality_warnings"] == []
        and gate["state"] in ("available", "frozen")
        and (row.get("research_evidence", {}).get("corporate_actions") or {}).get(
            "status"
        )
        == "available"
        and gate["pending"] == gate["gaps"] == []
        and item["status"] == "ok"
        and item["review_required"] is False
        and row["continuity"]["state"] in ("unassigned", "tracking")
        and row["status"]
        not in ("value_trap", "issuer_unverified", "data_error", "data_warning")
        and positive(inputs["shares_outstanding"])
        and positive(inputs["eps"])
    ):
        return False
    verified = _check_cutoff(snapshot, row)
    return verified is not None or snapshot["valuation"]["date"] == row["price_date"]


def _classify(snapshot, row, sector, lab, change):
    symbol = row["symbol"]
    inputs = row["inputs"]
    check = listing_check(row)
    result = {
        "symbol": symbol,
        "execution": False,
        "legacy_state": change["state"],
        "legacy_reasons": change.get("review_reasons", []),
        "state": "missing",
        "method": None,
        "band": None,
        "entry": None,
        "reference": None,
        "reason": "、".join(
            change.get("review_reasons")
            or sector.get("reasons")
            or ["缺适用的可比估值"]
        ),
        "listing": check,
        "margin": None,
        "price": row.get("current_price"),
    }
    if row.get("price_date") == "2026-12-18":
        result["reason"] = NOTES.get(symbol, result["reason"])
    if not (
        row["valuation_review"]["issuer_check"]["matched"] is True
        and row["price_date"]
        == snapshot["valuation"]["price_date"]
        == sector.get("price_date")
        and row["financial_period"] == sector.get("period")
        and sector.get("price") == row.get("current_price")
        and inputs["statement_currency"]
        == inputs["eps_currency"]
        == ("HKD" if symbol.endswith(".HK") else "USD")
        and check["status"] != "blocked"
        and change["state"] == row["research_gate"]["state"]
    ):
        result["reason"] = "发行人、财期、报价或每股单位未核"
        return result
    if (
        snapshot["issues"]
        or row["research_gate"]["pending"]
        or row["research_gate"]["gaps"]
        or not positive(row.get("current_price"))
        or inputs.get("price_warning")
        or inputs.get("price_source") != "regular_session_close"
    ):
        if symbol not in NOTES or row.get("price_date") != "2026-12-18":
            result["reason"] = "行情、市场或公告待核"
        return result
    profile = PROFILES.get(symbol) or {}
    op = lab.get("operating")
    e, c = sector.get("earnings_case"), sector.get("cash_case")
    result.update(earnings_case=e, cash_case=c)
    if op is not None:
        if not (
            op.get("status") == "ok"
            and _band(op.get("band"))
            and op.get("as_of") == snapshot["valuation"]["date"]
            and lab.get("symbol") == symbol == op.get("symbol")
            and op.get("period") == row["financial_period"]
        ):
            result["reason"] = "经营假设或财期失效，需复核"
            return result
        result.update(
            state="review",
            method="经营 FCFF",
            band=op["band"],
            reference=e,
            reason="经营与盈利路径未通过交叉复核",
        )
        if (
            op.get("warnings")
            or op.get("observation_frozen") is not False
            or op.get("price_conflict")
        ):
            result["reason"] = "、".join(op.get("warnings") or ["经营假设待核"])
            return result
        if not (
            op.get("price") == row["current_price"]
            and positive(inputs["free_cash_flow"])
            and not row["valuation_review"].get("hold_reason")
            and profile.get("basis") in ("platform", "current")
            and row["status"]
            in (
                "model_disagreement",
                "above_range",
                "fair",
                "below_range",
                "near_lower_bound",
                "undervalued",
                "overvalued",
                "slight_premium",
                "premium",
                "discount",
                "deep_discount",
            )
            and (row.get("earnings_check") or {}).get("verified") is True
        ):
            return result
        ref = e
        allowed = {WITHHELD["model_disagreement"]}
    elif _band(sector.get("band")):
        utility = profile.get("basis") == "utility"
        result.update(
            state="review",
            method="股息与盈利" if utility else "行业现金与盈利",
            band=sector["band"],
            reference=e,
        )
        if not utility:
            return result
        result["reason"] = "股息、负债或融资条件待核"
        if not (
            _band(c)
            and _band(e)
            and not material_valuation_disagreement([c[1], e[1]])
            and positive(sector.get("cash_base"))
            and sector["cash_base"] < inputs["eps"]
            and positive(inputs["total_debt"])
            and positive(inputs["cash"])
            and isclose(
                inputs["net_debt"], inputs["total_debt"] - inputs["cash"], abs_tol=1
            )
            and row["valuation_review"].get("hold_reason")
            in (None, "nonpositive_cash_flow")
            and row.get("earnings_check", {}).get("verified") is True
        ):
            return result
        ref = (lab.get("annual") or {}).get("new") or {}
        ref = ref.get("band")
        result["reference"] = ref
        allowed = {WITHHELD["nonpositive_cash_flow"]}
    elif change.get("state") == "available" and _band(change.get("band")):
        result.update(
            state="review",
            method="已复核主模型",
            band=change["band"],
            reason="另核入场条件",
        )
        return result
    else:
        # Keep only the named diagnostic for an incomplete model, never infer
        # a buy level from a lone cash path, earnings multiple or management guide.
        guide = _guide(row)
        if guide:
            name = (
                "三实一预盈利情景"
                if guide["basis"] == "next_gaap"
                else "调整盈利指引情景"
            )
            result.update(method=name, band=guide["band"], guide=guide)
        elif _band(c) and profile.get("basis") == "cycle":
            result.update(method="五年平均现金情景", band=c)
        elif (
            _band(e)
            and positive(inputs.get("eps"))
            and inputs.get("eps_basis") == "four reported quarters"
        ):
            result.update(method="盈利情景", band=e)
        elif _band(e) and profile.get("basis") == "cycle":
            result.update(method="周期盈利情景", band=e)
        if result["band"]:
            result["state"] = "scenario"
        return result
    if not (
        _band(ref)
        and not set(change.get("review_reasons", [])) - allowed
        and (change["state"] == "available" or bool(change.get("review_reasons")))
        and not material_valuation_disagreement([ref[1], result["band"][1]])
        and _clear(snapshot, row)
    ):
        return result
    # Existing sector margin, once, on the more conservative central value.
    conservative = min((result["band"], ref), key=lambda b: b[1])
    anchor = conservative[1]
    # Round only the final amounts. e.g. 195.25 * 70% is exactly 136.675.
    entry = _discount(anchor, profile.get("margin"))
    if entry and 0 < entry[0] < entry[1] < anchor:
        result.update(
            state="conditional",
            entry=entry,
            margin=profile["margin"],
            anchor=anchor,
            reason="重查股息覆盖、监管回报与融资成本"
            if profile["basis"] == "utility"
            else "复核最新收入、利润率与再投资假设",
        )
    return result


def evaluate(snapshot):
    """Build research output only from the just-computed, dated close."""
    changes = {r["symbol"]: r for r in snapshot["changes"]["rows"]}
    lab = {
        r["symbol"]: r for r in (snapshot.get("valuation_lab") or {}).get("rows", [])
    }
    sectors = {r["symbol"]: r for r in snapshot.get("sector_scenarios", [])}
    records = snapshot["valuation"]["watchlist_assessments"]
    rows = []
    for row in records:
        symbol = row["symbol"]
        try:
            item = _classify(
                snapshot, row, sectors[symbol], lab.get(symbol, {}), changes[symbol]
            )
        except (
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            ArithmeticError,
            IndexError,
        ) as exc:
            item = {
                "symbol": symbol,
                "state": "missing",
                "execution": False,
                "method": None,
                "band": None,
                "entry": None,
                "reason": f"关键字段待核（{exc}）",
            }
        rows.append(item)
    return {
        "version": "coverage-1",
        "price_date": snapshot["valuation"]["price_date"],
        "execution": False,
        "rows": rows,
        "counts": dict(Counter(r["state"] for r in rows)),
    }


def describe(result):
    def fmt(v):
        return " / ".join(f"{n:.2f}" for n in v) if v else "—"

    return [
        "",
        "## 公司估值复核与条件上车区",
        "",
        "估值为低、中、高情景。单项情景不作为公允价值。条件区仅用于到价重审，交易仍须通过独立的交易检查。",
        "",
        "|代码|研究状态|方法|估值或情景|条件上车区|需复核|",
        "|---|---|---|---|---|---|",
        *[
            f"|{r['symbol']}|{LABELS[r['state']]}|{r['method'] or '—'}|{fmt(r['band'])}|{fmt(r['entry'])}|{r['reason'].replace('|', '／')}|"
            for r in result["rows"]
        ],
    ]
