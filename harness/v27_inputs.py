"""Offline, per-issuer V2.7 inputs for one reviewed US close.

Only the supplied scan and the versioned, dated filing/operating references
checked by v2_current are eligible. No cache search or live backfill.
"""

from datetime import date
from math import isclose

from analysis.forward_earnings import age
from analysis.operating_forecast import _stamp
from analysis.v2_model import POLICY
from analysis.v26_ceiling import SECTORS
from harness.v2_current import _require, close_inputs


def _check_review(snapshot, row):
    """Tie an operating review to this exact issuer, session and scan."""
    lab = snapshot.get("valuation_lab") or {}
    s = row["symbol"]
    matches = [r for r in lab.get("rows", []) if r["symbol"] == s]
    _require(len(matches) <= 1, "经营复核记录重复")
    op = matches[0].get("operating") if matches else None
    if op is None:
        # A reconciled release can independently establish diluted shares.
        # The bridge rejects a missing denominator for all other issuers.
        return
    report = snapshot["valuation"]
    day = report["price_date"]
    today = _stamp(snapshot["monitor"]["as_of"]).date()
    _require(
        op.get("status") == "ok"
        and op["symbol"] == s
        and lab["price_date"] == day
        and op["price"] == row["current_price"]
        and op["period"] == row["financial_period"]
        and op["as_of"] == report["date"] == today.isoformat()
        and today < date.fromisoformat(op["review_by"])
        and (op["as_of"] == day or op.get("verified_close") == snapshot["close"]),
        "本期经营复核未通过、已过期或不属于同次收盘",
    )


def _collect_one(snapshot, row):
    report = snapshot["valuation"]
    s = row["symbol"]
    x = row["inputs"]
    _require(
        snapshot["market"] == report.get("market", "US") == "US"
        and snapshot["mode"] == "close",
        "仅支持美股收盘复核快照",
    )
    _require(s != "DUK.US", "受监管公用事业需专用估值模型")
    _require(s != "COIN.US", "客户托管资金与公司现金流需单独核验")
    _require(s in SECTORS, "尚未纳入本版行业模型")
    _require(row.get("status") != "data_error", "本次收盘财报取数失败")
    _require(
        x["statement_currency"] == x.get("eps_currency", "USD") == "USD"
        and row.get("currency", "USD") == "USD"
        and snapshot["quotes"][s].get("currency", "USD") == "USD",
        "仅支持美元财报与美元报价",
    )
    evidence = row["research_evidence"]
    basis = evidence["reported_share_basis"]
    _require(
        basis["price_date"] == report["price_date"]
        and basis["shares_outstanding"] == x["shares_outstanding"]
        and basis.get("reported_eps_currency", "USD") == "USD",
        "收盘股本、币种或日期与申报口径不符",
    )
    _require(
        _stamp(snapshot["close"])
        <= _stamp(evidence["corporate_actions"]["captured_at"])
        <= _stamp(snapshot["monitor"]["as_of"]),
        "公司行动采集时间不在本次收盘复核窗口内",
    )
    _check_review(snapshot, row)
    data = close_inputs(snapshot, row)
    qs = data["qs"]
    _require(
        0 < age(data["day"], qs[0]["end"]) <= POLICY["max_period_age"]
        and all(
            80 <= age(qs[i - 1]["end"], q["end"]) <= 102
            for i, q in enumerate(qs[1:], 1)
        ),
        "季度财报过期、日期异常或不连续",
    )
    if data["context"].get("verified_live"):
        windows = x["cash_windows"]
        growth = windows["growth_inputs"]
        q = qs[0]
        _require(
            q["revenue"] > 0
            and q["prior_revenue"] > 0
            and isclose(q["operating"] / q["revenue"], growth["margin"], abs_tol=1e-9)
            and isclose(
                q["prior_operating"] / q["prior_revenue"],
                growth["prior_margin"],
                abs_tol=1e-9,
            )
            and isclose(q["fcf"], windows["quarter"]["fcf"] / 1e6, abs_tol=1e-6)
            and isclose(
                sum(q["prior_revenue"] for q in qs),
                windows["prior"]["revenue"] / 1e6,
                abs_tol=1e-6,
            )
            and isclose(
                q["prior_revenue"],
                windows["prior_quarter"]["revenue"] / 1e6,
                abs_tol=1e-6,
            ),
            "单季利润率、现金流或同比收入与收盘快照不符",
        )
    return data


def collect(snapshot):
    """Return ({symbol: ceiling input}, {symbol: Chinese reason}) without mutation."""
    report = snapshot.get("valuation") or {}
    rows = {r["symbol"]: r for r in report.get("watchlist_assessments", [])}
    inputs, gaps = {}, {}
    missing = "收盘复核、季度财报或股本证据不完整"
    for s in report.get("requested_symbols", rows):
        if s in report.get("skipped_symbols", []):
            gaps[s] = "只跟踪行情"
        elif s not in rows:
            gaps[s] = "缺公司收盘快照"
        else:
            try:
                inputs[s] = _collect_one(snapshot, rows[s])
            except ValueError as exc:
                reason = str(exc)
                gaps[s] = reason if not reason.isascii() else missing
            except (
                KeyError,
                TypeError,
                AttributeError,
                ArithmeticError,
                IndexError,
                OSError,
            ):
                gaps[s] = missing
    return inputs, gaps
