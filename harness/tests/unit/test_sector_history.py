"""Coverage and timing invariants for the frozen sector panel."""

import json
from datetime import date, timedelta

import pytest

from harness import sector_history as history


def test_annual_window_lags_disclosure_and_applies_splits_from_filing():
    record = {
        "filed": "2024-03-01",
        "end": "2024-01-28",
        "shares": 500,
        "eps": 12,
        "fcf": 400,
        "revenue": 3000,
    }
    restated = {**record, "filed": "2024-07-01", "shares": 5000, "eps": 1.19}
    records = [record, restated]
    assert history.annual_years("NVDA.US", records, "2024-03-01") == []
    year = history.annual_years("NVDA.US", records, "2024-07-01")[-1]
    assert (year["shares"], year["eps"], year["fcf"]) == (5000, 1.2, 400)
    assert history.annual_years("NVDA.US", records, "2024-07-02")[-1]["eps"] == 1.19
    assert history.annual_years("NVDA.US", records, "2026-12-16") == []


def test_same_accession_revenue_dividend_and_operating_income(tmp_path):
    def unit(name, amount, accn="annual"):
        return {
            "units": {
                name: [
                    {
                        "form": "10-K",
                        "start": "2024-01-01",
                        "end": "2024-12-31",
                        "filed": "2025-02-18",
                        "val": amount,
                        "accn": accn,
                    }
                ]
            }
        }

    facts = {
        history.CFO: unit("USD", 500),
        "PaymentsToAcquirePropertyPlantAndEquipment": unit("USD", 150),
        "Revenues": unit("USD", 1200),
        "RevenueFromContractWithCustomerExcludingAssessedTax": unit("USD", 1100),
        "OperatingIncomeLoss": unit("USD", 100, "unrelated"),
        history.DIVIDENDS: unit("USD/shares", 2.5),
    }
    path = tmp_path / "CIK0001326160.json"
    path.write_text(json.dumps({"cik": 1326160, "facts": {"us-gaap": facts}}))
    row = history.annual_records(tmp_path, "DUK.US")[0]
    assert row["revenue"] == 1200 and row["dps"] == 2.5
    assert row["operating_income"] is None and row["fcf"] == 350
    assert (row["cfo"], row["capex"]) == (500, 150)

    facts[history.CAPEX] = unit("USD", 450, "unrelated")
    path.write_text(json.dumps({"cik": 1326160, "facts": {"us-gaap": facts}}))
    row = history.annual_records(tmp_path, "DUK.US")[0]
    assert row["cfo"] == 500 and row["capex"] is row["fcf"] is None


def test_sec_supplements_do_not_merge_accessions_or_count_class_b_twice():
    nvda = {
        "filed": "2023-02-24",
        "end": "2023-01-29",
        "accession": "0001045810-23-000017",
        "fcf": None,
    }
    unrelated = {**nvda, "accession": "other"}
    history._supplement("NVDA.US", unrelated, {5641000000})
    assert unrelated["fcf"] is None
    history._supplement("NVDA.US", nvda, {5641000000})
    assert nvda["fcf"] == 3808000000 and "000104581023000017" in nvda["supplement_url"]
    assert (nvda["cfo"], nvda["capex"]) == (5641000000, 1833000000)
    wrong_period = dict(unrelated, accession=nvda["accession"], end="2023-12-31")
    history._supplement("NVDA.US", wrong_period, {5641000000})
    assert wrong_period["fcf"] is None
    alphabet = {
        "filed": "2024-01-31",
        "end": "2023-12-31",
        "accession": "0001652044-24-000022",
        "shares": None,
        "eps": 5.80,
    }
    history._supplement("GOOGL.US", alphabet, set())
    assert alphabet["shares"] == 12722000000
    alphabet.update(
        filed="2016-02-11",
        end="2015-12-31",
        accession="0001652044-16-000012",
        shares=None,
        eps=None,
    )
    history._supplement("GOOGL.US", alphabet, set())
    assert alphabet["shares"] == 692930000 and alphabet["eps"] == 22.84


@pytest.mark.parametrize("start,amount", [("2024-01-02", 120), ("2024-01-01", -10)])
def test_cash_components_reject_mismatched_period_or_negative_outlay(start, amount):
    row = {"fcf": 500 - amount}
    facts = {history.CFO: {("2024-01-01", 500)}, history.CAPEX: {(start, amount)}}
    history._cash_components("GOOGL.US", row, facts)
    assert row["cfo"] == 500
    assert row["capex"] is row["fcf"] is None


def test_cash_components_use_reported_fallbacks_and_preserve_negative_fcf():
    row = {"fcf": -100, "accession": "annual", "end": "2024-12-31"}
    facts = {
        history.CFO: set(),
        history.CAPEX: set(),
        history.CONTINUING: {("2024-01-01", 400)},
        history.PRODUCTIVE: {("2024-01-01", 500)},
    }
    history._cash_components("AAPL.US", row, facts)
    assert (row["cfo"], row["capex"], row["fcf"]) == (400, 500, -100)
    row["fcf"] = 0
    with pytest.raises(ValueError, match="reconcile"):
        history._cash_components("AAPL.US", row, facts)


def test_horizons_use_adjusted_next_open_and_full_month_ends_only(
    monkeypatch, tmp_path
):
    start = date(2024, 1, 1)
    sessions = [
        (start + timedelta(days=n)).isoformat() for n in range(410) if n % 7 < 5
    ]
    benchmark = dict.fromkeys(sessions, (90, 100))
    adjusted = dict.fromkeys(sessions, (33, 36))
    adjusted["2024-02-01"] = (30, 36)
    raw = dict.fromkeys(sessions, (66, 72))

    def prices(_, symbol, kind, *args):
        if symbol == "SPY.US":
            return benchmark
        return adjusted if kind == "forward" else raw

    records = [
        {
            "filed": "2024-01-15",
            "end": "2023-12-31",
            "eps": 10,
            "shares": 90,
            "revenue": 900,
            "operating_income": 200,
            "fcf": 120,
        }
    ]
    monkeypatch.setattr(history, "read_series", prices)
    monkeypatch.setattr(history, "annual_records", lambda *_: records)
    monkeypatch.setattr(
        history,
        "load_watchlist_full",
        lambda: {
            "watchlist": [
                {"symbol": "MSFT.US"},
                {"symbol": "QQQ.US"},
                {"symbol": "BABA.US"},
            ]
        },
    )
    panel = history.build_panel(tmp_path, "2024-01-01", "2025-02-13")
    assert panel["months"][-1] == "2025-01-31"
    assert len(panel["coverage"]) == 3 and all(
        c["reason"] for c in panel["coverage"][1:]
    )
    row = panel["rows"][0]
    assert row["day"] == "2024-01-31" and row["entry_day"] == "2024-02-01"
    assert row["price"] == 72 and row["returns"]["1"] == pytest.approx(0.20)
    assert row["benchmark"]["1"] == pytest.approx(100 / 90 - 1)
    assert row["returns"]["2"] is row["returns"]["3"] is None
    assert history.outcome(adjusted, "2024-02-01", "missing") is None
