"""Point-in-time SEC bridges for the V2.10 historical research candidate.

Use only the latest quarter's matching USD balance sheet. Every reconciliation
is exact in source dollars. No generic rule treats a missing debt tag as zero.
"""

import re
from copy import deepcopy
from datetime import date

from analysis.v27_balances import (
    CASH,
    CURRENT,
    NONCURRENT,
    SMCI_BANK,
    SMCI_LONG,
    SMCI_OTHER,
)
from harness.historical_valuation import ISSUERS
from harness.issuer_history import quarterly_facts

COMBINED_CASH = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
CURRENT_TOTAL = "LiabilitiesCurrent"
TOTAL = "Liabilities"
AP = "AccountsPayableCurrent"
ACCRUED = "AccruedLiabilitiesCurrent"
OTHER = "OtherLiabilitiesCurrent"
PAPER = "CommercialPaper"
SHORT = "ShortTermBorrowings"
LONG = "LongTermDebtNoncurrent"
BORROWINGS = (
    "DebtCurrent",
    "DebtAndCapitalLeaseObligations",
    "LongTermDebt",
    LONG,
    "LongTermDebtCurrent",
    NONCURRENT,
    CURRENT,
    PAPER,
    SHORT,
    "FinanceLeaseLiability",
    "FinanceLeaseLiabilityCurrent",
    "FinanceLeaseLiabilityNoncurrent",
    "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    "NotesPayable",
    "NotesPayableCurrent",
    "ConvertibleNotesPayable",
    "ConvertibleLongTermNotesPayable",
    SMCI_BANK,
    "LineOfCredit",
)


class _Mismatch(Exception):
    """Incomplete or ambiguous historical evidence. Do not fill the gap."""


class _Statement:
    def __init__(self, facts, accession, end, filed):
        self.facts = facts
        self.key = accession, end, filed
        self.end = end
        self.amounts = {}
        self.form = None

    def get(self, tag, *, start=None):
        for row in self.facts.get(tag, {}).get("units", {}).get("USD", []):
            if (row.get("accn"), row.get("end"), row.get("filed")) != self.key:
                continue
            value = row.get("val")
            form = row.get("form")
            if (
                row.get("start") != start
                or form not in ("10-K", "10-Q")
                or self.form not in (None, form)
                or type(value) is not int
                or value < 0
                or self.amounts.setdefault(tag, value) != value
            ):
                raise _Mismatch("ambiguous_" + tag)
            self.form = form
        return self.amounts.get(tag)

    def __call__(self, tag):
        value = self.get(tag)
        if value is None:
            raise _Mismatch("missing_" + tag)
        return value

    def total(self, *tags):
        return sum(self(t) for t in tags)

    def check(self, tag, amount):
        if self(tag) != amount:
            raise _Mismatch("unreconciled_" + tag)


def _anet(a):
    # Arista's face statements folded operating lease liabilities, then
    # noncurrent income taxes, into other liabilities. Do not count footnote
    # details a second time. Exclude marketable securities from cash.
    if any(a.get(tag) for tag in BORROWINGS):
        raise _Mismatch("unexpected_borrowing")
    a.check(
        CURRENT_TOTAL,
        a.total(AP, ACCRUED, "ContractWithCustomerLiabilityCurrent", OTHER)
        + (a.get("AccruedIncomeTaxesCurrent") or 0),
    )
    later = a.total(
        "ContractWithCustomerLiabilityNoncurrent", "OtherLiabilitiesNoncurrent"
    )
    if a.end < "2024-12-31":
        later += a("AccruedIncomeTaxesNoncurrent")
    if a.end < "2023-12-31":
        later += a("OperatingLeaseLiabilityNoncurrent")
        later += a.get("DeferredIncomeTaxLiabilitiesNet") or 0
    a.check(TOTAL, a(CURRENT_TOTAL) + later)
    return a(CASH), 0, "no_separate_borrowing_line"


