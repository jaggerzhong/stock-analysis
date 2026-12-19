"""Verify quoted units against dated disclosures for a read-only P/S diagnostic."""

import json
import math
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

BOOK = json.loads(
    (
        Path(__file__).resolve().parents[1] / "references/listing-evidence.json"
    ).read_bytes()
)


def _positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def _mapping(value):
    return value if isinstance(value, dict) else {}


def listing_check(row):
    """Never modify the reported accounts, earnings check, or the valuation gate."""
    symbol = row.get("symbol")
    spec = BOOK.get(symbol)
    result = {
        "symbol": symbol,
        "status": "blocked" if spec else "unsupported",
        "execution": False,
        "reasons": [],
        "sources": [],
        "notes": [],
        "currency": None,
        "ordinary_per_unit": None,
        "shares": None,
        "revenue_ttm": None,
        "revenue_source": None,
        "price_sales": None,
    }
    if not spec:
        return result
    reasons = result["reasons"]
    try:
        day = date.fromisoformat(row["price_date"])
        last_filed = max(date.fromisoformat(s["filed"]) for s in spec["sources"])
        period_end = date.fromisoformat(spec["period_end"])
        shares_at = date.fromisoformat(spec["shares_at"])
        stamp = _mapping(row.get("research_gate"))["as_of"]
        # Python 3.9's ISO parser needs a numeric UTC offset.
        captured = datetime.fromisoformat(
            stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
        )
        zone = ZoneInfo(
            "Asia/Hong_Kong" if symbol.endswith(".HK") else "America/New_York"
        )
        if (
            not captured.tzinfo
            or day > captured.astimezone(zone).date()
            or not period_end <= shares_at <= last_filed < day
        ):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError):
        reasons.append("缺有效收盘日或当日尚无完整公开依据")
        return result
    if row.get("financial_period") != spec["period"]:
        reasons.append("财季已变化或与补证期间不一致")
        return result
    check = _mapping(_mapping(row.get("valuation_review")).get("issuer_check"))
    if (
        check.get("matched") is not True
        or check.get("provider_name") not in spec["names"]
    ):
        reasons.append("证券身份与披露主体不符")
        return result
    inputs = _mapping(row.get("inputs"))
    evidence = _mapping(row.get("research_evidence"))
    basis = _mapping(evidence.get("reported_share_basis"))
    price = row.get("current_price")
    if (
        not _positive(price)
        or inputs.get("price_source") != "regular_session_close"
        or inputs.get("price_warning")
        or basis.get("price_date") != row["price_date"]
    ):
        reasons.append("常规收盘价或股本记录日期待核")
    currency = spec["currency"]
    if (
        currency != ("HKD" if symbol.endswith(".HK") else "USD")
        or inputs.get("statement_currency") != currency
        or inputs.get("eps_currency") != currency
        or basis.get("reported_eps_currency") != currency
    ):
        reasons.append("财报与报价币种不一致")
    shares = inputs.get("shares_outstanding")
    # BABA's ordinary count is not divisible by eight. Compare to the
    # nearest whole ADS, without multiplying the USD amounts a second time.
    ratio = spec["ordinary_per_unit"]
    expected = sum(spec["ordinary_counts"]) / ratio
    if (
        not _positive(shares)
        or abs(shares - expected) > 0.5
        or basis.get("shares_outstanding") != shares
    ):
        reasons.append("股本与当期发行人披露的上市单位数不符")
    cap = inputs.get("market_cap")
    if (
        not _positive(cap)
        or not _positive(price)
        or not _positive(shares)
        or not math.isclose(cap, shares * price, rel_tol=1e-6, abs_tol=0.01)
    ):
        reasons.append("市值与收盘价乘股数不符")
    if evidence.get("stock_splits") != []:
        reasons.append("拆股记录缺失或有变，需重新确认股本口径")
    revenue = inputs.get("revenue")
    source = "Longbridge TTM"
    bridge = spec.get("revenue_usd_millions")
    if bridge:
        reported = (bridge["fy"] + bridge["ytd"] - bridge["prior_ytd"]) * 1_000_000
        # Each of the three SEC amounts is rounded to the nearest million.
        if revenue is None:
            revenue, source = reported, "SEC FY + YTD - prior YTD"
        elif not _positive(revenue) or abs(revenue - reported) > 1_500_000:
            reasons.append("长桥与 SEC 的滚动收入不一致")
    if not _positive(revenue):
        reasons.append("缺同币种滚动收入")
    result.update(
        sources=[s["url"] for s in spec["sources"]], filed=last_filed.isoformat()
    )
    if reasons:
        return result
    result.update(
        status="verified",
        shares=shares,
        shares_at=spec["shares_at"],
        currency=currency,
        ordinary_per_unit=ratio,
        revenue_ttm=revenue,
        revenue_source=source,
        price_sales=price * shares / revenue,
        notes=list(spec["notes"]),
    )
    return result
