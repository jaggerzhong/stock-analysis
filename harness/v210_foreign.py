"""Point-in-time reporting-currency research, separate from USD portfolio inputs.

The archive is a subset of published statements. The latest captured period
may lag the issuer's latest report. All amounts are millions of currency units.
FY, H1, 9M and Q can overlap. Never add them together or extrapolate a TTM.
"""

import json
from datetime import date
from hashlib import sha256
from math import isfinite
from pathlib import Path

REF = Path(__file__).resolve().parents[1] / "references" / "v210-foreign.json"
ISSUERS = {
    "BABA.US": (1577552, "CNY"),
    "SBSW.US": (1786909, "ZAR"),
    "TSM.US": (1046179, "TWD"),
    "ASML.US": (937966, "EUR"),
    "SPCX.US": (1181412, "USD"),
    "2513.HK": (None, "CNY"),
}


def _day(value):
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("Expected YYYY-MM-DD")
    return value


def _archive():
    data = json.loads(REF.read_bytes())
    items = data["issuers"]
    if data["unit"] != "millions" or set(items) != set(ISSUERS):
        raise ValueError("Unexpected unit or reporting panel")
    for symbol, (cik, currency) in ISSUERS.items():
        issuer = items[symbol]
        if issuer.get("cik") != cik or issuer["currency"] != currency:
            raise ValueError("Unmatched issuer or financial currency")
        prefix = (
            f"https://www.sec.gov/Archives/edgar/data/{cik}/"
            if cik
            else "https://www1.hkexnews.hk/listedco/listconews/sehk/"
        )
        seen = set()
        for row in issuer["records"]:
            key = tuple(_day(row[k]) for k in ("start", "end", "filed"))
            if key in seen or not key[0] < key[1] < key[2]:
                raise ValueError("Duplicate or invalid financial period")
            seen.add(key)
            if not row["source"].startswith(prefix) or not row["form"]:
                raise ValueError("Filing does not match the expected source")
            if row["period"] not in ("FY", "Q", "H1", "9M"):
                raise ValueError("Unexpected reporting period")
            values = [row["revenue"], row.get("cost_of_sales", row["operating"])]
            if not all(type(v) in (float, int) and isfinite(v) for v in values):
                raise ValueError("Invalid amount")
            if (symbol == "SBSW.US") != (row["operating"] is None):
                raise ValueError("Missing or unverified operating subtotal")
    return items


def verify_frozen(cache):
    """Match each tagged record against the original SEC Companyfacts files."""
    count = 0
    for symbol, issuer in _archive().items():
        cik, currency = ISSUERS[symbol]
        if cik is None:
            continue
        raw = (Path(cache) / f"CIK{cik:010d}.json").read_bytes()
        if sha256(raw).hexdigest() != issuer["cache_sha256"]:
            raise ValueError(f"Changed Companyfacts archive for {symbol}")
        facts = json.loads(raw)["facts"]
        for row in issuer["records"]:
            if "tags" not in row:
                continue
            namespace, revenue, profit = row["tags"]
            for tag, value in (
                (revenue, row["revenue"]),
                (profit, row.get("cost_of_sales", row["operating"])),
            ):
                entries = facts[namespace][tag]["units"][currency]
                found = {
                    e["val"] / 1e6
                    for e in entries
                    if all(
                        e.get(k) == row[k] for k in ("start", "end", "filed", "form")
                    )
                    and row["source"].endswith("/" + e["accn"] + "-index.htm")
                }
                if found != {value}:
                    raise ValueError(f"Conflicting evidence for {symbol} {tag}")
            count += 1
    return count


def foreign_rows(asof):
    """Return six research rows. On matching end dates prefer the shorter period.

    Later releases supersede estimates only from the following day. Pre-IPO
    comparative financials become visible only once listed AND disclosed.
    """
    _day(asof)
    result = []
    for symbol, issuer in _archive().items():
        listed = issuer.get("listed")
        before_listing = listed is not None and asof < _day(listed)
        by_period = {}
        if not before_listing:
            for row in issuer["records"]:
                key = row["end"], row["start"]
                if row["filed"] < asof and row["filed"] > by_period.get(key, {}).get(
                    "filed", ""
                ):
                    by_period[key] = row
        periods = [by_period[k] for k in sorted(by_period)]
        latest = periods[-1] if periods else {}
        status, reason = "ok", None
        if not latest:
            status = "unavailable"
            reason = (
                "本证券尚未上市" if before_listing else "尚无信号日前已披露的匹配记录"
            )
        elif latest["operating"] is None:
            status, reason = "partial", "未单列经营利润，销售成本与毛利仅作补充"
        cost = latest.get("cost_of_sales")
        result.append(
            {
                "symbol": symbol,
                "asof": asof,
                "currency": issuer["currency"],
                "unit": "millions",
                "status": status,
                "reason": reason,
                "portfolio_eligible": False,
                **{
                    k: latest.get(k)
                    for k in (
                        "start",
                        "end",
                        "period",
                        "filed",
                        "form",
                        "source",
                        "revenue",
                        "operating",
                    )
                },
                "cost_of_sales": cost,
                "gross_profit": round(latest["revenue"] - cost, 6)
                if cost is not None
                else None,
                "preliminary": latest.get("preliminary", False),
                "periods": periods,
            }
        )
    return result
