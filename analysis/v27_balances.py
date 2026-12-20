"""Issuer-specific bridges for historical net debt gaps. All raw tags are USD."""

import re
from copy import deepcopy
from datetime import date

from harness.issuer_history import quarterly_facts

# Restrict the bridge to the reviewed legal entities, including Broadcom's
# post-redomiciliation CIK only. Similar XBRL labels can have different scopes.
CIKS = {"AVGO.US": 1730168, "CEG.US": 1868275, "SMCI.US": 1375365}
CASH = "CashAndCashEquivalentsAtCarryingValue"
CURRENT = "LongTermDebtAndCapitalLeaseObligationsCurrent"
NONCURRENT = "LongTermDebtAndCapitalLeaseObligations"
AVGO_OTHER = ("AccountsPayableCurrent", "EmployeeRelatedLiabilitiesCurrent")
CEG_OTHER = (
    "AccountsPayableAndAccruedLiabilitiesCurrent",
    "DerivativeLiabilitiesCurrent",
    "EnergyMarketingAccountsPayable",
)
SMCI_OTHER = (
    "AccountsPayableCurrent",
    "AccruedLiabilitiesCurrent",
    "AccruedIncomeTaxesCurrent",
    "ContractWithCustomerLiabilityCurrent",
)
SMCI_LONG = ("OtherLiabilitiesNoncurrent", "ContractWithCustomerLiabilityNoncurrent")
SMCI_BANK = "DebtLongtermAndShorttermCombinedAmount"
SMCI_NOTE = "ConvertibleLongTermNotesPayable"


def _bridge(symbol, facts, accession, end, filed):
    """Verify both sides of the current and noncurrent liability subtotals."""
    tags = (CASH, "Liabilities", "LiabilitiesCurrent")
    if symbol == "AVGO.US":
        other, long, deferred = AVGO_OTHER, NONCURRENT, "OtherLiabilitiesNoncurrent"
        tags += (CURRENT, "DebtCurrent", "CommercialPaper", "ShortTermBorrowings")
    elif symbol == "SMCI.US":
        other, long, deferred = SMCI_OTHER, SMCI_NOTE, SMCI_BANK
        tags += SMCI_LONG
    else:
        other, long, deferred = (
            CEG_OTHER,
            "LongTermDebtNoncurrent",
            "DeferredCreditsAndOtherLiabilities",
        )
        tags += (CURRENT, "ShortTermBorrowings")
    if symbol != "SMCI.US":
        tags += ("OtherLiabilitiesCurrent",)
    amounts = {}
    forms = set()
    for tag in (*tags, *other, long, deferred):
        for x in facts.get(tag, {}).get("units", {}).get("USD", []):
            if (x.get("accn"), x.get("end"), x.get("filed")) != (accession, end, filed):
                continue
            value = x.get("val")
            if (
                x.get("start")
                or x.get("form") not in ("10-K", "10-Q")
                or type(value) is not int
                or value < 0
                or amounts.setdefault(tag, value) != value
            ):
                return None
            forms.add(x["form"])
    if len(forms) != 1:
        return None
    if symbol == "SMCI.US":
        # In these filings the combined amount covers bank facilities only.
        # Include the separate convertible line only if both the current and
        # noncurrent bank residuals reconcile exactly to the reported total.
        if not all(k in amounts for k in (*tags, *other, long, deferred)):
            return None
        due = amounts["LiabilitiesCurrent"] - sum(amounts[k] for k in SMCI_OTHER)
        later = (
            amounts["Liabilities"]
            - amounts["LiabilitiesCurrent"]
            - sum(amounts[k] for k in SMCI_LONG)
            - amounts[SMCI_NOTE]
        )
        if min(due, later) < 0 or due + later != amounts[SMCI_BANK]:
            return None
        return {
            "net_debt": (amounts[SMCI_BANK] + amounts[SMCI_NOTE] - amounts[CASH]) / 1e6,
            "debt_fields": [SMCI_BANK, SMCI_NOTE],
            "cash_field": CASH,
            "amounts_usd": amounts,
            "form": forms.pop(),
        }
    if symbol == "AVGO.US":
        # DebtCurrent already includes commercial paper and current maturities.
        # Filings without it must reconcile the entire current balance
        # with an explicit current-maturities line and no extra borrowing.
        debt = ("DebtCurrent",) if "DebtCurrent" in amounts else (CURRENT,)
        if debt == (CURRENT,) and any(
            amounts.get(k) for k in ("CommercialPaper", "ShortTermBorrowings")
        ):
            return None
        if "DebtCurrent" in amounts and any(
            amounts.get(k, 0) > amounts["DebtCurrent"]
            for k in ("CommercialPaper", "ShortTermBorrowings", CURRENT)
        ):
            return None
    else:
        # Require an explicit short-term balance, including an explicit zero.
        debt = (CURRENT, "ShortTermBorrowings")
    try:
        due = sum(amounts[k] for k in debt)
        if (
            due + sum(amounts[k] for k in (*other, "OtherLiabilitiesCurrent"))
            != amounts["LiabilitiesCurrent"]
            or amounts["LiabilitiesCurrent"] + amounts[long] + amounts[deferred]
            != amounts["Liabilities"]
        ):
            return None
        return {
            "net_debt": (due + amounts[long] - amounts[CASH]) / 1e6,
            "debt_fields": [*debt, long],
            "cash_field": CASH,
            "amounts_usd": amounts,
            "form": forms.pop(),
        }
    except KeyError:
        return None


def supplement(history, data):
    """Copy a History.inputs result and fill only a reconciled same-filing gap."""
    result = deepcopy(data)
    ctx = result["context"]
    sources = ctx.get("quarter_sources")
    symbol = data["symbol"]
    cik = CIKS.get(symbol)
    if (
        not cik
        or not result["qs"]
        or not sources
        or ctx.get("net_debt") is not None
        or ctx.get("pending_8k")
        or ctx.get("verified_live")
    ):
        return result
    q, source = result["qs"][0], sources[0]
    end, filed, day = q.get("end"), q.get("filed"), result["day"]
    accession = source.get("accession")
    if (
        not isinstance(accession, str)
        or not re.fullmatch(rf"{cik:010d}-\d{{2}}-\d{{6}}", accession)
        or not end
        or not filed
        or end != source.get("end")
        or filed != source.get("filed")
        or filed != source.get("sec_filed")
        or not date.fromisoformat(end)
        < date.fromisoformat(filed)
        < date.fromisoformat(day)
    ):
        return result
    facts = quarterly_facts(history.cache, {}, cik)
    evidence = _bridge(symbol, facts, accession, end, filed)
    if evidence:
        ctx.update(
            net_debt=evidence["net_debt"],
            balance_basis="v27_reconciled_sec_liabilities",
            balance_evidence={
                **evidence,
                "accession": accession,
                "end": end,
                "filed": filed,
                "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
            },
        )
    return result
