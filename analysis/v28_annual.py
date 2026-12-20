"""As-filed revenue CAGR and operating margins over two or three fiscal intervals."""

import json
from datetime import date
from math import isfinite
from pathlib import Path

_ARCHIVE = json.loads(
    (Path(__file__).resolve().parents[1] / "references/v28-annual.json").read_bytes()
)


def _point(row):
    sales, income = row["revenue"], row["operating"]
    start, end = date.fromisoformat(row["start"]), date.fromisoformat(row["end"])
    if (
        row["form"] not in ("10-K", "10-K/A")
        or not row["accession"]
        or not row["revenue_tag"]
        or not 345 <= (end - start).days + 1 <= 380
        or end >= date.fromisoformat(row["filed"])
        or not all(type(v) in (int, float) and isfinite(v) for v in (sales, income))
        or sales <= 0
    ):
        return None
    acc = row["accession"]
    url = f"https://www.sec.gov/Archives/edgar/data/{row['cik']}/{acc.replace('-', '')}/{acc}-index.htm"
    return {**row, "url": url}


def anchor(symbol, day, fiscal_end):
    """Require three consecutive fiscal years, prefer four. Return decimal rates.

    A missing year or issuer change terminates the usable history. Never replace
    a missing point with an older fiscal year or a later comparative column.
    """
    try:
        asof, fiscal = date.fromisoformat(day), date.fromisoformat(fiscal_end)
        if (
            asof.isoformat() != day
            or fiscal.isoformat() != fiscal_end
            or fiscal >= asof
            or _ARCHIVE["unit"] != "USD"
        ):
            return None
        latest = {}
        for row in _ARCHIVE["records"].get(symbol, ()):
            filed, end = row["filed"], row["end"]
            if filed >= day or filed > _ARCHIVE["through"] or end > fiscal_end:
                continue
            old = latest.get(end)
            if old is None or filed > old["filed"]:
                latest[end] = row
            elif filed == old["filed"] and old != row:
                latest[end] = {"filed": filed, "unavailable": "Conflicting filings"}
        points = []
        for end in sorted(latest, reverse=True)[:4]:
            row = latest[end]
            if "unavailable" in row:
                break
            point = _point(row)
            if not point:
                break
            if points and (
                point["cik"] != points[-1]["cik"]
                or (
                    date.fromisoformat(points[-1]["start"]) - date.fromisoformat(end)
                ).days
                != 1
            ):
                break
            points.append(point)
        if len(points) < 3:
            return None
        first, last = points[-1], points[0]
        if (fiscal - date.fromisoformat(last["end"])).days > 365:
            return None
        return {
            "cagr": (last["revenue"] / first["revenue"]) ** (1 / (len(points) - 1)) - 1,
            "margin": last["operating"] / last["revenue"],
            "prior_margin": first["operating"] / first["revenue"],
            "observations": len(points),
            "end": last["end"],
            "filed": max(p["filed"] for p in points),
            "sources": list(reversed(points)),
        }
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
