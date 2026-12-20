"""Synthetic continuous NAVs, including month boundaries and partial years."""

import json
from statistics import median

import pytest

from harness.risk_statistics import paired_test
from harness.v29_stability import evaluate


def _path(pairs, offset=0):
    x = y = 1.0
    rows = []
    for i, (a, b) in enumerate(pairs, offset):
        x *= 1 + a
        y *= 1 + b
        month = f"{2022 + i // 12}-{1 + i % 12:02d}"
        rows.append({"day": month + "-03", "v29": 1.1 * x, "watchlist": 0.9 * y})
        rows.append({"day": month + "-28", "v29": x, "watchlist": y})
    return rows


def test_calendar_years_keep_partial_returns_but_count_only_full_years():
    pairs = [(0.1, 0)] + [(0, 0.01)] * 12 + [(0.01, 0)] * 12 + [(0.05, 0)]
    rows = _path(pairs, offset=11)
    result = evaluate(rows)
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    first, second, third, last = result["annual"]
    assert [r["months"] for r in result["annual"]] == [1, 12, 12, 1]
    assert [r["complete"] for r in result["annual"]] == [False, True, True, False]
    assert first["year"] == "2022"
    assert first["model_return"] == pytest.approx(0.1)
    assert second["start"] == "2023-01-03" and second["end"] == "2023-12-28"
    assert second["benchmark_return"] == pytest.approx(1.01**12 - 1)
    assert third["model_return"] == pytest.approx(1.01**12 - 1)
    assert last["excess"] == pytest.approx(0.05)
    assert result["full_years"] == pytest.approx(
        {"count": 2, "wins": 1, "win_rate": 0.5, "median": 0, "worst": 1 - 1.01**12}
    )


def test_rolling_differences_are_cagrs_and_resampling_matches_existing_test():
    pairs = [(0.12, 0.01)] + [(0, 0)] * 36 + [(-0.05, 0.03)]
    result = evaluate(_path(pairs))
    assert result["months"] == 38
    for n in (1, 12, 24, 36):
        summary = result["rolling"][str(n)]
        windows = summary["windows"]
        assert len(windows) == summary["count"] == 39 - n
        assert summary["wins"] == 1
        assert summary["win_rate"] == pytest.approx(1 / (39 - n))
        assert windows[0]["start"] == "2022-01-03"
        assert windows[-1]["end"] == "2025-02-28"
        assert windows[0]["cagr_diff"] == pytest.approx(
            1.12 ** (12 / n) - 1.01 ** (12 / n)
        )
        assert windows[0]["excess"] == pytest.approx(0.11)
        assert summary["worst"] == pytest.approx(0.95 ** (12 / n) - 1.03 ** (12 / n))
        assert summary["median"] == median(x["cagr_diff"] for x in windows)
    control = paired_test(*zip(*pairs), block=3, repeats=5000, seed=20261220)
    for key, value in control.items():
        assert result["paired"][key] == pytest.approx(value)


def test_short_samples_and_custom_columns_do_not_fabricate_intervals():
    result = evaluate(_path([(0, 0), (0.1, 0.1)]), model="watchlist", benchmark="v29")
    assert result["model"] == "watchlist" and result["benchmark"] == "v29"
    assert result["rolling"]["1"]["wins"] == 0
    assert result["rolling"]["12"]["win_rate"] is None
    assert result["full_years"]["count"] == 0
    assert result["paired"]["cagr_diff"] == 0
    assert result["paired"]["p05"] is None and result["paired"]["p95"] is None
    assert result["paired"]["repeats"] == 0


@pytest.mark.parametrize("value", [False, 0, float("inf"), float("nan"), None])
def test_invalid_intra_month_values_are_rejected(value):
    rows = _path([(0.2, 0.1)])
    rows[0]["watchlist"] = value
    with pytest.raises((TypeError, ValueError)):
        evaluate(rows)


def test_bad_chronology_and_calendar_gaps_fail_closed():
    rows = _path([(0, 0)] * 3)
    for invalid in ([], rows[::-1], rows[:1] * 2, rows[:2] + rows[4:]):
        with pytest.raises(ValueError):
            evaluate(invalid)
