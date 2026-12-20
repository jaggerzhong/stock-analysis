"""V2.10 USD instant facts, with no subsequent-period or aggregate fallback."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from analysis import v210_balances as b


def _sample(symbol):
    if symbol == "ANET.US":
        return {
            b.CASH: 90,
            b.AP: 10,
            b.ACCRUED: 15,
            b.OTHER: 10,
            "AccruedIncomeTaxesCurrent": 5,
            "ContractWithCustomerLiabilityCurrent": 30,
            "ContractWithCustomerLiabilityNoncurrent": 8,
            "OtherLiabilitiesNoncurrent": 2,
            b.CURRENT_TOTAL: 70,
            b.TOTAL: 80,
            "AvailableForSaleSecuritiesDebtSecuritiesCurrent": 500,
        }, -90
    if symbol == "WMB.US":
        return {
            b.COMBINED_CASH: 20,
            "AssetsCurrent": 80,
            "ReceivablesNetCurrent": 30,
            "InventoryNet": 10,
            "OtherAssetsCurrent": 15,
            "DerivativeAssetsCurrent": 5,
            b.CURRENT: 30,
            b.NONCURRENT: 150,
            b.PAPER: 5,
            b.OTHER: 10,
            "DerivativeLiabilitiesCurrent": 15,
            b.AP: 10,
            b.CURRENT_TOTAL: 70,
            "Assets": 320,
            "DeferredTaxAndOtherLiabilitiesNoncurrent": 10,
            "OtherLiabilitiesAndDeferredRevenueNoncurrent": 30,
            "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest": 60,
        }, 165
    if symbol == "GOOGL.US":
        return {
            b.CASH: 60,
            b.NONCURRENT: 100,
            b.PAPER: 12,
            "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities": 130,
            "DebtInstrumentUnamortizedDiscountPremiumAndDebtIssuanceCostsNet": 8,
            "LongTermDebtCurrent": 20,
            "FinanceLeaseLiabilityCurrent": 2,
        }, 74
    if symbol == "CEG.US":
        return {
            b.CASH: 80,
            b.CURRENT: 5,
            b.LONG: 120,
            b.SHORT: 15,
            b.AP: 10,
            b.ACCRUED: 15,
            b.OTHER: 5,
            "DerivativeLiabilitiesCurrent": 10,
            "EnergyMarketingAccountsPayable": 10,
            b.CURRENT_TOTAL: 70,
            b.TOTAL: 200,
            "DeferredCreditsAndOtherLiabilities": 10,
        }, 60
    return {
        b.CASH: 35,
        b.SMCI_BANK: 30,
        b.LONG: 25,
        "ConvertibleNotesPayable": 100,
        b.CURRENT_TOTAL: 45,
        b.TOTAL: 190,
        **dict.fromkeys((*b.SMCI_LONG, *b.SMCI_OTHER), 10),
    }, 95


def _inputs(path, symbol="ANET.US", *, amounts=None, edit=None):
    cik = b.BRIDGES[symbol][0]
    quarter = {"end": "2025-03-31", "filed": "2025-05-01"}
    acc = f"{cik:010d}-25-000010"
    data = {
        "symbol": symbol,
        "day": "2025-05-02",
        "qs": [quarter],
        "context": {
            "net_debt": None,
            "quarter_sources": [
                {**quarter, "accession": acc, "sec_filed": quarter["filed"]}
            ],
        },
    }
    if amounts is None:
        amounts = _sample(symbol)[0]
    facts = {}
    for tag, v in amounts.items():
        fact = {**quarter, "form": "10-Q", "accn": acc, "val": v * 1_000_000}
        rows = [fact]
        if edit:
            edit(tag, rows)
        facts[tag] = {"units": {"USD": rows}}
    (path / f"CIK{cik:010d}.json").write_text(
        json.dumps({"cik": cik, "facts": {"us-gaap": facts}})
    )
    return SimpleNamespace(cache=path), data


@pytest.mark.parametrize("symbol", sorted(b.BRIDGES.keys() - {"COHR.US"}))
def test_fills_only_the_matching_statement_and_preserves_original(tmp_path, symbol):
    h, data = _inputs(tmp_path, symbol)
    before = deepcopy(data)
    got, ev = b.supplement(h, data)
    assert before == data
    assert got["context"]["net_debt"] == ev["net_debt"] == _sample(symbol)[1]
    assert (ev["debt_usd"] - ev["cash_usd"]) / 1e6 == ev["net_debt"]
    assert ev["status"] == "filled"
    assert ev["accession"] == data["context"]["quarter_sources"][0]["accession"]
    assert ev["filed"] == data["qs"][0]["filed"]
    assert ev["accession"] in ev["url"]
    assert b.supplement(h, got)[0] == got
    ev["amounts_usd"].clear()
    assert got["context"]["balance_evidence"]["amounts_usd"]


@pytest.mark.parametrize("key", [*sorted(b.COHR_NOTES), b.COHR_ANNUAL])
def test_cohr_accepts_only_reviewed_precise_restrictions(key):
    acc, end, filed = key
    annual = key == b.COHR_ANNUAL
    noncurrent = 4_233_000 if annual else 0
    total = 1_500_000_000
    amounts = {
        b.COMBINED_CASH: total,
        "AssetsCurrent": total + 400 - noncurrent,
        "AccountsReceivableNetCurrent": 100,
        "InventoryNet": 100,
        "PrepaidExpenseAndOtherAssetsCurrent": 100,
        "PrepaidTaxes": 100,
        "LongTermDebt": 900,
        "LongTermDebtCurrent": 100,
        b.LONG: 800,
    }
    if annual:
        tag = "RestrictedCash"
        amounts["RestrictedCashNoncurrent"] = noncurrent
        amounts[tag] = 16_256_000
    else:
        tag = "ProceedsFromIssuanceOfSeniorLongTermDebt"
        amounts[tag] = 990_000_000
    facts = {}
    for name, amount in amounts.items():
        row = {
            "accn": acc,
            "end": end,
            "filed": filed,
            "form": "10-K" if end.endswith("06-30") else "10-Q",
            "val": amount,
        }
        if name == "ProceedsFromIssuanceOfSeniorLongTermDebt":
            row["start"] = "2021-07-01"
        facts[name] = {"units": {"USD": [row]}}
    cash, debt, _ = b._cohr(b._Statement(facts, *key))
    assert debt == 900 and cash == total - amounts[tag]
    facts[tag]["units"]["USD"][0]["val"] -= 1
    with pytest.raises(b._Mismatch):
        b._cohr(b._Statement(facts, *key))
    with pytest.raises(b._Mismatch, match="no_exact_restricted_cash_split"):
        b._cohr(b._Statement(facts, "0000820318-23-000029", "2023-09-30", "2023-11-07"))


@pytest.mark.parametrize(
    "symbol,changes",
    [
        ("ANET.US", {"LongTermDebtCurrent": 1}),
        ("ANET.US", {b.CURRENT_TOTAL: 60, b.TOTAL: 70}),
        ("ANET.US", {b.TOTAL: 81}),
        ("WMB.US", {"AssetsCurrent": 81}),
        ("WMB.US", {"RestrictedCash": 2}),
        ("WMB.US", {b.PAPER: 0}),
        ("GOOGL.US", {"FinanceLeaseLiabilityCurrent": 3}),
        ("CEG.US", {"EnergyMarketingAccountsPayable": 11}),
        ("SMCI.US", {"ConvertibleNotesPayable": 101}),
    ],
)
def test_no_reconciliation_no_bridge(tmp_path, symbol, changes):
    h, data = _inputs(tmp_path, symbol, amounts={**_sample(symbol)[0], **changes})
    got, ev = b.supplement(h, data)
    assert got == data
    assert ev["status"] == "unavailable"


@pytest.mark.parametrize(
    "attributes",
    [
        {"accn": "0001596532-25-000022"},
        {"end": "2024-12-31"},
        {"filed": "2025-05-03"},
        {"form": "8-K"},
        {"start": "2025-01-01"},
        {"val": -1},
        {"val": 1.5},
    ],
)
def test_rejects_unsupported_or_late_facts(tmp_path, attributes):
    def edit(tag, rows):
        if tag == b.CASH:
            rows[0].update(attributes)

    h, data = _inputs(tmp_path, edit=edit)
    got, ev = b.supplement(h, data)
    assert got == data and ev["status"] == "unavailable"


def test_conflicting_instant_and_accession_date_guard(tmp_path):
    def edit(tag, rows):
        if tag == b.CASH:
            rows.append({**rows[0], "val": 1})

    h, data = _inputs(tmp_path, edit=edit)
    assert b.supplement(h, data)[1]["reason"] == "ambiguous_" + b.CASH
    h, data = _inputs(tmp_path)
    data["day"] = "2025-05-01"
    assert b.supplement(h, data)[0] == data
    data["day"] = "2025-05-02"
    data["context"]["quarter_sources"][0]["sec_filed"] = "2025-05-02"
    assert b.supplement(h, data)[0] == data
    data["context"]["quarter_sources"][0]["sec_filed"] = "2025-05-01"
    data["context"]["pending_8k"] = "2025-05-01"
    assert b.supplement(h, data)[0] == data
