"""Check resampling against direct compounding and dated NAV examples."""

from math import prod
from random import Random
from statistics import quantiles

import pytest

from harness.risk_statistics import drawdown, paired_test


def test_paired_circular_samples_wrap_and_trim_the_last_block():
    a = [0.11, -0.07, 0.12, 0, -0.08, 0.03, 0.01]
    b = [0.09, -0.03, 0.07, 0.01, -0.03, 0.02, 0.06]
    rng = Random(9)

    def gap(indices):
        def gross(series):
            return prod(1 + series[i] for i in indices) ** (12 / len(indices))

        return gross(a) - gross(b)

    differences = []
    for _ in range(100):
        indices = []
        while len(indices) < 7:
            start = rng.randrange(7)
            indices.extend((start + i) % 7 for i in range(3))
        differences.append(gap(indices[:7]))
    cuts = quantiles(differences, n=20, method="inclusive")
    r = paired_test(a, b, block=3, repeats=100, seed=9)
    assert r["cagr_diff"] == pytest.approx(gap(range(7)))
    assert r["p05"] == pytest.approx(cuts[0])
    assert r["p95"] == pytest.approx(cuts[-1])
    assert r["positive_share"] == sum(d > 0 for d in differences) / 100
    assert r["rolling36_count"] == r["rolling36_wins"] == 0
    assert paired_test(a, b, block=3, repeats=100, seed=9) == r


def test_rolling_windows_do_not_wrap_or_count_ties():
    a = [0.12] + [0] * 36 + [-0.05]
    result = paired_test(a, [0] * len(a), repeats=40)
    assert result["rolling36_count"] == 3
    assert result["rolling36_wins"] == 1
    tied = paired_test(a, a, repeats=40)
    assert tied["p05"] == tied["p95"] == tied["cagr_diff"] == 0
    assert tied["positive_share"] == tied["rolling36_wins"] == 0


def test_full_length_single_block_preserves_cagr():
    result = paired_test([0.01] * 12, [0] * 12, repeats=1)
    assert result["cagr_diff"] == pytest.approx(1.01**12 - 1)
    assert result["p05"] == result["p95"] == result["cagr_diff"]
    assert result["positive_share"] == 1


@pytest.mark.parametrize(
    "a,b,opts",
    [
        ([], [], {}),
        ([0], [], {}),
        ([0], [0], {"block": 2}),
        ([0], [0], {"block": 0}),
        ([0], [0], {"block": True}),
        ([0], [0], {"repeats": 0}),
        ([0], [0], {"seed": None}),
        ([0], [-1], {}),
        ([float("nan")], [0], {}),
        ([0], [float("inf")], {}),
        ([False], [0], {}),
        ([0], ["0"], {}),
        ([1e100], [0], {}),
    ],
)
def test_invalid_return_inputs(a, b, opts):
    with pytest.raises((TypeError, ValueError)):
        paired_test(a, b, **{"block": 1, **opts})


def history(*values):
    days = [
        "2024-01-04",
        "2024-01-05",
        "2024-01-08",
        "2024-01-09",
        "2024-01-11",
        "2024-01-12",
    ]
    return [{"day": day, "strategy": value} for day, value in zip(days, values)]


def test_peak_tie_and_exact_recovery():
    # Last equal peak on Friday. The first equally deep trough is on Monday.
    result = drawdown(history(2, 2, 1, 1, 2, 2.5), "strategy")
    assert result == {
        "mdd": -0.5,
        "peak": "2024-01-05",
        "trough": "2024-01-08",
        "recovered": "2024-01-11",
        "underwater_days": 6,
    }


def test_larger_unrecovered_drawdown_overrides_earlier_episode():
    result = drawdown(history(1, 0.9, 2, 1.5, 1.7), "strategy")
    assert result == {
        "mdd": -0.25,
        "peak": "2024-01-08",
        "trough": "2024-01-09",
        "recovered": None,
        "underwater_days": 3,
    }


def test_initial_capital_and_no_drawdown():
    result = drawdown(history(0.75, 0.88, 1.0), "strategy")
    assert result == {
        "mdd": -0.25,
        "peak": "initial",
        "trough": "2024-01-04",
        "recovered": "2024-01-08",
        "underwater_days": 4,
    }
    assert drawdown(history(1.0, 1.2, 1.2), "strategy") == {
        "mdd": 0.0,
        "peak": None,
        "trough": None,
        "recovered": None,
        "underwater_days": 0,
    }


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{}],
        [{"day": "2022-02-29", "strategy": 1}],
        [{"day": "2024-01-04", "other": 1}],
        history(1) + history(1),
        history(1, 2)[::-1],
        history(1, 0),
        history(-1),
        history(True),
        history(float("inf")),
        history(float("nan")),
    ],
)
def test_invalid_nav_inputs(rows):
    with pytest.raises((TypeError, ValueError)):
        drawdown(rows, "strategy")
