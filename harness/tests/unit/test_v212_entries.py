"""Synthetic event studies with known outcomes. No market or account access."""

import json
from datetime import date, timedelta

import pytest

from harness.v212_entries import evaluate

DATES = (
    ("2021-12-31", "2022-01-03"),
    ("2022-01-31", "2022-02-01"),
    ("2022-02-28", "2022-03-01"),
    ("2022-03-31", "2022-04-01"),
    ("2022-04-29", "2022-05-02"),
    ("2022-05-31", "2022-06-01"),
    ("2022-06-30", "2022-07-01"),
)
END = "2023-06-30"


def row(i=0, **changes):
    asof, entry = DATES[i]
    return {
        "symbol": "A",
        "asof": asof,
        "entry": entry,
        "price": 100,
        "old_entry": [100, 110],
        "value_entry": [90, 100],
        "new_entry": [90, 110],
        **changes,
    }


@pytest.fixture
def tapes():
    start, end = date.fromisoformat(DATES[0][0]), date.fromisoformat(END)
    days = (start + timedelta(days=i) for i in range((end - start).days + 1))
    dates = [d.isoformat() for d in days if d.weekday() < 5]
    return {
        s: dict.fromkeys(dates, (v, v))
        for s, v in (("SPY.US", 50), ("A", 10), ("B", 20))
    }


def test_raw_band_next_open_costs_and_full_pool_benchmark(tapes):
    tapes["A"].update(
        {
            "2021-12-31": (4, 4),  # adjusted signal close outside raw band
            "2022-01-03": (10, 20),
            "2022-01-04": (20, 5),
            "2022-03-31": (1, 12),
        }
    )
    rows = [row(), row(symbol="B", old_entry=None, value_entry=None, new_entry=None)]
    summary, events = evaluate(rows, tapes, END)
    assert json.loads(json.dumps([summary, events], allow_nan=False)) == [
        summary,
        events,
    ]
    assert (summary, events) == evaluate(rows[::-1], tapes, END)
    factor = (1 - 0.0005) / (1 + 0.0005)
    assert len(events) == 9
    for counts in summary.values():
        assert counts["total"] == 2 and counts["missing"] == counts["triggers"] == 1
        stats = counts["horizons"]["3"]
        assert stats["n"] == stats["positive_rate"] == stats["win_rate"] == 1
        assert stats["mean"] == stats["median"] == pytest.approx(1.2 * factor - 1)
        assert stats["equal"] == pytest.approx(1.1 * factor - 1)
        assert stats["excess"] == pytest.approx(0.1 * factor)
        assert stats["mean_mdd"] == stats["worst_mdd"] == pytest.approx(-0.75)
        assert stats["mean_equal_mdd"] == pytest.approx(-0.5)
        assert stats["worst_from_entry"] == pytest.approx(0.5 / 1.0005 - 1)
    first = events[0]
    assert first["peak"] == first["entry"] == "2022-01-03"
    assert first["trough"] == "2022-01-04"
    assert first["exit"] == "2022-03-31"


def test_runs_classification_and_nonoverlap_by_symbol_model_and_horizon(tapes):
    rows = [
        row(i, old_entry=band)
        for i, band in enumerate(
            ([90, 110], [110, 120], [90, 110], None, [90, 110], [80, 90], [90, 110])
        )
    ]
    rows += [row(1, symbol="B"), row(2, symbol="B")]
    summary, events = evaluate(rows[::-1], tapes, END, fee=0)
    old = summary["old"]
    assert old["total"] == 9
    assert old["below"] == old["above"] == old["missing"] == 1
    assert (old["inside"], old["triggers"], old["repeated"]) == (6, 5, 1)
    assert summary["new"]["triggers"] == summary["value"]["triggers"] == 2
    assert {k: v["nonoverlap"]["n"] for k, v in old["horizons"].items()} == {
        "3": 3,
        "6": 3,
        "12": 2,
    }
    assert [
        e["asof"]
        for e in events
        if e["model"] == "old"
        and e["symbol"] == "A"
        and e["months"] == 6
        and e["nonoverlap"]
    ] == [DATES[0][0], DATES[6][0]]
    stats = old["horizons"]["3"]
    assert stats["n"] == 5
    assert stats["mean"] == stats["positive_rate"] == stats["win_rate"] == 0


