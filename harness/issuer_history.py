"""Issuer-specific adaptations for as-filed SEC data, without mutating the cache."""

import json
import math
from collections import defaultdict

# Micron FY2016 10-K, cash flow statement (0000723125-16-000269).
CONTINUING_CFO = ("AAPL.US", "MSFT.US", "MU.US")
PRODUCTIVE_CAPEX = ("AAPL.US", "NVDA.US", "ANET.US")
INCOME = "OperatingIncomeLoss"
SALES = ("SalesRevenueNet", "RevenueFromContractWithCustomerExcludingAssessedTax")
COSTS = (
    "CostOfRevenue",
    "ResearchAndDevelopmentExpense",
    "SellingGeneralAndAdministrativeExpense",
)
COHR = (
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "InterestExpenseOperating",
    "OtherOperatingIncomeExpenseNet",
)


def _key(row):
    return tuple(row.get(k) for k in ("accn", "filed", "form", "fp", "start", "end"))


def _usd(facts, tag):
    return facts.get(tag, {}).get("units", {}).get("USD", [])


def operating_facts(symbol, facts):
    """Fill only missing operating subtotals within one statement and period."""
    if symbol not in ("ETN.US", "COHR.US"):
        return facts
    inputs = (*SALES, *COSTS) if symbol == "ETN.US" else COHR
    groups = defaultdict(lambda: defaultdict(set))
    rows = {}
    for tag in (*inputs, INCOME):
        for row in _usd(facts, tag):
            if not row.get("start") or row["form"] not in (
                "10-K",
                "10-Q",
                "10-K/A",
                "10-Q/A",
            ):
                continue
            key = _key(row)
            rows[key] = row
            groups[key][tag].add(row["val"])
    extra = []
    for key, data in groups.items():
        if INCOME in data:
            continue
        values = {k: next(iter(v)) for k, v in data.items() if len(v) == 1}
        if symbol == "ETN.US":
            sales = next((t for t in SALES if t in data), None)
            tags = (sales, *COSTS)
            signs = (1, -1, -1, -1)
        else:
            # COHR discloses pretax profit, interest expense and net other income.
            tags, signs = COHR, (1, 1, -1)
        if all(
            type(values.get(k)) in (int, float) and math.isfinite(values[k])
            for k in tags
        ):
            total = sum(sign * values[tag] for sign, tag in zip(signs, tags))
            extra.append(dict(rows[key], val=total, derived_from=tags))
    result = dict(facts)
    if symbol == "ETN.US" and "Revenues" in facts:
        # Early Eaton filings also tagged a zero Revenues alongside positive net sales.
        result["Revenues"] = _with_usd(
            facts["Revenues"],
            [
                r
                for r in _usd(facts, "Revenues")
                if r["val"] != 0
                or not any(v > 0 for v in groups.get(_key(r), {}).get(SALES[0], ()))
            ],
        )
    result[INCOME] = _with_usd(facts.get(INCOME, {}), [*_usd(facts, INCOME), *extra])
    return result


def _with_usd(tag, rows):
    return dict(tag, units={**tag.get("units", {}), "USD": rows})


def quarterly_facts(cache, issuer, cik):
    """Use only the individually reviewed accession from a co-filer's feed."""
    path = cache / f"CIK{cik:010d}.json"
    payload = json.loads(path.read_bytes())
    if int(payload["cik"]) != cik:
        raise ValueError(f"Wrong CIK in {path}")
    facts = payload["facts"].get("us-gaap", {})
    for accn, source in issuer.get("cofiled_quarters", {}).items():
        path = cache / f"CIK{source:010d}.json"
        if not accn.startswith(f"{cik:010d}-") or not path.is_file():
            continue
        # Prefer the original feed if SEC has subsequently corrected its index.
        if any(r["accn"] == accn for r in _usd(facts, "Revenues")):
            continue
        doc = json.loads(path.read_bytes())
        if int(doc["cik"]) != source:
            raise ValueError(f"Wrong CIK in {path}")
        for tag, body in doc["facts"].get("us-gaap", {}).items():
            for unit, rows in body.get("units", {}).items():
                matches = [r for r in rows if r["form"] == "10-Q" and r["accn"] == accn]
                if matches:
                    facts.setdefault(tag, {"units": {}})["units"].setdefault(
                        unit, []
                    ).extend(matches)
    return facts
