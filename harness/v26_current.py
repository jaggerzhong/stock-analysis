"""Rebuild post-close inputs, independently of the return study."""

from math import isclose

from analysis.v2_model import BALANCES
from harness.v2_current import (
    _bridge,
    _cofiled,
    _current_quarters,
    _filing_inputs,
    _raw_reports,
)
from harness.v24_replay import read


def current_data(inputs, history):
    snapshot = read(inputs / "source/US-result.json")
    rows = {x["symbol"]: x for x in snapshot["valuation"]["watchlist_assessments"]}
    prev = read(inputs / "current/current.json")
    quarterly = _raw_reports(inputs / "quarterly")
    co = read(inputs / "current/cofiling.json")
    day = snapshot["valuation"]["price_date"]
    out = {}
    for x in prev["rows"]:
        s = x["symbol"]
        if not x.get("band") or s not in rows:
            continue
        row = rows[s]
        audit = {}
        if x["day"] != day or x["price"] != snapshot["quotes"][s]["last"]:
            raise ValueError("Mismatched close")
        data = _filing_inputs(history, row, day)
        if row["inputs"].get("filing_balance"):
            _cofiled(row, data, co, audit)
        else:
            _current_quarters(snapshot, row, quarterly.get(s), data, audit)
        _bridge(snapshot, row, data, audit, [])
        if data["context"].get("net_debt") is None:
            released, cash, short, long, _ = BALANCES[s][data["qs"][0]["end"]]
            if released >= day:
                raise ValueError("Unreleased balance")
            data["context"]["net_debt"] = short + long - cash
        if not isclose(data["shares"], x["shares"], rel_tol=1e-5) or not isclose(
            data["context"]["net_debt"], x["net_debt"], rel_tol=1e-5, abs_tol=0.001
        ):
            raise ValueError(f"Share or debt mismatch {s}")
        out[s] = data
    return out
