from copy import deepcopy

import pytest

from analysis.filing_balance import supplement


def close_row(symbol="DUK.US"):
    name, path, reported = {
        "DUK.US": (
            "Duke Energy",
            "1094093/000132616026000051/duk-20260930.htm",
            "2026-11-05",
        ),
        "CEG.US": (
            "Constellation Energy",
            "1168165/000186827526000119/ceg-20260930.htm",
            "2026-11-09",
        ),
    }[symbol]
    return {
        "symbol": symbol,
        "price_date": "2026-12-18",
        "financial_period": "Q3 2026",
        "valuation_review": {"issuer_check": {"matched": True, "provider_name": name}},
        "inputs": {
            "sec_reconciliation": {
                "symbol": symbol,
                "period": "Q3 2026",
                "verified_on": "2026-12-15",
                "interim_source": "https://www.sec.gov/Archives/edgar/data/" + path,
            },
            "cash_windows": {"period": "Q3 2026", "currency": "USD"},
            "statement_currency": "USD",
            "eps_currency": "USD",
            "cash": None,
            "total_debt": None,
            "net_debt": None,
        },
        "statement_fallback": [
            {
                "period": "Q3 2026",
                "period_end": "2026-09-30",
                "reported_on": reported,
                "currency": "USD",
            }
        ],
        "data_quality_clean": False,
        "data_quality_warnings": [
            "Missing statement input: cash",
            "Missing statement input: net_debt",
        ],
        "research_gate": {"state": "frozen"},
    }


@pytest.mark.parametrize(
    ("symbol", "amounts"),
    [("DUK.US", (451, 92789, 92338)), ("CEG.US", (603, 23387, 22784))],
)
def test_group_debt_excludes_restricted_cash_and_preserves_snapshot(symbol, amounts):
    row = close_row(symbol)
    original = deepcopy(row)
    output = supplement(row)
    assert row == original
    assert output["data_quality_clean"] and not output["data_quality_warnings"]
    assert tuple(
        output["inputs"][k] for k in ("cash", "total_debt", "net_debt")
    ) == tuple(x * 1_000_000 for x in amounts)
    assert (
        output["inputs"]["filing_balance"]["source"]
        == row["inputs"]["sec_reconciliation"]["interim_source"]
    )
    assert output["research_gate"] == {"state": "frozen"}
    assert supplement(output) is output


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("symbol", "X.US"),
        ("financial_period", "Q4 2026"),
        ("price_date", "2026-11-05"),
        ("price_date", "2026-12-14"),
        ("price_date", "2027-04-30"),
        ("price_date", "invalid"),
        ("valuation_review.issuer_check.matched", False),
        ("valuation_review.issuer_check.provider_name", "Other"),
        ("inputs.sec_reconciliation.period", "Q2 2026"),
        (
            "inputs.sec_reconciliation.interim_source",
            "https://www.sec.gov/Archives/edgar/data/1094093/000132616026000052/duk-20260930.htm",
        ),
        ("inputs.sec_reconciliation.symbol", "CEG.US"),
        ("inputs.statement_currency", "CNY"),
        ("inputs.eps_currency", "CAD"),
        ("inputs.cash_windows.currency", "HKD"),
        ("inputs.cash", 0),
        ("inputs.total_debt", 92000000000),
        ("inputs.net_debt", float("inf")),
    ],
)
def test_skip_unverified_balance(key, value):
    row = close_row()
    node = row
    path = key.split(".")
    for k in path[:-1]:
        node = node[k]
    node[path[-1]] = value
    assert supplement(row) is row


def test_only_matching_missing_fields_clear_their_warnings():
    row = close_row()
    row["inputs"]["total_debt"] = 92789000000
    row["data_quality_warnings"].append("Staff review requested")
    result = supplement(row)
    assert not result["data_quality_clean"]
    assert result["data_quality_warnings"] == ["Staff review requested"]
    assert set(result["inputs"]["filing_balance"]["filled"]) == {"net_debt", "cash"}
    row["statement_fallback"][0]["period_end"] = "2026-09-29"
    assert supplement(row) is row
