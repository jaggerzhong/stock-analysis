"""Read-only forward-adjusted US daily bars and offline V2.7 risk validation."""

import json
from datetime import date, datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from analysis.sessions import session_day
from analysis.v26_risk import LOOKBACK, SECTOR
from harness.close_session import completed_session, read_command
from harness.historical_valuation import ISSUERS

SPY = "SPY.US"
SOURCE = "longbridge kline history --period day --session intraday --adjust forward"


def _universe(snapshot):
    if snapshot["market"] != "US" or snapshot["mode"] != "close":
        raise ValueError("仅接受美股收盘快照")
    end = date.fromisoformat(snapshot["valuation"]["price_date"])
    requested = snapshot["valuation"]["requested_symbols"]
    symbols = sorted(set(requested).intersection(SECTOR))
    if not symbols:
        raise ValueError("缺少已覆盖标的")
    return end, [SPY, *symbols]


def _calendar(end, reader):
    # The CLI limits a single calendar request to one month. Half days are
    # returned separately and are valid observations, including Black Friday.
    result = {"trading_days": [], "half_trading_days": []}
    for offset in (84, 56, 28, 0):
        last = end - timedelta(days=offset)
        first = last - timedelta(days=27)
        data = reader(
            "trading", "days", "US", "--start", str(first), "--end", str(last)
        )
        for key, days in result.items():
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                raise TypeError(f"美股交易日历缺失 {first} 至 {last}")
            if any(not first <= date.fromisoformat(d) <= last for d in data[key]):
                raise ValueError(f"交易日历越界 {first} 至 {last}")
            days.extend(data[key])
    return result


def _window(snapshot, calendar, end):
    days = calendar["trading_days"] + calendar["half_trading_days"]
    sessions = sorted(set(days))[-(LOOKBACK + 1) :]
    if (
        len(days) != len(set(days))
        or len(sessions) != LOOKBACK + 1
        or sessions[-1] != str(end)
    ):
        raise ValueError("交易日历重复、不足或截止日与快照不一致")
    close = datetime.fromisoformat(snapshot["close"])
    if close.tzinfo is None or completed_session(calendar, close) != close:
        raise ValueError("快照并非交易所正式收盘")
    if close.date() != end:
        raise ValueError("快照与估值收盘日不一致")
    return sessions


def _positive(value):
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise TypeError("价格缺失")
    price = float(value)
    if not isfinite(price) or price <= 0:
        raise ValueError("价格无效")
    return price


def _verify(symbol, rows, sessions, snapshot):
    if not isinstance(rows, list) or not rows:
        raise ValueError("无前复权日线")
    since = ISSUERS.get(symbol, {}).get("since", "")
    expected = [day for day in sessions if day >= since]
    cutoff = datetime.fromisoformat(snapshot["close"])
    tape = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("symbol", symbol) != symbol:
            raise ValueError("日线格式或代码不匹配")
        if not isinstance(row.get("time"), str):
            raise TypeError("日线时间缺失")
        if len(row["time"]) > 10:
            instant = datetime.fromisoformat(row["time"].replace("Z", "+00:00"))  # noqa: FURB162 - Python 3.9
            if instant.tzinfo is None or instant > cutoff:
                raise ValueError("日线时间缺时区或晚于快照收盘")
        day = session_day(symbol, row)
        if day in tape or day not in expected:
            raise ValueError(f"日线重复、越界或非交易日 {day}")
        tape[day] = (_positive(row["open"]), _positive(row["close"]))
    if list(tape) != expected or len(tape) < 2:
        missing = sorted(set(expected) - tape.keys())
        raise ValueError(f"日线不足或乱序，缺失 {missing[:3]}")
    if symbol != SPY:
        q = snapshot["quotes"][symbol]
        if (
            q["symbol"] != symbol
            or q["price_source"] != "regular_session_close"
            or q["price_date"] != sessions[-1]
            or q["prev_price_date"] != sessions[-2]
        ):
            raise ValueError("快照收盘或前收日期不一致")
        for day, key in ((sessions[-1], "last"), (sessions[-2], "prev_close")):
            if abs(tape[day][1] - _positive(q[key])) > 0.005:
                raise ValueError(f"{day} 前复权日线与快照 {key} 不一致")
        if "close" in q and abs(tape[sessions[-1]][1] - _positive(q["close"])) > 0.005:
            raise ValueError("快照 close 与日线不一致")
    return tape


def _validate(snapshot, captured):
    end, symbols = _universe(snapshot)
    if captured["source"] != SOURCE or captured["price_date"] != str(end):
        raise ValueError("归档来源或收盘日不一致")
    sessions = _window(snapshot, captured["calendar"], end)
    if captured["sessions"] != sessions or sorted(captured["bars"]) != sorted(symbols):
        raise ValueError("归档交易日或标的与快照不匹配")
    tapes, short, issues = {}, {}, []
    for symbol in symbols:
        try:
            tape = _verify(symbol, captured["bars"][symbol], sessions, snapshot)
            tapes[symbol] = tape
            if len(tape) < LOOKBACK + 1:
                short[symbol] = {
                    "since": ISSUERS[symbol]["since"],
                    "source": "references/history-issuers.json",
                    "returns": len(tape) - 1,
                }
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            issues.append(f"{symbol} {exc}")
    return tapes, sessions, short, issues


def capture_prices(snapshot, reader=None):
    """Capture a JSON archive. Any partial result remains explicitly blocked."""
    reader = reader or read_command
    result = {"source": SOURCE, "status": "blocked", "issues": [], "bars": {}}
    try:
        end, symbols = _universe(snapshot)
        now = datetime.now(ZoneInfo("UTC"))
        result.update(price_date=str(end), captured_at=now.isoformat())
        if datetime.fromisoformat(snapshot["close"]) > now:
            raise ValueError("快照收盘时间晚于抓取时间")
        result["calendar"] = _calendar(end, reader)
        sessions = result["sessions"] = _window(snapshot, result["calendar"], end)
        for symbol in symbols:
            since = ISSUERS.get(symbol, {}).get("since", "")
            rows = reader(
                "kline",
                "history",
                symbol,
                "--period",
                "day",
                "--session",
                "intraday",
                "--adjust",
                "forward",
                "--start",
                max(sessions[0], since),
                "--end",
                str(end),
            )
            try:
                json.dumps(rows, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{symbol} 日线无法归档 {exc}") from exc
            result["bars"][symbol] = rows
        _, _, result["short_history"], result["issues"] = _validate(snapshot, result)
        if not result["issues"]:
            result["status"] = "ok"
    except (
        KeyError,
        ValueError,
        TypeError,
        OSError,
        RuntimeError,
        OverflowError,
    ) as exc:
        result["issues"].append(str(exc))
    return result


def unpack_prices(snapshot, captured):
    """Recheck the entire archive without consulting a clock or network."""
    try:
        if captured["status"] != "ok" or captured["issues"] != []:
            raise ValueError(f"行情归档不可用 {captured['issues']}")
        if datetime.fromisoformat(captured["captured_at"]) < datetime.fromisoformat(
            snapshot["close"]
        ):
            raise ValueError("行情归档早于收盘")
        tapes, sessions, short, issues = _validate(snapshot, captured)
        if issues:
            raise ValueError(" / ".join(issues))
        if captured["short_history"] != short:
            raise ValueError("新股上市日期或短历史说明不匹配")
        return tapes, sessions
    except (KeyError, TypeError, OverflowError) as exc:
        raise ValueError(f"行情归档不完整 {exc}") from exc
