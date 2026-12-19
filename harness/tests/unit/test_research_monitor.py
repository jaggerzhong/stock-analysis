"""Market-data fixtures only. No account, live calendar, or order calls."""

from copy import deepcopy
from datetime import datetime

import pytest

from harness.research_monitor import LIMIT, monitor
from watchlist_utils import load_valuation_watchlist

START = "2026-11-23T21:00:00Z"
END = "2026-11-24T21:00:00Z"
SYMBOL = "NVDA.US"


def _monitor(events=(), calendar=None, news=None, filing=None, as_of=END):
    def reader(*args):
        if args[0] == "finance-calendar":
            return {"list": [{"infos": calendar or [], "date": "2026-11-25"}]}
        return {"news": news or [], "filing": filing or []}[args[0]]

    theme = {
        "id": "compute",
        "symbols": [SYMBOL],
        "question": "What changes?",
        "indicators": ["earnings"],
        "verify": "issuer",
        "falsifier": "delays",
    }
    config = {"themes": [theme], "events": list(events)}
    original = deepcopy(config)
    report = monitor([SYMBOL], since=START, as_of=as_of, reader=reader, config=config)
    assert config == original
    return report["symbols"][SYMBOL]


def _event(**changes):
    return {
        "id": "license-change",
        "symbols": [SYMBOL],
        "kind": "policy",
        "published_at": "2026-10-10T21:00:00Z",
        "verified_at": "2026-10-11T21:00:00Z",
        "summary": "Test policy scope",
        "impact": "Recheck shipment timing",
        "source": "https://example.org/document",
        **changes,
    }


def _calendar(day, status, value):
    return {
        "id": day,
        "symbol": SYMBOL,
        "ext": {"local_date": day},
        "content": "FY Q3 earnings",
        "financial_market_time": "after",
        "type": status,
        "data_kv": [{"type": "actual_eps", "value_raw": value}],
    }


def test_tracks_all_enabled_companies_via_market_only_cli_and_calendar_batches():
    symbols, calls = load_valuation_watchlist(), []

    def reader(*args):
        calls.append(args)
        return {"list": []} if args[0] == "finance-calendar" else []

    report = monitor([*symbols, symbols[0]], since=START, as_of=END, reader=reader)
    rows = report["symbols"]
    assert list(rows) == symbols
    assert all(row["themes"] and row["status"] == "ok" for row in rows.values())
    assert all(
        t["question"] and t["indicators"] and t["verify"] and t["falsifier"]
        for t in report["themes"]
    )
    assert {c[0] for c in calls} == {"filing", "news", "finance-calendar"}
    assert not any("--filter" in c for c in calls)
    batches = [c for c in calls if c[0] == "finance-calendar"]
    assert sum(c.count("--symbol") for c in batches) == len(symbols)
    assert all(c.count("--symbol") <= 10 for c in batches)


def test_live_feeds_disabled_for_historical_cutoff(monkeypatch):
    monkeypatch.setattr(
        "harness.close_session.LongbridgeDataFetcher.run_command",
        lambda _: pytest.fail("Live feed"),
    )
    row = monitor([SYMBOL], as_of=END)["symbols"][SYMBOL]
    assert row["status"] == "unavailable" and not row["leads"]


def test_timezone_cutoff_dedup_and_headlines_never_confirm_results():
    news = [
        {"id": n, "title": "Earnings surprise", "published_at": stamp}
        for n, stamp in [
            (1, START),
            (2, END),
            (2, END),
            (3, "2026-11-25T05:00:01+08:00"),
        ]
    ]
    row = _monitor(
        news=news, filing=[{"id": 8, "file_name": "NT 10-Q", "publish_at": END}]
    )
    assert [lead["id"] for lead in row["leads"]] == ["news:2", "filing:8"]
    assert row["leads"][0]["kind"] == "earnings"
    assert not row["pause_execution"] and not row["verified"]


