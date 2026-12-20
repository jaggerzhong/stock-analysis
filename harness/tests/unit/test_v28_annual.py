"""Test statutory-year visibility, continuity and operating-margin arithmetic."""

import json

import pytest

from analysis import v28_annual
from analysis.v28_annual import anchor
from harness.v28_annual import _record


@pytest.fixture
def records(monkeypatch):
    rows = [
        {
            "cik": 1,
            "accession": f"0000000001-{year - 2000:02d}-123456",
            "form": "10-K",
            "start": f"{year}-01-01",
            "end": f"{year}-12-31",
            "filed": f"{year + 1}-02-15",
            "revenue_tag": "Revenues",
            "revenue": sales,
            "operating": income,
        }
        for year, sales, income in (
            (2020, 100, -10),
            (2021, 120, 10),
            (2022, 144, 20),
            (2023, 172.8, 43.2),
        )
    ]
    monkeypatch.setattr(
        v28_annual,
        "_ARCHIVE",
        {"through": "2026-12-17", "unit": "USD", "records": {"TEST.US": rows}},
    )
    return rows


def test_current_year_not_comparative_and_conflicting_facts_fail_closed():
    doc = {
        "cik": 1,
        "form": "10-K",
        "fp": "FY",
        "accession": "0000000001-24-123456",
        "end": "2023-12-31",
        "filed": "2024-02-05",
        "facts": {
            ("2022-01-01", "2022-12-31"): {
                "Revenues": {100},
                "OperatingIncomeLoss": {1},
            },
            ("2023-01-01", "2023-12-31"): {
                "Revenues": {120},
                "OperatingIncomeLoss": {-2},
            },
        },
    }
    point = _record(doc)
    assert point["revenue"] == 120 and point["operating"] == -2
    doc["facts"]["2023-01-01", "2023-12-31"]["Revenues"].add(121)
    assert "unavailable" in _record(doc)
    del doc["facts"]["2023-01-01", "2023-12-31"]
    assert "unavailable" in _record(doc)


def test_reporting_day_exclusion_cagr_margins_and_sources(records):
    three = anchor("TEST.US", "2024-02-15", "2023-12-31")
    assert three["observations"] == 3 and three["end"] == "2022-12-31"
    assert three["cagr"] == pytest.approx(0.20)
    four = anchor("TEST.US", "2024-02-16", "2023-12-31")
    assert four["observations"] == 4 and four["end"] == "2023-12-31"
    assert four["cagr"] == pytest.approx(0.20)
    assert four["margin"] == pytest.approx(0.25)
    assert four["prior_margin"] == pytest.approx(-0.10)
    assert four["filed"] == "2024-02-15"
    assert [r["end"] for r in four["sources"]] == [r["end"] for r in records]
    assert all(r["accession"] in r["url"] for r in four["sources"])
    four["sources"][0]["revenue"] = 0
    assert records[0]["revenue"] == 100
    assert anchor("TEST.US", "2024-02-16", "2023-09-30") == three


def test_late_amendment_only_affects_subsequent_decisions(records):
    prev = anchor("TEST.US", "2024-04-01", "2023-12-31")
    amendment = {
        **records[0],
        "form": "10-K/A",
        "accession": "amended",
        "filed": "2024-04-01",
        "revenue": 150,
    }
    records.insert(0, amendment)
    assert anchor("TEST.US", "2024-04-01", "2023-12-31") == prev
    result = anchor("TEST.US", "2024-04-02", "2023-12-31")
    assert result["filed"] == amendment["filed"]
    assert result["cagr"] == pytest.approx((172.8 / 150) ** (1 / 3) - 1)
    assert result["sources"][0]["accession"] == "amended"


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda rows: rows.pop(2),
        lambda rows: rows[2].update(revenue=0),
        lambda rows: rows[2].update(operating=float("nan")),
        lambda rows: rows[2].update(cik=2),
        lambda rows: rows[2].update(start="2022-01-02"),
        lambda rows: rows[2].update(unavailable="invalid filing"),
        lambda rows: rows.append({**rows[2], "accession": "conflict"}),
    ],
)
def test_never_bridge_a_broken_period(records, corrupt):
    corrupt(records)
    assert anchor("TEST.US", "2024-04-01", "2023-12-31") is None


def test_freshness_and_issuer_change(records):
    records[0]["cik"] = 2
    assert anchor("TEST.US", "2025-01-02", "2024-12-30")["observations"] == 3
    assert anchor("TEST.US", "2025-01-02", "2024-12-31") is None
    assert anchor("OTHER.US", "2024-04-01", "2023-12-31") is None
    assert anchor("TEST.US", "2024-04-01", None) is None
    assert anchor("TEST.US", "2024-04-01", "2024-06-30") is None


def test_frozen_history_preserves_ipo_gap_and_dated_sources():
    assert anchor("SNDK.US", "2026-12-18", "2026-10-01") is None
    value = anchor("NVDA.US", "2025-07-25", "2025-04-27")
    assert value["observations"] == 4 and value["end"] == "2025-01-26"
    assert all(x["end"] < x["filed"] < "2025-07-25" for x in value["sources"])
    json.dumps(value, allow_nan=False)
