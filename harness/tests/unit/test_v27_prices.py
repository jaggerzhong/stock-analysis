"""Only synthetic readers are used in these risk archive tests."""

import json
from datetime import date, timedelta

import pytest

from harness import v27_prices
from harness.v27_prices import capture_prices, unpack_prices


def fixture():
    end = date(2025, 3, 14)
    days = [
        str(end - timedelta(days=i))
        for i in reversed(range(112))
        if (end - timedelta(days=i)).weekday() < 5
    ]
    quotes = {
        symbol: {
            "symbol": symbol,
            "price_source": "regular_session_close",
            "price_date": days[-1],
            "prev_price_date": days[-2],
            "last": 120,
            "prev_close": 119,
        }
        for symbol in ("NVDA.US", "SNDK.US")
    }
    snapshot = {
        "market": "US",
        "mode": "close",
        "close": "2025-03-14T13:00:00-04:00",
        "quotes": quotes,
        "valuation": {
            "requested_symbols": [*quotes, "UNKNOWN.US"],
            "price_date": days[-1],
        },
    }

    def reader(command, mode, symbol, *args):
        options = dict(zip(args[::2], args[1::2]))
        window = [d for d in days if options["--start"] <= d <= options["--end"]]
        if command == "trading":
            assert (mode, symbol) == ("days", "US")
            return {"trading_days": window[:-1], "half_trading_days": window[-1:]}
        assert (command, mode) == ("kline", "history")
        assert symbol in {*quotes, "SPY.US"}
        assert options["--adjust"] == "forward"
        assert options["--session"] == "intraday"
        assert options["--period"] == "day"
        return [
            {
                "time": d + "T05:00:00Z",
                "open": "100",
                "close": str(121 - len(window) + i),
            }
            for i, d in enumerate(window)
        ]

    return snapshot, reader


def test_offline_archive_conserves_half_days_and_explains_ipo(monkeypatch):
    snapshot, reader = fixture()
    captured = json.loads(json.dumps(capture_prices(snapshot, reader), allow_nan=False))
    assert captured["status"] == "ok", captured["issues"]
    monkeypatch.setattr(v27_prices, "read_command", lambda *_: pytest.fail("offline"))
    tapes, sessions = unpack_prices(snapshot, captured)
    assert len(sessions) == 64
    assert list(tapes["SPY.US"]) == list(tapes["NVDA.US"]) == sessions
    assert tapes["NVDA.US"][sessions[-1]] == (100, 120)
    assert min(tapes["SNDK.US"]) == "2025-02-24"
    assert captured["short_history"] == {
        "SNDK.US": {
            "since": "2025-02-24",
            "source": "references/history-issuers.json",
            "returns": 14,
        }
    }


@pytest.mark.parametrize("symbol", ["SPY.US", "NVDA.US", "SNDK.US"])
def test_missing_bar_blocks_capture_and_replay(symbol):
    snapshot, reader = fixture()

    def missing(*args):
        rows = reader(*args)
        return rows[1:] if args[2] == symbol else rows

    captured = capture_prices(snapshot, missing)
    assert captured["status"] == "blocked"
    assert symbol in captured["issues"][0]
    with pytest.raises(ValueError, match=symbol):
        unpack_prices(snapshot, captured)


@pytest.mark.parametrize("key", ["last", "prev_close", "prev_price_date", "price_date"])
def test_reconcile_both_close_sessions(key):
    snapshot, reader = fixture()
    captured = capture_prices(snapshot, reader)
    snapshot["quotes"]["NVDA.US"][key] = 110
    with pytest.raises(ValueError, match="NVDA.US"):
        unpack_prices(snapshot, captured)
    assert capture_prices(snapshot, reader)["status"] == "blocked"


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda a: a["bars"]["NVDA.US"].pop(3),
        lambda a: a["bars"]["SPY.US"][3].update(time="2025-03-17T04:00:00Z"),
        lambda a: a["bars"]["SPY.US"][-1].update(time="2025-03-14T17:01:00Z"),
        lambda a: a["bars"]["NVDA.US"][0].update(time=None),
        lambda a: a["bars"]["NVDA.US"][3].update(open="nan"),
        lambda a: a["bars"]["NVDA.US"][3].update(close=0),
        lambda a: a["bars"]["NVDA.US"].append(a["bars"]["NVDA.US"][3]),
        lambda a: a["bars"].pop("NVDA.US"),
        lambda a: a["short_history"].clear(),
        lambda a: a.update(captured_at="2025-03-14T16:00:00+00:00"),
        lambda a: a["calendar"]["trading_days"].append("2025-03-17"),
    ],
)
def test_offline_rechecks_archive(corrupt):
    snapshot, reader = fixture()
    captured = capture_prices(snapshot, reader)
    assert captured["status"] == "ok"
    corrupt(captured)
    with pytest.raises(ValueError):
        unpack_prices(snapshot, captured)


def test_close_time_and_calendar_are_required():
    snapshot, reader = fixture()
    assert capture_prices(snapshot, lambda *_: None)["status"] == "blocked"
    snapshot["close"] = "2025-03-14T13:00:00-04:00"
    assert capture_prices(snapshot, reader)["status"] == "ok"
    snapshot["close"] = "2025-03-14T12:59:00-04:00"
    assert capture_prices(snapshot, reader)["status"] == "blocked"


def test_bad_feed_still_produces_strict_json():
    snapshot, reader = fixture()

    def bad_reader(*args):
        rows = reader(*args)
        if args[2] == "NVDA.US":
            rows[0]["close"] = float("nan")
        return rows

    result = capture_prices(snapshot, bad_reader)
    assert result["status"] == "blocked"
    assert "NVDA.US" in result["issues"][0]
    json.dumps(result, allow_nan=False)
