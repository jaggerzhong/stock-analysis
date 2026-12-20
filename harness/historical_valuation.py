"""As-filed annual US-GAAP research panel. Never modifies live valuation history."""

import csv
import json
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from analysis.engine import StockData, ValuationMetricsCalculator
from analysis.sessions import session_day
from harness.issuer_history import CONTINUING_CFO, PRODUCTIVE_CAPEX
from watchlist_utils import load_valuation_watchlist

ROOT = Path(__file__).resolve().parents[1]
ISSUERS = json.loads((ROOT / "references/history-issuers.json").read_text())
FIELDS = {
    "eps": ("EarningsPerShareDiluted", "USD/shares"),
    "shares": ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities", "USD"),
    "continuing": (
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        "USD",
    ),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", "USD"),
    "productive": ("PaymentsToAcquireProductiveAssets", "USD"),
}


def month(day):
    return int(day[:4]) * 12 + int(day[5:7]) - 1


def read_series(folder, symbol, kind, end, start=None):
    result = {}
    ranges = []
    for path in sorted(folder.glob(f"{symbol}_{kind}_????-??-??_????-??-??.json")):
        _, lo, hi = path.stem.rsplit("_", 2)
        ranges.append((lo, hi))
        for row in json.loads(path.read_bytes()):
            day = session_day(symbol if kind != "temp" else "SPY.US", row)
            if not day:
                raise ValueError(f"Invalid timestamp in {path}")
            if day > end or day < ISSUERS.get(symbol, {}).get("since", ""):
                continue
            if kind == "temp":
                value = tuple(float(row[k]) for k in ("temperature", "sentiment"))
                valid = all(0 <= x <= 100 for x in value)
            else:
                value = tuple(float(row[k]) for k in ("open", "close"))
                valid = all(math.isfinite(x) and x > 0 for x in value)
            if not valid or result.setdefault(day, value) != value:
                raise ValueError(f"Invalid or inconsistent bars for {symbol} {day}")
    if start is not None:
        cursor = start
        for lo, hi in ranges:
            if lo <= cursor <= hi:
                cursor = (date.fromisoformat(hi) + timedelta(days=1)).isoformat()
        if cursor <= end:
            raise ValueError(f"Missing cache window {symbol} {kind} from {cursor}")
    if not result and symbol in ("US", "SPY.US"):
        raise ValueError(f"Missing {symbol} in {folder}")
    return result


def filings(folder, symbol):
    """Use a reported annual period as a unit, never splice fields across filings."""
    config = ISSUERS.get(symbol, {})
    if config.get("exclude_facts"):
        return []
    blocks = defaultdict(lambda: defaultdict(set))
    for cik in config.get("ciks", []):
        path = folder / f"CIK{cik:010d}.json"
        data = json.loads(path.read_bytes())
        if int(data["cik"]) != cik:
            raise ValueError(f"Wrong CIK in {path}")
        facts = data["facts"].get("us-gaap", {})
        for field, (tag, unit) in FIELDS.items():
            for row in facts.get(tag, {}).get("units", {}).get(unit, []):
                if row["form"] not in ("10-K", "10-K/A") or not row.get("start"):
                    continue
                duration = (
                    date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])
                ).days
                if (
                    345 <= duration <= 380
                    and row["end"] < row["filed"]
                    and math.isfinite(row["val"])
                ):
                    blocks[row["filed"], row["end"], row["accn"]][field].add(row["val"])
    result = []
    for (filed, end, accn), fields in sorted(blocks.items()):
        values = {k: next(iter(v)) for k, v in fields.items() if len(v) == 1}
        cfo = values.get("cfo")
        capex = values.get("capex")
        if cfo is None and symbol in CONTINUING_CFO:
            cfo = values.get("continuing")
        if capex is None and symbol in PRODUCTIVE_CAPEX:
            capex = values.get("productive")
        fcf = (
            cfo - capex
            if cfo is not None and capex is not None and capex >= 0
            else None
        )
        result.append(
            {
                "filed": filed,
                "end": end,
                "accession": accn,
                "eps": values.get("eps"),
                "shares": values.get("shares"),
                "fcf": fcf,
            }
        )
    return result


def split_factor(symbol, after, through):
    return math.prod(
        n
        for day, n in ISSUERS.get(symbol, {}).get("splits", {}).items()
        if after < day <= through
    )


def validate_adjustment(symbol, adj, raw):
    """A large change in price units needs external confirmation, not an inferred split."""
    if adj.keys() != raw.keys():
        raise ValueError(f"Inconsistent prices for {symbol}")
    days = sorted(raw)
    for prev, day in zip(days[:-1], days[1:]):
        ratio = raw[prev][1] * adj[day][1] / (raw[day][1] * adj[prev][1])
        expected = split_factor(symbol, prev, day)
        # Also allow modest distributions and rounding of early adjusted prices.
        if abs(ratio / expected - 1) > 0.12:
            raise ValueError(
                f"Check corporate action {symbol} {day}, observed factor {ratio:.4f}, configured {expected}"
            )


def annual_window(records, day):
    # Comparative values are usable only after the document reporting them.
    known = {}
    for r in records:
        if r["filed"] >= day:
            break
        known[r["end"]] = r
    result = []
    for end in sorted(known, reverse=True):
        gap = (
            date.fromisoformat(result[-1]["end"] if result else day)
            - date.fromisoformat(end)
        ).days
        if (not result and gap > 550) or (result and not 345 <= gap <= 380):
            break
        result.append(known[end])
        if len(result) == 10:
            break
    return result


