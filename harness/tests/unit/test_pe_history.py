"""One-symbol P/E recovery must leave all V1 pricing and risk checks intact."""

from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from analysis.engine import StockData, ValuationMetricsCalculator
from analysis.valuation_policy import VERSION, verified_pricing
from harness import generate_valuation as valuation
from harness.pe_history import supplement_pe
from harness.valuation_history import MARKET_TIME

DAY = "2026-12-18"
SYMBOL = "TEST.US"
ARGS = ("valuation", SYMBOL, "--history", "--indicator", "pe", "--range", "5")
DEFAULT = {
    "overview": {"metrics": {"pb": {"metric": "8x"}}},
    "history": {"metrics": {"pb": {"median": "7"}}},
}


def history(current="10", median="22"):
    return {
        "metrics": {
            "pe": {
                "desc": f"The current P/E ratio is <strong>{current}</strong>, "
                "cheaper than 25% of the time, industry Median 200.",
                "median": median,
                "list": [{"timestamp": "1796101200", "value": "5.5"}],
            }
        },
        "range": 5,
    }


@pytest.mark.parametrize("lang", ["en", "zh"])
def test_raw_history_replay_reads_current_not_chart_or_industry_median(lang):
    raw = history()
    if lang == "zh":
        raw["metrics"]["pe"]["desc"] = (
            "当前市盈率 <strong>10</strong>，比近 5 年 25% 的时间便宜"
        )
    original = deepcopy(DEFAULT)
    result, proof = supplement_pe(SYMBOL, original, lambda *a: {ARGS: raw}[a], DAY)
    assert original == DEFAULT
    assert proof["command"] == list(ARGS)
    assert proof["response"] == raw and proof["price_date"] == DAY
    assert result["overview"]["metrics"]["pb"] == {"metric": "8x"}
    core = valuation.calculate_core_value(
        {
            "symbol": SYMBOL,
            "current_price": 50,
            "financial_data": {"ttm_data": {"eps": 5}},
        },
        result,
    )
    assert core["pe_current"] == 10 and core["pe_median"] == 22
    assert core["pe_percentile"] == 75 and core["layer1_value"] == 110


@pytest.mark.parametrize("section", ["overview", "history"])
def test_partial_or_conflicting_default_is_not_replaced(section):
    data = deepcopy(DEFAULT)
    data[section]["metrics"]["pe"] = {"median": "-12", "metric": "-10x"}
    assert supplement_pe(
        SYMBOL, data, lambda *a: pytest.fail("unexpected fetch"), DAY
    ) == (
        data,
        None,
    )


@pytest.mark.parametrize(
    "bad",
    [
        None,
        {"error": {"code": "unsupported"}},
        {"metrics": {"pb": {}}, "range": 5},
        dict(history(), range=3),
        dict(history(), symbol="OTHER.US"),
        history("-12"),
        history("nan"),
        history(median="-8"),
        history(median=True),
        history(median="NaN"),
        history("10.4.5"),
    ],
)
def test_wrong_instrument_range_or_malformed_result_has_no_vote(bad):
    data, proof = supplement_pe(SYMBOL, DEFAULT, lambda *a: bad, DAY)
    assert data == DEFAULT and proof["status"] in {"unavailable", "invalid"}


@pytest.mark.parametrize(
    "change",
    [
        {"desc": "Industry median is 22, cheaper than 10% of the time"},
        {"desc": "The current P/B ratio is 10, median 22"},
        {"symbol": "OTHER.US"},
        {"list": []},
        {"list": [{"timestamp": "1796101200", "value": "nan"}]},
        {"list": [{"timestamp": "1801458000", "value": "55"}]},
        {"list": [{"timestamp": "1721016000", "value": "55"}]},
    ],
)
def test_stale_future_incomplete_or_wrong_metric(change):
    raw = history()
    raw["metrics"]["pe"].update(change)
    result, proof = supplement_pe(SYMBOL, DEFAULT, lambda *a: raw, DAY)
    assert result == DEFAULT and proof["status"] == "invalid"


@pytest.mark.parametrize(
    "current, median, verified, allowed",
    [
        ("10.5", "22", True, True),
        ("10.6", "22", False, False),
        ("10", "90", True, False),
    ],
)
def test_close_uses_same_eps_tolerance_and_dcf_disagreement(
    monkeypatch, current, median, verified, allowed
):
    analysis = {
        "symbol": SYMBOL,
        "current_price": 50,
        "quote_details": {"price_date": DAY},
        "valuation_inputs": {
            "eps": 5,
            "eps_currency": "USD",
            "eps_basis": "four reported quarters",
            "statement_currency": "USD",
            "free_cash_flow": 100,
            "shares_outstanding": 10,
            "price_source": "regular_session_close",
        },
        "valuation_analysis": ValuationMetricsCalculator.analyze_stock_valuation(
            StockData(SYMBOL, [50.0], free_cash_flow=100, shares_outstanding=10, eps=5)
        ),
        "financial_data": {
            "latest_period": "Q3 2026",
            "ttm_data": {"eps": 5},
            "data_quality": {"is_clean": True, "warnings": []},
        },
    }
    fake = SimpleNamespace(
        analyze_symbol=lambda *a, **kw: analysis,
        fetcher=SimpleNamespace(fetch_valuation=lambda s: DEFAULT),
    )
    monkeypatch.setattr(valuation, "StockAnalyzer", lambda: fake)
    monkeypatch.setattr(
        valuation,
        "read_command",
        lambda *a: history(current, median) if a == ARGS else {},
    )
    report = valuation.generate_value_assessment(
        datetime.now(MARKET_TIME).date().isoformat(), [SYMBOL], price_date=DAY
    )
    (row,) = report["watchlist_assessments"]
    assert row["pe_history_evidence"]["current"] == float(current)
    assert row["earnings_check"]["verified"] is verified
    assert verified_pricing(row, VERSION) is allowed
    if allowed:
        assert row["core_value"] == row["models"]["dcf"]["dcf_value"]
    else:
        assert row["action"] == "HOLD"
