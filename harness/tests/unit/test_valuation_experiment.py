"""Timing, eligibility and transaction-cost checks on small deterministic markets."""

import json
from datetime import date, timedelta

import pytest

from harness import valuation_experiment as study


def _row(day, symbol="NVDA.US", old=120, new=130):
    return {
        "day": day,
        "symbol": symbol,
        "price": 100,
        "old": old,
        "new": new,
        "old_zone": [95, 100],
        "new_zone": [95, 100],
        "sector": "compute",
        "years": [{"filed": "2023-03-01", "end": "2023-01-30", "accession": "k"}],
    }


def test_discount_applied_once_to_midpoint():
    assert study.entry_band("NVDA.US", [40, 100, 200]) == [65, 75]
    assert study.entry_band("MSFT.US", [40, 100, 200]) == [70, 80]
    assert study.entry_band("2513.HK", [40, 100, 200]) is None
    for bad in ([100, 90, 200], [0, 90, 200], [40, 90, float("nan")]):
        with pytest.raises(ValueError):
            study.entry_band("NVDA.US", bad)


def test_signal_snapshot_is_independent_of_labels_and_future_rows():
    day = "2024-01-31"
    row = _row(day)
    row["years"] = [
        {
            "filed": f"{year}-03-01",
            "end": f"{year}-01-30",
            "accession": f"k{year}",
            "shares": 100,
            "revenue": 1000,
            "operating_income": 200,
            "eps": 1.5,
            "cfo": 150,
            "capex": 50,
            "fcf": 100,
        }
        for year in range(2020, 2024)
    ]
    panel = {"months": [day], "rows": [row]}
    first = study.signals(panel, {})[0]
    assert first["new"] > 0 and first["combined"] is None
    later = _row("2024-02-29")
    panel["months"].append(later["day"])
    panel["rows"] = [later, dict(row, returns={"1": 100}, benchmark={"1": -1})]
    assert study.signals(panel, {})[0] == first
    with pytest.raises(ValueError):
        study.signals(dict(panel, rows=[row, row]), {})
    row["years"][0]["filed"] = day
    with pytest.raises(ValueError):
        study.signals(dict(panel, rows=[row]), {})


def test_same_universe_next_open_two_sided_fees_and_rebalance():
    a, x, b, y, c = "2024-01-31", "2024-02-01", "2024-02-29", "2024-03-01", "2024-03-28"
    tapes = {
        s: dict.fromkeys((a, x, b, y, c), (10, 10))
        for s in ("A", "B", "C", *study.BENCH)
    }
    tapes["A"][a] = (1, 1)
    tapes["A"][x] = (10, 8)
    tapes["A"][b] = (10, 15)
    tapes["A"][y] = (20, 4)
    rows = [
        _row(a, "A", 150, 105),
        _row(a, "B", 130, 120),
        _row(a, "C", 120, 160),
        _row(a, "unpaired", 999, None),
        _row(b, "A"),
        _row(b, "C"),
    ]
    results, orders, nav = study.portfolios([a, b, c], rows, tapes, fee=0.01)
    assert orders[0]["entry"] == x and orders[0]["common"] == 3
    assert orders[0]["old"] == ["A", "B"] and orders[0]["new"] == ["C", "B"]
    assert orders[1]["old"] == orders[1]["new"] == orders[1]["equal"] == []
    assert [r["day"] for r in nav] == [x, b, y, c]
    assert nav[0]["old"] == pytest.approx(0.9 / 1.01)
    round_trip = 0.99 / 1.01
    for basket in ("old", "new", "equal"):
        assert nav[2][basket] == nav[3][basket]
    assert nav[-1]["old"] == pytest.approx(1.5 * round_trip)
    assert nav[-1]["new"] == pytest.approx(round_trip)
    assert nav[-1]["equal"] == pytest.approx(4 / 3 * round_trip)
    assert nav[-1]["QQQ.US"] == pytest.approx(round_trip**2)
    old = next(r for r in results if r["model"] == "old")
    assert old["active"] == 1 and old["mdd"] == pytest.approx(0.9 / 1.01 - 1)
    _, delayed, _ = study.portfolios([a, b, c], rows, tapes, delay=2)
    assert delayed[0]["entry"] == b
    del tapes["A"][b]
    with pytest.raises(ValueError, match="Missing"):
        study.portfolios([a, b, c], rows, tapes)