def test_partial_month_is_pending_even_with_future_prices_in_tapes(tapes):
    tapes["A"]["2022-06-30"] = (0, -1)
    summary, events = evaluate([row()], tapes, "2022-06-10")
    stats = summary["new"]["horizons"]
    assert stats["3"]["n"] == 1
    assert stats["6"]["pending"] == stats["12"]["pending"] == 1
    assert stats["6"]["mean"] is None
    assert all(
        e["status"] == "pending" and e["return"] is None and e["exit"] is None
        for e in events
        if e["months"] >= 6
    )


def test_no_survivorship_filter_or_promotion_on_missing_marks(tapes):
    del tapes["B"]["2022-02-01"]
    rows = [row(i, symbol=s) for i in (0, 2) for s in ("A", "B")]
    summary, events = evaluate(rows, tapes, END)
    stats = summary["new"]["horizons"]["3"]
    assert stats["incomplete"] == stats["n"] == 2
    assert stats["nonoverlap"]["incomplete"] == 2
    assert stats["nonoverlap"]["n"] == 0
    assert all(
        e["status"] == "incomplete" and e["equal"] is None
        for e in events
        if e["asof"] == DATES[0][0]
    )


@pytest.mark.parametrize(
    "delta",
    [
        {"price": float("nan")},
        {"price": 0},
        {"value_entry": [120, 100]},
        {"new_entry": [80, float("inf")]},
        {"entry": "2022-01-04"},
        {"asof": "2022-01-03"},
    ],
)
def test_reject_malformed_inputs(tapes, delta):
    with pytest.raises(ValueError):
        evaluate([row(**delta)], tapes, END)


def test_reject_duplicates_invalid_cost_or_corrupt_marks(tapes):
    with pytest.raises(ValueError):
        evaluate([row(), row()], tapes, END)
    with pytest.raises(ValueError):
        evaluate([row()], tapes, END, fee=-1)
    tapes["A"]["2022-01-03"] = (0, 10)
    with pytest.raises(ValueError):
        evaluate([row()], tapes, END)


def test_open_check_uses_pre_split_share_units_and_adjusted_outcome():
    start = date(2024, 9, 30)
    dates = (start + timedelta(days=i) for i in range(93))
    tape = {d.isoformat(): (5, 6) for d in dates if d.weekday() < 5}
    s, day, entry = "SMCI.US", "2024-09-30", "2024-10-01"
    rows = [row(symbol=s, asof=day, entry=entry)]
    raw = {s: {entry: (10, 30)}}  # 10:1 split on entry, 100 at the old share count
    summary, events = evaluate(
        rows, {"SPY.US": tape, s: tape}, "2024-12-31", fee=0, raw=raw
    )
    assert all(
        e["raw_open"] == 10 and e["equivalent_open"] == 100 and e["filled"]
        for e in events
    )
    for counts in summary.values():
        assert counts["gapped"] == 0
        assert counts["horizons"]["3"]["filled"]["mean"] == pytest.approx(0.2)
        assert counts["horizons"]["6"]["filled"]["pending"] == 1


def test_open_gaps_annotate_without_restarting_runs_or_altering_main_study(tapes):
    rows = [row(), row(1), row(symbol="B")]
    raw = {"A": {DATES[0][1]: (99, 100)}, "B": {DATES[0][1]: (102, 100)}}
    tapes["A"]["2022-06-30"] = (10, 5)
    tapes["B"]["2022-06-30"] = (20, 30)
    baseline, unconditional = evaluate(rows, tapes, END, fee=0)
    summary, events = evaluate(rows, tapes, END, fee=0, raw=raw)
    assert len(events) == len(unconditional)
    for event, base in zip(events, unconditional):
        assert all(event[k] == v for k, v in base.items())
    for model, counts in summary.items():
        assert counts["triggers"] == 2 and counts["repeated"] == 1
        assert counts["gapped"] == (0 if model == "new" else 1)
        for h, stats in counts["horizons"].items():
            assert {k: v for k, v in stats.items() if k != "filled"} == baseline[model][
                "horizons"
            ][h]
            assert stats["filled"]["n"] == counts["triggers"] - counts["gapped"]
    old = summary["old"]["horizons"]["6"]["filled"]
    assert old["win_rate"] == 1
    assert old["mean"] == old["excess"] == pytest.approx(0.5)
    assert summary["value"]["horizons"]["6"]["filled"]["mean_mdd"] == -0.5
    assert summary["new"]["horizons"]["6"]["filled"]["mean"] == 0


@pytest.mark.parametrize("raw", [{}, {"A": {DATES[0][1]: (0, 100)}}])
def test_missing_raw_open_cannot_be_counted_as_gap(tapes, raw):
    with pytest.raises(ValueError, match="raw open"):
        evaluate([row()], tapes, END, raw=raw)
