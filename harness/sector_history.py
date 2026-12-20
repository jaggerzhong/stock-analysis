"""Build monthly US equity observations from a frozen harness.watchlist_history cache.

No network or live valuation reads. Annual facts use filing-date availability.
Forward returns are labels for evaluation and must never enter model features.
"""

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from harness.historical_valuation import (
    FIELDS,
    ISSUERS,
    annual_window,
    filings,
    month,
    read_series,
    split_factor,
    validate_adjustment,
)
from harness.issuer_history import CONTINUING_CFO, PRODUCTIVE_CAPEX, operating_facts
from harness.valuation_history import write_json
from watchlist_utils import load_valuation_disabled_symbols, load_watchlist_full

# Prefer consolidated revenue over a subset from contracts with customers.
REVENUE_TAGS = (
    "Revenues",
    "RegulatedAndUnregulatedOperatingRevenue",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
HORIZONS = (1, 2, 3)
DIVIDENDS = "CommonStockDividendsPerShareDeclared"
CFO, CONTINUING, CAPEX, PRODUCTIVE = (
    FIELDS[key][0] for key in ("cfo", "continuing", "capex", "productive")
)
CASH_TAGS = (CFO, CONTINUING, CAPEX, PRODUCTIVE)

# Manual transcriptions of the consolidated cash flow and diluted EPS tables.
# Each vector is specific to ONE 10-K, most recent fiscal year first, followed
# by that filing's own comparative columns. Never backfill a different filing.
# NVIDIA's purchases of property, equipment and intangibles, USD millions.
NVDA_CAPEX = {
    "0001045810-13-000008": ("nvda-2013x10k.htm", [183.309, 138.735, 97.890]),
    "0001045810-14-000030": ("nvda-2014x10k.htm", [255.186, 183.309, 138.735]),
    "0001045810-15-000036": ("nvda-2015x10k.htm", [122.381, 255.186, 183.309]),
    "0001045810-16-000205": ("nvda-2016x10k.htm", [86, 122, 255]),
    "0001045810-17-000027": ("nvda-2017x10k.htm", [176, 86, 122]),
    "0001045810-18-000010": ("nvda-2018x10k.htm", [593, 176, 86]),
    "0001045810-19-000023": ("nvda-2019x10k.htm", [600, 593, 176]),
    "0001045810-20-000010": ("nvda-2020x10k.htm", [489, 600, 593]),
    "0001045810-21-000010": ("nvda-20210131.htm", [1128, 489, 600]),
    "0001045810-22-000036": ("nvda-20220130.htm", [976, 1128, 489]),
    "0001045810-23-000017": ("nvda-20230129.htm", [1833, 976, 1128]),
}
NVDA_PERIOD_ENDS = {
    "2011-01-30",
    "2012-01-29",
    "2013-01-27",
    "2014-01-26",
    "2015-01-25",
    "2016-01-31",
    "2017-01-29",
    "2018-01-28",
    "2019-01-27",
    "2020-01-26",
    "2021-01-31",
    "2022-01-30",
    "2023-01-29",
}

# Class A assumes conversion of B, so adding B again double counts it.
# Each pair is (diluted class A, diluted class C) in the 10-K's own units.
GOOGL_DILUTED = {
    "0001652044-16-000012": ("goog10-k2015.htm", [(343780, 349150), (342377, 344693)]),
    "0001652044-17-000008": (
        "goog10-kq42016.htm",
        [(345131, 353575), (343780, 349150), (342377, 344693)],
    ),
    "0001652044-18-000007": (
        "goog10-kq42017.htm",
        [(345942, 357642), (345131, 353575), (343780, 349150)],
    ),
    "0001652044-19-000004": (
        "goog10-kq42018.htm",
        [(346101, 357184), (345942, 357642), (345131, 353575)],
    ),
    "0001652044-20-000008": (
        "goog10-k2019.htm",
        [(346342, 352214), (346101, 357184), (345942, 357642)],
    ),
    "0001652044-21-000010": (
        "goog-20201231.htm",
        [(346084, 340944), (346342, 352214), (346101, 357184)],
    ),
    "0001652044-22-000019": (
        "goog-20211231.htm",
        [(345755, 331919), (346084, 340944), (346342, 352214)],
    ),
    "0001652044-23-000016": (
        "goog-20221231.htm",
        [(6881, 6278), (6915, 6638), (6922, 6819)],
    ),
    "0001652044-24-000022": (
        "goog-20231231.htm",
        [(6799, 5923), (6881, 6278), (6915, 6638)],
    ),
}


def _supplement(symbol, row, cash_flows):
    accession = row["accession"]
    year = int(row["end"][:4])
    if symbol == "NVDA.US" and accession in NVDA_CAPEX and row["fcf"] is None:
        document, amounts = NVDA_CAPEX[accession]
        index = int(row["filed"][:4]) - year
        if (
            not 0 <= index < len(amounts)
            or len(cash_flows) != 1
            or row["end"] not in NVDA_PERIOD_ENDS
            or row.get("capex") is not None
        ):
            return
        row["cfo"] = next(iter(cash_flows))
        row["capex"] = round(amounts[index] * 1_000_000)
        row["fcf"] = row["cfo"] - row["capex"]
    elif symbol == "GOOGL.US" and accession in GOOGL_DILUTED and row["shares"] is None:
        document, amounts = GOOGL_DILUTED[accession]
        index = int(row["filed"][:4]) - 1 - year
        if not 0 <= index < len(amounts):
            return
        units = 1_000_000 if row["filed"] >= "2023-01-01" else 1_000
        row["shares"] = sum(amounts[index]) * units
        if row["eps"] is None:
            # GOOGL is Class A. Class C had a separate payment in 2015.
            row["eps"] = {2014: 20.57, 2015: 22.84, 2016: 27.85, 2017: 18.00}.get(year)
    else:
        return
    cik = int(accession.split("-")[0])
    row["supplement_url"] = (
        f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"
    )


def _cash_components(symbol, row, options):
    """Keep the source amounts. Never infer capex by subtracting FCF from CFO."""

    def reported(tag):
        items = options[tag]
        return next(iter(items)) if len(items) == 1 else (None, None)

    start, cfo = reported(CFO)
    if cfo is None and symbol in CONTINUING_CFO:
        start, cfo = reported(CONTINUING)
    capex_start, capex = reported(CAPEX)
    if capex is None and symbol in PRODUCTIVE_CAPEX:
        capex_start, capex = reported(PRODUCTIVE)
    if capex is not None and (capex < 0 or (start and capex_start != start)):
        capex = None
    row.update(cfo=cfo, capex=capex)
    if cfo is None or capex is None:
        row["fcf"] = None
    elif row["fcf"] != cfo - capex:
        raise ValueError(
            f"Cash flows do not reconcile for {symbol} {row['accession']} {row['end']}"
        )


def annual_records(folder, symbol):
    """Attach sales and operating income to the same SEC filing and fiscal end."""
    records = filings(folder, symbol)
    values = defaultdict(lambda: defaultdict(set))
    for cik in ISSUERS[symbol]["ciks"]:
        data = json.loads((folder / f"CIK{cik:010d}.json").read_bytes())
        facts = operating_facts(symbol, data["facts"].get("us-gaap", {}))
        for tag in (*REVENUE_TAGS, "OperatingIncomeLoss", DIVIDENDS, *CASH_TAGS):
            unit = "USD/shares" if tag == DIVIDENDS else "USD"
            for r in facts.get(tag, {}).get("units", {}).get(unit, []):
                if r["form"] not in ("10-K", "10-K/A") or not r.get("start"):
                    continue
                duration = (
                    date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])
                ).days
                if 345 <= duration <= 380 and math.isfinite(r["val"]):
                    value = (r["start"], r["val"]) if tag in CASH_TAGS else r["val"]
                    values[r["filed"], r["end"], r["accn"]][tag].add(value)
    for row in records:
        options = values[row["filed"], row["end"], row["accession"]]
        tag = next((t for t in REVENUE_TAGS if t in options), None)
        row["revenue_tag"] = tag
        row["revenue"] = (
            next(iter(options[tag])) if tag and len(options[tag]) == 1 else None
        )
        income = options["OperatingIncomeLoss"]
        row["operating_income"] = next(iter(income)) if len(income) == 1 else None
        if symbol == "DUK.US":
            dividends = options[DIVIDENDS]
            row["dps"] = next(iter(dividends)) if len(dividends) == 1 else None
        _cash_components(symbol, row, options)
        _supplement(symbol, row, {row["cfo"]} if row["cfo"] is not None else set())
    return records


