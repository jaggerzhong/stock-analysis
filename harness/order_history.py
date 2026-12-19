"""As-filed order evidence. Balances (RPO, backlog) and bookings stay separate.

USD RPO is the issuer's disclosed contract scope, often excluding contracts
of up to one year. In particular NVDA/SMCI RPO is not GPU/server order flow.
Use only after the publication day. No proxy from sales or deferred revenue.
"""

import json
import math
from collections import defaultdict
from datetime import date
from pathlib import Path

REF = Path(__file__).resolve().parents[1] / "references"
RPO = "RevenueRemainingPerformanceObligation"


def _rpo(cache, symbol, cik, breaks):
    path = cache / f"CIK{cik:010d}.json"
    if not path.exists():
        return
    payload = json.loads(path.read_bytes())
    if int(payload["cik"]) != cik:
        raise ValueError(f"Wrong CIK in {path}")
    facts = payload["facts"].get("us-gaap", {})

    def usd(tag):
        return facts.get(tag, {}).get("units", {}).get("USD", [])

    # The same filing can contain prior periods, including restatements.
    # Anchor to the latest balance sheet and never re-date those comparatives.
    ends = {}
    for r in usd("Assets"):
        ends[r["accn"]] = max(ends.get(r["accn"], ""), r["end"])
    docs = defaultdict(lambda: defaultdict(set))
    for r in usd(RPO):
        fp, form, accession = r.get("fp"), r["form"], r["accn"]
        if (
            form not in ("10-K", "10-Q", "10-K/A", "10-Q/A")
            or fp not in ("FY", "Q1", "Q2", "Q3")
            or (fp == "FY") != form.startswith("10-K")
            or r.get("start")
            or r["end"] >= r["filed"]
        ):
            continue
        key = r["filed"], form.endswith("/A"), accession, fp
        docs[key][r["end"]].add(r.get("val"))

    history = {}
    for (day, _, accession, fp), amounts in sorted(docs.items()):
        end = ends.get(accession, max(amounts))
        if end not in amounts:
            continue
        if len(amounts[end]) != 1:
            raise ValueError(f"Conflicting RPO {symbol} {accession}")
        value = next(iter(amounts[end]))
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid RPO {symbol} {accession}")
        prior_ends = [
            dt
            for dt, (period, _) in history.items()
            if period == fp
            and 345 <= (date.fromisoformat(end) - date.fromisoformat(dt)).days <= 380
        ]
        prior = None
        if len(prior_ends) == 1:
            dt = prior_ends[0]
            candidate = history[dt][1]
            # Withhold a ratio when the perimeter changed or the new filing
            # reports a different comparative than the original filing.
            if (
                candidate["value"] > 0
                and not any(dt < change <= end for change in breaks)
                and (dt not in amounts or amounts[dt] == {candidate["value"]})
            ):
                prior = candidate
        base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}"
        row = {
            "symbol": symbol,
            "day": day,
            "end": end,
            "kind": "rpo",
            "value": value,
            "prior": prior["value"] if prior else None,
            "url": f"{base}/{accession}-index.htm",
            "prior_url": prior["url"] if prior else None,
        }
        history[end] = fp, row
        yield row


def order_history(cache: Path, symbols: list[str]) -> list[dict]:
    """Build an offline event ledger. The caller sets the as-of cutoff."""
    issuers = json.loads((REF / "history-issuers.json").read_bytes())
    evidence = json.loads((REF / "order-observations.json").read_bytes())
    rows = []
    for symbol in sorted(set(symbols)):
        issuer = issuers.get(symbol, {})
        if issuer.get("exclude_facts"):
            continue
        breaks = evidence["scope_changes"].get(symbol, {})
        for cik in issuer.get("ciks", []):
            rows.extend(
                row
                for row in _rpo(cache, symbol, cik, breaks)
                if row["day"] >= issuer.get("since", "")
            )
    for item in evidence["observations"]:
        if item["symbol"] not in symbols:
            continue
        reported = date.fromisoformat(item["day"])
        if date.fromisoformat(item["end"]) > reported or not item["url"].startswith(
            "https://"
        ):
            raise ValueError(f"Invalid order observation {item}")
        if item["kind"] == "bookings":
            rate = item["reported_yoy"]
            if type(rate) not in (int, float) or not math.isfinite(rate) or rate < -1:
                raise ValueError(f"Invalid bookings growth {item}")
            item.update(basis="reported_yoy", value=None, prior=None)
        elif item["kind"] != "backlog" or not (
            0 <= item["value"] < math.inf and 0 < item["prior"] < math.inf
        ):
            raise ValueError(f"Invalid backlog comparison {item}")
        rows.append(dict(item, prior_url=item["url"]))
    return sorted(rows, key=lambda x: (x["day"], x["symbol"], x["end"], x["kind"]))
