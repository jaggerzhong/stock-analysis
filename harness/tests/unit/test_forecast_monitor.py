"""Immutable, versioned forecast verification. All statements below are synthetic."""

from copy import deepcopy
from datetime import date, datetime

import pytest

from analysis.operating_forecast import operating_forecast
from harness.forecast_monitor import describe, monitor
from harness.tests.unit.test_operating_forecast import DAY, row
from harness.valuation_history import write_json


def snapshot(symbol="MSFT.US"):
    stock = row(symbol)
    scan = stock["research_gate"]["as_of"]
    forecast = operating_forecast(stock, DAY)
    assert forecast["status"] == "ok"
    return {
        "market": "US",
        "mode": "close",
        "issues": [],
        "close": DAY + "T16:00:00-05:00",
        "valuation": {
            "assessment_date": DAY + "T21:00:10-05:00",
            "price_date": DAY,
            "date": DAY,
            "reviewed_at": scan,
            "watchlist_assessments": [stock],
        },
        "monitor": {"as_of": scan},
        "valuation_lab": {
            "price_date": DAY,
            "execution": False,
            "rows": [{"symbol": symbol, "operating": forecast}],
        },
    }


def shift(snap, day, period="Q2 2027", revenue=100.0, preserve=False):
    new = deepcopy(snap)
    stamp = day + "T21:12:00-05:00"
    new["close"] = day + "T16:00:00-05:00"
    new["monitor"]["as_of"] = stamp
    report = new["valuation"]
    report.update(
        reviewed_at=stamp,
        assessment_date=day + "T21:00:00-05:00",
        date=day,
        price_date=day,
    )
    stock = report["watchlist_assessments"][0]
    stock["research_gate"]["as_of"] = stamp
    stock.update(price_date=day, financial_period=period)
    if preserve:
        new["valuation_lab"]["price_date"] = day
        new["valuation_lab"]["rows"][0]["operating"]["as_of"] = day
        return new
    new.pop("valuation_lab")
    windows = stock["inputs"]["cash_windows"]
    windows["period"] = period
    windows["quarter"]["revenue"] = revenue * 1e9
    windows["current"]["revenue"] = stock["inputs"]["revenue"] = 400e9
    stock["inputs"]["operating_income"] = 140e9
    return new


def save(folder, snap, name="completed"):
    write_json(
        folder / snap["valuation"]["price_date"] / (name + ".json"),
        snap,
        immutable=True,
    )


def test_new_york_cutoff_and_late_close(tmp_path):
    original = snapshot()
    save(tmp_path, original)
    save(tmp_path, snapshot("NVDA.US"), "manual")
    assert monitor(tmp_path, "2026-12-18T16:00:00-05:00")["rows"] == []
    assert monitor(tmp_path, "2026-12-19T02:00:46Z")["rows"] == []
    result = monitor(tmp_path, date.fromisoformat(DAY))
    assert result["summary"]["pending"] == 8 and not result["execution"]
    assert result["summary"]["mape"] is None
    assert all(r["after_close"] for r in result["rows"])
    assert "尚无可比实报" in "\n".join(describe(result))
    assert result == monitor(tmp_path, DAY, current=original)
    with pytest.raises(ValueError, match="zone"):
        monitor(tmp_path, datetime(2026, 12, 18, 23))


def test_no_future_imputation_revisions_and_splits(tmp_path):
    s = snapshot()
    save(tmp_path, s)
    save(tmp_path, shift(s, "2026-12-21", period="Q1 2027", preserve=True))
    assert monitor(tmp_path, "2027-01-28")["summary"]["awaiting"] == 1
    # Unreleased forecast or incomplete capture must not be mistaken for an actual.
    partial = shift(s, "2027-01-29", revenue=99)
    partial["issues"] = ["unresolved"]
    save(tmp_path, partial)
    assert monitor(tmp_path, "2027-01-29")["summary"]["matched"] == 0
    actual = shift(s, "2027-02-02")
    stock = actual["valuation"]["watchlist_assessments"][0]
    stock["research_evidence"]["stock_splits"] = [{"date": "20270130", "factor": 2}]
    save(tmp_path, actual)
    first = monitor(tmp_path, "2027-02-02")
    scored = first["rows"][0]
    assert first["summary"]["forecasts"] == 4
    assert scored["period"] == "Q2 2027" and scored["actual_bn"] == 100
    assert scored["forecast_bn"] == 96.55
    assert scored["surprise"] == pytest.approx(100 / 96.55 - 1)
    assert first["summary"]["mape"] == pytest.approx(0.0345)
    assert first["summary"]["bias"] == pytest.approx(-0.0345)
    assert "3.45%" in "\n".join(describe(first))
    save(tmp_path, shift(s, "2027-02-03", revenue=102))
    assert first == monitor(tmp_path, "2027-02-02")
    revised = monitor(tmp_path, "2027-02-03")
    assert revised["summary"]["revised"] == 1
    assert revised["rows"][0]["actual_bn"] == 100
    assert revised["rows"][0]["revisions"][0]["actual_bn"] == 102
    assert revised["summary"]["mape"] == first["summary"]["mape"]


