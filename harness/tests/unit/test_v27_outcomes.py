"""Match first reports to the operating path used by the V2.7 DCF."""

import json

import pytest

from analysis.v26_ceiling import ceiling
from harness import v27_outcomes as outcomes
from harness.tests.unit.test_v26_outcomes import reports


class History:
    cache = None
    symbols = ("MU.US", "COIN.US", "UNLISTED")
    months = ("2020-11-30", "2020-12-31", "2020-12-31", "2027-12-31")
    end = "2024-12-31"

    def price(self, symbol, day):
        assert day == "2020-12-31"
        return None if symbol == "UNLISTED" else 25

    def inputs(self, symbol, day):
        return {
            "symbol": symbol,
            "day": day,
            "shares": 10,
            "context": {"net_debt": 0},
            "qs": [
                {
                    "end": end,
                    "filed": filed,
                    "revenue": 90,
                    "prior_revenue": 85,
                    "operating": 45,
                    "prior_operating": 20,
                    "fcf": 10,
                }
                for end, filed in (
                    ("2020-09-30", "2020-11-02"),
                    ("2020-06-30", "2020-08-03"),
                    ("2020-03-31", "2020-05-01"),
                    ("2019-12-31", "2020-02-03"),
                )
            ],
        }


def test_matches_transitional_dcf_and_flat_on_the_same_dates(monkeypatch):
    history = History()
    actual = reports()
    for q in actual:
        q.update(revenue=200, operating=90)
    monkeypatch.setattr(outcomes, "first_reports", lambda *args: actual)
    result = outcomes.evaluate(history, [])
    json.dumps(result, allow_nan=False)
    assert len(result["rows"]) == 4
    short, long = result["summary"]["3"], result["summary"]["5"]
    assert short["n"] == short["reported"] == short["full_ttm"]["n"] == 1
    assert short["above_upper_sales"] == short["above_upper_op"] == 1
    assert short["base_beats_flat_sales"] == 1
    assert short["flat"]["sales_mae_usdm"] == 440
    assert short["flat"]["op_mae_usdm"] == 180
    assert long["n"] == 0 and long["pending"] == 1
    assert short["unavailable"] == long["unavailable"] == 1
    start = history.inputs("MU.US", "2020-12-31")
    paths = ceiling(start, 25)["horizons"]
    for row in result["rows"]:
        if row["symbol"] != "MU.US":
            assert "actual_op" not in row
            continue
        year = row["years"]
        assert row["target"] == f"{2020 + year}-09-30"
        for k in ("base", "upper"):
            margin = paths["5"][k + "_margin"]
            sales = paths[str(year)][k + "_sales"]
            expected = 0.5 + (margin - 0.5) * year / 5
            assert row[k + "_sales"] == pytest.approx(sales)
            assert row[k + "_op"] == pytest.approx(sales * expected)


@pytest.mark.parametrize(
    ("cutoff", "missing", "expected"),
    [
        ("2023-10-31", False, "pending"),
        ("2023-11-01", False, "reported"),
        ("2024-12-31", True, "gap"),
    ],
)
def test_no_unpublished_or_incomplete_actuals(monkeypatch, cutoff, missing, expected):
    history = History()
    history.symbols = ("MU.US",)
    history.end = cutoff
    actual = reports()
    if missing:
        actual.pop(1)
    monkeypatch.setattr(outcomes, "first_reports", lambda *args: actual)
    result = outcomes.evaluate(history, [])
    summary = result["summary"]["3"]
    assert summary[expected] == 1
    assert summary["base"]["n"] == summary["flat"]["n"] == int(expected == "reported")
    row = result["rows"][0]
    if expected == "reported":
        assert row["actual_op"] == -8
        assert row["actual_filed"][-1] == cutoff
        assert row["base_op_ae_over_sales"] == pytest.approx((row["base_op"] + 8) / 400)
    else:
        assert "actual_sales" not in row and "base_op_ae_over_sales" not in row


def test_duplicate_target_excluded_from_both_forecast_and_control(monkeypatch):
    history = History()
    history.symbols = ("MU.US",)
    forecasts = list(outcomes._forecasts(history, [], "MU.US", ["2020-12-31"]))
    duplicate = {**forecasts[0], "day": "2021-12-31"}
    monkeypatch.setattr(outcomes, "_forecasts", lambda *args: [*forecasts, duplicate])
    monkeypatch.setattr(outcomes, "first_reports", lambda *args: reports())
    summary = outcomes.evaluate(history, [])["summary"]["3"]
    assert summary["duplicates"] == summary["base"]["n"] == summary["flat"]["n"] == 1