def annual_inputs(symbol, records, day, cpi):
    rows = annual_window(records, day)
    if not rows:
        return None
    current = rows[0]
    fcf = []
    for row in rows:
        if row["fcf"] is None:
            break
        fcf.append({"currency": "USD", "value": row["fcf"]})
    eps = []
    ref = cpi.get(month(day) - 3)
    if (
        len(rows) == 10
        and ref
        and all(r["eps"] is not None and cpi.get(month(r["end"])) for r in rows)
    ):
        eps = [
            r["eps"]
            * ref
            / cpi[month(r["end"])]
            / split_factor(symbol, r["filed"], day)
            for r in rows
        ]
    shares = (current["shares"] or 0) * split_factor(symbol, current["filed"], day)
    return {
        "filed": current["filed"],
        "fiscal_end": current["end"],
        "accession": current["accession"],
        "shares": shares,
        "fcf": fcf,
        "eps": eps,
    }


def estimate(symbol, day, price, inputs, past):
    if not inputs:
        return {}
    m = month(day)
    history = {str(idx): v for idx, v in past.items() if m - 60 <= idx < m}
    fcf = inputs["fcf"]
    stock = StockData(
        symbol,
        [price],
        shares_outstanding=inputs["shares"] or None,
        free_cash_flow=fcf[0]["value"] if fcf else None,
        annual_fcf_history=fcf,
        real_eps_history=inputs["eps"],
        cape_observations=history,
    )
    report = ValuationMetricsCalculator.analyze_stock_valuation(stock, legacy_cape=True)
    diag = report["dcf_diagnostics"]
    # Do not convert a loss in the historical series into a flat-growth buy.
    usable = bool(fcf and fcf[0]["value"] > 0 and not diag.get("cycle_sensitive"))
    if diag["base_basis"] == "trailing four quarters" and any(
        r["value"] <= 0 for r in fcf[:4]
    ):
        usable = False
    dcf = (report.get("dcf_result") or {}) if usable else {}
    cape = report["cape_diagnostics"]
    shiller = (report.get("shiller_result") or {}).get("shiller_intrinsic_mid")
    band = report["valuation_range"] if dcf and shiller else {}
    return {
        **{k: inputs[k] for k in ("filed", "fiscal_end", "accession", "shares")},
        "annual_fcf": fcf[0]["value"] if fcf else None,
        "fcf_years": len(fcf),
        "dcf": dcf.get("dcf_value"),
        "dcf_low": dcf.get("dcf_lower"),
        "dcf_high": dcf.get("dcf_upper"),
        "cape_ratio": cape.get("observed_cape"),
        "cape_months": len(history),
        "cape_note": cape.get("reason"),
        "cape_value": shiller,
        "dual": band.get("valuation_mid"),
        "dual_low": band.get("valuation_lower"),
        "dual_high": band.get("valuation_upper"),
    }


def market_ranks(folder, days):
    """Prior 20 years, six-month reporting buffer. PE10 is a revised series."""
    with (folder / "sp.csv").open() as f:
        series = {
            month(r["Date"]): float(r["PE10"]) for r in csv.DictReader(f) if r["PE10"]
        }
    ranks = {}
    for m in {month(day) for day in days}:
        known = m - 6
        prior = [series[i] for i in range(known - 240, known) if i in series]
        if len(prior) != 240 or not series.get(known):
            raise ValueError(
                f"Missing historical PE10 at {known // 12}-{known % 12 + 1:02d}"
            )
        ranks[m] = sum(x <= series[known] for x in prior) / len(prior)
    return ranks


def build_panel(folder, start, end):
    forward, raw, signals = {}, {}, {}
    cpi = {
        month(k): v for k, v in json.loads((folder / "cpi.json").read_bytes()).items()
    }
    benchmark = read_series(folder, "SPY.US", "forward", end, start)
    all_days = sorted(benchmark)
    consecutive = list(zip(all_days[:-1], all_days[1:]))
    days = [d for d in all_days if d >= start]
    if (
        not days
        or (date.fromisoformat(days[0]) - date.fromisoformat(start)).days > 6
        or (date.fromisoformat(end) - date.fromisoformat(days[-1])).days > 6
    ):
        raise ValueError("Insufficient benchmark coverage")
    if any(
        (date.fromisoformat(b) - date.fromisoformat(a)).days > 7 for a, b in consecutive
    ):
        raise ValueError("Gap in benchmark prices")
    temp = read_series(folder, "US", "temp", end, start)
    ranks = market_ranks(folder, days)

    def week(d):
        return date.fromisoformat(d).isocalendar()[:2]

    weekly = {a for a, b in consecutive if week(a) != week(b) and a >= start}
    monthly = {a for a, b in consecutive if a[:7] != b[:7]}
    for day in sorted(weekly):
        t, s = temp[day]
        signals[day] = {
            "temperature": t,
            "sentiment": s,
            "rank": ranks[month(day)],
            "stocks": {},
        }
    for symbol in load_valuation_watchlist():
        adj = forward[symbol] = read_series(folder, symbol, "forward", end, all_days[0])
        prices = raw[symbol] = read_series(folder, symbol, "none", end, all_days[0])
        validate_adjustment(symbol, adj, prices)
        if not symbol.endswith(".US") or not prices:
            continue
        missing = [d for d in days if d >= min(prices) and d not in prices]
        if missing:
            raise ValueError(f"{symbol} missing prices {missing[:5]}")
        records = filings(folder, symbol)
        past = {}
        for day in sorted((monthly | weekly) & prices.keys()):
            price = prices[day][1]
            val = estimate(
                symbol, day, price, annual_inputs(symbol, records, day, cpi), past
            )
            if day in monthly and val.get("cape_ratio"):
                past[month(day)] = val["cape_ratio"]
            if day in weekly:
                signals[day]["stocks"][symbol] = dict(price=price, **val)
    return days, signals, forward, raw, benchmark
