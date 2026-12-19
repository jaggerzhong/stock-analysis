"""Tiny synthetic SEC files to exercise filing-time and fiscal basis checks."""

import json
from copy import deepcopy

import pytest

from harness.quarterly_history import CAPEX, CFO, INCOME, quarterly_panel

SALES = "Revenues"


def _add(
    records,
    fp,
    filed,
    start,
    end,
    sales,
    operating,
    cash=None,
    investment=None,
    amendment=False,
    tag=SALES,
):
    for field, amount in (
        (tag, sales),
        (INCOME, operating),
        (CFO, cash),
        (CAPEX, investment),
    ):
        if amount is not None:
            records.setdefault(field, []).append(
                {
                    "form": ("10-K" if fp == "FY" else "10-Q")
                    + ("/A" if amendment else ""),
                    "filed": filed,
                    "start": start,
                    "end": end,
                    "val": amount,
                    "fp": fp,
                    "accn": f"{fp}-{filed}",
                }
            )


def _base():
    records = {}
    for year, scale in [(2023, 1), (2024, 2)]:
        jan = f"{year}-01-01"
        _add(
            records,
            "Q1",
            "2024-05-03",
            jan,
            f"{year}-03-31",
            50 * scale,
            10 * scale,
            8 * scale,
            3 * scale,
        )
        _add(
            records,
            "Q2",
            "2024-08-03",
            f"{year}-04-01",
            f"{year}-06-30",
            70 * scale,
            12 * scale,
        )
        _add(
            records,
            "Q2",
            "2024-08-03",
            jan,
            f"{year}-06-30",
            120 * scale,
            22 * scale,
            17 * scale,
            7 * scale,
        )
        _add(
            records,
            "Q3",
            "2024-11-03",
            f"{year}-07-01",
            f"{year}-09-30",
            80 * scale,
            14 * scale,
        )
        _add(
            records,
            "Q3",
            "2024-11-03",
            jan,
            f"{year}-09-30",
            200 * scale,
            36 * scale,
            24 * scale,
            9 * scale,
        )
        _add(
            records,
            "FY",
            "2025-02-03",
            jan,
            f"{year}-12-31",
            300 * scale,
            57 * scale,
            40 * scale,
            15 * scale,
        )
    return records


def _run(tmp_path, records, day="2024-08-31"):
    facts = {tag: {"units": {"USD": values}} for tag, values in records.items()}
    (tmp_path / "CIK0001045810.json").write_text(
        json.dumps({"cik": 1045810, "facts": {"us-gaap": facts}})
    )
    panel = {
        "rows": [{"symbol": "NVDA.US", "day": day, "returns": {1: 1e8}, "price": 1e-8}]
    }
    original = deepcopy(panel)
    result = quarterly_panel(tmp_path, panel)["NVDA.US"][day]
    assert panel == original
    assert all(record["filed"] < day for record in result["sources"])
    return result


def test_same_day_excluded_quarter_vs_ytd_and_split_invariance(tmp_path):
    items = _base()
    q1 = _run(tmp_path, items, "2024-08-03")
    assert q1["ok"] and q1["end"] == "2024-03-31" and q1["revenue"] == 100
    assert q1["revenue_yoy"] == 1 and q1["prev_revenue_yoy"] is None
    # NVDA's 10:1 stock split does not apply to consolidated USD amounts.
    q = _run(tmp_path, items, "2024-08-04")
    assert q["ok"] and q["revenue"] == 140 and q["operating_income"] == 24
    assert q["prior_revenue"] == 70 and q["margin"] == pytest.approx(24 / 140)
    assert (
        q["prev_revenue_yoy"] == 1 and q["prev_margin"] == q["prev_prior_margin"] == 0.2
    )
    assert q["cfo"] == 18 and q["capex"] == 8 and q["fcf"] == 10
    assert len(q["sources"]) == 2
    items[SALES][-1]["val"] = 1e12
    assert _run(tmp_path, items, "2024-08-04") == q


def test_only_comparative_column_of_current_filing(tmp_path):
    items = _base()
    for r in items[INCOME]:
        if r["start"] == "2023-04-01":
            r["val"] = -3
    q = _run(tmp_path, items)
    assert q["ok"] and q["prior_margin"] < 0 and q["operating_income_yoy"] is None
    items[INCOME] = [r for r in items[INCOME] if r["start"] != "2023-04-01"]
    broken = _run(tmp_path, items)
    assert not broken["ok"] and broken["end"] == "2024-06-30"
    assert broken["reasons"] and broken["revenue_yoy"] is None


