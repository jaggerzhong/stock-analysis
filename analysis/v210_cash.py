"""Supplement missing cash flow inputs without treating an annual tag as a quarter."""

from copy import deepcopy
from datetime import date
from math import fsum

from harness.quarterly_history import CAPEX, CFO, PRODUCTIVE, _number, _period

# As published, YTD USD millions, 'Purchases related to property and equipment
# and intangible assets'. These filings use an extension missing from Companyfacts.
# Use the original statements, not the comparative columns of later filings.
NVDA = {
    "0001045810-21-000010": ("2021-01-31", "2021-02-26", 1128),
    "0001045810-22-000036": ("2022-01-30", "2022-03-18", 976),
    "0001045810-22-000079": ("2022-05-01", "2022-05-27", 361),
    "0001045810-22-000147": ("2022-07-31", "2022-08-31", 794),
    "0001045810-22-000166": ("2022-10-30", "2022-11-18", 1324),
    "0001045810-23-000017": ("2023-01-29", "2023-02-24", 1833),
    "0001045810-23-000093": ("2023-04-30", "2023-05-26", 248),
    "0001045810-23-000175": ("2023-07-30", "2023-08-28", 537),
}
SNDK_SOURCE = "https://www.sec.gov/Archives/edgar/data/2023554/000119312525013282/d835366dex991.htm"
CIK = {"NVDA.US": 1045810, "ANET.US": 1596532}


def _ytd(symbol, doc):
    start, end, fields = _period(doc, doc["fp"])
    filing = doc["accession"]
    if (
        doc["cik"] != CIK[symbol]
        or not filing.startswith(f"{CIK[symbol]:010d}-")
        or not start < end == doc["end"] < doc["filed"]
        or doc["form"] != ("10-K" if doc["fp"] == "FY" else "10-Q")
    ):
        raise ValueError("Unmatched issuer or fiscal window")
    tag = CAPEX if symbol == "ANET.US" and doc["fp"] == "Q3" else PRODUCTIVE
    if filing in NVDA:
        if NVDA[filing][:2] != (end, doc["filed"]) or tag in fields or CAPEX in fields:
            raise ValueError("Unexpected revision to issuer mapping")
        capex = NVDA[filing][2]
        tag = "issuer_ppe_and_intangibles"
    else:
        capex = _number(fields, tag) / 1e6
    if capex < 0:
        raise ValueError("Invalid outlay")
    url = (
        f"https://www.sec.gov/Archives/edgar/data/{doc['cik']}/"
        f"{filing.replace('-', '')}/{symbol.split('.')[0].lower()}-{end.replace('-', '')}.htm"
    )
    return {
        "start": start,
        "end": end,
        "filed": doc["filed"],
        "accession": filing,
        "cfo": _number(fields, CFO) / 1e6,
        "capex": capex,
        "tag": tag,
        "url": url,
    }


def _bridge(symbol, docs, q, source, day):
    # Restrict tag bridges to reviewed fiscal periods. No universal cross-tag fallback.
    key = source.get("accession")
    if (
        not key
        or source.get("filed") != source.get("sec_filed")
        or source["filed"] != q["filed"]
    ):
        return None
    if symbol == "NVDA.US" and key not in NVDA and key != "0001045810-23-000227":
        return None
    if symbol == "ANET.US" and not "2020-12-31" <= q["end"] <= "2025-12-31":
        return None
    by_end = {x["end"]: x for x in docs if x["filed"] <= q["filed"] < day}
    doc = by_end.get(q["end"])
    if not doc or doc["accession"] != key or doc["filed"] != q["filed"]:
        return None
    end = _ytd(symbol, doc)
    prev = None
    if doc["fp"] != "Q1":
        earlier = [
            r
            for r in by_end.values()
            if 80
            <= (date.fromisoformat(doc["end"]) - date.fromisoformat(r["end"])).days
            <= 102
        ]
        if (
            len(earlier) != 1
            or earlier[0]["fp"] != {"Q2": "Q1", "Q3": "Q2", "FY": "Q3"}[doc["fp"]]
        ):
            return None
        prev = _ytd(symbol, earlier[0])
        if prev["start"] != end["start"]:
            return None
    cfo = end["cfo"] - (prev["cfo"] if prev else 0)
    capex = end["capex"] - (prev["capex"] if prev else 0)
    if capex < 0:
        return None
    # ANET annual spending includes intangibles, unlike the nine-month PPE row.
    # All residual spending in Q4 gives a lower bound, none gives the upper.
    low = cfo - capex
    high = cfo if symbol == "ANET.US" else low
    return {
        "end": q["end"],
        "low": low,
        "high": high,
        "current": end,
        "prior": prev,
        "method": "bounded" if high != low else "ytd",
    }


def supplement(history, data):
    """Report exact Q amounts or sign-identifiable bounds separately in USD millions."""
    s, ctx, day = data["symbol"], data["context"], data["day"]
    if s not in (*CIK, "SNDK.US") or ctx.get("pending_8k") or ctx.get("verified_live"):
        return data, []
    qs = data["qs"]
    sources = ctx.get("quarter_sources") or []
    if len(qs) != len(sources) or not any(q.get("fcf") is None for q in qs):
        return data, []
    result = deepcopy(data)
    evidence = []
    for i, (q, source) in enumerate(zip(qs, sources)):
        if (
            q.get("fcf") is not None
            or q["end"] != source["end"]
            or not q["end"] < q["filed"] < day
        ):
            continue
        if s == "SNDK.US":
            if not (
                q["end"] == "2024-09-27"
                and q["revenue"] == 1883
                and q["operating"] == 291
                and source.get("accession") == "0002023554-25-000004"
                and "2025-01-27" < day
            ):
                continue
            item = {
                "end": q["end"],
                "method": "carve_out",
                "low": -198,
                "high": -198,
                "current": {
                    "cfo": -131,
                    "capex": 67,
                    "filed": "2025-01-27",
                    "url": SNDK_SOURCE,
                    "accession": "0001193125-25-013282",
                },
            }
        else:
            docs = history._issuer(s)[0]
            try:
                item = _bridge(s, docs, q, source, day)
            except ValueError:
                continue
        if not item:
            continue
        if item["method"] == "bounded":
            # Only use a strict sign. Keep partial statements and ambiguous
            # totals out of the ranking. Never present a bound as a reported FCF.
            rest = [r.get("fcf") for j, r in enumerate(qs) if j != i]
            if (
                len(rest) != 3
                or None in rest
                or item["low"] <= 0
                or min(rest) <= 0
                or fsum(rest) + item["low"] <= 0
            ):
                continue
        result["qs"][i]["fcf"] = item["low"]
        evidence.append(item)
    return result, evidence
