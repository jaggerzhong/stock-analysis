"""Unit tests for the standalone Z-Hybrid valuation model and PIT backtest harness."""

from math import isclose

import pytest

from analysis.z_hybrid import (
    LIGHT_ECON,
    FundamentalInput,
    allocate_month,
    dcf_multiple,
    evaluate,
    implied_growth_5y,
    six_point_grid,
)
from harness.z_hybrid_replay import _build_fundamental_input, _simulate_daily


def test_six_point_grid_exact_z_ratios():
    grid = six_point_grid(350.0, k_moat=1.40)
    fl, fh = grid["fair"]
    bl, bh = grid["buy"]
    sl, sh = grid["sell"]
    assert isclose(fl / fh, 0.75, rel_tol=1e-3)
    assert isclose(bl / fl, 0.50, rel_tol=1e-3)
    assert isclose(bh / fh, 0.50, rel_tol=1e-3)
    assert isclose(sl / fl, 1.40, rel_tol=1e-3)
    assert isclose(sh / fh, 1.40, rel_tol=1e-3)

    ultra = six_point_grid(400.0, k_moat=1.50)
    assert isclose(ultra["sell"][0] / ultra["fair"][0], 1.50, rel_tol=1e-3)


def test_intrinsic_value_is_strictly_price_independent():
    inp = FundamentalInput(
        symbol="NVDA.US",
        as_of="2026-12-18",
        eps_ttm=9.31,
        eps_fwd=11.35,
        op_eps_run=10.29,
        fcf_per_share=6.17,
        revenue_yoy=1.03,
        operating_margin=0.669,
        fcf_conversion=0.78,
        demand_confirmed=True,
    )
    low_px = evaluate(inp, price=80.0)
    high_px = evaluate(inp, price=500.0)
    assert low_px["v_mid"] == high_px["v_mid"]
    assert low_px["fair"] == high_px["fair"]
    assert low_px["buy"] == high_px["buy"]
    assert low_px["sell"] == high_px["sell"]
    assert low_px["zone"] == "buy_zone"
    assert high_px["zone"] == "sell_zone"
    assert low_px["execution"] is False


def test_reverse_dcf_roundtrip():
    base_eps = 10.0
    price = 280.0
    g5 = implied_growth_5y(price, base_eps, LIGHT_ECON)
    assert g5 is not None
    recovered = base_eps * dcf_multiple(g5, 5, g5, **LIGHT_ECON)
    assert isclose(recovered, price, rel_tol=1e-3)


def test_expansion_four_pillar_duration_gate():
    strong = FundamentalInput(
        symbol="NVDA.US",
        as_of="2026-12-18",
        eps_ttm=9.31,
        eps_fwd=11.35,
        fcf_per_share=6.17,
        revenue_yoy=0.80,
        operating_margin=0.60,
        fcf_conversion=0.78,
        demand_confirmed=True,
    )
    r_strong = evaluate(strong, price=150.0)
    assert r_strong["duration_years"] == 2
    assert r_strong["quality_pass"] is True

    # Negative FCF must cap duration at 1 year and fail quality_pass
    cash_burn = FundamentalInput(
        symbol="COHR.US",
        as_of="2026-12-18",
        eps_ttm=4.82,
        eps_fwd=10.77,
        fcf_per_share=-9.36,
        revenue_yoy=0.50,
        operating_margin=0.16,
        fcf_conversion=-2.14,
        demand_confirmed=True,
    )
    r_burn = evaluate(cash_burn, price=293.0)
    assert r_burn["duration_years"] == 1
    assert r_burn["k_cash"] == 0.75
    assert r_burn["quality_pass"] is False

    # Low-margin hardware assembly (opm < 12%) capped at 1y and fails quality_pass
    assembly = FundamentalInput(
        symbol="SMCI.US",
        as_of="2026-12-18",
        eps_ttm=4.78,
        eps_fwd=5.65,
        fcf_per_share=-9.82,
        revenue_yoy=2.97,
        operating_margin=0.096,
        fcf_conversion=-1.5,
        demand_confirmed=True,
    )
    r_asm = evaluate(assembly, price=26.06)
    assert r_asm["duration_years"] == 1
    assert r_asm["quality_pass"] is False


def test_cyclical_dual_cap_and_trough_handling():
    # Peak memory boom (83% OPM) must be compressed by normalized mid-cycle cap
    peak = FundamentalInput(
        symbol="MU.US",
        as_of="2026-12-18",
        eps_ttm=110.78,
        eps_fwd=197.91,
        op_eps_run=148.77,
        fcf_per_share=80.16,
        revenue_per_share=224.0,
        operating_margin=0.829,
        fcf_conversion=0.78,
    )
    r_peak = evaluate(peak, price=806.37)
    assert r_peak["status"] == "ok"
    # Uncapped 10.5x of avg(110.78, 197.91) would be ~1620; normalized cap keeps it ~800
    assert 600 < r_peak["v_mid"] < 950

    # Cyclical trough with negative EPS falls back to discounted mid-cycle normalized anchor
    trough = FundamentalInput(
        symbol="MU.US",
        as_of="2023-09-30",
        eps_ttm=-5.34,
        fcf_per_share=-3.0,
        revenue_per_share=14.2,
        operating_margin=-0.35,
    )
    r_trough = evaluate(trough, price=68.0)
    assert r_trough["status"] == "ok"
    assert r_trough["v_mid"] is not None and r_trough["v_mid"] > 0


