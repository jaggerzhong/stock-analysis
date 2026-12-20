"""Point-in-time repairs for the V2 historical challenger only."""

import json
from collections import defaultdict

from analysis.forward_earnings import REF
from harness.historical_valuation import ISSUERS
from harness.issuer_history import quarterly_facts

CALENDAR = json.loads((REF / "v2-earnings.json").read_bytes())
CALENDAR_END = "2026-12-18"
DEBT_FIELDS = (
    "DebtAndCapitalLeaseObligations",
    "DebtCurrent",
    "LongTermDebtAndCapitalLeaseObligations",
    "CashAndCashEquivalentsAtCarryingValue",
)


def lease_balances(cache, symbol):
    facts_by_key = defaultdict(lambda: defaultdict(set))
    for cik in ISSUERS[symbol]["ciks"]:
        facts = quarterly_facts(cache, ISSUERS[symbol], cik)
        for k in DEBT_FIELDS:
            for x in facts.get(k, {}).get("units", {}).get("USD", []):
                facts_by_key[(x["accn"], x["end"], x["filed"])][k].add(x["val"])
    return reconciled(facts_by_key)


def reconciled(facts_by_key):
    results = {}
    for key, values in facts_by_key.items():
        if any(len(values.get(k, ())) != 1 for k in DEBT_FIELDS):
            continue
        total, current, long, cash = (next(iter(values[k])) for k in DEBT_FIELDS)
        if total == current + long and min(total, current, long, cash) >= 0:
            results[key] = (total - cash) / 1e6
    return results


def pending(symbol, day, quarter):
    if symbol not in CALENDAR or day > CALENDAR_END:
        raise ValueError(
            "Refresh SEC item 2.02 coverage before extending the experiment"
        )
    filed = max(quarter["filed"], quarter.get("sec_filed") or "")
    return max((d for d in CALENDAR[symbol] if filed < d < day), default=None)


def supplement(data, balances):
    """Mutate only the new research snapshot. V1 uses the original vintage."""
    s, day, qs, ctx = (data[k] for k in ("symbol", "day", "qs", "context"))
    if not qs:
        return data
    source = ctx["quarter_sources"][0]
    wait = pending(s, day, source)
    if wait:
        ctx["pending_8k"] = wait
        data["qs"] = []
        return data
    if s == "MU.US":
        key = source["accession"], source["end"], source["sec_filed"]
        ctx["net_debt"] = balances.get(key)
        ctx["balance_basis"] = "debt_including_capital_leases"
    if s == "SNDK.US" and qs[0]["end"] == "2025-06-27" and day > "2025-08-14":
        if ctx.get("net_debt") is None:
            ctx["net_debt"] = 20 + 1829 - 1481
            ctx["balance_basis"] = "2025-08-14 issuer release"
        # 2025-03-07 initial six-month filing less Q2, in USD millions.
        # The first available quarter was inside the former parent.
        if [q["end"] for q in qs] == ["2025-06-27", "2025-03-28", "2024-12-27"]:
            if (qs[-1]["revenue"], qs[-1]["operating"]) != (1876, 195):
                raise ValueError("Conflicting carve-out quarter")
            prior = {
                "end": "2024-09-27",
                "filed": "2025-03-07",
                "revenue": 3759 - 1876,
                "operating": 486 - 195,
                "prior_revenue": 3198 - 1665,
                "prior_operating": -732 - (-245),
                "fcf": None,
            }
            qs.append(prior)
            ctx["quarter_sources"].append(
                {
                    "end": prior["end"],
                    "filed": prior["filed"],
                    "accession": "0002023554-25-000004",
                    "source": "https://www.sec.gov/Archives/edgar/data/2023554/000202355425000004/sndk-20241227.htm",
                    "basis": "carve-out H1 minus Q2",
                }
            )
    return data
