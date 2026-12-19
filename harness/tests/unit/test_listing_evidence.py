from copy import deepcopy

import pytest

from analysis.listing_evidence import listing_check

DAY = "2026-12-18"
CASES = {
    "BABA.US": ("Alibaba", "Q2 2027", 2_487_744_939, 8, "2026-12-01"),
    "SBSW.US": ("Sibanye Stillwater", "Q2 2026", 707_641_816, 4, "2026-09-01"),
    "SPCX.US": ("SpaceX", "Q3 2026", 13_581_063_709, 1, "2026-10-22"),
    "2513.HK": ("Z.AI", "Q2 2026", 487_588_090, 1, "2026-09-18"),
}


def row(symbol="BABA.US"):
    name, period, shares, _, _ = CASES[symbol]
    currency = "HKD" if symbol.endswith(".HK") else "USD"
    return {
        "symbol": symbol,
        "financial_period": period,
        "price_date": DAY,
        "current_price": 100,
        "research_gate": {"state": "frozen", "as_of": "2026-12-19T06:55:34+00:00"},
        "valuation_review": {"issuer_check": {"provider_name": name, "matched": True}},
        "research_evidence": {
            "stock_splits": [],
            "reported_share_basis": {
                "shares_outstanding": shares,
                "price_date": DAY,
                "reported_eps_currency": currency,
            },
        },
        "inputs": {
            "statement_currency": currency,
            "eps_currency": currency,
            "price_source": "regular_session_close",
            "market_cap": shares * 100,
            "shares_outstanding": shares,
            "revenue": None if symbol == "SPCX.US" else shares * 10,
        },
    }


@pytest.mark.parametrize("symbol", CASES)
def test_verified_units_do_not_unfreeze_or_apply_fx_or_deposit_ratio_twice(symbol):
    original = row(symbol)
    saved = deepcopy(original)
    checked = listing_check(original)
    _, _, shares, ratio, filed = CASES[symbol]
    assert checked["status"] == "verified"
    assert checked["filed"] == filed and checked["sources"]
    assert checked["ordinary_per_unit"] == ratio and checked["shares"] == shares
    assert checked["execution"] is False
    if symbol == "SPCX.US":
        assert checked["revenue_ttm"] == 32_043_000_000
        assert checked["price_sales"] == pytest.approx(100 * shares / 32_043_000_000)
    else:
        assert checked["price_sales"] == pytest.approx(10)
    assert saved == original


@pytest.mark.parametrize("symbol", CASES)
def test_never_use_documents_on_filing_day_or_for_a_new_quarter(symbol):
    original = row(symbol)
    filed = CASES[symbol][-1]
    original["price_date"] = filed
    original["research_evidence"]["reported_share_basis"]["price_date"] = filed
    checked = listing_check(original)
    assert checked["status"] == "blocked" and not checked["sources"]
    assert checked["revenue_ttm"] is None and checked["price_sales"] is None
    assert (
        listing_check({**row(symbol), "financial_period": "Q3 2028"})["status"]
        == "blocked"
    )


@pytest.mark.parametrize(
    "section,key,value",
    [
        ("inputs", "statement_currency", "CNY"),
        ("inputs", "eps_currency", "CNY"),
        ("inputs", "market_cap", 0),
        ("inputs", "price_source", "intraday"),
        ("inputs", "revenue", float("nan")),
        ("inputs", "shares_outstanding", 19_901_959_514),
        ("research_evidence", "reported_share_basis", None),
        ("research_evidence", "stock_splits", [{"ratio": 2}]),
        ("research_gate", "as_of", "2026-12-17T18:42:03Z"),
        (
            "valuation_review",
            "issuer_check",
            {"provider_name": "Another issuer", "matched": True},
        ),
    ],
)
def test_block_conflicting_inputs(section, key, value):
    original = row()
    original[section][key] = value
    checked = listing_check(original)
    assert checked["status"] == "blocked" and checked["reasons"]
    assert checked["price_sales"] is None and checked["execution"] is False


def test_ticker_reuse_and_disagreement_cannot_override_reported_revenue():
    original = row("SPCX.US")
    original["valuation_review"]["issuer_check"]["provider_name"] = (
        "The SPAC and New Issue ETF"
    )
    assert listing_check(original)["status"] == "blocked"
    original = row("SPCX.US")
    original["inputs"]["revenue"] = 100
    assert listing_check(original)["status"] == "blocked"
    assert listing_check({"symbol": "OTHER.US"})["status"] == "unsupported"