def test_mature_non_operating_gain_guard():
    # When TTM EPS >> operating EPS (one-off investment gain), use operating/forward anchor
    googl = FundamentalInput(
        symbol="GOOGL.US",
        as_of="2026-12-18",
        eps_ttm=19.15,
        eps_fwd=14.08,
        op_eps_run=10.56,
        fcf_per_share=1.61,
        revenue_yoy=0.247,
        operating_margin=0.318,
        fcf_conversion=0.16,
    )
    r = evaluate(googl, price=282.49)
    # Rejects distorted TTM 19.15 (>1.35 * 10.56), uses clean forward 14.08 (<=1.35 * 10.56)
    assert r["base_eps"] == pytest.approx(14.08, rel=1e-3)
    assert r["k_cash"] == 0.85

    # Without clean forward EPS, falls back directly to operating EPS 10.56
    googl_no_fwd = FundamentalInput(
        symbol="GOOGL.US",
        as_of="2026-12-18",
        eps_ttm=19.15,
        op_eps_run=10.56,
        fcf_per_share=1.61,
        revenue_yoy=0.247,
        operating_margin=0.318,
        fcf_conversion=0.16,
    )
    assert evaluate(googl_no_fwd, price=282.49)["base_eps"] == pytest.approx(10.56, rel=1e-3)


def test_missing_and_special_archetypes():
    spcx = evaluate(FundamentalInput(symbol="SPCX.US", as_of="2026-12-18"), price=154.0)
    assert spcx["status"] == "missing"
    assert spcx["v_mid"] is None and spcx["buy"] is None

    tsla = evaluate(
        FundamentalInput(symbol="TSLA.US", as_of="2026-12-18", eps_fwd=1.16, fcf_per_share=0.84),
        price=393.33,
    )
    assert tsla["status"] == "scenario"
    assert tsla["quality_pass"] is False


def test_allocation_invariants_and_bear_cash_discipline():
    vals = {
        "BUY_GOOD": {"status": "ok", "quality_pass": True, "zone": "buy_zone", "price": 50.0, "fair": [100.0, 133.3], "sell": [140.0, 186.7]},
        "BUY_TRAP": {"status": "ok", "quality_pass": False, "zone": "buy_zone", "price": 20.0, "fair": [50.0, 66.7], "sell": [70.0, 93.3]},
        "FAIR_OK": {"status": "ok", "quality_pass": True, "zone": "fair", "price": 110.0, "fair": [100.0, 133.3], "sell": [140.0, 186.7]},
        "SELL_HOT": {"status": "ok", "quality_pass": True, "zone": "sell_zone", "price": 200.0, "fair": [100.0, 133.3], "sell": [140.0, 186.7]},
    }
    bull = allocate_month(vals, max_weight=0.45, spy_bear=False)
    bear = allocate_month(vals, max_weight=0.45, spy_bear=True)

    # z_tilt is 100% invested and overweights BUY_GOOD, never BUY_TRAP or SELL_HOT
    assert isclose(sum(bull["z_tilt"].values()), 1.0, abs_tol=1e-9)
    assert bull["z_tilt"]["BUY_GOOD"] > bull["z_tilt"]["FAIR_OK"] > bull["z_tilt"]["SELL_HOT"]
    assert bull["z_tilt"]["BUY_TRAP"] < bull["z_tilt"]["FAIR_OK"]

    # z_cash trims SELL_HOT into cash in bull market
    assert sum(bull["z_cash"].values()) < 1.0
    assert bull["z_cash"]["SELL_HOT"] < bull["z_tilt"]["SELL_HOT"]

    # In bear regime, z_cash keeps BUY_GOOD untouched while cutting FAIR_OK
    assert isclose(bear["z_cash"]["BUY_GOOD"], bull["z_cash"]["BUY_GOOD"], abs_tol=1e-9)
    assert bear["z_cash"]["FAIR_OK"] < bull["z_cash"]["FAIR_OK"]


def test_pit_filter_rejects_future_filings():
    row = {
        "symbol": "AAPL.US",
        "day": "2024-10-31",
        "years": [
            {"end": "2023-09-30", "filed": "2023-11-03", "eps": 6.13, "shares": 15.8e9, "fcf": 99.6e9, "revenue": 383.3e9, "operating_income": 114.3e9},
            {"end": "2024-09-28", "filed": "2024-11-01", "eps": 99.99, "shares": 15.4e9, "fcf": 999e9, "revenue": 999e9, "operating_income": 500e9},
        ],
    }
    inp = _build_fundamental_input(row, [])
    assert inp.eps_ttm == 6.13


def test_simulate_daily_deterministic_accounting():
    tapes = {
        "SPY.US": {"2025-01-02": [100.0, 100.0], "2025-01-03": [100.0, 102.0]},
        "AAA.US": {"2025-01-02": [50.0, 55.0], "2025-01-03": [55.0, 60.0]},
    }
    plans = [
        {
            "asof": "2024-12-31",
            "entry": "2025-01-02",
            "weights": {"m1": {"AAA.US": 1.0}, "m2": {"AAA.US": 0.5}},
        }
    ]
    stats, nav = _simulate_daily(plans, tapes, "2025-01-03", fee=0.0, model_names=("m1", "m2"))
    # AAA goes 50 -> 60 (+20%): 100% invested gives 1.20, 50% cash gives 1.10
    assert isclose(stats["m1"]["final"], 1.20, rel_tol=1e-6)
    assert isclose(stats["m2"]["final"], 1.10, rel_tol=1e-6)
    assert len(nav) == 2
