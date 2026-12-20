"""Calendar-period diagnostics on aligned, after-cost daily portfolio NAVs."""

from datetime import date
from math import fsum, log1p
from statistics import median

from harness.risk_statistics import EPSILON, _annual_diff, _number, paired_test


def _months(daily, model, benchmark):
    """Keep the first date and the last mark of each consecutive calendar month."""
    starts, ends, marks = [], [], [(1.0, 1.0)]
    prev = None
    for row in daily:
        if not isinstance(row, dict) or not isinstance(row.get("day"), str):
            raise TypeError("Expected a dated NAV record")
        day = date.fromisoformat(row["day"])
        if day.isoformat() != row["day"] or (prev and day <= prev):
            raise ValueError("Expected strictly increasing YYYY-MM-DD dates")
        values = (_number(row.get(model), 0), _number(row.get(benchmark), 0))
        if prev and (day.year, day.month) == (prev.year, prev.month):
            ends[-1], marks[-1] = row["day"], values
        else:
            if prev and (day.year - prev.year) * 12 + day.month - prev.month != 1:
                raise ValueError("Missing calendar month in the NAV history")
            starts.append(row["day"])
            ends.append(row["day"])
            marks.append(values)
        prev = day
    if not starts:
        raise ValueError("Empty NAV history")
    return starts, ends, marks


def _summary(diffs):
    count = len(diffs)
    wins = sum(x > EPSILON for x in diffs)
    return {
        "count": count,
        "wins": wins,
        "win_rate": wins / count if count else None,
        "median": median(diffs) if count else None,
        "worst": min(diffs, default=None),
    }


def evaluate(daily, model="v29", benchmark="watchlist"):
    """Start from unit capital. The caller supplies complete trading months.

    Annual rows and window excess use actual period returns, including partial
    calendar years. Only January–December years enter full_years. Rolling
    summaries use differences of CAGRs. Adjacent windows overlap. The paired
    90% resampling interval follows V2.8 and is unavailable below three months.
    """
    starts, ends, marks = _months(daily, model, benchmark)
    n = len(starts)

    def change(i, j, k):
        return _number(marks[j][k] / marks[i][k] - 1, -1)

    monthly = [[change(i, i + 1, k) for i in range(n)] for k in (0, 1)]
    logs = [[log1p(x) for x in series] for series in monthly]

    def gap(i, j):
        return _annual_diff(fsum(logs[0][i:j]), fsum(logs[1][i:j]), j - i)

    def period(i, j):
        x, y = (change(i, j, k) for k in (0, 1))
        return {
            "start": starts[i],
            "end": ends[j - 1],
            "model_return": x,
            "benchmark_return": y,
            "excess": x - y,
        }

    annual = []
    i = 0
    for j in range(1, n + 1):
        if j == n or starts[j][:4] != starts[i][:4]:
            annual.append(
                {
                    "year": starts[i][:4],
                    "months": j - i,
                    "complete": j - i == 12,
                    **period(i, j),
                }
            )
            i = j

    rolling = {}
    for length in (1, 12, 24, 36):
        windows = [
            {**period(j - length, j), "cagr_diff": gap(j - length, j)}
            for j in range(length, n + 1)
        ]
        rolling[str(length)] = {
            **_summary([x["cagr_diff"] for x in windows]),
            "windows": windows,
        }

    config = {"block": 3, "repeats": 5000, "seed": 20261220}
    if n >= config["block"]:
        paired = {**config, **paired_test(*monthly, **config)}
    else:
        paired = {
            **config,
            "repeats": 0,
            "cagr_diff": gap(0, n),
            "p05": None,
            "p95": None,
            "positive_share": None,
            "rolling36_wins": 0,
            "rolling36_count": 0,
        }
    return {
        "model": model,
        "benchmark": benchmark,
        "months": n,
        "annual": annual,
        "full_years": _summary([x["excess"] for x in annual if x["complete"]]),
        "rolling": rolling,
        "paired": paired,
    }