def test_limits_check_raw_fill_and_use_adjusted_return_with_no_overlap():
    days = ["2024-01-31", "2024-02-29", "2024-03-28"]
    first, second, third = "2024-02-01", "2024-03-01", "2024-04-01"
    sessions = [days[0], first, days[1], second, days[2], third]
    tapes = {s: dict.fromkeys(sessions, (10, 11)) for s in ("NVDA.US", *study.BENCH)}
    tapes["NVDA.US"][days[2]] = (10, 15)
    raw = {"NVDA.US": dict.fromkeys(sessions, (95, 98))}
    rows = [_row(d) for d in days]

    def entries():
        return study.limits(rows, days, raw, tapes, ["new"], 2, 0.01, True)

    mature, pending = entries()
    assert (mature["entry"], mature["exit"]) == (first, days[2])
    assert mature["stock"] == pytest.approx(1.5 * 0.99 / 1.01 - 1)
    assert mature["ex_spy"] == pytest.approx(0.4 * 0.99 / 1.01)
    assert pending["entry"] == third and pending["status"] == "pending"
    assert study.summarize([mature, pending])["n"] == 1
    tapes["SPY.US"] = dict(reversed(list(tapes["SPY.US"].items())))
    assert study.limits(rows[::-1], days, raw, tapes, ["new"], 2, 0.01, True) == [
        mature,
        pending,
    ]
    del tapes["QQQ.US"][days[2]]
    assert entries()[0]["status"] == "missing"
    raw["NVDA.US"][first] = (101, 100)
    assert entries()[0]["status"] == "gap_or_split"
    del raw["NVDA.US"][first]
    assert entries()[0]["status"] == "no_entry"
    rows[0]["old"] = None
    assert entries()[0]["entry"] == second
    rows[1]["price"] = 94
    assert entries()[0]["entry"] == third


def test_split_between_signal_and_entry_blocks_trade():
    day, entry = "2024-06-07", "2024-06-10"
    raw = {"NVDA.US": {day: (100, 100), entry: (100, 100)}}
    tapes = {s: raw["NVDA.US"] for s in ("NVDA.US", *study.BENCH)}
    records = study.limits([_row(day)], [day], raw, tapes, ["old"], 6, 0, False)
    assert records[0]["status"] == "gap_or_split"


def test_run_checks_calendar_and_unadjusted_prices(tmp_path, monkeypatch):
    start = date(2024, 1, 1)
    sessions = [(start + timedelta(days=n)).isoformat() for n in range(88) if n % 7 < 5]
    prices = dict.fromkeys(sessions, (100, 100))
    adjusted = dict.fromkeys(sessions, (50, 50))
    monkeypatch.setattr(
        study,
        "read_series",
        lambda cache, symbol, kind, *args: prices if kind == "none" else adjusted,
    )
    days = ["2024-01-31", "2024-02-29", "2024-03-28"]
    panel = {
        "start": "2024-01-01",
        "end": "2024-03-31",
        "months": days,
        "rows": [_row(days[0])],
        "coverage": [{"symbol": "NVDA.US"}],
    }
    panel_path, cpi = tmp_path / "panel.json", tmp_path / "cpi.json"
    cpi.write_text("{}")

    def run(sample, folder):
        panel_path.write_text(json.dumps(sample))
        return study.run(panel_path, cpi, tmp_path, tmp_path, tmp_path / folder)

    with pytest.raises(ValueError, match="calendar"):
        run(dict(panel, months=days[::2]), "gap")
    prices[days[0]] = (100, 101)
    with pytest.raises(ValueError, match="unadjusted"):
        run(panel, "wrong_price")
    prices[days[0]] = (100, 100)
    first = run(panel, "first")
    assert first["observations"] == 1
    assert first == run(panel, "second")


def test_pair_ranking_uses_next_open_and_relative_value():
    day, next_open, end = "2026-01-30", "2026-02-02", "2026-02-27"
    tapes = {
        "SPY.US": dict.fromkeys([day, next_open, end], (1, 1)),
        "A.US": {next_open: (110, 200), end: (100, 132)},
        "B.US": {next_open: (50, 10), end: (100, 51)},
    }
    a = _row(day, "A.US", old=140, new=110)
    b = dict(_row(day, "B.US", old=55, new=70), price=50)
    result = study.pair_ranks([a, b], [day, end], tapes, 1)
    assert result[0]["return_diff"] == pytest.approx(0.18)
    assert (result[0]["old"], result[0]["new"]) == (1, 0)
    b["new"] = 55
    assert study.pair_ranks([a, b], [day, end], tapes, 1)[0]["new"] == 0.5
    b["new"] = None
    assert not study.pair_ranks([a, b], [day, end], tapes, 1)