def _wmb(a):
    # Williams changed the tagging of its primary cash line. Only accept
    # combined cash when the current-asset subtotal isolates that exact amount.
    cash = a.get(CASH)
    if cash is None:
        cash = a(COMBINED_CASH)
        if any(
            a.get(t)
            for t in (
                "RestrictedCash",
                "RestrictedCashCurrent",
                "RestrictedCashNoncurrent",
                "RestrictedCashAndCashEquivalents",
                "RestrictedCashAndCashEquivalentsAtCarryingValue",
            )
        ):
            raise _Mismatch("restricted_cash")
        assets = a.total(
            "ReceivablesNetCurrent",
            "InventoryNet",
            "DerivativeAssetsCurrent",
            "OtherAssetsCurrent",
        )
        assets += (
            a.get("AssetsOfDisposalGroupIncludingDiscontinuedOperationCurrent") or 0
        )
        a.check("AssetsCurrent", cash + assets)
    # Commercial paper is distinct from the current maturities line.
    paper = a.get(PAPER) or 0
    if a.get(SHORT):
        raise _Mismatch("unexpected_short_term_borrowing")
    other = a(OTHER if a.end >= "2024-12-31" else ACCRUED)
    if a.end >= "2022-12-31":
        other += a("DerivativeLiabilitiesCurrent")
    other += (
        a.get("LiabilitiesOfDisposalGroupIncludingDiscontinuedOperationCurrent") or 0
    )
    a.check(CURRENT_TOTAL, a.total(AP, CURRENT) + paper + other)
    a.check(
        "Assets",
        a.total(
            CURRENT_TOTAL,
            NONCURRENT,
            "DeferredTaxAndOtherLiabilitiesNoncurrent",
            "OtherLiabilitiesAndDeferredRevenueNoncurrent",
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        ),
    )
    return cash, a.total(CURRENT, NONCURRENT) + paper, "leases_and_commercial_paper"


