"""V2.10 historical quarter and diluted-share bridges, with no price labels."""

import json
from copy import deepcopy
from datetime import date
from math import isclose, isfinite
from pathlib import Path

from harness.historical_valuation import split_factor
from harness.quarterly_history import _cash, _date, _operation, _pair, _period
from harness.v2_asof import CALENDAR, pending

BOOK = Path(__file__).resolve().parents[1] / "references/v210-quarters.json"
# The issuer's Q4 release must independently confirm both computed columns
# when consolidated revenue switched XBRL tags between nine months and FY.
# Values in millions of USD, ordered current sales, EBIT, prior sales, EBIT.
BRIDGES = {
    ("GOOGL.US", "2020-12-31"): (
        "0001652044-21-000010",
        "0001652044-20-000050",
        (56898, 15651, 46075, 9266),
    ),
    ("GOOGL.US", "2021-12-31"): (
        "0001652044-22-000019",
        "0001652044-21-000057",
        (75325, 21885, 56898, 15651),
    ),
    ("NVDA.US", "2021-01-31"): (
        "0001045810-21-000010",
        "0001045810-20-000189",
        (5003, 1507, 3105, 990),
    ),
    # The late 10-K is usable inside a later quarter's history only once filed.
    ("SMCI.US", "2024-06-30"): ("0001375365-25-000004", "0001375365-24-000022", None),
}
SNDK = "0002023554-25-000004"
UNITS = {"thousand": 1000, "million": 1, "shares": 1_000_000}


def _read_book():
    records = {}
    for r in json.loads(BOOK.read_bytes())["records"]:
        s, end, day = r["symbol"], r["end"], r["reported"]
        if (
            (s, end) in records
            or day not in CALENDAR[s]
            or not 0 < (date.fromisoformat(day) - date.fromisoformat(end)).days <= 100
            or not r["source"].startswith("https://")
            or r["unit"] not in UNITS
            or type(r["shares"]) not in (int, float)
            or not isfinite(r["shares"])
            or r["shares"] <= 0
        ):
            raise ValueError("Invalid or duplicate release shares")
        records[s, end] = r
    return records


RELEASES = _read_book()


def _link(doc):
    acc = doc["accession"]
    return f"https://www.sec.gov/Archives/edgar/data/{doc['cik']}/{acc.replace('-', '')}/{acc}-index.htm"


def _source(doc, end, basis):
    return {
        "end": end,
        "filed": doc["filed"],
        "sec_filed": doc["filed"],
        "accession": doc["accession"],
        "source": _link(doc),
        "basis": basis,
    }


def _carve(doc, second):
    """SNDK first subsidiary quarter from the original H1 statement."""
    if (
        doc["accession"] != SNDK
        or doc["filed"] != "2025-03-07"
        or doc["end"] != second["end"]
    ):
        raise ValueError("Unmatched first filing")
    values = []
    for prior in (False, True):
        half, q2 = _period(doc, "Q2", prior), _period(doc, "Q1", prior)
        ht, sales, op = _operation(half)
        qt, r, i = _operation(q2)
        if (
            ht != qt
            or half[1] != q2[1]
            or not 80
            <= (date.fromisoformat(q2[0]) - date.fromisoformat(half[0])).days
            <= 102
        ):
            raise ValueError("Unmatched H1 and Q2")
        prefix = "prior_" if prior else ""
        if (
            second[prefix + "revenue"] != r / 1e6
            or second[prefix + "operating"] != i / 1e6
            or sales <= r
        ):
            raise ValueError("Conflicting carve-out quarter")
        values.extend([(sales - r) / 1e6, (op - i) / 1e6])
    end = _date(_period(doc, "Q1")[0], -1)
    return values, _source(doc, end, "H1 less Q2, carve-out"), None


