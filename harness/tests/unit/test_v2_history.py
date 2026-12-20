"""Small, synthetic vintages. No downloads and no dependency on a local replay."""

import pytest

from harness.v2_history import History, _continuous


def _quarter(end, filed, **changes):
    return {
        "end": end,
        "filed": filed,
        "revenue": 500,
        "prior_revenue": 450,
        "operating": 30,
        "prior_operating": 25,
        "fcf": 20,
        "diluted_shares": 10,
        **changes,
    }


def test_release_cannot_fill_a_gap_or_duplicate_a_quarter():
    sec = [_quarter("2025-12-31", "2026-02-05", start="2025-10-01")]
    release = _quarter("2025-12-31", "2026-01-30")
    event = _quarter("2026-03-31", "2026-04-30")
    missing_q3 = _quarter("2025-06-30", "2025-08-01")
    q4, sources = _continuous(
        sec, [missing_q3, release, release, event], "2026-04-30", "2025-12-31"
    )
    assert q4 == sec and sources == [release]
    assert _continuous([], [release], "2026-05-06", "2026-03-31") == ([], [])
    with pytest.raises(ValueError, match="Conflicting"):
        _continuous(sec, [release, dict(release, fcf=1)], "2026-04-30", "2025-12-31")


def test_only_exact_adjacent_sec_periods_can_be_merged():
    sec = [_quarter("2025-12-31", "2026-01-30", start="2025-10-01")]
    odd = _quarter("2025-09-29", "2025-10-31")
    assert _continuous(sec, [odd], "2026-02-02", "2025-12-31") == (sec, [])


def test_earlier_release_displaces_old_debt_and_same_day_is_invisible(monkeypatch):
    s = "SNDK.US"
    h = History.__new__(History)
    h._leases = {}
    h.symbols = (s,)
    h.sessions = {"2026-01-29", "2026-01-30", "2026-02-02"}
    h._prices = {s: {d: (1, 2) for d in h.sessions}}
    h._events = {s: []}
    release = _quarter("2026-01-02", "2026-01-29")
    # The SEC version has the same period but a different release date.
    sec = [
        _quarter("2025-10-03", "2025-11-07", start="2025-06-28", accession="old"),
        _quarter("2026-01-02", "2026-01-30", start="2025-10-04", accession="new"),
    ]
    debt = {(q["accession"], q["end"], q["filed"]): i for i, q in enumerate(sec, 1)}
    h._data = {s: (sec, {}, debt, [], [release], [])}
    monkeypatch.setattr("harness.v2_history.window", lambda s, d, v: list(reversed(v)))
    monkeypatch.setattr("harness.v2_history.usd_millions", lambda q: q)
    monkeypatch.setattr("harness.v2_history.denominator", lambda *a: (10e6, "quarter"))
    current = h.inputs(s, "2026-02-02")
    assert current["context"]["net_debt"] == 2
    assert len(current["qs"]) == 2
    assert current["context"]["quarter_sources"][0]["accession"] == "new"
    earlier = h.inputs(s, "2026-01-30")
    assert earlier["context"]["net_debt"] is None
    assert earlier["qs"][0]["filed"] == "2026-01-29"
    assert earlier["context"]["quarter_sources"][0]["accession"] is None
    old = h.inputs(s, "2026-01-29")
    assert old["qs"][0]["end"] == "2025-10-03"
    assert old["context"]["net_debt"] == 1
    assert set(old) == {"symbol", "day", "qs", "shares", "context"}
    with pytest.raises(ValueError, match="session"):
        h.inputs(s, "2026-01-31")


def test_split_changes_shares_and_eps_once_and_later_annual_is_hidden():
    s = "SNDK.US"
    h = History.__new__(History)
    h._leases = {}
    h.symbols = (s,)
    h._events = {s: []}
    annual = [{"end": "2026-07-03", "filed": "2026-08-17", "eps": 16, "shares": 10e6}]
    quarter = _quarter("2026-10-02", "2026-10-29")
    future = _quarter("2027-01-01", "2027-02-01", diluted_shares=999)
    h._data = {s: ([], {}, {}, annual, [quarter, future], [])}
    before = h.disclosures(s, "2026-11-19")
    after = h.disclosures(s, "2026-11-20")
    assert (before["shares"], before["context"]["annual_eps"]) == (10, [16])
    assert (after["shares"], after["context"]["annual_eps"]) == (80, [2])
    assert after["context"]["share_split_factor"] == 8
    assert after["qs"] == before["qs"]
    assert h.disclosures(s, "2026-08-17")["context"]["annual_eps"] == []
    with pytest.raises(ValueError, match="Pre-listing"):
        h.disclosures(s, "2025-02-21")
