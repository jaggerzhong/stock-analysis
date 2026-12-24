"""Unit tests for A-share (CN) AI watchlist white-box valuation & tracking pipeline."""

from pathlib import Path

from harness.cn_valuation import (
    build_report,
    evaluate_cn_item,
    load_cn_watchlist,
    write_outputs,
)


def _mock_snapshot(price_scale: float = 1.0) -> dict:
    base = {
        "600183.SH": {"price": 56.19, "change_pct": -6.19, "total_shares_yi": 24.29, "mktcap_yi": 1364.9, "pb": 5.68, "pe_ttm_reported": 17.92},
        "002028.SZ": {"price": 99.03, "change_pct": -2.13, "total_shares_yi": 7.87, "mktcap_yi": 779.7, "pb": 4.44, "pe_ttm_reported": 23.19},
        "300308.SZ": {"price": 375.83, "change_pct": -6.38, "total_shares_yi": 11.72, "mktcap_yi": 4405.7, "pb": 4.93, "pe_ttm_reported": 17.01},
        "002463.SZ": {"price": 67.95, "change_pct": -6.92, "total_shares_yi": 19.34, "mktcap_yi": 1314.5, "pb": 6.40, "pe_ttm_reported": 19.54},
        "300502.SZ": {"price": 163.45, "change_pct": -6.00, "total_shares_yi": 13.95, "mktcap_yi": 2279.7, "pb": 8.15, "pe_ttm_reported": 15.64},
        "603893.SH": {"price": 228.85, "change_pct": -2.20, "total_shares_yi": 4.234, "mktcap_yi": 968.9, "pb": 17.72, "pe_ttm_reported": 60.84},
        "688825.SH": {"price": 37.22, "change_pct": -2.54, "total_shares_yi": 678.84, "mktcap_yi": 25266.5, "pb": 9.84, "pe_ttm_reported": 18.15},
        "300442.SZ": {"price": 44.58, "change_pct": -3.28, "total_shares_yi": 16.41, "mktcap_yi": 731.6, "pb": 5.07, "pe_ttm_reported": 34.05},
        "688111.SH": {"price": 211.45, "change_pct": -2.85, "total_shares_yi": 4.64, "mktcap_yi": 981.2, "pb": 6.48, "pe_ttm_reported": 29.78},
        "688012.SH": {"price": 250.50, "change_pct": -2.54, "total_shares_yi": 9.58, "mktcap_yi": 2399.4, "pb": 7.64, "pe_ttm_reported": 47.66},
    }
    return {
        "market": "CN",
        "currency": "CNY",
        "price_date": "2026-12-23",
        "captured_at": "2026-12-23T08:00:00+00:00",
        "source": "unit-test",
        "symbols": {
            sym: {**vals, "price": round(vals["price"] * price_scale, 2)}
            for sym, vals in base.items()
        },
    }


def test_cn_valuation_is_strictly_price_independent():
    cfg = load_cn_watchlist()
    snap_lo = _mock_snapshot(0.5)
    snap_hi = _mock_snapshot(2.0)
    for item in cfg["watchlist"]:
        sym = item["symbol"]
        r_lo = evaluate_cn_item(item, snap_lo["symbols"][sym])
        r_hi = evaluate_cn_item(item, snap_hi["symbols"][sym])
        assert r_lo["band"] == r_hi["band"], f"{sym} band changed with market price"
        assert r_lo["v_mid"] == r_hi["v_mid"]
        assert r_lo["entry"] == r_hi["entry"]
        assert r_lo["zp_buy"] == r_hi["zp_buy"]
        assert r_lo["zp_sell"] == r_hi["zp_sell"]
        assert r_lo["state"] == r_hi["state"]
        assert r_lo["execution"] is False


def test_cn_governance_gates_and_cyclical_dual_cap():
    cfg = load_cn_watchlist()
    rep = build_report(cfg, _mock_snapshot(1.0))
    by_sym = {r["symbol"]: r for r in rep["rows"]}

    # Clean cash-generative leaders pass conditional gate with explicit entry bands
    assert by_sym["600183.SH"]["state"] == "conditional"
    assert by_sym["600183.SH"]["entry"] is not None
    assert by_sym["002028.SZ"]["state"] == "conditional"
    assert by_sym["603893.SH"]["state"] == "conditional"
    assert by_sym["603893.SH"]["action"] == "高估减仓观察"

    # Negative-FCF expansion or non-op distortion -> review without entry band
    for sym in ("300308.SZ", "002463.SZ", "300502.SZ", "688111.SH"):
        assert by_sym[sym]["state"] == "review"
        assert by_sym[sym]["entry"] is None

    # DRAM peak cycle, deep negative FCF infra, and negative CFO -> scenario only
    for sym in ("688825.SH", "300442.SZ", "688012.SH"):
        assert by_sym[sym]["state"] == "scenario"
        assert by_sym[sym]["entry"] is None

    # Cyclical DRAM dual-cap prevents capitalizing 89.5% peak margin at 20x
    assert by_sym["688825.SH"]["v_mid"] < 25.0
    assert by_sym["688825.SH"]["z_zone"] == "sell_zone"


def test_cn_archive_and_previous_diff_outputs(tmp_path: Path):
    cfg = load_cn_watchlist()
    r1 = build_report(cfg, _mock_snapshot(1.0))
    d1 = tmp_path / "2026-12-23"
    write_outputs(r1, d1)
    assert (d1 / "current.json").exists()
    assert (d1 / "current.csv").exists()
    assert (d1 / "report.md").exists()

    snap2 = _mock_snapshot(1.05)
    snap2["price_date"] = "2026-12-24"
    snap2["captured_at"] = "2026-12-24T08:00:00+00:00"
    r2 = build_report(cfg, snap2, previous=r1)
    d2 = tmp_path / "2026-12-24"
    write_outputs(r2, d2)
    assert (d2 / "changes.md").exists()
    assert r2["changes"]["current_date"] == "2026-12-24"
    assert "600183.SH" in (d2 / "changes.md").read_text(encoding="utf-8")


def test_cn_future_leak_guard_intraday_check_and_staleness():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pytest
    from harness.cn_valuation import _is_cn_intraday

    cfg = load_cn_watchlist()
    r_future = build_report(cfg, {**_mock_snapshot(1.0), "price_date": "2026-12-25", "captured_at": "2026-12-25T08:00:00+00:00"})
    with pytest.raises(ValueError, match="未来信息"):
        build_report(cfg, _mock_snapshot(1.0), previous=r_future)

    # Stale >180d report period downgrades conditional leader to review without entry zone
    stale_snap = {**_mock_snapshot(1.0), "price_date": "2027-06-01"}
    rep_stale = build_report(cfg, stale_snap)
    by_sym = {r["symbol"]: r for r in rep_stale["rows"]}
    assert by_sym["600183.SH"]["state"] == "review"
    assert by_sym["600183.SH"]["entry"] is None
    assert any("180天" in reason for reason in by_sym["600183.SH"]["reasons"])

    # Intraday vs post-close detection in Asia/Shanghai
    tz = ZoneInfo("Asia/Shanghai")
    assert _is_cn_intraday(datetime(2026, 12, 24, 10, 30, tzinfo=tz)) is True
    assert _is_cn_intraday(datetime(2026, 12, 24, 15, 10, tzinfo=tz)) is False
    assert _is_cn_intraday(datetime(2026, 12, 26, 10, 30, tzinfo=tz)) is False

