"""Time, price independence, statement quality and overlap checks for research scenarios."""

import copy

import pytest

from analysis.sector_models import (
    PROFILES,
    _dividends,
    cash_pv,
    estimate,
    historical,
    live,
)
from harness.sector_backtest import label, paper
from harness.sector_report import joined


def test_watchlist_case_families():
    assert {"NVDA.US", "2513.HK", "GOOGL.US", "SPCX.US", "DUK.US"} <= set(PROFILES)
    for p in PROFILES.values():
        if p["basis"] != "segments":
            assert p["return"] > 0.025 and p["exit_pe"] == sorted(p["exit_pe"])
            assert p["growth"] == sorted(p["growth"])


def test_constant_growth_is_gordon():
    assert cash_pv(1, 0.02, 0.1, 0.02) == pytest.approx(1.02 / 0.08)
    with pytest.raises(ValueError):
        cash_pv(1, 0.1, 0.01, 0.02)


def test_model_is_price_independent_and_excludes_future_labels():
    row = {
        "symbol": "NVDA.US",
        "day": "2022-01-31",
        "price": 100,
        "years": [{"eps": 5, "shares": 100, "fcf": 400, "operating_income": 600}],
        "returns": {"1": 2},
    }
    first = historical(row)
    assert first["band"] and first["eps_base"] == pytest.approx(4.8)
    assert historical({**row, "price": 5, "returns": {"1": -0.8}}) == first
    assert first["zone"][1] == pytest.approx(first["band"][1] * 0.75, abs=0.01)
    assert label(first["zone"][1], first) == "zone"
    assert label(first["zone"][0] - 0.01, first) == "review"


def test_five_year_cycle_keeps_losses():
    data = estimate("SNDK.US", 50, 50, 60, [10, -2, 1, -2, -2], [4, 1, 1, 2, -3])
    assert data["eps_base"] == 1
    assert data["cash_base"] == 1
    assert estimate("SNDK.US", 50, 50, 60, [10, 1, 2, 3], [1] * 5)["zone"] is None


def test_compressed_capex_does_not_auto_recover_and_segments_do_not_get_pe():
    data = estimate("GOOGL.US", 10, 1, 10, [6] * 3, [5] * 3)
    assert data["band"] is None and data["eps_base"] == 8
    assert estimate("SPCX.US", 10, 8, 11, [10] * 5, [8] * 5)["zone"] is None


def test_negative_or_missing_cash_does_not_fill_a_zone():
    for cash in [None, 0, -3, float("nan")]:
        assert not estimate("BE.US", 5, cash, 6, [1] * 5, [3] * 3)["zone"]


def test_live_event_blocks_even_good_cases():
    row = {
        "symbol": "NVDA.US",
        "price_date": "2026-12-17",
        "current_price": 100,
        "valuation_review": {"issuer_check": {"matched": True}},
        "research_gate": {"pending": [], "gaps": [], "state": "frozen"},
        "data_quality_clean": True,
        "financial_period": "Q3 2027",
        "continuity": {"state": "tracking"},
        "inputs": {
            "price_source": "regular_session_close",
            "eps_currency": "USD",
            "statement_currency": "USD",
            "eps_basis": "four reported quarters",
            "shares_outstanding": 100,
            "eps": 5,
            "operating_income": 650,
            "free_cash_flow": 400,
        },
    }
    case = live(row)
    assert case["zone"] and case["execution"] is False
    row["research_gate"]["pending"] = ["filing:5"]
    assert live(row)["zone"] is None


def test_dividend_dates_not_counted_four_times():
    items = [
        {
            "action": "DividendExDate",
            "date_type": kind,
            "date": f"2026{m:02d}15",
            "act_desc": "Cash dividend 1.25 USD",
        }
        for m in (2, 5, 8, 11)
        for kind in ("Record Date", "Payment Date", "Ex Date", "Announcement Date")
    ]
    row = {
        "symbol": "DUK.US",
        "price_date": "2026-12-17",
        "research_evidence": {"corporate_actions": {"data": {"items": items}}},
    }
    assert _dividends(row) == 5
    items.pop(2)
    assert _dividends(row) is None


def test_open_outside_zone_and_overlapping_returns():
    record = {
        "symbol": "NVDA.US",
        "day": "2026-01-30",
        "entry_day": "2026-02-02",
        "label": "zone",
        "zone": [80, 90],
        "returns": {"1": 0.5},
        "benchmark": {"1": 0.25},
        "target_dates": {"1": "2027-01-29"},
    }
    other = {**record, "day": "2026-02-27", "entry_day": "2026-03-02"}
    prices = {"NVDA.US": {"2026-02-02": [85, 88], "2026-03-02": [88, 90]}}
    trades = paper([record, other], prices)
    assert [r["status"] for r in trades] == ["到期", "已有观察仓"]
    assert 0 < trades[0]["excess"] < 0.25
    prices["NVDA.US"]["2026-02-02"][0] = 95
    assert paper([record, other], prices)[1]["status"] == "到期"


def test_screen_does_not_accept_later_filings():
    selection = {
        "cutoff": "2022-11-29",
        "rows": [{"symbol": "NVDA.US", "filed": "2022-11-28", "status": "selected"}],
    }
    prices = {
        "rows": [
            {
                "symbol": "NVDA.US",
                "cutoff": "2022-11-29",
                "entry_date": "2022-11-30",
                "periods": {},
            }
        ]
    }
    assert joined(selection, prices)["rows"][0]["status"] == "selected"
    late = copy.deepcopy(selection)
    late["rows"][0]["filed"] = "2022-12-01"
    with pytest.raises(ValueError):
        joined(late, prices)
