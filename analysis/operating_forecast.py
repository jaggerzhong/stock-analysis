"""Dated FCFF scenarios for a verified US close. No live reads or execution rights.

The research vintage is selected by New York information date. Forecasts are in
USD billions and diluted shares in billions. Only the reverse solve sees price.
"""

import json
import math
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from analysis.ai_cash_flow import reconciles
from analysis.longbridge_data import number
from harness.valuation_continuity import positive, split_dates

BOOK = Path(__file__).resolve().parents[1] / "references/operating-forecasts.json"
NY = ZoneInfo("America/New_York")
BILLION = 10**9


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _stamp(raw):
    t = datetime.fromisoformat(raw.replace("Z", "+00:00"))  # noqa: FURB162 (Python 3.9)
    _require(t.tzinfo is not None, "证据时间缺少时区")
    return t.astimezone(NY)


def _vintage(symbol, as_of):
    records = json.loads(BOOK.read_text(encoding="utf-8"))["vintages"]
    days = [date.fromisoformat(r["as_of"]) for r in records]
    _require(days == sorted(set(days)), "经营假设版本日期重复或乱序")
    for day, record in reversed(list(zip(days, records))):
        if day <= as_of:
            if symbol in record["companies"]:
                return record
            # Only an explicitly partial update can inherit other issuers.
            if record.get("scope") != "company_patch":
                return None
    return None


def _validate(row, book, a, today, verified_close=None):
    """Reject stale, partial, mismatched and post-cutoff evidence before pricing."""
    close = date.fromisoformat(row["price_date"])
    effective = date.fromisoformat(book["as_of"])
    # A new weekend vintage is a post-close study. The lab must first verify
    # the exchange session and that all intervening releases were reviewed.
    later = (
        close < effective <= today
        and isinstance(verified_close, datetime)
        and verified_close.tzinfo is not None
        and verified_close.astimezone(NY).date() == close
        and verified_close < _stamp(book["available_at"])
    )
    _require(effective <= close <= today or later, "收盘日与假设版本不匹配")
    _require(today < date.fromisoformat(a["review_by"]), "经营假设到期，请按新财报复核")
    _require(row.get("financial_period") == a["period"], "财报期变化或缺失，需重建经营假设")
    _require(row["valuation_review"]["issuer_check"]["matched"] is True, "发行人身份未核实")
    _require(
        row.get("status") != "data_error"
        and row.get("data_quality_clean") is True
        and row["data_quality_warnings"] == [],
        "报表质量待核",
    )
    gate = row["research_gate"]
    scan = _stamp(gate["as_of"])
    available = _stamp(book["available_at"])
    _require(
        available.date().isoformat() == book["as_of"] and available <= scan,
        "经营假设所需信息尚未完整可用",
    )
    _require(
        scan.date() == today
        and gate["state"] in ("frozen", "available")
        and gate["pending"] == gate["gaps"] == [],
        "收盘扫描时点、待办或数据缺口待核",
    )
    inputs = row["inputs"]
    _require(
        inputs["price_source"] == "regular_session_close"
        and not inputs.get("price_warning")
        and positive(row["current_price"]),
        "收盘价待核",
    )
    _require(inputs["eps_basis"] == "four reported quarters", "报表期间口径待核")
    windows = inputs["cash_windows"]
    _require(
        windows["period"] == a["period"]
        and windows["currency"]
        == book["currency"]
        == inputs["statement_currency"]
        == inputs["eps_currency"]
        == "USD"
        and book["amount_scale"] == BILLION,
        "报表财期、币种或单位待核",
    )
    _require(
        reconciles(windows["current"]) and reconciles(windows["quarter"]),
        "现金流口径不一致",
    )
    sales, last = windows["current"]["revenue"], windows["quarter"]["revenue"]
    _require(
        math.isclose(inputs["revenue"], sales)
        and math.isclose(sales / BILLION, a["ttm_revenue_bn"], abs_tol=0.0005)
        and math.isclose(last / BILLION, a["quarter_revenue_bn"], abs_tol=0.0005),
        "财报收入或单位偏离已核版本，需复核",
    )
    _require(
        positive(a["diluted_bn"])
        and positive(inputs["shares_outstanding"])
        and math.isclose(inputs["shares_outstanding"] / BILLION, a["diluted_bn"], rel_tol=0.05),
        "股数与申报稀释口径偏差超过 5% 或缺失",
    )

    research = row["research_evidence"]
    if "reported_share_basis" in research:
        basis = research["reported_share_basis"]
        _require(
            basis["price_date"] == row["price_date"]
            and basis["reported_eps_basis"] == inputs["eps_basis"]
            and basis["reported_eps_currency"] == inputs["eps_currency"]
            and basis["shares_outstanding"] == inputs["shares_outstanding"],
            "申报股本与收盘口径不一致",
        )
    for key in ("corporate_actions", "consensus_by_fiscal_period"):
        src = research[key]
        captured = _stamp(src["captured_at"])
        _require(
            src["status"] == "available" and captured.date() == today and captured <= scan,
            "公司行动或一致预期缺失、过期或晚于收盘扫描",
        )
    dates = split_dates(research["corporate_actions"]["data"])
    _require(dates is not None and isinstance(research["stock_splits"], list), "拆股记录待核")
    dates += [
        datetime.strptime(x["date"].replace("-", ""), "%Y%m%d").date().isoformat()
        for x in research["stock_splits"]
    ]
    dates.extend(row["continuity"].get("split_dates", []))
    period_end = date.fromisoformat(a["period_end"])
    _require(
        period_end <= date.fromisoformat(book["as_of"])
        and not any(period_end < date.fromisoformat(d) <= today for d in dates),
        "申报股本基础后发生拆股，需重建每股口径",
    )
    _require(row["continuity"]["state"] in ("tracking", "unassigned"), "独立研究口径待核")
    return sales / BILLION, last / BILLION


