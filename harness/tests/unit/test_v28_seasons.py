"""Synthetic checks for independent, overlapping forecast-origin panels."""

import json
from datetime import date, timedelta

import pytest

from harness import v28_seasons as seasons


class History:
    cache = None
    end = "2025-08-01"
    symbols = ("MATCH", "OLD_ONLY", "NEW_ONLY", "UNLISTED")
    months = (
        "2020-09-30",
        "2020-03-31",
        "2020-03-31",
        "2020-06-30",
        "2020-12-31",
        "2020-02-28",
        "2025-09-30",
    )

    def __init__(self):
        self.origins = {
            "2020-03-31": "2019-12-31",
            "2020-06-30": "2020-03-31",
            "2020-09-30": "2020-06-30",
        }

    def price(self, symbol, day):
        assert day in self.origins
        return None if symbol == "UNLISTED" else 25.0

    def inputs(self, symbol, day):
        assert symbol != "UNLISTED"
        return {
            "day": day,
            "symbol": symbol,
            "qs": [{"end": self.origins[day], "operating": -2, "revenue": 90}],
            "context": {},
        }


def _projection(delta):
    base = {"sales3": 400 + delta, "op3": 80, "sales5": 400 + 2 * delta, "op5": 90}
    return {"status": "ok", "base": base, "upper": {**base, "op3": 100, "op5": 120}}


def _candidate(data, price, guides):
    assert price == 25 and guides == ["dated"]
    if data["symbol"] == "OLD_ONLY":
        return {"status": "missing"}
    return _projection(4 * int(data["day"][5:7]))


@pytest.fixture
def reports(monkeypatch):
    def previous(data, price, guides):
        assert price == 25 and guides == ["dated"]
        if data["symbol"] == "NEW_ONLY":
            return {"status": "missing"}
        return _projection(-20)

    actual = []
    for year in (2022, 2023, 2024, 2025):
        for end in ("03-31", "06-30", "09-30", "12-31"):
            stamp = f"{year}-{end}"
            actual.append(
                {
                    "end": stamp,
                    "filed": (
                        date.fromisoformat(stamp) + timedelta(days=30)
                    ).isoformat(),
                    "source": stamp,
                    "revenue": 100,
                    "operating": 20,
                }
            )
    monkeypatch.setattr(seasons.v27_model, "study", previous)
    monkeypatch.setattr(seasons, "first_reports", lambda *args: actual)
    return actual


def test_separate_origins_and_horizons_use_only_the_matching_issuer(reports):
    result = seasons.evaluate(History(), ["dated"], _candidate)
    json.dumps(result, allow_nan=False)
    assert set(result) == {"03", "06", "09"}
    for month, horizons in result.items():
        assert set(horizons) == {"3", "5"}
        for years, group in horizons.items():
            scale = 1 if years == "3" else 2
            assert group["n"] == group["companies"] == 1
            assert group["v27"]["sales"]["bias"] == pytest.approx(-0.05 * scale)
            assert group["v28"]["sales"]["bias"] == pytest.approx(
                int(month) / 100 * scale
            )
            assert group["flat"]["sales"]["bias"] == pytest.approx(-0.1)
            assert group["flat"]["op"]["bias"] == pytest.approx(-0.22)


def test_first_report_cutoff_is_inclusive_and_missing_years_are_empty(reports):
    history = History()
    history.end = "2023-04-29"
    result = seasons.evaluate(history, ["dated"], _candidate)
    assert [result[m]["3"]["n"] for m in ("03", "06", "09")] == [1, 0, 0]
    assert all(v["5"]["v28"]["op"]["mean_abs"] is None for v in result.values())
    history.end = "2023-04-30"
    result = seasons.evaluate(history, ["dated"], _candidate)
    assert [result[m]["3"]["n"] for m in ("03", "06", "09")] == [1, 1, 0]


@pytest.mark.parametrize("duplicated", [False, True])
def test_no_replacement_of_missing_or_ambiguous_first_reports(reports, duplicated):
    if duplicated:
        reports.append(dict(reports[0]))
    else:
        reports.pop(0)
    result = seasons.evaluate(History(), ["dated"], _candidate)
    assert result["03"]["3"]["n"] == 0
    assert result["03"]["5"]["n"] == result["06"]["3"]["n"] == 1


def test_shared_actual_target_kept_once_in_each_distinct_origin_month(reports):
    history = History()
    history.origins = {
        **history.origins,
        "2020-06-30": "2019-12-31",
        "2021-03-31": "2019-12-31",
    }
    history.months = (*history.months, "2021-03-31")
    result = seasons.evaluate(history, ["dated"], _candidate)
    assert result["03"]["3"]["n"] == result["06"]["3"]["n"] == 1


def test_invalid_operating_forecast_cannot_disappear_as_a_missing_year(reports):
    with pytest.raises(ValueError, match="seasonal operating forecast"):
        seasons.evaluate(History(), ["dated"], lambda *args: _projection(float("nan")))
