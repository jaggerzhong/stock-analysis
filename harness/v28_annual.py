"""Extract current-year 10-K operations from the frozen US Companyfacts cache."""

import argparse
import json
from pathlib import Path

from harness.historical_valuation import ISSUERS
from harness.quarterly_history import _filings, _operation, _period
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

REFERENCE = Path(__file__).resolve().parents[1] / "references/v28-annual.json"


def _record(doc):
    row = {k: doc[k] for k in ("cik", "accession", "form", "end", "filed")}
    try:
        # Never treat a later filing's prior-year comparison as a contemporaneous fact.
        period = _period(doc, "FY")
        tag, revenue, operating = _operation(period)
        if doc["fp"] != "FY" or revenue <= 0 or row["end"] >= row["filed"]:
            raise ValueError("Invalid annual statement")
    except ValueError as exc:
        # Keep an invalid accession visible. Dropping it could revive an older report.
        return {**row, "unavailable": str(exc)}
    return {
        **row,
        "start": period[0],
        "revenue_tag": tag,
        "revenue": revenue,
        "operating": operating,
    }


def extract(source):
    """Verify only the input manifest, universe and SEC files needed for extraction."""
    source = Path(source)
    manifest = json.loads((source / "study/results.json").read_bytes())
    panel = source / "inputs/panel.json"
    if sha(panel) != manifest["panel"]:
        raise ValueError("Frozen panel changed")
    data = json.loads(panel.read_bytes())
    symbols = sorted(x["symbol"] for x in data["coverage"] if x["rows"])
    cache = source / "cache"
    records = {}
    for symbol in symbols:
        issuer = ISSUERS[symbol]
        for cik in (*issuer["ciks"], *issuer.get("cofiled_quarters", {}).values()):
            file = cache / f"CIK{cik:010d}.json"
            if sha(file) != manifest["cache"].get(file.name):
                raise ValueError(f"Changed Companyfacts {file.name}")
        records[symbol] = [
            _record(doc)
            for doc in _filings(cache, symbol)
            if doc["form"] in ("10-K", "10-K/A") and doc["filed"] <= data["end"]
        ]
    return {"through": data["end"], "unit": "USD", "records": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", type=Path, help="Write archive instead of checking it")
    args = parser.parse_args()
    data = extract(args.source)
    if args.out:
        write_json(args.out, data)
    elif json.loads(REFERENCE.read_bytes()) != data:
        parser.error("Annual reference differs from frozen source")
    print(
        data["through"], len(data["records"]), sum(map(len, data["records"].values()))
    )


if __name__ == "__main__":
    main()
