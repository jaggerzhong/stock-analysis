"""Paired monthly resampling and recovery dates from daily portfolio NAV."""

from datetime import date
from math import expm1, fsum, isfinite, log1p
from numbers import Real
from random import Random

EPSILON = 1e-12  # Do not classify numerical ties as outperformance.


def _number(value, floor):
    if isinstance(value, bool) or not isinstance(value, Real):
        raise TypeError("Expected a numeric observation")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError("Observation out of range") from exc
    if not isfinite(value) or value <= floor:
        raise ValueError(f"Expected a finite observation greater than {floor}")
    return value


def _annual_diff(a, b, months):
    try:
        return expm1(a * 12 / months) - expm1(b * 12 / months)
    except OverflowError as exc:
        raise ValueError("Annual return out of range") from exc


def _quantile(ordered, p):
    index = p * (len(ordered) - 1)
    left = int(index)
    right = min(left + 1, len(ordered) - 1)
    return ordered[left] + (ordered[right] - ordered[left]) * (index - left)


def paired_test(
    active: list[float],
    benchmark: list[float],
    block=12,
    repeats=2000,
    seed=20261218,
) -> dict:
    """Compare aligned monthly simple returns, including idle months.

    Draw the same circular blocks for both portfolios. Truncate only the last
    block to preserve the original horizon. Quantiles describe resampled CAGR
    differences. The 36-month windows use the original chronology, no wrapping.
    """
    if not isinstance(active, (list, tuple)) or not isinstance(
        benchmark, (list, tuple)
    ):
        raise TypeError("Expected two monthly return sequences")
    n = len(active)
    if not n or n != len(benchmark):
        raise ValueError("Expected non-empty, aligned histories")
    if type(block) is not int or not 1 <= block <= n:
        raise ValueError("Block length must be between one and the sample length")
    if type(repeats) is not int or repeats < 1 or type(seed) is not int:
        raise ValueError("Expected a positive repeat count and an integer seed")

    a, b = ([log1p(_number(x, -1)) for x in series] for series in (active, benchmark))
    full, tail = divmod(n, block)
    lengths = [block] * full + ([tail] if tail else [])
    # Cache all possible paired blocks, including the short terminal block.
    aa, bb = a + a, b + b
    blocks = {
        size: [(fsum(aa[i : i + size]), fsum(bb[i : i + size])) for i in range(n)]
        for size in set(lengths)
    }
    rng = Random(seed)
    samples = []
    for _ in range(repeats):
        x, y = zip(*(blocks[size][rng.randrange(n)] for size in lengths))
        samples.append(_annual_diff(fsum(x), fsum(y), n))
    samples.sort()
    windows = max(0, n - 35)
    wins = sum(
        _annual_diff(fsum(a[i : i + 36]), fsum(b[i : i + 36]), 36) > EPSILON
        for i in range(windows)
    )
    return {
        "cagr_diff": _annual_diff(fsum(a), fsum(b), n),
        "p05": _quantile(samples, 0.05),
        "p95": _quantile(samples, 0.95),
        "positive_share": sum(x > EPSILON for x in samples) / repeats,
        "rolling36_wins": wins,
        "rolling36_count": windows,
    }


def drawdown(nav: list[dict], key: str) -> dict:
    """Deepest close-to-close loss, starting with unit capital before day one.

    Use the last equal high before the earliest deepest trough. Recovery is
    the first close returning to that high. Count calendar days from the peak
    to recovery or the last close. For an undated initial high the first
    observed date is the earliest available start of the duration.
    """
    if (
        not isinstance(nav, (list, tuple))
        or not nav
        or not isinstance(key, str)
        or not key
    ):
        raise ValueError("Expected a non-empty NAV history and column name")
    days = []
    values = []
    for row in nav:
        if not isinstance(row, dict) or not isinstance(row.get("day"), str):
            raise TypeError("Expected a dated NAV record")
        day = date.fromisoformat(row["day"])
        if day.isoformat() != row["day"] or (days and day <= days[-1]):
            raise ValueError("Expected strictly increasing YYYY-MM-DD dates")
        days.append(day)
        values.append(_number(row.get(key), 0))

    peak, peak_index = 1.0, -1
    mdd = 0.0
    episode = None
    for i, value in enumerate(values):
        if value >= peak:
            peak, peak_index = value, i
        decline = value / peak - 1
        if decline < mdd:
            mdd = decline
            episode = peak_index, i, peak
    if episode is None:
        return {
            "mdd": 0.0,
            "peak": None,
            "trough": None,
            "recovered": None,
            "underwater_days": 0,
        }
    start, low, high = episode
    recovery = next(
        (days[i] for i in range(low + 1, len(days)) if values[i] >= high), None
    )
    return {
        "mdd": mdd,
        "peak": days[start].isoformat() if start >= 0 else "initial",
        "trough": days[low].isoformat(),
        "recovered": recovery.isoformat() if recovery else None,
        "underwater_days": ((recovery or days[-1]) - days[max(0, start)]).days,
    }
