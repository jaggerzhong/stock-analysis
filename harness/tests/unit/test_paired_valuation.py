"""Replay parity, model eligibility, cash-flow arithmetic and date controls."""

import json

import pytest

from analysis.paired_valuation import combine, compare
from harness.historical_valuation import estimate, month


def _row(symbol="AAPL.US", years=10):
    return {
        "symbol": symbol,
        "day": "2025-03-31",
        "price": 40.0,
        "years": [
            {
                "end": f"{year}-12-31",
                "filed": f"{year + 1}-02-12",
                "shares": 100.0,
                "eps": 1.5,
                "revenue": 1000.0,
                "operating_income": 200.0,
                "cfo": 200.0,
                "capex": 80.0,
                "fcf": 120.0,
            }
            for year in range(2025 - years, 2025)
        ],
    }


def _cape():
    return {
        "stable": True,
        "raw_band": [10.5, 12.75, 15.0],
        "band": [12.0, 13.0, 14.0],
        "hist_n": 48,
        "good_n": 36,
    }


def test_legacy_matches_annual_engine_and_keeps_dcf_when_cape_unavailable():
    row = _row()
    values = _cape()
    inputs = {
        "filed": row["years"][-1]["filed"],
        "fiscal_end": row["years"][-1]["end"],
        "accession": "test",
        "fcf": [{"value": y["fcf"], "currency": "USD"} for y in reversed(row["years"])],
        "eps": [y["eps"] for y in reversed(row["years"])],
        "shares": row["years"][-1]["shares"],
    }
    past = {month(row["day"]) - i: 7 if i <= 24 else 10 for i in range(1, 49)}
    engine = estimate(row["symbol"], row["day"], row["price"], inputs, past)
    old = compare(row, values)["old"]
    assert old["dcf_band"] == [engine[k] for k in ("dcf_low", "dcf", "dcf_high")]
    assert old["band"] == [engine[k] for k in ("dual_low", "dual", "dual_high")]
    assert not old["cape_missing"] and not old["disagreement"]
    fallback = compare(row, None)["old"]
    assert fallback["band"] == old["dcf_band"] and fallback["cape_missing"]
    values["raw_band"] = [40, 50, 60]
    conflict = compare(row, values)["old"]
    assert conflict["disagreement"] and conflict["band"] is None
    assert conflict["dcf_band"] == old["dcf_band"]


def test_no_current_price_or_forward_labels_in_either_method():
    row, cape = _row(), _cape()
    first = compare(row, cape)
    row.update(price=1, returns={"1": 1.8}, market_rank=0.9)
    cape.update(rank=1, cape=0.02)
    assert first == compare(row, cape)
    assert all(v["execution"] is False and v["band"] for v in first.values())
    json.dumps(first, allow_nan=False)


@pytest.mark.parametrize("key", ["filed", "end", "currency", "shares"])
def test_dates_currency_and_share_units_fail_closed(key):
    row = _row()
    row["years"][-1][key] = {
        "filed": row["day"],
        "end": "2023-12-31",
        "currency": "CNY",
        "shares": 0,
    }[key]
    assert all(
        v["reasons"] and v["band"] is None for v in compare(row, _cape()).values()
    )


def test_reject_stale_reports_mispaired_cape_and_short_eps_history():
    row = _row()
    assert not compare({**row, "day": "2026-08-31"}, None)["new"]["band"]
    for field, value in (("symbol", "MSFT.US"), ("day", "2025-04-01")):
        with pytest.raises(ValueError, match="CAPE"):
            compare(row, {**_cape(), field: value})
    short = compare(_row(years=9), _cape())
    assert short["new"]["band"] and short["combined"]["band"] is None
    assert short["old"]["cape_missing"]