def annual_years(symbol, records, day):
    """Split-adjust the diluted EPS and shares as reported by each vintage."""
    years = []
    for r in reversed(annual_window(records, day)):
        factor = split_factor(symbol, r["filed"], day)
        years.append(
            {
                **r,
                "year": int(r["end"][:4]),
                "split_factor": factor,
                "eps": r["eps"] / factor if r["eps"] is not None else None,
                "shares": r["shares"] * factor if (r["shares"] or 0) > 0 else None,
            }
        )
        if r.get("dps") is not None:
            years[-1]["dps"] = r["dps"] / factor
    return years


def month_ends(benchmark, start, end):
    """Use the last SPY session of each completed calendar month."""
    sessions = sorted(d for d in benchmark if start <= d <= end)
    days = list(map(date.fromisoformat, sessions))
    if (
        not days
        or (days[0] - date.fromisoformat(start)).days > 7
        or (date.fromisoformat(end) - days[-1]).days > 7
        or any((days[i] - days[i - 1]).days > 7 for i in range(1, len(days)))
    ):
        raise ValueError("Insufficient SPY session coverage")
    cutoff = month((date.fromisoformat(end) + timedelta(days=1)).isoformat())
    return {month(day): day for day in sessions if month(day) < cutoff}


def outcome(series, entry, target):
    if entry not in series or target not in series:
        return None
    return series[target][1] / series[entry][0] - 1


