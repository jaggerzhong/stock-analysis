"""Download only research inputs. The simulation never calls a live service."""

import argparse
import csv
import io
import json
import os
import subprocess
import time
from datetime import date
from pathlib import Path

from harness.historical_valuation import ISSUERS
from harness.valuation_history import MARKET_TIME, write_json
from watchlist_utils import load_valuation_watchlist


def fetch(folder, stem, cmd):
    path = folder / (stem + ".json")
    if path.is_file():
        return
    for attempt in range(3):
        try:
            run = subprocess.run(
                ["longbridge", *cmd, "--format", "json"],
                cwd=folder,
                text=True,
                capture_output=True,
                timeout=80,
                check=True,
            )
            rows = json.loads(run.stdout)
            if not isinstance(rows, list):
                raise TypeError("Expected a list of daily observations")
            write_json(path, rows)
            print(stem, len(rows), flush=True)
            time.sleep(0.24)
            return
        except (subprocess.SubprocessError, ValueError) as exc:
            if attempt == 2:
                raise RuntimeError(f"Failed to collect {stem}") from exc
            else:
                time.sleep(1 + attempt)


def public_series(folder):
    """Freeze each endpoint once per study. Use a fresh directory to refresh."""
    agent = os.environ.get(
        "SEC_USER_AGENT", "stock-analysis/1.0 historical equity research"
    )

    def fetch_url(url):
        return subprocess.run(
            ["curl", "-fsSL", "--max-time", "90", "--retry", "2", "-A", agent, url],
            check=True,
            capture_output=True,
        ).stdout

    if not (folder / "sp.csv").is_file():
        content = fetch_url(
            "https://raw.githubusercontent.com/datasets/s-and-p-500/main/data/data.csv"
        )
        if b"PE10" not in content.splitlines()[0]:
            raise ValueError("Missing Shiller series")
        (folder / "sp.csv").write_bytes(content)
    if not (folder / "cpi.json").is_file():
        content = fetch_url(
            "https://fred.stlouisfed.org/graph/fredgraph.csv?id=CPIAUCNS"
        )
        reader = csv.reader(io.StringIO(content.decode()))
        if next(reader)[-1] != "CPIAUCNS":
            raise ValueError("Missing CPI series")
        write_json(
            folder / "cpi.json",
            {k[:7]: float(v) for k, v in reader if v not in ("", ".")},
        )
    for symbol in load_valuation_watchlist():
        issuer = ISSUERS.get(symbol, {})
        if issuer.get("exclude_facts"):
            continue
        for cik in [*issuer.get("ciks", []), *issuer.get("cofiled_quarters", {}).values()]:
            path = folder / f"CIK{cik:010d}.json"
            if not path.is_file():
                content = fetch_url(
                    "https://data.sec.gov/api/xbrl/companyfacts/" + path.name
                )
                if int(json.loads(content)["cik"]) != cik:
                    raise ValueError(f"Invalid SEC data for {symbol}")
                path.write_bytes(content)
                time.sleep(0.5)


def download(folder, start, end):
    folder.mkdir(parents=True, exist_ok=True)
    tickers = list(dict.fromkeys(["SPY.US", "QQQ.US", *load_valuation_watchlist()]))
    for symbol in ["US", *tickers]:
        for first in range(start.year, end.year + 1, 3):
            lo, hi = max(start, date(first, 1, 1)), min(end, date(first + 2, 12, 31))
            if symbol == "US":
                cmd = ["market-temp", "US", "--history"]
                kinds = ["temp"]
            else:
                cmd = [
                    "kline",
                    "history",
                    symbol,
                    "--period",
                    "day",
                    "--session",
                    "intraday",
                ]
                kinds = ["forward"] if symbol in ("SPY.US", "QQQ.US") else ["forward", "none"]
            for kind in kinds:
                extra = [] if kind == "temp" else ["--adjust", kind]
                fetch(
                    folder,
                    f"{symbol}_{kind}_{lo}_{hi}",
                    cmd + extra + ["--start", str(lo), "--end", str(hi)],
                )


if __name__ == "__main__":
    from datetime import datetime

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, default=date(2014, 1, 1))
    parser.add_argument("--end", type=date.fromisoformat, default=date(2025, 12, 31))
    a = parser.parse_args()
    if a.end >= datetime.now(MARKET_TIME).date() or a.end <= a.start:
        parser.error("Use a completed historical interval")
    download(a.folder, a.start, a.end)
    public_series(a.folder)