def test_gordon_when_growth_is_constant_and_no_double_reinvestment_charge():
    row = _row()
    for i, y in enumerate(row["years"]):
        scale = 1.025 ** (i - 9)
        for key in ("revenue", "operating_income", "eps", "cfo", "capex", "fcf"):
            y[key] *= scale
    new = compare(row, None)["new"]
    assert new["growth"] == pytest.approx(0.025)
    assert new["band"][1] == pytest.approx(1.2 * 1.025 / (new["rate"] - 0.025))
    assert new["mature_margin"] == pytest.approx(0.12)
    assert 0 < new["terminal_fraction"] < 1
    for y in row["years"]:
        y["eps"] /= 5
        y["shares"] *= 5
    split = compare(row, None)["new"]
    assert split["band"] == pytest.approx([v / 5 for v in new["band"]])


def test_capped_growth_and_terminal_reinvestment_leave_first_two_years_intact():
    row = _row("NVDA.US")
    for y in row["years"][-3:]:
        y.update(fcf=180, capex=20)
    row["years"][-4]["revenue"] = 100
    new = compare(row, None)["new"]
    assert new["growth"] == pytest.approx(0.20)
    assert new["initial_margin"] == new["normal_margin"] == pytest.approx(0.15)
    assert new["mature_margin"] == pytest.approx(0.15 * (1 - 0.025 / 0.15))
    assert new["cash_per_share_y1_y5_y10"][0] == pytest.approx(1.5 * 1.20)


@pytest.mark.parametrize(
    "key,val",
    [
        ("cfo", None),
        ("capex", -1),
        ("fcf", 123),
        ("eps", float("nan")),
        ("operating_income", None),
        ("revenue", False),
    ],
)
def test_no_imputation_of_broken_annual_fields(key, val):
    row = _row()
    row["years"][-2][key] = val
    result = compare(row, _cape())
    assert result["new"]["reasons"] and result["combined"]["band"] is None
    json.dumps(result, allow_nan=False)


def test_platform_buildout_must_be_funded_by_growing_operations():
    row = _row("MSFT.US")
    row["years"][-1].update(capex=240, fcf=-40)
    investing = compare(row, None)
    assert investing["old"]["band"] is None and investing["new"]["band"]
    assert investing["new"]["cash_per_share_y1_y5_y10"][0] < 0
    assert not compare({**row, "symbol": "SMCI.US"}, None)["new"]["band"]
    row["years"][-1].update(cfo=180, fcf=-60)
    assert not compare(row, None)["new"]["band"]


def test_cycle_keeps_loss_years_and_rejects_incomplete_average():
    row = _row("SNDK.US", years=5)
    row["years"][1].update(fcf=-220, capex=420)
    r = compare(row, None)
    assert r["new"]["normal_margin"] == pytest.approx((4 * 120 - 220) / 5000)
    assert r["old"]["cycle_sensitive"] and r["old"]["dcf_band"] is None
    row["years"].pop(0)
    assert not compare(row, None)["new"]["band"]


def test_utility_uses_covered_dividend_and_exclusions_remain_excluded():
    row = _row("DUK.US")
    for y in row["years"]:
        y.update(dps=1.1, fcf=-20, capex=220)
    result = compare(row, None)["new"]
    assert result["method"] == "dividend" and result["band"]
    row["years"][-2]["eps"] = 1
    assert not compare(row, None)["new"]["band"]
    for name in ("SPCX.US", "BABA.US", "SBSW.US", "2513.HK", "COIN.US"):
        assert not compare(_row(name), None)["new"]["band"]


def test_intersection_needs_stable_history_and_preserves_cash_midpoint():
    new = {"band": [8, 10, 12]}
    cape = {**_cape(), "band": [9, 11, 14]}
    assert combine(new, cape)["band"] == [9, 10, 12]
    for patch in (
        {"stable": False},
        {"good_n": 35},
        {"good_n": None},
        {"band": [11, 12, 14]},
        {"band": [13, 14, 18]},
        {"band": [9, 22, 30]},
    ):
        result = combine(new, {**cape, **patch})
        assert result["band"] is None and result["reasons"]