def test_pending_survives_window_until_reviewed_without_lookahead():
    pending = _event(reviewed_at="2026-11-25T00:00:00Z")
    future = _event(id="future", verified_at="2026-11-24T21:00:01Z")
    other = _event(id="unrelated", symbols=["OTHER.US"])
    row = _monitor([pending, future, other])
    assert row["review_required"] and row["pause_execution"]
    assert row["verified"] == [_event()]
    assert row["reviewed_ids"] == []
    after = _monitor(
        [pending], as_of=datetime.fromisoformat("2026-11-25T08:00:00+08:00")
    )
    assert after["reviewed_ids"] == [pending["id"]]
    assert not after["review_required"] and not after["pause_execution"]


def test_calendar_uses_exchange_day_and_actual_value_including_zero():
    future = _calendar("2026-12-08", "report", "")
    too_far = _calendar("2026-12-09", "report", "")
    actual = _calendar("2026-11-23", "financial", "0")
    scheduled = _monitor(calendar=[future, too_far, {**actual, "symbol": "MSFT.US"}])
    assert len(scheduled["earnings_calendar"]) == 1
    assert scheduled["earnings_calendar"][0]["status"] == "scheduled"
    assert not scheduled["pause_execution"]
    row = _monitor(calendar=[actual])
    assert row["earnings_calendar"][0]["status"] == "reported_unverified"
    assert row["earnings_calendar"][0]["date"] == "2026-11-23"
    assert row["pause_execution"] and not row["verified"]
    invalid = _monitor(calendar=[_calendar("2026-11-25", "financial", "4.2")])
    assert (
        invalid["gaps"] == ["calendar:invalid_row"] and not invalid["earnings_calendar"]
    )


def test_periodic_filing_pauses_and_only_linked_evidence_is_resolved():
    filing = [
        {
            "id": 11,
            "publish_at": END,
            "file_name": "10-Q - Test",
            "file_urls": ["https://example.org/report"],
        }
    ]
    row = _monitor(filing=filing)
    assert (
        row["pause_execution"]
        and row["leads"][0]["source"] == "https://example.org/report"
    )
    review = _event(
        kind="earnings", lead_ids=["calendar:2026-11-23", "filing:11"], reviewed_at=END
    )
    actual = _calendar("2026-11-23", "financial", "4.1")
    cleared = _monitor([review], filing=filing, calendar=[actual])
    assert not cleared["pause_execution"] and not cleared["leads"]
    assert not cleared["earnings_calendar"]
    assert set(cleared["reviewed_ids"]) == {
        "license-change",
        "calendar:2026-11-23",
        "filing:11",
    }
    assert _monitor([review], filing=[{**filing[0], "id": 12}])["pause_execution"]


def test_gaps_are_explicit_and_do_not_hide_valid_evidence():
    def reader(*args):
        if args[0] == "news":
            raise TimeoutError
        if args[0] == "finance-calendar":
            return {"error": {"code": 99}}
        return [{"id": 1, "file_name": "10-K", "publish_at": END}, None]

    row = monitor([SYMBOL], as_of=END, reader=reader)["symbols"][SYMBOL]
    assert row["status"] == "partial"
    assert row["gaps"] == [
        "calendar:unavailable",
        "filing:invalid_row",
        "news:unavailable",
    ]
    assert row["pause_execution"]
    limited = _monitor(
        news=[
            {"id": n + 1, "title": "New order", "published_at": END}
            for n in range(LIMIT)
        ]
    )
    assert limited["gaps"] == ["news:window_truncated"]


@pytest.mark.parametrize(
    "changes",
    [
        {"published_at": END},
        {"verified_at": "2026-11-23"},
        {"source": "headline"},
        {"reviewed_at": "2026-01-01T10:00:00Z"},
        {"impact": ""},
        {"id": "news:1"},
        {"lead_ids": ["other-event"]},
    ],
)
def test_invalid_manual_evidence_rejected(changes):
    with pytest.raises(ValueError):
        _monitor([_event(**changes)])