@pytest.mark.parametrize(
    "fault", ["units", "currency", "quarter", "missing", "quality", "wrong_time"]
)
def test_bad_evidence_never_counts_as_an_actual(tmp_path, fault):
    s = snapshot()
    save(tmp_path, s)
    actual = shift(s, "2027-01-29")
    stock = actual["valuation"]["watchlist_assessments"][0]
    window = stock["inputs"]["cash_windows"]
    if fault == "units":
        window["quarter"]["revenue"] = float("nan")
    if fault == "currency":
        window["currency"] = "HKD"
    if fault == "quarter":
        window["period"] = "Q1 2027"
    if fault == "missing":
        window.pop("quarter")
    if fault == "quality":
        stock["data_quality_clean"] = False
    if fault == "wrong_time":
        stock["research_gate"]["as_of"] = "2027-05-15T22:00:00Z"
    result = monitor(tmp_path, "2027-01-29", current=actual)
    assert result["summary"]["matched"] == 0
    assert result["summary"]["bias"] is None
    assert result["rows"][0]["actual_bn"] is None
    assert result["rows"][0]["status"] == (
        "awaiting" if fault == "wrong_time" else "missing"
    )


def test_versions_do_not_duplicate_or_rewrite_original_forecast(tmp_path):
    s = snapshot()
    save(tmp_path, s)
    save(tmp_path, s, "manual-dup")
    changed = shift(s, "2026-12-21", period="Q1 2027", preserve=True)
    plan = changed["valuation_lab"]["rows"][0]["operating"]
    plan["quarters"][0]["revenue_bn"] += 1
    plan["years"][0]["revenue"] += 1
    result = monitor(tmp_path, "2026-12-21", current=changed)
    assert result["summary"]["forecasts"] == 4 and result["gaps"]
    assert result["rows"][0]["forecast_bn"] == 96.55
    plan.update(
        version="v2", effective="2026-12-21", available_at="2026-12-21T17:00:00-05:00"
    )
    result = monitor(tmp_path, "2026-12-21", current=changed)
    assert result["summary"]["forecasts"] == 8 and not result["gaps"]


def test_horizon_requires_exact_year_and_quarter(tmp_path):
    s = snapshot()
    save(tmp_path, s)
    save(tmp_path, shift(s, "2027-10-29", period="Q1 2028", revenue=120))
    result = monitor(tmp_path, "2027-10-29")
    assert result["summary"]["matched"] == 1
    assert result["summary"]["missing"] == 3
    ttm = result["rows"][3]["year1"]
    assert ttm["actual_bn"] == 400
    assert ttm["actual_margin"] == 0.35
    assert ttm["margin_error_pp"] == pytest.approx(
        (ttm["forecast_margin"] - 0.35) * 100
    )
    assert "actual_fcff_bn" not in ttm and "cash_status" in ttm


@pytest.mark.parametrize(
    "fault", ["future", "mislabel", "bad_total", "stale", "blocked", "partial"]
)
def test_reject_invalid_forecasts(tmp_path, fault):
    snap = snapshot()
    op = snap["valuation_lab"]["rows"][0]["operating"]
    if fault == "future":
        op["available_at"] = DAY + "T23:59:00-05:00"
    if fault == "mislabel":
        op["quarters"][1]["period"] = "Q3 2026"
    if fault == "bad_total":
        op["years"][0]["revenue"] += 1
    if fault == "stale":
        op["review_by"] = DAY
    if fault == "blocked":
        op["status"] = "blocked"
    if fault == "partial":
        snap["issues"] = ["partial"]
    assert not monitor(tmp_path, DAY, current=snap)["rows"]


def test_later_snapshot_cannot_backfill_a_known_outcome(tmp_path):
    s = snapshot()
    save(tmp_path, shift(s, "2026-12-21", period="Q2 2027"))
    later = shift(s, "2026-12-22", period="Q1 2027", preserve=True)
    result = monitor(tmp_path, "2026-12-22", current=later)
    assert not result["rows"] and result["gaps"]


def test_disagreeing_same_time_actuals_do_not_depend_on_filename(tmp_path):
    s = snapshot()
    save(tmp_path, s)
    a, b = shift(s, "2027-01-29"), shift(s, "2027-01-29", revenue=88)
    save(tmp_path, a)
    result = monitor(tmp_path, "2027-01-29", current=b)
    assert not result["summary"]["matched"] and result["gaps"]
    assert "冲突快照" in result["gaps"][0]