def test_restatement_becomes_available_next_session(tmp_path):
    items = _base()
    _add(items, "Q2", "2024-08-15", "2024-04-01", "2024-06-30", 200, 36, amendment=True)
    assert _run(tmp_path, items, "2024-08-15")["revenue"] == 140
    # Do not splice the missing comparative from the original accession.
    assert not _run(tmp_path, items, "2024-08-16")["ok"]
    _add(items, "Q2", "2024-08-15", "2023-04-01", "2023-06-30", 50, 6, amendment=True)
    q = _run(tmp_path, items)
    assert q["ok"] and q["revenue_yoy"] == 3 and q["accession"] == "Q2-2024-08-15"
    assert q["prev_revenue_yoy"] == 1
    assert q["cfo"] is None and q["fcf"] is None


def test_duplicate_value_conflict_is_not_averaged(tmp_path):
    items = _base()
    _add(items, "Q2", "2024-08-03", "2024-04-01", "2024-06-30", 999, 24)
    q = _run(tmp_path, items)
    assert not q["ok"] and "冲突" in q["reasons"][0]


def test_q4_subtracts_nine_months_for_current_and_comparative(tmp_path):
    q = _run(tmp_path, _base(), "2025-02-28")
    assert q["ok"] and q["revenue"] == 200 and q["prior_revenue"] == 100
    assert q["start"] == "2024-10-01" and q["prior_start"] == "2023-10-01"
    assert q["operating_income"] == 42 and q["operating_income_yoy"] == 1
    assert q["prev_end"] == "2024-09-30" and q["prev_margin"] == pytest.approx(14 / 80)
    assert (q["cfo"], q["capex"], q["fcf"]) == (32, 12, 20)


@pytest.mark.parametrize(
    "defect", ["missing", "direct_conflict", "tag_change", "subsequent_amendment"]
)
def test_q4_refuses_different_bases(tmp_path, defect):
    items = _base()
    if defect == "missing":
        items[INCOME] = [r for r in items[INCOME] if r["fp"] != "Q3"]
    if defect == "tag_change":
        items["SalesRevenueNet"] = [r for r in items[SALES] if r["fp"] == "FY"]
        items[SALES] = [r for r in items[SALES] if r["fp"] != "FY"]
    if defect == "direct_conflict":
        _add(items, "FY", "2025-02-03", "2024-10-01", "2024-12-31", 210, 42)
    if defect == "subsequent_amendment":
        for year in [2023, 2024]:
            _add(
                items,
                "Q3",
                "2025-02-10",
                f"{year}-01-01",
                f"{year}-09-30",
                200,
                36,
                amendment=True,
            )
    q = _run(tmp_path, items, "2025-02-28")
    assert not q["ok"] and q["end"] == "2024-12-31" and q["reasons"]


def test_cash_gaps_do_not_fabricate_free_cash(tmp_path):
    items = _base()
    for row in items[CAPEX]:
        if row["end"] == "2024-06-30":
            row["val"] = 0
    q = _run(tmp_path, items)
    assert q["ok"] and q["cfo"] == 18 and q["capex"] is None and q["fcf"] is None
    assert q["cash_gaps"]


def test_missing_cache_stale_and_duplicate_days(tmp_path):
    row = {"symbol": "NVDA.US", "day": "2024-08-31"}
    q = quarterly_panel(tmp_path, {"rows": [row]})["NVDA.US"][row["day"]]
    assert not q["ok"] and "缓存" in q["reasons"][0]
    assert not _run(tmp_path, _base(), "2025-12-31")["ok"]
    with pytest.raises(ValueError, match="duplicate"):
        quarterly_panel(tmp_path, {"rows": [row, row]})


def test_latest_non_usd_filing_never_reuses_previous_quarter(tmp_path):
    _run(tmp_path, _base())
    path = tmp_path / "CIK0001045810.json"
    data = json.loads(path.read_bytes())
    for values in data["facts"]["us-gaap"].values():
        units = values["units"]
        units["EUR"] = [r for r in units["USD"] if r["fp"] == "Q2"]
        units["USD"] = [r for r in units["USD"] if r["fp"] != "Q2"]
    path.write_text(json.dumps(data))
    panel = {"rows": [{"symbol": "NVDA.US", "day": "2024-08-31"}]}
    q = quarterly_panel(tmp_path, panel)["NVDA.US"]["2024-08-31"]
    assert not q["ok"] and q["filed"] == "2024-08-03" and q["revenue"] is None