def _forecast_quarters(row, a, sales, last):
    """Four contiguous quarters. Guidance supersedes estimates for that quarter."""
    data = row["research_evidence"]["consensus_by_fiscal_period"]["data"]
    _require(
        data["current_period"] == "qf" and data["currency"] == "USD",
        "一致预期财期或币种错误",
    )
    fiscal = 4 * int(a["period"][-4:]) + int(a["period"][1]) - 1
    names = [f"Q{i % 4 + 1} {i // 4}" for i in range(fiscal - 3, fiscal + 5)]
    values = {}
    for period in data["list"]:
        label = f"Q{period['fiscal_period']} {period['fiscal_year']}"
        if label not in names:
            continue
        _require(
            label == period["period_text"] and label not in values,
            "重复或错位的预期财期",
        )
        fields = [x for x in period["details"] if x["key"] == "revenue"]
        actual = label in names[:4]
        _require(
            len(fields) == 1
            and fields[0]["is_released"] is actual
            and (actual or fields[0].get("actual") in (None, "")),
            "预期与已披露收入冲突，需刷新财报",
        )
        v = fields[0]["actual" if actual else "estimate"]
        amount = number(v)
        _require(not isinstance(v, bool) and positive(amount), "季度收入缺失或无效")
        values[label] = amount / BILLION
    _require(
        math.isclose(sum(values[k] for k in names[:4]), sales, rel_tol=0.02)
        and math.isclose(values[names[3]], last, rel_tol=0.02),
        "一致预期的历史财报与申报收入不一致",
    )
    # A new consensus is evidence for a review. Only a new vintage can reprice.
    frozen = a["consensus_bn"]
    expected = names[4:5] if "guide_weeks" in a else names[4:7]
    _require(
        set(frozen) == set(expected)
        and all(
            0.05 * sales < values[k] < sales and 0.05 * sales < frozen[k] < sales for k in expected
        ),
        "预测季度、收入或单位偏离已核版本",
    )
    revisions = {
        k: values[k] / frozen[k] - 1 for k in expected if not math.isclose(values[k], frozen[k])
    }
    guide = a.get("first_guidance")
    if "guide_weeks" in a:
        qs = [guide] + [
            guide * 13 / a["guide_weeks"] * (1 + a["sequential"]) ** j for j in range(1, 4)
        ]
        sources = ["guidance"] + ["weekly_run_rate"] * 3
    else:
        qs = [frozen[k] for k in names[4:7]] + [last * (1 + a["last_yoy"])]
        sources = ["consensus"] * 3 + ["yoy_scenario"]
        if guide is not None:
            qs[0], sources[0] = guide, "guidance"
    _require(
        all(positive(x) and 0.05 * sales < x < sales for x in qs),
        "季度收入假设或单位需复核",
    )
    quarters = [
        {"period": p, "revenue_bn": v, "source": s} for p, v, s in zip(names[4:], qs, sources)
    ]
    return quarters, revisions