def _googl(a):
    # These quarterly reports identify the aggregate *before* the debt
    # discount. Reconcile the carrying amount with the current lease portion
    # and reported long-term debt. Commercial paper is a separate facility.
    debt = a("LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
    debt -= a("DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet")
    current = a.get("LongTermDebtCurrent") or 0
    if debt != a.total(NONCURRENT, "FinanceLeaseLiabilityCurrent") + current:
        raise _Mismatch("unreconciled_debt_discount")
    if a.get(SHORT):
        raise _Mismatch("unexpected_short_term_borrowing")
    return a(CASH), debt + a(PAPER), "lease_inclusive_carrying_amount_plus_paper"


def _ceg(a):
    # Earlier Constellation filings presented payables and accruals separately.
    subtotal = a.get("AccountsPayableAndAccruedLiabilitiesCurrent")
    if subtotal is None:
        subtotal = a.total(AP, ACCRUED)
    short = a.get(SHORT)
    if short is None:
        a.check("LineOfCredit", 0)
        short = 0
    due = short + a(CURRENT)
    a.check(
        CURRENT_TOTAL,
        due
        + subtotal
        + a.total(
            "DerivativeLiabilitiesCurrent", "EnergyMarketingAccountsPayable", OTHER
        ),
    )
    a.check(TOTAL, a.total(CURRENT_TOTAL, LONG, "DeferredCreditsAndOtherLiabilities"))
    return a(CASH), due + a(LONG), "separate_payables_or_zero_credit_line"


def _smci(a):
    # Bank principal includes both maturities. Convertible notes are reported
    # separately under the earlier tag. Test against both liability totals.
    if a.get("ConvertibleLongTermNotesPayable"):
        raise _Mismatch("conflicting_note_scope")
    note = a.get("ConvertibleNotesPayable") or 0
    bank = a(SMCI_BANK)
    if bank < a(LONG):
        raise _Mismatch("invalid_bank_balance")
    a.check(CURRENT_TOTAL, bank - a(LONG) + a.total(*SMCI_OTHER))
    a.check(TOTAL, a.total(CURRENT_TOTAL, LONG, *SMCI_LONG) + note)
    return a(CASH), bank + note, "bank_debt_and_separate_convertibles"


# Each listed 10-Q/K explicitly specifies the restriction on the full proceeds
# of the acquisition notes. Only match the reviewed document, never infer a
# restricted amount from the mere existence of a financing cash flow.
COHR_NOTES = {
    ("0000820318-22-000004", "2021-12-31", "2022-02-09"),
    ("0000820318-22-000010", "2022-03-31", "2022-05-10"),
    ("0000820318-22-000019", "2022-06-30", "2022-08-29"),
}
COHR_ANNUAL = ("0000820318-23-000016", "2023-06-30", "2023-08-18")


def _cohr(a):
    if a.key in COHR_NOTES:
        restricted = a.get(
            "ProceedsFromIssuanceOfSeniorLongTermDebt", start="2021-07-01"
        )
        if restricted != 990_000_000 or a.get("RestrictedCash") not in (
            None,
            restricted,
        ):
            raise _Mismatch("unverified_restricted_note_proceeds")
        noncurrent = 0
        reason = "restricted_senior_note_proceeds"
    elif a.key == COHR_ANNUAL:
        # FY2023 accounting policies specify the total in thousands. Deduct
        # it once from the cash-flow statement, which includes both portions.
        a.check("RestrictedCash", 16_256_000)
        restricted = a("RestrictedCash")
        noncurrent = a("RestrictedCashNoncurrent")
        reason = "reported_total_restricted_cash"
    else:
        raise _Mismatch("no_exact_restricted_cash_split")
    combined = a(COMBINED_CASH)
    if not noncurrent <= restricted <= combined or a.get(SHORT):
        raise _Mismatch("unverified_cash_or_debt")
    a.check(
        "AssetsCurrent",
        combined
        - noncurrent
        + a.total(
            "AccountsReceivableNetCurrent",
            "InventoryNet",
            "PrepaidExpenseAndOtherAssetsCurrent",
            "PrepaidTaxes",
        ),
    )
    a.check("LongTermDebt", a.total("LongTermDebtCurrent", LONG))
    return combined - restricted, a("LongTermDebt"), reason


BRIDGES = {
    "ANET.US": (1596532, _anet),
    "WMB.US": (107263, _wmb),
    "GOOGL.US": (1652044, _googl),
    "CEG.US": (1868275, _ceg),
    "SMCI.US": (1375365, _smci),
    "COHR.US": (820318, _cohr),
}


def supplement(history, data):
    """Return an independent snapshot and a per-observation coverage record."""
    out = deepcopy(data)
    context = out["context"]
    symbol, day = out["symbol"], out["day"]
    base = {"symbol": symbol, "day": day, "status": "unavailable"}
    if context.get("net_debt") is not None:
        return out, {
            **base,
            "status": "retained",
            "reason": "prior_balance",
            "net_debt": context["net_debt"],
        }
    if symbol not in BRIDGES:
        return out, {**base, "reason": "no_reviewed_bridge"}
    if (
        not out["qs"]
        or not context.get("quarter_sources")
        or context.get("pending_8k")
        or context.get("verified_live")
    ):
        return out, {**base, "reason": "no_eligible_filing"}
    cik, bridge = BRIDGES[symbol]
    q, src = out["qs"][0], context["quarter_sources"][0]
    accession = src.get("accession")
    end, filed = q.get("end"), q.get("filed")
    if (
        not isinstance(accession, str)
        or not re.fullmatch(rf"{cik:010d}-\d{{2}}-\d{{6}}", accession)
        or not end
        or not filed
        or src.get("end") != end
        or src.get("filed") != filed
        or src.get("sec_filed") != filed
        or not date.fromisoformat(end)
        < date.fromisoformat(filed)
        < date.fromisoformat(day)
    ):
        return out, {**base, "reason": "unmatched_or_undisclosed_filing"}
    base.update(
        accession=accession,
        end=end,
        filed=filed,
        url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{accession}-index.htm",
    )
    facts = quarterly_facts(history.cache, ISSUERS[symbol], cik)
    statement = _Statement(facts, accession, end, filed)
    try:
        cash, debt, reason = bridge(statement)
    except _Mismatch as exc:
        return out, {**base, "reason": str(exc)}
    evidence = {
        **base,
        "status": "filled",
        "reason": reason,
        "form": statement.form,
        "amounts_usd": statement.amounts,
        "cash_usd": cash,
        "debt_usd": debt,
        "net_debt": (debt - cash) / 1e6,
    }
    if symbol == "COHR.US":
        folder = base["url"].rsplit("/", 1)[0]
        evidence["statement_url"] = f"{folder}/iivi-{end.replace('-', '')}.htm"
        evidence["restricted_cash_usd"] = statement(COMBINED_CASH) - cash
    context.update(
        net_debt=evidence["net_debt"],
        balance_basis="v210_reconciled_sec",
        balance_evidence=deepcopy(evidence),
    )
    return out, evidence
