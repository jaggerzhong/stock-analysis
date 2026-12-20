"""Read-only Longbridge quarterly estimates. Run `python -m harness.v25_snapshots -h`.

Capture records local receipt time. Compare uses only finished captures known by
the explicit cutoff, and measures consensus changes, not analyst vote counts.
"""

import argparse
import json
import re
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from harness.close_session import read_command
from harness.valuation_continuity import split_dates
from harness.valuation_history import MARKET_TIME, write_json
from watchlist_utils import load_watchlist

UTC_ZONE = timezone.utc  # noqa: UP017 - support the system Python 3.9
ARCHIVE = Path(__file__).parent / "data" / "v25-snapshots"
METRICS = {
    "revenue",
    "ebit",
    "net_income",
    "normalized_net_income",
    "eps",
    "normalized_eps",
}
KEY = (
    "provider",
    "endpoint",
    "symbol",
    "report_type",
    "fiscal_year",
    "fiscal_period",
    "currency",
    "metric",
)
SYMBOL = re.compile(r"\.?[A-Z0-9][A-Z0-9.-]{0,24}\.[A-Z]{2,4}")


def _stamp(value):
    if isinstance(value, str):
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("Timestamp requires a time zone")
    return value.astimezone(UTC_ZONE)


def _symbols(symbols):
    if not symbols or any(
        not isinstance(s, str) or not SYMBOL.fullmatch(s) for s in symbols
    ):
        raise ValueError("Expected exchange-qualified symbols, e.g. NVDA.US")
    return list(dict.fromkeys(symbols))


def _number(value):
    # Provider estimates are decimal strings. Reject booleans, NaN, infinity and exponents.
    if not re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,18})?", str(value)):
        raise ValueError("Invalid consensus estimate")
    return Decimal(str(value))


def _period(year, quarter):
    if (
        type(year) is not int
        or not 1900 <= year <= 9999
        or quarter not in ("1", "2", "3", "4")
    ):
        raise ValueError("Invalid fiscal period")
    return year, quarter


def extract(symbol, raw, observed_at):
    """Require a positive revenue anchor. Some old EPS-only rows look unreleased."""
    _symbols([symbol])
    observed = _stamp(observed_at)
    if (
        not isinstance(raw, dict)
        or raw.get("current_period") != "qf"
        or not isinstance(raw.get("list"), list)
    ):
        raise ValueError("No quarterly consensus")
    currency = raw.get("currency")
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError("Invalid currency")
    periods = {}
    reported = (0, "0")
    for item in raw["list"]:
        target = _period(item["fiscal_year"], str(item["fiscal_period"]))
        fields = item["details"]
        details = {d["key"]: d for d in fields}
        if target in periods or len(details) != len(fields):
            raise ValueError("Duplicate period or metric")
        periods[target] = details
        if any(
            d.get("is_released") is True or d.get("actual") not in ("", None)
            for d in fields
        ):
            reported = max(reported, target)
    rows = []
    for (year, quarter), details in sorted(periods.items()):
        if (year, quarter) <= reported or any(
            d.get("is_released") is not False for d in details.values()
        ):
            continue
        if "revenue" not in details:
            continue
        estimates = {
            k: _number(details[k]["estimate"])
            for k in sorted(METRICS & details.keys())
            if details[k].get("estimate") not in ("", None)
        }
        if estimates.get("revenue", 0) <= 0:
            continue
        for name, value in estimates.items():
            rows.append(
                {
                    "provider": "longbridge",
                    "endpoint": "consensus",
                    "symbol": symbol,
                    "report_type": "qf",
                    "fiscal_year": year,
                    "fiscal_period": quarter,
                    "currency": currency,
                    "metric": name,
                    "estimate": format(value, "f"),
                    "observed_at": observed.isoformat(),
                    "is_released": False,
                    "source": f"longbridge consensus {symbol}",
                }
            )
    return rows


def capture(symbols, archive=ARCHIVE):
    """Append a single immutable capture. Do not accept a caller-supplied vintage."""
    rows, excluded, splits = [], {}, {}
    for symbol in _symbols(symbols):
        raw = read_command("consensus", symbol, "--lang", "en")
        try:
            found = extract(symbol, raw, datetime.now(UTC_ZONE))
        except (KeyError, AttributeError, ValueError, TypeError):
            excluded[symbol] = "invalid_or_unavailable_consensus"
            continue
        if not found:
            excluded[symbol] = "no_eligible_unreleased_quarter"
            continue
        rows.extend(found)
        splits[symbol] = split_dates(
            read_command("corp-action", symbol, "--lang", "en")
        )
    completed = datetime.now(UTC_ZONE)
    path = Path(archive) / completed.strftime("snapshot-%Y%m%dT%H%M%S%fZ.json")
    write_json(
        path,
        {
            "schema": 1,
            "execution": False,
            "completed_at": completed.isoformat(),
            "rows": rows,
            "excluded": excluded,
            "stock_splits": splits,
        },
        immutable=True,
    )
    return path


