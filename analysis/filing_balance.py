"""Supplement missing USD balances in a close review, never change the input snapshot."""

import json
import re
from copy import deepcopy
from datetime import date, datetime
from pathlib import Path

from analysis.growth_regime import RULES, numeric

_REF = Path(__file__).resolve().parents[1] / "references"
_BALANCES = json.loads((_REF / "filing-balances.json").read_bytes())
_ISSUERS = json.loads((_REF / "history-issuers.json").read_bytes())
_DEBT = (
    "notes_and_short_term_borrowings",
    "current_long_term_debt",
    "noncurrent_long_term_debt",
)
_WARNINGS = {
    "cash": "Missing statement input: cash",
    "net_debt": "Missing statement input: net_debt",
}


def _matches(row, doc):
    # Multi-registrant reports can use a subsidiary's EDGAR directory. Check the
    # primary accession, the group's CIK and the exact filing already used for CFO.
    inputs = row["inputs"]
    issuer = row["valuation_review"]["issuer_check"]
    flows = inputs["sec_reconciliation"]
    windows = inputs["cash_windows"]
    symbol, period = doc["symbol"], doc["period"]
    accession = doc["accession"]
    end = date.fromisoformat(doc["period_end"])
    filed = date.fromisoformat(doc["filed"])
    day = date.fromisoformat(row["price_date"])
    accepted = datetime.fromisoformat(doc["accepted_at"])
    url = doc["source"]
    return (
        issuer["matched"] is True
        and issuer["provider_name"] == doc["provider_name"]
        and symbol == flows["symbol"] == row["symbol"]
        and doc["cik"] in _ISSUERS[symbol]["ciks"]
        and re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
        and int(accession[:10]) == doc["cik"]
        and accession[11:13] == filed.strftime("%y")
        and url.startswith("https://www.sec.gov/Archives/edgar/data/")
        and url == flows["interim_source"]
        and url.endswith(
            f"/{accession.replace('-', '')}/{symbol[:-3].lower()}-{end:%Y%m%d}.htm"
        )
        and doc["index"] == url.rsplit("/", 1)[0] + "/" + accession + "-index.htm"
        and period == row["financial_period"] == flows["period"] == windows["period"]
        and period == f"Q{end.month // 3} {end.year}"
        and doc["currency"]
        == inputs["statement_currency"]
        == windows["currency"]
        == "USD"
        and inputs["eps_currency"] == "USD"
        and accepted.tzinfo is not None
        and accepted.date() == filed
        and end < filed < day
        and filed <= date.fromisoformat(flows["verified_on"]) <= day
        and (day - end).days <= RULES["max_age_days"]
        and all(
            v.get("period_end") == doc["period_end"]
            and v.get("currency") == "USD"
            and v.get("reported_on") == doc["filed"]
            for v in (row.get("statement_fallback") or [])
            if v.get("period") == period
        )
    )


def supplement(row):
    """Return the original row unchanged on absent, conflicting or stale evidence."""
    try:
        candidates = [
            d
            for d in _BALANCES
            if d["symbol"] == row["symbol"] and d["period"] == row["financial_period"]
        ]
        if len(candidates) != 1 or not _matches(row, candidates[0]):
            return row
        doc = candidates[0]
        fields = doc["millions"]
        if not all(
            numeric(fields[k]) and fields[k] >= 0
            for k in ("cash_and_equivalents", *_DEBT)
        ):
            return row
        cash = fields["cash_and_equivalents"] * 1_000_000
        debt = sum(fields[k] for k in _DEBT) * 1_000_000
        amounts = {"cash": cash, "total_debt": debt, "net_debt": debt - cash}
        original = row["inputs"]
        warnings = row["data_quality_warnings"]
        if "filing_balance" in original or not isinstance(warnings, list):
            return row
        # Do not blend sources with different cash definitions or silently
        # absorb a different provider debt total.
        missing = {}
        for k, amount in amounts.items():
            if original.get(k) is None:
                missing[k] = amount
            elif not numeric(original[k]) or original[k] != amount:
                return row
        cleared = [
            _WARNINGS[k] for k in _WARNINGS if k in missing and _WARNINGS[k] in warnings
        ]
        if not cleared:
            return row
    except (KeyError, AttributeError, TypeError, ValueError):
        return row
    result = deepcopy(row)
    result["inputs"].update(missing)
    result["inputs"]["filing_balance"] = dict(
        deepcopy(doc), filled=missing, cleared=cleared
    )
    result["data_quality_warnings"] = [w for w in warnings if w not in cleared]
    result["data_quality_clean"] = not result["data_quality_warnings"]
    return result
