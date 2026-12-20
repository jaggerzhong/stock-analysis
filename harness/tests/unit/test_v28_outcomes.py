"""Synthetic V2.8 first-report comparisons. No historical model results needed."""

import json
from copy import deepcopy

import pytest

from harness import v27_outcomes as prior
from harness import v28_outcomes as outcomes
from harness.tests.unit.test_v26_outcomes import reports
from harness.tests.unit.test_v27_outcomes import History


def _model(base, upper, missing=()):
    def forecast(data, price, guides):
        assert data["day"] == "2020-12-31" and price == 25 and guides == []
        if data["symbol"] in missing:
            return {"status": "missing"}
        return {
            "status": "ok",
            **{
                name: {
                    "sales3": sales,
                    "op3": op,
                    "eps3": 1,
                    "sales5": 2 * sales,
                    "op5": 2 * op,
                    "eps5": 2,
                }
                for name, (sales, op) in (("base", base), ("upper", upper))
            },
        }

    return forecast


@pytest.fixture
def panel(monkeypatch):
    history = History()
    history.symbols = ("MU.US", "SMCI.US", "NVDA.US", "UNLISTED")
    actual = reports()
    for q in actual:
        q.update(revenue=100, operating=25)
    monkeypatch.setattr(prior, "first_reports", lambda *args: deepcopy(actual))
    monkeypatch.setattr(outcomes, "first_reports", lambda *args: deepcopy(actual))
    monkeypatch.setattr(prior, "study", _model((420, 110), (450, 130), ["NVDA.US"]))
    monkeypatch.setattr(outcomes, "study", _model((360, 60), (400, 80), ["SMCI.US"]))
    return history, prior.evaluate(history, [])


def test_panel_keeps_disjoint_missing_forecasts_and_same_issuer_flat_control(panel):
    history, frozen = panel
    frozen["rows"].reverse()
    initial = deepcopy(frozen)
    result = outcomes.evaluate(history, [], frozen)
    json.dumps(result, allow_nan=False)
    assert initial == frozen
    assert len(result["rows"]) == 6
    short, long = result["summary"]["3"], result["summary"]["5"]
    assert short["total"] == 3
    assert short["v27_reported"] == short["reported"] == 2
    assert short["v27_only"] == short["v28_only"] == 1
    assert short["unavailable_reasons"] == {"missing": 1}
    assert long["pending"] == long["v27_pending"] == 2
    assert long["matched"]["n"] == 0
    assert long["matched"]["v28"]["sales"]["mean_abs"] is None
    group = short["matched"]
    assert group["n"] == group["companies"] == short["full_ttm"]["n"] == 1
    assert group["v28"]["sales"]["bias"] == pytest.approx(-0.1)
    assert group["v28"]["sales"]["under_rate"] == 1
    assert group["v28"]["sales"]["above_upper_rate"] == 0  # strict tie
    assert group["v28"]["sales"]["beats_flat_rate"] == 0
    assert group["v28"]["margin"]["bias"] == pytest.approx(60 / 360 - 100 / 400)
    assert group["v28"]["margin"]["above_upper_rate"] == 1
    assert group["v28"]["op"]["median_abs"] == pytest.approx(40 / 400)
    assert group["v28"]["op"]["above_upper_rate"] == 1
    assert group["v28"]["op"]["beats_flat_rate"] == 1
    assert group["v27"]["op"]["mean_abs"] == pytest.approx(10 / 400)
    assert group["flat"]["op"]["mean_abs"] == pytest.approx(80 / 400)
    assert group["flat"]["op"]["above_upper_rate"] is None
    assert group["flat"]["margin"]["mean_abs"] == pytest.approx(0.25)
    assert result["rows"][1]["base_sales"] == 720


@pytest.mark.parametrize(
    "edit",
    [
        lambda b: b.update(cutoff="2030-12-31"),
        lambda b: b["rows"].pop(),
        lambda b: b["rows"].append(b["rows"][0]),
        lambda b: b["rows"][0].update(base_sales=1),
        lambda b: b["rows"][0].update(actual_sources=[]),
        lambda b: b["summary"]["3"].update(reported=42),
    ],
)
def test_no_missing_or_changed_baseline_rows(panel, edit):
    history, baseline = panel
    edit(baseline)
    with pytest.raises(ValueError):
        outcomes.evaluate(history, [], baseline)


@pytest.mark.parametrize("change", [{"source": "other"}, {"filed": "2025-01-01"}])
def test_actuals_must_match_including_sources_and_cutoff(panel, monkeypatch, change):
    history, baseline = panel
    first = outcomes.first_reports

    def divergent(*args):
        rows = first(*args)
        rows[-1].update(change)
        return rows

    monkeypatch.setattr(outcomes, "first_reports", divergent)
    with pytest.raises(ValueError, match="Misaligned"):
        outcomes.evaluate(history, [], baseline)


@pytest.mark.parametrize("bad", [(0, 1), (1, float("nan"))])
def test_bad_forecast_cannot_disappear_from_panel(panel, monkeypatch, bad):
    history, baseline = panel
    monkeypatch.setattr(outcomes, "study", _model(bad, (450, 130)))
    with pytest.raises(ValueError, match="Invalid operating forecast"):
        outcomes.evaluate(history, [], baseline)


def test_issuer_equal_medians_vintage_split_and_leader_exclusions():
    rows = []
    for year in (2017, 2018, 2019, 2020):
        leader = year == 2020
        row = {
            "symbol": "NVDA.US" if leader else "MU.US",
            "day": f"{year}-12-31",
            "status": "ok",
            "outcome": "reported",
            "quarters": 3 if leader else 4,
            "actual_sales": 100,
            "actual_op": -10,
            "flat_sales": 100,
            "flat_op": 0,
            "base_sales": 50 if leader else 110,
            "base_op": -12,
            "upper_sales": 120,
            "upper_op": 10,
        }
        rows.append({**row, "v27": dict(row), "pair": "matched"})
    result = outcomes._summary(rows)
    equal = result["issuer_equal"]
    assert equal["n"] == 4 and equal["companies"] == 2
    assert equal["v28"]["sales"]["median_abs"] == pytest.approx(0.3)
    assert equal["v28"]["sales"]["mean_abs"] == pytest.approx(0.3)
    assert equal["v28"]["sales"]["bias"] == pytest.approx(-0.2)
    assert equal["v28"]["sales"]["under_rate"] == 0.5
    assert equal["v28"]["op"]["bias"] == pytest.approx(-0.02)
    assert result["matched"]["v28"]["sales"]["median_abs"] == pytest.approx(0.1)
    assert result["matched"]["v28"]["sales"]["mean_abs"] == pytest.approx(0.2)
    assert result["early"]["n"] == result["full_ttm"]["n"] == 3
    assert result["late"]["n"] == result["by_year"]["2020"]["n"] == 1
    assert result["no_leaders"]["n"] == result["no_nvda"]["n"] == 3
    assert result["no_smci"]["n"] == result["no_sndk"]["n"] == 4
