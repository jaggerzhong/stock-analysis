"""Collect one market at its verified close. No account or order calls."""

from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.close_session import closing_quote
from harness.generate_valuation import generate_value_assessment
from harness.market_environment import generate_environment
from harness.valuation_history import MARKET_TIME, write_json


def capture(symbols, close, market):
    day = close.date()
    quotes = {}
    issues = []
    for symbol in symbols:
        try:
            quote = closing_quote(symbol, day)
            if quote:
                quotes[symbol] = quote
            if not quote or quote.get("warning"):
                issues.append(f"{symbol} 缺收盘价或可比前收盘")
        except (ValueError, TypeError, KeyError, RuntimeError) as exc:
            issues.append(f"{symbol} 行情异常 {exc}")
    environment = {}
    if market == "US":
        with TemporaryDirectory() as work:
            path = Path(work) / "quotes.json"
            write_json(path, list(quotes.values()))
            try:
                environment = generate_environment(path, day)
            except (ValueError, TypeError, KeyError, RuntimeError, OSError) as exc:
                issues.append(f"市场环境异常 {exc}")
    today = datetime.now(MARKET_TIME).date().isoformat()
    report = generate_value_assessment(
        today, symbols, close_quotes=quotes, price_date=str(day), research=True
    )
    if (
        report["date"]
        != datetime.fromisoformat(report["assessment_date"])
        .astimezone(MARKET_TIME)
        .date()
        .isoformat()
    ):
        raise ValueError("采集跨越纽约信息日，请重新运行")
    return {
        "market": market,
        "close": close.isoformat(),
        "valuation": report,
        "quotes": quotes,
        "environment": environment,
        "issues": issues,
    }
