"""Research-only CAPE reconstructed from dated US 10-Ks and unadjusted closes.

The upstream sector panel has already aligned splits to the observation date.
The CPI window limits publication lag, not subsequent data-vintage revisions.
No reconstruction here creates a live valuation observation.
"""

from datetime import date
from statistics import mean

from analysis.longbridge_data import number


def _month(day):
    return day.year * 12 + day.month - 1


def _month_label(index):
    year, zero_based_month = divmod(index, 12)
    return f"{year:04d}-{zero_based_month + 1:02d}"


def cpi_reference(day):
    """Month-end proxy for the panel. Use two months' lag earlier in a month
    unless the BLS release is confirmed. October 2025 was not published.

    https://www.bls.gov/bls/news-release/cpi.htm
    https://www.bls.gov/schedule/news_release/cpi.htm
    """
    released = day.day >= 25 or date(2026, 12, 10) <= day < date(2027, 1, 1)
    ref = _month_label(_month(day) - (1 if released else 2))
    return "2025-09" if ref == "2025-10" else ref


def _positive(value):
    return not isinstance(value, bool) and (number(value) or 0) > 0


def _earnings(years, cutoff, cpi, ref):
    if not years or len(years) != 10:
        raise ValueError("缺连续十个财年 EPS")
    if not cpi or not _positive(cpi.get(ref)):
        raise ValueError(f"缺 {ref} CPI")
    result = []
    previous = None
    for row in sorted(years, key=lambda y: y["end"]):
        end = date.fromisoformat(row["end"])
        filed = date.fromisoformat(row["filed"])
        if not end < filed < cutoff:
            raise ValueError("财报提交日未早于估值日或日期异常")
        if previous and not 345 <= (end - previous).days <= 380:
            raise ValueError("财年不连续")
        previous = end
        if number(row.get("eps")) is None or isinstance(row["eps"], bool):
            raise ValueError(f"缺 {end} 稀释 EPS")
        month = row["end"][:7]
        if month > ref or not _positive(cpi.get(month)):
            raise ValueError(f"缺可用的 {month} 财年末 CPI")
        value = float(row["eps"]) * float(cpi[ref]) / float(cpi[month])
        if number(value) is None:
            raise ValueError("实际 EPS 无效")
        result.append(value)
    if (cutoff - previous).days > 550:
        raise ValueError("最近财年已过期")
    return result


def _quantile(ordered, q):
    index = (len(ordered) - 1) * q
    start = int(index)
    return ordered[start] + (ordered[start + 1] - ordered[start]) * (index - start)


def _bands(values, avg, legacy=False):
    if len(values) < 36:
        return None
    ordered = sorted(values)
    low, high = (_quantile(ordered, q) for q in (0.25, 0.75))
    mid = (low + high) / 2 if legacy else _quantile(ordered, 0.5)
    return [avg * v for v in (low, mid, high)]


def cape_at(history, years, day, price, cpi):
    """Evaluate a dated observation with at most one prior close per month.

    'rank' is the empirical CDF across all usable months. 'band' uses only
    stable periods. 'raw_band' preserves the old all-month calibration and
    quartile midpoint. Both require the current earnings test.
    """
    cutoff = date.fromisoformat(day)
    # Keep the latest dated observation per prior month. In particular, exclude
    # the current month even when the full reconstructed history is supplied.
    prior = {}
    for stamp, obs in sorted(history.items()):
        if 0 < _month(cutoff) - _month(date.fromisoformat(stamp)) <= 60:
            prior[stamp[:7]] = obs
    sample = [v for v in prior.values() if _positive(v.get("cape"))]
    stable = [float(v["cape"]) for v in sample if v.get("stable") is True]
    ref = cpi_reference(cutoff)
    reasons = []
    result = {
        "day": day,
        "ref": ref,
        "old": None,
        "new": None,
        "avg": None,
        "cape": None,
        "ratio": None,
        "stable": False,
        "rank": None,
        "hist_n": len(sample),
        "good_n": len(stable),
        "raw_band": None,
        "band": None,
        "reasons": reasons,
        "execution": False,
    }
    try:
        eps = _earnings(years, cutoff, cpi, ref)
    except (KeyError, TypeError, AttributeError):
        reasons.append("财报日期或 EPS 字段缺失")
        return result
    except ValueError as exc:
        reasons.append(str(exc))
        return result
    old, new, avg = mean(eps[:5]), mean(eps[5:]), mean(eps)
    result.update(old=old, new=new, avg=avg)
    if min(old, new) > 0:
        ratio = number(max(old, new) / min(old, new))
        result.update(ratio=ratio, stable=ratio is not None and ratio <= 2)
    if not result["stable"]:
        reasons.append("前后五年盈利均值非正或相差超过两倍")
    if avg <= 0:
        reasons.append("十年实际盈利均值非正")
        return result
    if not _positive(price) or not _positive(float(price) / avg):
        reasons.append("缺有效收盘价或 CAPE 无效")
        return result
    cape = float(price) / avg
    values = [float(v["cape"]) for v in sample]
    result["cape"] = cape
    if values:
        result["rank"] = 100 * sum(v <= cape for v in values) / len(values)
    if len(stable) < 36:
        reasons.append(f"过去五年稳定 CAPE 仅 {len(stable)} 个月，需至少 36 个月")
    if result["stable"]:
        result["band"] = _bands(stable, avg)
        result["raw_band"] = _bands(values, avg, legacy=True)
    return result


def cape_series(panel, cpi):
    """Return symbol -> session -> CAPE diagnostics from the frozen SEC panel."""
    series = {}
    for row in sorted(panel["rows"], key=lambda x: x["day"]):
        symbol, day = row["symbol"], row["day"]
        if not symbol.endswith(".US"):
            continue
        history = series.setdefault(symbol, {})
        if day in history:
            raise ValueError(f"Duplicate CAPE observation {symbol} {day}")
        history[day] = cape_at(history, row.get("years"), day, row.get("price"), cpi)
    return series
