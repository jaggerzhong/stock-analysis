"""Unit tests for portfolio risk decomposition, CLI JSON parsing, CPI fallback, and registry completeness."""

import json
import math
from pathlib import Path

import pytest

from analysis.analyze import _fallback_cached_cpi
from analysis.longbridge_data import parse_cli_json
from analysis.portfolio_risk import compute_risk_decomposition, reconcile_account_balance
from analysis.v26_ceiling import ALL_SECTORS, SECTORS
from watchlist_utils import load_watchlist_full


def test_parse_cli_json_tolerates_trailing_update_notice():
    raw = '[{"symbol":"NVDA.US","last":"140.81"}]\n\nNew version 0.35.0 is available, run `longbridge update` to update.\nRelease notes: https://open.longbridge.cn/docs/cli/release-notes.md\n'
    parsed = parse_cli_json(raw)
    assert isinstance(parsed, list) and parsed[0]["symbol"] == "NVDA.US"

    raw_obj = '{"overview":{"total_asset":"9847.78"}}\nNew version 0.35.0 is available\n'
    assert parse_cli_json(raw_obj)["overview"]["total_asset"] == "9847.78"

    with pytest.raises(ValueError):
        parse_cli_json("no json here at all")


def test_reconcile_account_balance_and_inferred_option_mark():
    portfolio_payload = {
        "overview": {
            "total_asset": "9099.90",
            "market_cap": "9049.80",
            "total_cash": "50.10",
            "margin_call": "0",
            "risk_level": 0,
            "leverage_ratio": "0",
            "currency": "USD",
        },
        "cash_balances": [
            {"currency": "USD", "total_amount": "50.10", "balance": "50.10", "frozen_cash": "0.00", "withdraw_cash": "50.10"}
        ],
    }
    assets_payload = [
        {
            "currency": "USD",
            "net_assets": "9099.90",
            "total_cash": "50.10",
            "buy_power": "1230.24",
            "risk_level": "Safe",
            "cash_infos": [
                {"currency": "USD", "available_cash": "50.10", "frozen_cash": "0.00", "settling_cash": "0.00", "withdraw_cash": "50.10"}
            ],
        }
    ]
    stocks = [{"symbol": "MSTR.US", "position_details": {"market_value_usd": 3933.15}}]
    options = [{"symbol": "GOOGL270917C265000.US", "market_value": None, "quantity": 1, "multiplier": 100, "cost_price": 40.95}]

    bal = reconcile_account_balance(portfolio_payload, assets_payload, stocks, options)
    assert bal["net_assets_usd"] == pytest.approx(9099.90)
    assert bal["total_cash_usd"] == pytest.approx(50.10)
    assert bal["cash_weight"] == pytest.approx(50.10 / 9099.90, abs=1e-4)
    # Residual 9049.80 - 3933.15 = 5116.65 inferred cleanly for unpriced option
    assert options[0]["valuation_basis"] == "inferred_from_account_nav"
    assert options[0]["inferred_market_value_usd"] == pytest.approx(5116.65)
    assert options[0]["inferred_pnl_usd"] == pytest.approx(1021.65)
    assert len(bal["inferred_options"]) == 1


def _synthetic_bars(daily_returns: list[float], start_price: float = 100.0) -> list[dict]:
    from datetime import date, timedelta

    bars = []
    px = start_price
    d = date(2026, 1, 2)
    bars.append({"time": f"{d.isoformat()}T05:00:00Z", "close": str(round(px, 4))})
    for r in daily_returns:
        d += timedelta(days=1)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        px *= 1.0 + r
        bars.append({"time": f"{d.isoformat()}T05:00:00Z", "close": str(round(px, 4))})
    return bars


def test_compute_risk_decomposition_euler_sum_and_warnings():
    # Build 80 aligned daily returns: HI_VOL is 3x SPY + idiosyncratic noise; LO_VOL is 0.8x SPY
    spy_r = [0.01 * math.sin(i * 0.4) + (0.004 if i % 3 == 0 else -0.003) for i in range(80)]
    hi_r = [2.8 * r + 0.03 * math.cos(i * 0.7) for i, r in enumerate(spy_r)]
    lo_r = [0.8 * r + 0.005 * math.sin(i * 1.1) for i, r in enumerate(spy_r)]

    klines = {
        "SPY.US": _synthetic_bars(spy_r, 500.0),
        "MSTR.US": _synthetic_bars(hi_r, 60.0),
        "GOOGL.US": _synthetic_bars(lo_r, 290.0),
    }
    holdings_usd = {"MSTR.US": 5500.0, "GOOGL.US": 3500.0}
    res = compute_risk_decomposition(holdings_usd, nav_usd=10000.0, kline_by_symbol=klines, cash_usd=1000.0)
    assert res["status"] == "ok"
    w60 = res["windows"]["60d"]
    # Euler decomposition must sum to ~1.0
    assert sum(w60["risk_contribution"].values()) == pytest.approx(1.0, abs=1e-3)
    # High-vol 55% capital holding must dominate total portfolio variance (>80%)
    assert w60["risk_contribution"]["MSTR.US"] > 0.80
    assert w60["daily_cvar_95_pct"] <= w60["daily_var_95_pct"] < 0
    assert w60["static_window_mdd"] < 0
    assert any("风险极度集中" in msg for msg in res["warnings"])
    assert any("单一标的超限" in msg for msg in res["warnings"])
    assert len(res["stress_tests"]) == 5


def test_fallback_cached_cpi_uses_recent_valid_vintage_and_rejects_stale(tmp_path: Path):
    valid_cpi = {f"{2015 + m // 12}-{m % 12 + 1:02d}": 250.0 + m * 0.5 for m in range(132)}
    (tmp_path / "CPIAUCNS-2026-12-15.json").write_text(json.dumps(valid_cpi))
    (tmp_path / "CPIAUCNS-2026-10-01.json").write_text(json.dumps(valid_cpi))
    # Corrupt newer file should be skipped in favor of valid 2026-12-15
    (tmp_path / "CPIAUCNS-2026-12-17.json").write_text("{bad json")

    got = _fallback_cached_cpi(tmp_path, "2026-12-18", max_age_days=35)
    assert len(got) == 132

    # Too old (>35 days) must return empty dict
    stale = _fallback_cached_cpi(tmp_path, "2027-03-01", max_age_days=35)
    assert stale == {}


def test_extended_sector_registry_covers_core_non_v26_leaders():
    assert len(SECTORS) == 20
    for sym in ("TSM.US", "ASML.US", "BABA.US", "SBSW.US"):
        assert sym in ALL_SECTORS
    wl_non_track = {
        x["symbol"]
        for x in load_watchlist_full()["watchlist"]
        if not x["symbol"].startswith(".") and x["symbol"] not in ("QQQ.US", "DRAM.US", "VIXM.US", "SPCX.US", "2513.HK")
    }
    assert wl_non_track <= set(ALL_SECTORS)