def _lerp(low, high, weight):
    return low + (high - low) * weight


def _path(sales, qs, a, shared, *, case=0, dr=0.0, shift=0.0):
    """Project operations before applying the balance-sheet and share bridge."""
    rate = a["wacc"] + dr - case * shared["wide_case_wacc_move"]
    g = shared["terminal_growth"] + case * shared["terminal_growth_move"]
    r5, rt = (
        a[k] + case * shared["reinvestment_return_move"] for k in ("roic_y5", "roic_infinity")
    )
    _require(
        0 < g < min(rate, rt) and rate < 1 and r5 > 0 and 0 <= a["tax"] < 1,
        "折现率、税率或增量资本回报不支持终值",
    )
    g2, g5 = (v + case * a["growth_step"] + shift for v in a["growth_y2_y5"])
    m1, m5, m10 = (v + case * z for v, z in zip(a["margin_y1_y5_y10"], a["margin_step"]))
    first = qs[0] + sum(qs[1:]) * (1 + case * a["y1_later_quarter_shock"])
    years = {}
    revenue = first
    for t in range(1, 12):
        fade = max(0, min(1, (t - 5) / 5))
        if t > 1:
            growth = _lerp(g2, g5, (t - 2) / 3) if t <= 5 else _lerp(g5, g, fade)
            revenue *= 1 + growth
        margin = _lerp(m1, m5, (t - 1) / 4) if t <= 5 else _lerp(m5, m10, fade)
        _require(positive(revenue) and 0 < margin < 1, "收入或经营利润率无效")
        years[t] = {
            "year": t,
            "revenue": revenue,
            "margin": margin,
            "nopat": revenue * margin * (1 - a["tax"]),
        }

    for t in range(1, 11):
        year = years[t]
        rev = year["revenue"]
        if t <= 2:
            capex = rev * (a["capex"][t - 1] - case * a["capex_step"])
            da = rev * a["depreciation"][t - 1]
            wc = (rev - (years[t - 1]["revenue"] if t > 1 else sales)) * a["wc_delta_sales"]
            _require(0 <= capex < rev and 0 <= da < rev, "资本开支或折旧无效")
            invested = capex - da + wc
            initial = invested / rev
            year.update(capex=capex, da=da, delta_wc=wc)
        else:
            # Investment funds new sales even if the margin on existing sales declines.
            nxt = years[t + 1]
            roc = _lerp(r5, rt, max(0, (t - 5) / 5))
            required = max(0, nxt["revenue"] - rev) * nxt["margin"] * (1 - a["tax"]) / roc
            invested = _lerp(rev * initial, required, min(1, (t - 2) / 3))
        fcff = year["nopat"] - invested
        year.update(reinvestment=invested, fcff=fcff, pv=fcff / (1 + rate) ** t)
    terminal = years.pop(11)["nopat"] * (1 - g / rt) / (rate - g) / (1 + rate) ** 10
    ev = sum(y["pv"] for y in years.values()) + terminal
    bridge = (
        a["liquid"]
        - sales * shared["reserve_to_sales"]
        - a["financial_debt"]
        - a["preferred"]
        - a.get("noncontrolling", 0)
        + shared["listed_fraction"] * a["listed"]
        + shared["private_fraction"] * a["private"]
    )
    value = (ev + bridge) / a["diluted_bn"]
    _require(positive(ev) and math.isfinite(value), "经营价值或每股估值无效")
    return {
        "value": value,
        "ev": ev,
        "bridge": bridge,
        "terminal_share": terminal / ev,
        "growth": (years[5]["revenue"] / first) ** 0.25 - 1,
        "years": list(years.values()),
    }


def _reverse(path, price):
    """Move Y2–5 growth in parallel. Reject unbracketed or multiple solutions."""
    points = [(j / 100, path(shift=j / 100)["value"] - price) for j in range(-10, 36)]
    hits = [
        (x, y)
        for (x, left), (y, right) in zip(points, points[1:])  # noqa: RUF007 (Python 3.9)
        if left * right < 0
    ]
    hits.extend((x, x) for x, v in points if v == 0)
    if len(hits) != 1:
        return None
    lo, hi = hits[0]
    lower = path(shift=lo)["value"] - price
    for _ in range(40):
        mid = (lo + hi) / 2
        if (path(shift=mid)["value"] - price) * lower <= 0:
            hi = mid
        else:
            lo = mid
    result = path(shift=lo)
    return result["growth"] if abs(result["value"] - price) < 0.01 else None


