"""Same-accession debt checks using a synthetic frozen companyfacts directory."""

import json
from types import SimpleNamespace

import pytest

from analysis.v27_balances import CASH, CIKS, CURRENT, NONCURRENT, supplement


def example(path, symbol="AVGO.US", change=None):
    cik = CIKS[symbol]
    acc = f"{cik:010d}-25-000019"
    q = {"end": "2025-03-31", "filed": "2025-05-01"}
    data = {
        "day": "2025-05-02",
        "qs": [q],
        "symbol": symbol,
        "context": {
            "net_debt": None,
            "quarter_sources": [{**q, "accession": acc, "sec_filed": q["filed"]}],
        },
    }
    values = {
        CASH: 100,
        "LiabilitiesCurrent": 50,
        "Liabilities": 160,
        "OtherLiabilitiesCurrent": 10,
    }
    if symbol == "AVGO.US":
        values.update(
            {
                "AccountsPayableCurrent": 10,
                "EmployeeRelatedLiabilitiesCurrent": 5,
                "DebtCurrent": 25,
                "CommercialPaper": 12,
                NONCURRENT: 70,
                "OtherLiabilitiesNoncurrent": 40,
            }
        )
    elif symbol == "SMCI.US":
        values.pop("OtherLiabilitiesCurrent")
        values.update(
            {
                "AccountsPayableCurrent": 10,
                "AccruedLiabilitiesCurrent": 5,
                "AccruedIncomeTaxesCurrent": 5,
                "ContractWithCustomerLiabilityCurrent": 5,
                "OtherLiabilitiesNoncurrent": 20,
                "ContractWithCustomerLiabilityNoncurrent": 20,
                "DebtLongtermAndShorttermCombinedAmount": 50,
                "ConvertibleLongTermNotesPayable": 45,
            }
        )
    else:
        values.update(
            {
                "AccountsPayableAndAccruedLiabilitiesCurrent": 5,
                "DerivativeLiabilitiesCurrent": 5,
                "EnergyMarketingAccountsPayable": 5,
                "ShortTermBorrowings": 0,
                CURRENT: 25,
                "LongTermDebtNoncurrent": 70,
                "DeferredCreditsAndOtherLiabilities": 40,
            }
        )
    facts = {
        k: {"units": {"USD": [{**q, "accn": acc, "form": "10-Q", "val": v * 10**6}]}}
        for k, v in values.items()
    }
    if change:
        change(facts)
    doc = {"cik": cik, "facts": {"us-gaap": facts}}
    (path / f"CIK{cik:010d}.json").write_text(json.dumps(doc))
    return SimpleNamespace(cache=path), data


@pytest.mark.parametrize("symbol", ["AVGO.US", "CEG.US", "SMCI.US"])
def test_net_debt_reconciles_without_double_count(tmp_path, symbol):
    h, d = example(tmp_path, symbol)
    x = supplement(h, d)
    assert x["context"]["net_debt"] == -5
    assert d["context"]["net_debt"] is None
    assert x["context"]["balance_evidence"]["amounts_usd"][CASH] == 100_000_000
    assert x == supplement(h, x)


def test_combined_debt_may_already_include_convertibles(tmp_path):
    def change(tags):
        tags["DebtLongtermAndShorttermCombinedAmount"]["units"]["USD"][0]["val"] = (
            95_000_000
        )

    h, d = example(tmp_path, "SMCI.US", change)
    assert supplement(h, d) == d


def test_missing_tax_residual_unverified(tmp_path):
    h, d = example(tmp_path, "SMCI.US", lambda x: x.pop("AccruedIncomeTaxesCurrent"))
    assert supplement(h, d) == d


def test_omitted_short_term_is_not_a_reported_zero(tmp_path):
    h, d = example(tmp_path, "CEG.US", lambda tags: tags.pop("ShortTermBorrowings"))
    assert supplement(h, d) == d


def test_annual_maturity_instead_of_aggregate(tmp_path):
    def change(tags):
        tags[CURRENT] = tags.pop("DebtCurrent")
        tags.pop("CommercialPaper")

    h, d = example(tmp_path, change=change)
    assert supplement(h, d)["context"]["net_debt"] == -5


@pytest.mark.parametrize("key", ["net_debt", "pending_8k", "verified_live"])
def test_never_override_or_reactivate(tmp_path, key):
    h, d = example(tmp_path)
    d["context"][key] = 0 if key == "net_debt" else True
    x = supplement(h, d)
    assert x == d and x["qs"][0] is not d["qs"][0]


@pytest.mark.parametrize(
    "info",
    [
        {"filed": "2025-05-03"},
        {"accn": "0001730168-25-000020"},
        {"end": "2024-12-31"},
        {"form": "10-Q/A"},
        {"start": "2025-01-01"},
        {"val": -5},
        {"val": True},
    ],
)
def test_nonmatching_or_invalid_cash(tmp_path, info):
    h, d = example(
        tmp_path, change=lambda tags: tags[CASH]["units"]["USD"][0].update(info)
    )
    assert supplement(h, d) == d


@pytest.mark.parametrize(
    "tag", ["LiabilitiesCurrent", "Liabilities", "DebtCurrent", NONCURRENT]
)
def test_unreconciled_layout(tmp_path, tag):
    h, d = example(
        tmp_path, change=lambda tags: tags[tag]["units"]["USD"][0].update(val=1234)
    )
    assert supplement(h, d) == d


def test_conflicting_tag(tmp_path):
    def change(tags):
        cash = tags[CASH]["units"]["USD"]
        cash.append({**cash[0], "val": 99})

    h, d = example(tmp_path, change=change)
    assert supplement(h, d) == d


def test_report_day_excluded(tmp_path):
    h, d = example(tmp_path)
    d["day"] = "2025-05-01"
    assert supplement(h, d) == d
