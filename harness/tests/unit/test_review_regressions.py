"""Offline regression cases for pricing, exposure and evaluation integrity."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from analysis.analyze import StockAnalyzer, LongbridgeDataFetcher
from analysis.engine import OptionAnalyzer, OptionPosition
from analysis.serenity_chokepoint import Candidate, score_candidate
from harness import close_session, strategy_backtest
from harness.strategy_rules import action_weight, MarketEnvironment


def test_missing_stock_and_cost(monkeypatch):
    a = StockAnalyzer()
    positions = [
        dict(symbol=s, quantity=10, cost_price=c)
        for s, c in [("X.US", 100), ("Y.US", None)]
    ]
    monkeypatch.setattr(a.fetcher, "fetch_positions", lambda: positions)
    monkeypatch.setattr(
        a.fetcher, "fetch_quote", lambda s: {} if s == "X.US" else {"last_done": 110}
    )
    monkeypatch.setattr(a, "analyze_symbol", lambda *args, **kw: {})
    report = a.analyze_portfolio()
    summary = report["summary"]
    assert summary["total_market_value"] is summary["total_profit_loss"] is None
    assert summary["priced_market_value"] == 1100
    assert summary["unpriced_stocks"] == ["X.US"]
    assert report["positions"][0]["position_details"]["pnl_percent"] is None
    assert "N/A" in a.engine.generate_report(report)


def test_unknown_beta_is_not_low():
    risk = StockAnalyzer()._calculate_portfolio_risk(
        [{"position_details": {"market_value": 100}, "risk_analysis": {"beta": None}}]
    )
    assert risk["weighted_beta"] is None and risk["risk_level"] == "Unknown"


def test_bad_markdown_inputs():
    a = StockAnalyzer()
    assert "No data" in a.engine.generate_report({"symbol": "X.US", "error": "No data"})
    report = a._format_watchlist_report([{"symbol": "X.US", "error": "missing"}], {})
    assert "missing" in report and "50.0/100" not in report
    summary = dict(total_market_value=None, total_profit_loss=None)
    assert "N/A" in a.engine.generate_report(
        dict(positions=[], summary=summary, option_positions=[{"pnl": None}])
    )
    report = a._format_watchlist_report(
        [{"symbol": "Y.US", "risk_analysis": {"historical_volatility": 0.058886}}], {}
    )
    assert "5.89%" in report and ":.2%" not in report


def opt(kind="call", quantity=-1):
    return OptionPosition(
        "X300101C100000.US",
        "X",
        kind,
        "long" if quantity > 0 else "short",
        100,
        "2030-01-01",
        quantity,
        2,
        current_price=3,
        implied_volatility=0.25,
    )


def test_short_legs_and_strict_json():
    for kind in ("put", "call"):
        result = OptionAnalyzer.analyze_option(opt(kind), 100)
        assert result["strategy"]["coverage"] == "unverified"
        json.dumps(result, allow_nan=False)
        assert "N/A" not in result["strategy"]["name"]
        assert "X300101" in OptionAnalyzer.generate_option_report(result)
        if kind == "call":
            assert result["risk_metrics"]["max_loss"] is None
            assert result["risk_metrics"]["unbounded_loss"]


def test_mixed_quarterly_currency():
    def account(name, currency):
        periods = ["Q3 2026", "Q2 2026", "Q1 2026", "Q4 2025"]
        return dict(
            field=name,
            name=f"{name}({currency})",
            values=[dict(period=p, value=100) for p in periods],
        )

    rows = [account("NetOperateCashFlow", "CNY"), account("CapEx", "USD")]
    raw = {"list": {"CF": {"indicators": [{"accounts": rows}]}}}
    assert (
        LongbridgeDataFetcher._extract_financial_data(raw)["ttm_data"]["free_cash_flow"]
        is None
    )


def test_negated_evidence():
    c = Candidate(
        "X.US",
        "X",
        "Technology",
        "AI GPU 光模块 无合作，未签署 contract，收入没有增长",
        "",
        5,
        [],
    )
    result = score_candidate(c)
    assert result["investment_confidence"] == "low"
    assert result["scores"]["financial_validation"] < 3


def test_no_new_weight_for_excluded_names():
    env = MarketEnvironment(qqq_spy="down", xlu_spy="up", rsp_spy="up")
    for action in ["AVOID", "HOLD", "WAIT", "BUY"]:
        r = dict(symbol="DUK.US", action=action, moat_score=8, data_quality_clean=False)
        assert action_weight(r, env) == 0


def test_strategy_rejects_replayed_sessions(tmp_path):
    p, q = tmp_path / "predictions", tmp_path / "daily"
    p.mkdir()
    q.mkdir()
    for run in ("2026-12-12", "2026-12-13"):
        report = dict(
            price_date="2026-12-11",
            watchlist_assessments=[dict(symbol="X.US", action="BUY", moat_score=8)],
        )
        (p / f"assessment-{run}.json").write_text(json.dumps(report))

    def quote(run, session):
        (q / f"quotes-{run}.json").write_text(
            json.dumps(
                [dict(symbol="X.US", price_date=session, last=110, prev_close=100)]
            )
        )

    quote("2026-12-14", "2026-12-11")
    assert strategy_backtest.run_backtest(tmp_path)["periods"] == 0
    quote("2026-12-15", "2026-12-14")
    result = strategy_backtest.run_backtest(tmp_path)
    assert result["periods"] == 1
    assert 0 < result["optimized_total_return"] <= 0.015001


def test_cashflow_unit_and_conversion():
    from analysis.portfolio import summarize
    from types import SimpleNamespace

    def stock(code, currency):
        return dict(
            symbol=code,
            position_details=dict(currency=currency, market_value=1000, profit_loss=10),
        )

    stocks = [stock("A.US", "USD"), stock("B.HK", "HKD")]
    bad = summarize(stocks, [], SimpleNamespace(run_command=lambda _: None))
    assert bad["total_market_value"] is None and bad["missing_fx"] == ["HKD"]
    response = {
        "exchanges": [
            dict(base_currency="USD", other_currency="HKD", average_rate=0.127)
        ]
    }
    ok = summarize(
        stocks, [], SimpleNamespace(run_command=lambda _: json.dumps(response))
    )
    assert ok["total_market_value"] == 1127 and ok[
        "total_profit_loss"
    ] == pytest.approx(11.27)


def test_expiry_monotone_and_theta():
    o = opt("put", 1)
    now = datetime(2026, 12, 15, 17, tzinfo=timezone.utc)
    o.as_of = now

    def price(days):
        o.expiry_at = now + timedelta(days=days)
        return OptionAnalyzer.estimate_premium_bsm(o, 100, implied_vol=0.25)

    assert price(0) == 0
    assert price(0.1) < price(1) < price(30)
    slope = (price(364) - price(366)) / 2
    price(365)
    assert OptionAnalyzer.estimate_greeks(
        o, 100, implied_vol=0.25
    ).theta == pytest.approx(slope, abs=0.0001)
    price(0)
    assert (
        OptionAnalyzer.analyze_option(o, 100)["recommendation"]["action"]
        == "UNAVAILABLE"
    )


def test_stale_gate_and_completed_session(monkeypatch):
    from analysis import sessions

    monkeypatch.setattr(
        sessions,
        "calendar",
        lambda *args: {date(2026, 12, 11): False, date(2026, 12, 14): False},
    )
    now = datetime(2026, 12, 14, 13, tzinfo=timezone.utc)
    q = {"last": 110}
    bars = [dict(time="2026-12-11", close=110)]
    assert sessions.quote_warning("X.US", q, bars, now) is None
    assert sessions.quote_warning("X.US", {}, bars, now)
    issue = sessions.quote_warning("X.US", q, [dict(time="2021-09-07", close=110)], now)
    assert issue
    analysis = dict(
        overall_assessment=dict(
            recommendation="BUY", position_sizing=dict(recommended_position_size=0.12)
        )
    )
    StockAnalyzer._apply_data_quality_gate(
        analysis, dict(data_quality=dict(is_clean=False, price_warning=issue))
    )
    assessment = analysis["overall_assessment"]
    assert assessment["recommendation"] == "UNAVAILABLE"
    assert assessment["position_sizing"]["recommended_position_size"] == 0
    assert (
        sessions.quote_warning(
            "X.US",
            dict(q, price_source="regular_session_close"),
            bars,
            now + timedelta(hours=3),
        )
        is None
    )


def test_missing_previous_trading_day(monkeypatch):
    monkeypatch.setattr(
        close_session, "calendar", lambda *args: {date(2026, 12, 11): False}
    )
    monkeypatch.setattr(
        close_session,
        "candles",
        lambda *args: [
            dict(time="2026-12-10", close=100),
            dict(time="2026-12-14", close=120),
        ],
    )
    row = close_session.closing_quote("X.US", date(2026, 12, 14))
    assert row["last"] == 120 and row["change_percentage"] is None


def test_position_limits():
    from analysis.portfolio import constrain_targets

    items = [
        dict(
            symbol=str(i),
            market_environment={"target_exposure": 0.45},
            valuation_inputs={"sector": str(i // 3)},
            overall_assessment=dict(
                recommendation="BUY",
                overall_score=75,
                position_sizing=dict(recommended_position_size=0.25),
            ),
        )
        for i in range(10)
    ]
    allocation = constrain_targets(items)
    assert allocation["proposed_exposure"] == pytest.approx(0.45)
    assert max(allocation["by_sector"].values()) <= 0.30
    assert all(
        r["overall_assessment"]["position_sizing"]["recommended_position_size"] <= 0.15
        for r in items
    )


def test_after_close_signal_cannot_earn_overnight_gap(tmp_path):
    p, q = tmp_path / "predictions", tmp_path / "daily"
    p.mkdir()
    q.mkdir()
    report = dict(
        price_date="2026-12-11",
        assessment_date="2026-12-12T09:00:00+08:00",
        watchlist_assessments=[dict(symbol="X.US", action="BUY", moat_score=8)],
    )
    (p / "assessment-2026-12-12.json").write_text(json.dumps(report))
    row = dict(
        symbol="X.US",
        price_date="2026-12-14",
        prev_price_date="2026-12-11",
        last=121,
        open=110,
        prev_close=100,
    )
    (q / "quotes-2026-12-15.json").write_text(json.dumps([row]))
    result = strategy_backtest.run_backtest(tmp_path)
    assert result["periods"] == 1 and result["optimized_total_return"] == pytest.approx(
        0.015
    )


def test_all_errors_do_not_replace_output(monkeypatch, tmp_path):
    import sys
    from harness import generate_valuation as g

    path = tmp_path / "saved.json"
    path.write_text("previous")
    monkeypatch.setattr(sys, "argv", ["valuation", "X.US", "--output", str(path)])
    monkeypatch.setattr(
        g,
        "generate_value_assessment",
        lambda *a, **kw: {"watchlist_assessments": [{"status": "data_error"}]},
    )
    monkeypatch.setattr(
        g, "compare_and_archive", lambda *a: pytest.fail("unexpected archive")
    )
    with pytest.raises(SystemExit) as e:
        g.main()
    assert e.value.code == 1 and path.read_text() == "previous"


def test_market_constraints_reach_primary_engine(monkeypatch):
    from harness import market_environment
    from analysis import analyze

    a = StockAnalyzer()
    monkeypatch.setattr(analyze, "quote_warning", lambda *args: None)
    monkeypatch.setattr(
        a.fetcher,
        "fetch_kline",
        lambda *a, **k: [
            dict(
                time=str(date(2025, 1, 1) + timedelta(days=i)),
                close=100 + i % 7,
                low=99,
                high=111,
                volume=100,
            )
            for i in range(250)
        ],
    )
    monkeypatch.setattr(
        a.fetcher, "fetch_financials", lambda *a: {"data_quality": {"is_clean": True}}
    )
    monkeypatch.setattr(a.fetcher, "fetch_calc_index", lambda *a: {})

    def run(score, cap):
        a.environments.clear()
        monkeypatch.setattr(
            a.fetcher, "fetch_market_sentiment", lambda **k: dict(temperature=50)
        )
        monkeypatch.setattr(
            market_environment,
            "generate_environment",
            lambda **k: dict(
                assessment=dict(environment_score=score, position_cap=cap, warnings=[])
            ),
        )
        return a.analyze_symbol("X.US", prefetched_quote={"last": 100})[
            "overall_assessment"
        ]

    normal, stressed = run(75, 1), run(10, 0.25)
    assert stressed["overall_score"] < normal["overall_score"]
    assert (
        stressed["position_sizing"]["recommended_position_size"]
        < normal["position_sizing"]["recommended_position_size"]
    )


def test_collateral_scoped_consumed_and_partial():
    from analysis.portfolio import check_collateral

    positions = [
        dict(
            account_id="A",
            symbol="X.US",
            quantity=160,
            unencumbered_shares=150,
            unencumbered_cash_usd=9000,
        ),
        dict(account_id="B", symbol="X.US", quantity=200, unencumbered_shares=200),
    ]
    legs = [opt(), opt(), opt(), opt("put"), opt()]
    for leg in legs[:-1]:
        leg.account_id = "A"
    legs[-1].account_id = "C"
    rows = [OptionAnalyzer.analyze_option(c, 100) for c in legs]
    check_collateral(positions, legs, rows)
    assert [r["strategy"]["coverage"] for r in rows] == [
        "full",
        "partial",
        "none",
        "partial",
        "unverified",
    ]


def test_half_day_cutoff(monkeypatch):
    from analysis import sessions

    monkeypatch.setattr(sessions, "calendar", lambda *args: {date(2026, 11, 27): True})
    now = datetime(2026, 11, 27, 18, 1, tzinfo=timezone.utc)
    assert (
        sessions.quote_warning(
            "X.US", {"last": 10}, [dict(time="2026-11-27", close=10)], now
        )
        is None
    )


def test_real_beta_zero_vs_missing():
    from analysis.engine import RiskMetricsCalculator
    from analysis.portfolio import equity_risk

    series = [0.03, 0.01, -0.04, 0.02]
    assert RiskMetricsCalculator.calculate_beta(series, series)[0] == pytest.approx(1)
    row = dict(position_details=dict(market_value_usd=20), risk_analysis=dict(beta=0))
    assert equity_risk([row])["weighted_beta"] == 0
    assert (
        equity_risk([row, dict(position_details=dict(market_value_usd=20))])[
            "beta_coverage"
        ]
        == 0.5
    )