def operating_forecast(row, as_of, *, verified_close=None):
    """Price as of the scan date. Only the lab supplies a verified latest session."""
    symbol = row.get("symbol")
    out = {
        "symbol": symbol,
        "as_of": as_of,
        "execution": False,
        "status": "blocked",
        "reasons": [],
        "band": None,
        "stress": None,
        "implied_growth": None,
        "base_growth": None,
        "wacc": None,
        "terminal_share": None,
        "price_conflict": False,
        "warnings": [],
        "observation_frozen": True,
    }
    try:
        today = date.fromisoformat(as_of)
        book = _vintage(symbol, today)
        if book is None:
            return None
        a = book["companies"][symbol]
        _require(
            a["sources"]
            and a["basis"]
            and 0 <= a.get("noncontrolling", 0) < 10 * a["ttm_revenue_bn"]
            and all(
                0 <= a[k] < 10 * a["ttm_revenue_bn"]
                for k in ("liquid", "financial_debt", "preferred", "listed", "private")
            ),
            "企业价值转为股权价值的来源或金额单位待核",
        )
        out.update(
            version=book["version"],
            effective=book["as_of"],
            available_at=book["available_at"],
            consensus_source=book["consensus_source"],
            review_by=a["review_by"],
            period=a["period"],
            sources=a["sources"],
        )
        sales, last = _validate(row, book, a, today, verified_close)
        quarters, revisions = _forecast_quarters(row, a, sales, last)
        shared = book["shared"]
        qs = [q["revenue_bn"] for q in quarters]

        def path(**kwargs):
            return _path(sales, qs, a, shared, **kwargs)

        base = path()
        move = shared["sensitivity_wacc_move"]
        band = [path(dr=move)["value"], base["value"], path(dr=-move)["value"]]
        stress = [path(case=-1)["value"], base["value"], path(case=1)["value"]]
        _require(
            0 < band[0] < band[1] < band[2]
            and stress[0] < stress[1] < stress[2],
            "情景顺序异常或估值非正",
        )
        warnings = list(a["risks"])
        if stress[0] <= 0:
            out["stress_equity_before_floor"] = stress[0]
            stress[0] = 0.0
            warnings.append("压力情景下企业价值不足以覆盖优先权益和净债务，普通股按零计")
        if revisions:
            warnings.append("季度收入预期变动，保留已核版本等待复核")
        quote = row["current_price"]
        conflict = a.get("price_conflict") or {}
        if conflict.get("day") == row["price_date"] and quote != conflict.get("reference"):
            quote = conflict["reference"]
            _require(positive(quote), "冲突报价复核值缺失")
            out.update(price_conflict=True, price_source=conflict["source"])
            warnings.append("收盘价存在冲突，另核价格仅用于反推")
        if row["price_date"] != as_of:
            if (
                isinstance(verified_close, datetime)
                and verified_close.tzinfo
                and verified_close.astimezone(NY).date().isoformat() == row["price_date"]
            ):
                out["verified_close"] = verified_close.isoformat()
            else:
                warnings.append("跨纽约日期采集，仅供研究")
        implied = _reverse(path, quote)
        if implied is None:
            warnings.append("收入增速平移 −10 至 +35 个百分点未得到唯一可复核解")
        out.update(
            status="ok",
            price=quote,
            warnings=warnings,
            observation_frozen=bool(warnings),
            band=[round(x, 2) for x in band],
            stress=[round(x, 2) for x in stress],
            implied_growth=implied,
            base_growth=base["growth"],
            wacc=a["wacc"],
            terminal_share=base["terminal_share"],
            terminal_growth=shared["terminal_growth"],
            quarters=quarters,
            consensus_revisions=revisions,
            years=base["years"],
            ev_bn=base["ev"],
            bridge_bn=base["bridge"],
            diluted_bn=a["diluted_bn"],
            basis=a["basis"],
        )
    except KeyError as exc:
        out["reasons"].append(f"经营预测缺少字段或财期（{exc.args[0]}）")
    except (
        TypeError,
        AttributeError,
        ValueError,
        OSError,
        IndexError,
        ArithmeticError,
    ) as exc:
        out["reasons"].append(f"经营预测未通过校验（{exc}）")
    return out