def _observations(folder, symbol, sector, start, end, dates, benchmark, gaps):
    prices = read_series(folder, symbol, "none", end, start)
    adjusted = read_series(folder, symbol, "forward", end, start)
    validate_adjustment(symbol, adjusted, prices)
    records = annual_records(folder, symbol)
    sessions = sorted(benchmark)
    following = {prev: sessions[i] for i, prev in enumerate(sessions[:-1], 1)}
    rows = []
    for m, day in dates.items():
        if day not in prices:
            gaps["无当月收盘行情"] += 1
            continue
        years = annual_years(symbol, records, day)
        if not years:
            gaps["无已披露且未过期的年度财报"] += 1
            continue
        targets = {str(n): dates.get(m + 12 * n) for n in HORIZONS}
        entry = following.get(day)
        rows.append(
            {
                "symbol": symbol,
                "sector": sector,
                "day": day,
                "price": prices[day][1],
                "entry_day": entry,
                "years": years,
                "target_dates": targets,
                "returns": {
                    key: outcome(adjusted, entry, target)
                    for key, target in targets.items()
                },
                "benchmark": {
                    key: outcome(benchmark, entry, target)
                    for key, target in targets.items()
                },
            }
        )
    return rows


def build_panel(folder, start="2016-01-01", end="2026-12-17"):
    """Cover the current watchlist, explaining exclusions and missing months."""
    folder = Path(folder)
    benchmark = read_series(folder, "SPY.US", "forward", end, start)
    dates = month_ends(benchmark, start, end)
    rows, coverage = [], []
    disabled = load_valuation_disabled_symbols()
    for stock in load_watchlist_full()["watchlist"]:
        symbol, sector = stock["symbol"], stock.get("sector")
        issuer = ISSUERS.get(symbol, {})
        reason = issuer.get("exclude_facts")
        if symbol in disabled:
            reason = "行情观察项，停用公司估值"
        elif not issuer.get("ciks") and not reason:
            reason = "缺少已验证的 SEC 发行人映射"
        sample = []
        gaps = Counter()
        if not reason:
            try:
                sample = _observations(
                    folder, symbol, sector, start, end, dates, benchmark, gaps
                )
            except (FileNotFoundError, ValueError) as exc:
                reason = str(exc)
            if not sample and not reason:
                reason = "，".join(gaps) or "缺少完整月末"
        rows.extend(sample)
        coverage.append(
            {
                "symbol": symbol,
                "sector": sector,
                "rows": len(sample),
                "first": sample[0]["day"] if sample else None,
                "last": sample[-1]["day"] if sample else None,
                "reason": reason,
                "gaps": dict(gaps),
                "missing_latest": {
                    k: sum(r["years"][-1].get(k) is None for r in sample)
                    for k in (
                        "revenue",
                        "operating_income",
                        "eps",
                        "fcf",
                        "shares",
                        "cfo",
                        "capex",
                    )
                },
                "outcomes": {
                    str(n): sum(r["returns"][str(n)] is not None for r in sample)
                    for n in HORIZONS
                },
            }
        )
    return {
        "start": start,
        "end": end,
        "months": list(dates.values()),
        "coverage": coverage,
        "rows": sorted(rows, key=lambda r: (r["day"], r["symbol"])),
        "method": {
            "universe": "Current watchlist, subject to selection and survivorship bias",
            "price": "USD unadjusted close on completed SPY month end",
            "years": "USD annual 10-K/10-K/A, filed before day, up to ten consecutive years, fiscal end year",
            "cash": "USD cash from operations less nonnegative cash capital expenditure, same filing and fiscal period",
            "shares": "Diluted weighted average shares and EPS split-adjusted from filing date to observation",
            "dps": "DUK common dividends declared per share, split-adjusted, not cash paid",
            "labels": "Adjusted next SPY session open to 12/24/36-month month-end close, cumulative decimal returns before costs",
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).parent / "data/sector-study/panel.json",
    )
    parser.add_argument("--start", default="2016-01-01")
    parser.add_argument("--end", default="2026-12-17")
    args = parser.parse_args()
    panel = build_panel(args.cache, args.start, args.end)
    write_json(args.output, panel)
    print(len(panel["rows"]), "observations across", len(panel["months"]), "months")
    for item in panel["coverage"]:
        print(item["symbol"], item["rows"], item["reason"] or item["missing_latest"])
