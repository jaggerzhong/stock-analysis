"""Frozen customer cash-investment evidence, never supplier bookings.

Emit at the first 10-Q/K filing after a public link is known. The caller
must use day < decision_day. A company's total investment includes unrelated
projects. Productive assets may be broader than PP&E, so never switch tags
within a comparison or add one tag to another.
"""

import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from harness.quarterly_history import (
    CAPEX,
    PRODUCTIVE,
    SPANS,
    _date,
    _days,
    _number,
    _period,
)

LINKS = Path(__file__).resolve().parents[1] / "references/customer-links.json"
PREVIOUS = {"Q2": "Q1", "Q3": "Q2", "FY": "Q3"}


def _reports(path, cik, tag):
    payload = json.loads(path.read_bytes())
    if int(payload["cik"]) != cik:
        raise ValueError(f"Wrong CIK in {path}")
    filings = {}
    facts = payload["facts"].get("us-gaap", {})
    for key in ("Assets", tag):
        for r in facts.get(key, {}).get("units", {}).get("USD", []):
            fp, form = r.get("fp"), r.get("form")
            if fp not in SPANS or form != ("10-K" if fp == "FY" else "10-Q"):
                continue
            acc = r["accn"]
            if acc not in filings:
                filings[acc] = {
                    "filed": r["filed"],
                    "fp": fp,
                    "end": r["end"],
                    "facts": defaultdict(lambda: defaultdict(set)),
                    "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/"
                    f"{acc.replace('-', '')}/{acc}-index.htm",
                }
            doc = filings[acc]
            if fp != doc["fp"] or r["filed"] != doc["filed"]:
                raise ValueError(f"Inconsistent filing metadata {acc}")
            doc["end"] = max(doc["end"], r["end"])
            if key == tag and r.get("start"):
                doc["facts"][r["start"], r["end"]][tag].add(r.get("val"))
    return sorted(filings.values(), key=lambda d: (d["filed"], d["end"]))


def _quarter(doc, previous, tag):
    # Both columns come from the same accession. For Q2-Q4 subtract the
    # preceding report's matching YTD columns for BOTH years.
    fp = doc["fp"]
    if fp != "Q1" and (not previous or previous["fp"] != PREVIOUS[fp]):
        raise ValueError("Missing adjacent YTD")
    values, lengths = [], []
    for prior in (False, True):
        start, end, facts = _period(doc, fp, prior)
        value = _number(facts, tag)
        length = _days(end, start) + 1
        if fp != "Q1":
            old_start, old_end, old = _period(previous, previous["fp"], prior)
            length = _days(end, old_end)
            if old_start != start or not 80 <= length <= 102:
                raise ValueError("Mismatched fiscal periods")
            value -= _number(old, tag)
            direct = doc["facts"].get((_date(old_end, 1), end), {})
            if tag in direct and _number(direct, tag) != value:
                raise ValueError("Reported and reconstructed quarter disagree")
        values.append(value)
        lengths.append(length)
    if values[0] < 0 or values[1] <= 0 or abs(lengths[0] - lengths[1]) > 7:
        raise ValueError("Invalid cash investment comparison")
    return values


def _history(cache, config):
    cik = config["cik"]
    tag = {"ppe": CAPEX, "productive": PRODUCTIVE}[config["tag"]]
    path = cache / f"CIK{cik:010d}.json"
    if not path.is_file():
        return
    previous = None
    for doc in _reports(path, cik, tag):
        if not 0 < _days(doc["filed"], doc["end"]) <= 120:
            continue
        if previous and doc["end"] <= previous["end"]:
            continue
        try:
            value, prior = _quarter(doc, previous, tag)
        except ValueError:
            previous = doc
            continue
        yield {
            "day": doc["filed"],
            "end": doc["end"],
            "value": value,
            "prior": prior,
            "url": doc["url"],
            "prior_url": doc["url"],
            "subtract_url": previous["url"] if doc["fp"] != "Q1" else None,
            "basis": "quarter",
            "tag": tag,
        }
        previous = doc


def customer_history(cache: Path, symbols: list[str]) -> list[dict]:
    """One event per supplier/customer/period. Never replay pre-link reports."""
    book = json.loads(LINKS.read_text(encoding="utf-8"))
    pairs = defaultdict(list)
    for link in book["links"]:
        for customer in link["customers"]:
            if link["symbol"] in symbols:
                pairs[link["symbol"], customer].append(link)
    result = []
    histories = {}
    for (symbol, customer), links in pairs.items():
        if customer not in histories:
            histories[customer] = list(_history(cache, book["customers"][customer]))
        for row in histories[customer]:
            visible = [link for link in links if link["day"] <= row["day"]]
            if not visible:
                continue
            link = max(visible, key=lambda x: x["day"])
            if row["day"] >= link.get("until", date.max.isoformat()):
                continue
            if _days(row["day"], link["day"]) > book["max_link_age_days"]:
                continue
            result.append(
                {
                    **row,
                    "symbol": symbol,
                    "customer": customer,
                    "link_day": link["day"],
                    "link_url": link["url"],
                    "link_until": link.get("until"),
                    "link_max_age_days": book["max_link_age_days"],
                    "link_status": link["status"],
                    "link_strength": link["strength"],
                    "link_kind": link["kind"],
                }
            )
    return sorted(result, key=lambda r: (r["day"], r["symbol"], r["customer"]))
