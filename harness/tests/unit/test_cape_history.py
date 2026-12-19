"""No live data, old price archives or account credentials needed."""

import json
from calendar import timegm
from urllib.error import HTTPError

import pytest

from analysis import analyze
from analysis.cape_history import cape_at, cape_series

DAY = "2026-12-18"


def years():
    return [
        {"end": f"{year}-06-30", "filed": f"{year}-07-30", "eps": 2}
        for year in range(2017, 2027)
    ]


def cpi():
    return {f"{y}-{m:02d}": 100 for y in range(2017, 2027) for m in range(1, 13)}


def observations():
    return {
        f"{y}-{m:02d}-28": {"cape": 5 + (y - 2024) * 12 + m, "stable": True}
        for y in range(2024, 2027)
        for m in range(1, 13)
    }


def test_cape_current_month_and_future_rows_are_excluded():
    hist = observations()
    hist["2021-11-30"] = {"cape": 1, "stable": True}  # 61 months ago
    hist["2027-01-29"] = {"cape": 1, "stable": True}
    hist["2026-12-01"] = {"cape": 1, "stable": True}
    hist["2025-01-02"] = {"cape": 1, "stable": True}  # keep only the last of January
    short = cape_at(hist, years(), DAY, 40, cpi())
    assert short["hist_n"] == 35
    assert short["raw_band"] is short["band"] is None
    hist["2021-12-31"] = {"cape": 5, "stable": True}  # 60 months ago
    good = cape_at(hist, years(), DAY, 40, cpi())
    assert good["hist_n"] == good["good_n"] == 36
    assert good["avg"] == 2 and good["cape"] == 20
    assert good["rank"] == pytest.approx(100 * 16 / 36)
    assert good["band"] == [27.5, 45, 62.5]
    assert good["execution"] is False and not good["reasons"]


def test_old_and_new_calibrations_have_different_histories_and_centres():
    hist = observations()
    hist["2023-12-29"] = {"cape": 5, "stable": False}
    legacy = cape_at(hist, years(), DAY, 40, cpi())
    assert legacy["raw_band"] == [27.5, 45, 62.5]
    assert legacy["good_n"] == 35 and legacy["band"] is None
    hist["2023-12-29"]["stable"] = True
    hist["2024-05-28"]["cape"] = 9
    combined = cape_at(hist, years(), DAY, 40, cpi())
    assert combined["band"][1] == 45
    hist["2024-10-28"]["cape"] = 9
    combined = cape_at(hist, years(), DAY, 40, cpi())
    assert combined["raw_band"][1] != combined["band"][1]
    data = years()
    data[-1]["eps"] = 20
    unstable = cape_at(hist, data, DAY, 40, cpi())
    assert unstable["ratio"] == pytest.approx(2.8)
    assert unstable["rank"] is not None and not unstable["stable"]
    assert unstable["band"] is unstable["raw_band"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"eps": None},
        {"eps": float("nan")},
        {"filed": DAY},
        {"filed": "2027-01-15"},
        {"end": "2020-06-30"},
    ],
)
def test_no_mixed_or_future_filing(change):
    data = years()
    data[-1].update(change)
    invalid = cape_at({}, data, DAY, 40, cpi())
    assert invalid["avg"] is None and invalid["reasons"]
    json.dumps(invalid, allow_nan=False)


def test_cpi_effective_period_and_distinct_gaps():
    index = cpi()
    index["2026-11"] = 110
    index["2026-12"] = 999
    assert cape_at({}, years(), "2026-12-09", 40, index)["avg"] == 2
    assert cape_at({}, years(), DAY, 40, index)["avg"] == 2.2
    shifted = [
        {"end": f"{y}-10-31", "filed": f"{y}-11-12", "eps": 2}
        for y in range(2016, 2026)
    ]
    index["2016-10"] = 90
    del index["2025-10"]
    # The latest available CPI is September 2025 for the November observation.
    # A fiscal October EPS still cannot be rebased without its own CPI.
    gap = cape_at({}, shifted, "2025-11-28", 40, index)
    assert gap["ref"] == "2025-09" and gap["cape"] is None
    del index["2026-11"]
    assert cape_at({}, years(), DAY, 40, index)["cape"] is None


def test_per_symbol_chronology_unaffected_by_performance_or_splits():
    rows = [
        {"symbol": "A.US", "day": DAY, "years": years(), "price": 40},
        {"symbol": "B.US", "day": DAY, "years": years(), "price": 50},
        {"symbol": "A.US", "day": "2026-11-30", "years": years(), "price": 40},
    ]
    result = cape_series({"rows": rows}, cpi())
    for row in rows:
        row.update(returns={"1": 1e6}, price=row["price"] / 2)
        for r in row["years"]:
            r["eps"] /= 2
    rebuild = cape_series({"rows": rows}, cpi())
    assert result["A.US"][DAY]["hist_n"] == 1
    assert result["B.US"][DAY]["hist_n"] == 0
    assert result["A.US"][DAY]["cape"] == rebuild["A.US"][DAY]["cape"]
    assert result["A.US"]["2026-11-30"]["hist_n"] == 0


@pytest.mark.parametrize("stale", [False, True])
def test_live_failed_or_stale_cpi_cannot_erase_nominal_eps(
    monkeypatch, tmp_path, stale
):
    analyzer = analyze.StockAnalyzer()
    annual = [
        {"year": y, "value": 2, "fp_end": timegm((y, 6, 30, 0, 0, 0))}
        for y in range(2025, 2015, -1)
    ]

    def forbidden(*args, **kwargs):
        raise HTTPError("fred", 403, "Forbidden", None, None)

    monkeypatch.setattr(analyze, "__file__", str(tmp_path / "analysis" / "analyze.py"))
    monkeypatch.setattr(analyze, "urlopen", forbidden)
    monkeypatch.setattr(analyze.time, "sleep", lambda *a: None)
    monkeypatch.setattr(analyze, "monthly_cape_history", lambda *a: {})
    monkeypatch.setattr(analyze, "quote_warning", lambda *a: None)
    if stale:
        monkeypatch.setattr(analyze, "us_monthly_cpi", lambda: {"1900-01": 100})
    monkeypatch.setattr(
        analyzer.fetcher,
        "fetch_financials",
        lambda *a: {"annual_eps": annual, "eps_currency": "USD"},
    )
    monkeypatch.setattr(
        analyzer.fetcher, "fetch_kline", lambda *a, **kw: [{"time": DAY, "close": 40}]
    )
    monkeypatch.setattr(analyzer.fetcher, "fetch_calc_index", lambda *a: {})
    monkeypatch.setattr(analyzer.engine, "analyze_stock", lambda *a, **kw: {})
    analyze._read_daily_cpi.cache_clear()
    try:
        result = analyzer.analyze_symbol(
            "A.US",
            include_market=False,
            prefetched_quote={"last": 40, "sector": "Technology"},
        )["valuation_inputs"]
    finally:
        analyze._read_daily_cpi.cache_clear()
    assert result["annual_eps_observations"] == annual
    assert result["real_eps_history"] == []
    assert result["cpi_month"] is result["cpi_series"] is None
    assert ("stale" if stale else "unavailable") in result["cape_input_gap"]
