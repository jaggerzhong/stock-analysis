"""Regression checks for selection, exposure diagnostics and paired controls."""

import pytest

from harness.v28_replay import _check_daily, _score, assess, smooth_exposure


def test_old_controls_must_align_daily():
    x = {"day": "2025-01-02", "v1": 1.02, "v27": 1.01, "watchlist": 1.0}
    _check_daily([dict(x, v28=1.1)], [x])
    for wrong in ([], [dict(x, v27=2)], [dict(x, day="2025-01-03")]):
        with pytest.raises(ValueError):
            _check_daily([x], wrong)


def test_extension_has_no_annualized_or_pass_claim():
    block = {"watchlist": {"final": 1.1, "mdd": -0.1, "cagr": 3.0}}
    assert _score("extension", {}, block, [], True) == {}
    assert block["watchlist"]["return"] == pytest.approx(0.1)
    assert not {"cagr", "pass"} & block["watchlist"].keys()


def test_stages_need_both_horizons_and_stresses():
    group = {
        "n": 5,
        "v27": {"margin": {"median_abs": 0.1}, "sales": {"median_abs": 0.3}},
        "v28": {"margin": {"median_abs": 0.08}, "sales": {"median_abs": 0.2}},
    }
    summary = {n: {"matched": group, "v27_only": 0} for n in ("3", "5")}
    tests = {k: {"models": {"v28": {"pass": True}}} for k in ("main", "no_sndk")}
    assert assess(tests, summary)["stage"] == "forward_validation"
    tests["no_sndk"]["models"]["v28"]["pass"] = False
    assert assess(tests, summary)["stage"] == "research"
    summary["5"]["v27_only"] = 1
    assert not assess(tests, summary)["forecast_pass"]
    summary["5"]["v27_only"] = 0
    group["v28"]["margin"]["median_abs"] = 0.1
    assert not assess(tests, summary)["forecast_pass"]


@pytest.mark.parametrize(
    "breadth,expected", [(0, 0.9), (0.2, 0.95), (0.4, 1), (7 / 19, 0.9921052631578947)]
)
def test_exploratory_exposure_changes_continuously(breadth, expected):
    assert smooth_exposure({"defensive": True, "breadth": breadth}) == pytest.approx(
        expected
    )
    assert smooth_exposure({"defensive": False, "breadth": breadth}) == 1
    with pytest.raises(ValueError):
        smooth_exposure({"defensive": True, "breadth": 1.1})