def _validate(row, completed):
    key = tuple(row[k] for k in KEY)
    _symbols([row["symbol"]])
    _period(row["fiscal_year"], row["fiscal_period"])
    observed = _stamp(row["observed_at"])
    if (
        observed > completed
        or row.get("is_released") is not False
        or row.get("actual") not in (None, "")
        or row["provider"] != "longbridge"
        or row["endpoint"] != "consensus"
        or row["report_type"] != "qf"
        or not re.fullmatch("[A-Z]{3}", row["currency"])
        or row["metric"] not in METRICS
    ):
        raise ValueError("Invalid or released estimate")
    estimate = _number(row["estimate"])
    if row["metric"] == "revenue" and estimate <= 0:
        raise ValueError("Invalid revenue")
    return key, observed, estimate


def _split_safe(days, old, new):
    if not isinstance(days, list):
        return False
    first = old.astimezone(MARKET_TIME).date()
    last = new.astimezone(MARKET_TIME).date()
    return not any(first <= date.fromisoformat(day) <= last for day in days)


def compare(snapshots, as_of):
    """Pair adjacent observations for each series, independent of file names and order."""
    cutoff = _stamp(as_of)
    series = {}
    captures = 0
    for snapshot in snapshots:
        completed = _stamp(snapshot["completed_at"])
        if completed > cutoff:
            continue
        if snapshot.get("schema") != 1 or not isinstance(snapshot.get("rows"), list):
            raise ValueError("Invalid snapshot")
        captures += 1
        records = {}
        for row in snapshot["rows"]:
            key, observed, estimate = _validate(row, completed)
            if key in records:
                raise ValueError("Duplicate metric in snapshot")
            records[key] = (observed, estimate)
        for key, (observed, estimate) in records.items():
            if records.get((*key[:-1], "revenue"), (None,))[0] != observed:
                raise ValueError("Missing concurrent revenue anchor")
            events = series.setdefault(key, {})
            value = (estimate, snapshot.get("stock_splits", {}).get(key[2]), completed)
            if events.setdefault(observed, value) != value:
                raise ValueError("Conflicting observations at identical time")
    rows = []
    skipped = 0
    stale = 0
    for key, events in sorted(series.items()):
        # A late-finishing run may contain older estimates. It cannot rewrite
        # an already visible pair or become the next revision baseline.
        times = []
        for stamp in sorted(events, key=lambda t: (events[t][2], t)):
            if times and stamp < times[-1]:
                stale += 1
                continue
            times.append(stamp)
        for j in range(1, len(times)):
            old, new = times[j - 1], times[j]
            a, _, known = events[old]
            b, splits, completed = events[new]
            if key[-1] in {"eps", "normalized_eps"} and not _split_safe(
                splits, old, new
            ):
                skipped += 1
                continue
            diff = b - a
            rows.append(
                {
                    **dict(zip(KEY, key)),
                    "previous_at": old.isoformat(),
                    "observed_at": new.isoformat(),
                    "available_at": max(known, completed).isoformat(),
                    "previous_estimate": str(a),
                    "estimate": str(b),
                    "delta": str(diff),
                    "revision_fraction": float(diff / abs(a)) if a else None,
                    "direction": "up" if diff > 0 else "down" if diff < 0 else "flat",
                }
            )
    counts = Counter(r["direction"] for r in rows)
    summary = {
        "snapshots": captures,
        "pairs": len(rows),
        "skipped_eps": skipped,
        "late_stale_metrics": stale,
        **{name: counts[name] for name in ("up", "down", "flat")},
    }
    return {
        "as_of": cutoff.isoformat(),
        "execution": False,
        "summary": summary,
        "rows": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    collect = sub.add_parser("capture", help="Append one read-only capture")
    choices = collect.add_mutually_exclusive_group()
    choices.add_argument("--symbols", nargs="+")
    choices.add_argument("--watchlist", type=Path, help="JSON with watchlist[].symbol")
    check = sub.add_parser(
        "compare", help="Compare snapshot*.json files without network access"
    )
    check.add_argument(
        "--as-of", required=True, help="ISO timestamp with explicit offset"
    )
    check.add_argument("--out", type=Path)
    for command in (collect, check):
        command.add_argument("--archive", type=Path, default=ARCHIVE)
    args = parser.parse_args(argv)
    if args.command == "capture":
        if args.watchlist:
            symbols = [
                x["symbol"] for x in json.loads(args.watchlist.read_text())["watchlist"]
            ]
        else:
            symbols = args.symbols or load_watchlist()
        path = capture(symbols, args.archive)
        snapshot = json.loads(path.read_text())
        print(
            json.dumps(
                {
                    "file": str(path),
                    "completed_at": snapshot["completed_at"],
                    "metrics": len(snapshot["rows"]),
                    "excluded": snapshot["excluded"],
                }
            )
        )
        if not snapshot["rows"]:
            raise SystemExit(1)
        return
    paths = sorted(args.archive.glob("snapshot*.json"))
    if not paths:
        parser.error("No snapshot*.json archives found")
    result = compare((json.loads(path.read_text()) for path in paths), args.as_of)
    if args.out:
        if args.out.parent.resolve() == args.archive.resolve() and args.out.match(
            "snapshot*.json"
        ):
            parser.error("snapshot*.json names are reserved for archive input")
        write_json(args.out, result, immutable=True)
    print(
        json.dumps(
            result["summary"] if args.out else result,
            ensure_ascii=False,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