def _quarter(symbol, doc, visible, day):
    """Rebuild a quarter on the SEC vintage available at its filing date."""
    known = {
        x["end"]: x
        for x in visible
        if x["cik"] == doc["cik"]
        and x["filed"] <= doc["filed"]
        and x["end"] <= doc["end"]
    }
    special = BRIDGES.get((symbol, doc["end"]))
    evidence = _source(doc, doc["end"], "SEC quarter")
    if special:
        annual, nine, expected = special
        third = next((x for x in known.values() if x["accession"] == nine), None)
        if doc["accession"] != annual or third is None:
            raise ValueError("Unreviewed annual or nine-month filing")
        evidence.update(
            basis="FY less 9M", nine_source=_link(third), nine_filed=third["filed"]
        )
        if expected:
            r = RELEASES[symbol, doc["end"]]
            if r["reported"] >= day:
                raise ValueError("Undisclosed Q4 cross-check")
            evidence.update(release=r["source"], reported=r["reported"])
            third = deepcopy(third)
            for prior in (False, True):
                annual_tag = _operation(_period(doc, "FY", prior))[0]
                p = _period(third, "Q3", prior)
                old = _operation(p)[0]
                if {old, annual_tag} != {
                    "Revenues",
                    "RevenueFromContractWithCustomerExcludingAssessedTax",
                } or annual_tag in p[2]:
                    raise ValueError("Unreviewed revenue tag change")
                p[2][annual_tag] = p[2].pop(old)
            known[third["end"]] = third
    result = _pair(doc, known, {})
    amounts = [
        result[k] / 1e6
        for k in (
            "revenue",
            "operating_income",
            "prior_revenue",
            "prior_operating_income",
        )
    ]
    if special and expected and tuple(amounts) != expected:
        raise ValueError("Issuer release and reconstructed Q4 disagree")
    prev = known.get(_date(result["start"], -1))
    if prev and prev["filed"] <= doc["filed"]:
        evidence.update(previous_source=_link(prev), previous_filed=prev["filed"])
    flow = {"cfo": None, "capex": None, "fcf": None, "cash_gaps": []}
    _cash(symbol, doc, prev, flow)
    return amounts, evidence, None if flow["fcf"] is None else flow["fcf"] / 1e6


def _extend(h, data):
    symbol, day, qs = data["symbol"], data["day"], data["qs"]
    if symbol not in {"GOOGL.US", "SMCI.US", "SNDK.US", "NVDA.US"} or len(qs) >= 4:
        return []
    visible = [x for x in h._issuer(symbol)[0] if x["filed"] < day]
    if not visible:
        return []
    docs = {x["end"]: x for x in visible}
    if not qs:
        latest = docs[max(docs)]
        if (
            symbol != "GOOGL.US"
            or (symbol, latest["end"]) not in BRIDGES
            or (date.fromisoformat(day) - date.fromisoformat(latest["end"])).days > 180
            or pending(symbol, day, latest)
        ):
            return []
    additions = []
    while len(qs) < 4:
        if qs and symbol == "SNDK.US" and qs[-1]["end"] == "2024-12-27":
            original = next((x for x in visible if x["accession"] == SNDK), None)
            if not original:
                break
            values, src, fcf = _carve(original, qs[-1])
        else:
            if not qs:
                doc = latest
            else:
                cur = docs.get(qs[-1]["end"])
                if not cur:
                    break
                if cur["fp"] == "FY":
                    key = BRIDGES.get((symbol, cur["end"]))
                    if not key:
                        break
                    doc = next((x for x in visible if x["accession"] == key[1]), None)
                else:
                    doc = docs.get(_date(_period(cur, "Q1")[0], -1))
                if not doc or doc["cik"] != cur["cik"] or doc["filed"] > cur["filed"]:
                    break
            if not additions and (symbol, doc["end"]) not in BRIDGES:
                break
            values, src, fcf = _quarter(symbol, doc, visible, day)
        rev, op, prev_rev, prev_op = values
        q = {
            "end": src["end"],
            "filed": src["filed"],
            "revenue": rev,
            "operating": op,
            "prior_revenue": prev_rev,
            "prior_operating": prev_op,
            "fcf": fcf,
        }
        if (
            qs
            and not 80
            <= (date.fromisoformat(qs[-1]["end"]) - date.fromisoformat(q["end"])).days
            <= 102
        ):
            raise ValueError("Discontinuous quarter")
        qs.append(q)
        data["context"]["quarter_sources"].append(src)
        additions.append({**src, "values": q.copy()})
        if symbol == "SNDK.US":
            break
    return additions


def supplement(h, data):
    """Return a new historical record and its changed fields only. No live inputs."""
    out = deepcopy(data)
    s, d, ctx = out["symbol"], out["day"], out["context"]
    if ctx.get("pending_8k") or ctx.get("verified_live"):
        return out, {}
    additions = _extend(h, out)
    evidence = {"quarters": additions} if additions else {}
    if not out["qs"]:
        return out, evidence
    q = out["qs"][0]
    r = RELEASES.get((s, q["end"]))
    if (
        not r
        or r["reported"] >= d
        or not q.get("filed")
        or q["filed"] >= d
        or ctx.get("share_basis") not in (None, "annual_proxy")
        or (ctx.get("share_basis") is None and out.get("shares") is not None)
    ):
        return out, evidence
    ratio = split_factor(s, r["reported"], d)
    shares = r["shares"] * ratio / UNITS[r["unit"]]
    if out.get("shares") and not isclose(out["shares"], shares, rel_tol=0.25):
        raise ValueError("Check share units or split")
    evidence["shares"] = {
        **r,
        "split_factor": ratio,
        "shares_m": shares,
        "previous": out.get("shares"),
        "basis": "quarterly GAAP diluted shares",
    }
    out["shares"] = shares
    ctx.update(share_basis="release_diluted", share_split_factor=ratio)
    return out, evidence
