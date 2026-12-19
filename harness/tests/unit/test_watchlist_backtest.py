"""Behavioral guards for a historical replay with no live account or market calls."""

import json
from datetime import date, timedelta

import pytest

from harness.historical_valuation import (
    annual_inputs,
    annual_window,
    estimate,
    filings,
    market_ranks,
    month,
    read_series,
    split_factor,
    validate_adjustment,
)
from harness.watchlist_backtest import horizons, option_checks, payoff_hurdle
from harness.watchlist_portfolio import allocate, decision, simulate, stats


def record(year, filed, eps=4):
    return {
        "filed": filed,
        "end": f"{year}-12-31",
        "eps": eps,
        "shares": 10,
        "fcf": 80,
        "accession": "example",
    }


def test_filing_not_public_or_restated_retroactively():
    records = [
        record(2019, "2020-03-01"),
        record(2019, "2021-02-01", 9),
        record(2020, "2021-02-01"),
    ]
    assert not annual_window(records, "2020-03-01")
    assert annual_window(records, "2021-02-01")[0]["eps"] == 4
    assert annual_window(records, "2021-02-02")[1]["eps"] == 9
    assert not annual_window(records, "2023-01-01")
    assert (
        len(annual_window([records[0], record(2021, "2022-01-31")], "2022-02-01")) == 1
    )


def test_annual_components_must_match_period_currency_and_document(tmp_path):
    def field(unit, value, accn, start="2020-01-01"):
        return {
            "units": {
                unit: [
                    {
                        "form": "10-K",
                        "filed": "2021-02-01",
                        "start": start,
                        "end": "2020-12-31",
                        "accn": accn,
                        "val": value,
                    }
                ]
            }
        }

    data = {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "PaymentsToAcquirePropertyPlantAndEquipment": field("USD", 12, "one"),
                "NetCashProvidedByUsedInOperatingActivities": field("USD", 80, "two"),
                "EarningsPerShareDiluted": field("EUR/shares", 4, "one"),
                "WeightedAverageNumberOfDilutedSharesOutstanding": field(
                    "shares", 99, "one", "2020-10-01"
                ),
            }
        },
    }
    path = tmp_path / "CIK0000320193.json"
    path.write_text(json.dumps(data))
    rows = filings(tmp_path, "AAPL.US")
    assert len(rows) == 2
    assert all(
        r["fcf"] is None and r["shares"] is None and r["eps"] is None for r in rows
    )
    data["cik"] = 42
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="CIK"):
        filings(tmp_path, "AAPL.US")


def test_split_on_price_date_and_cpi_delay():
    records = [record(y, f"{y + 1}-02-01") for y in range(2010, 2020)]
    cpi = {month(r["end"]): 100 for r in records}
    cpi.update({month("2020-05"): 125, month("2020-08"): 2000})
    pre = annual_inputs("AAPL.US", records, "2020-08-28", cpi)
    post = annual_inputs("AAPL.US", records, "2020-08-31", cpi)
    assert pre["shares"] == 10 and post["shares"] == 40
    assert pre["eps"][0] == 5 and post["eps"][0] == 1.25
    assert split_factor("AAPL.US", "2020-08-31", "2020-09-02") == 1
    assert pre["fcf"] == post["fcf"]


def test_cape_excludes_current_and_future_months():
    inputs = {
        "filed": "2020-01-01",
        "shares": 10,
        "accession": "x",
        "fiscal_end": "2019-12-31",
        "eps": [4] * 10,
        "fcf": [{"value": 100, "currency": "USD"}] * 4,
    }
    m = month("2020-09")
    series = {m - i: 20.0 for i in range(1, 36)}
    series.update({m: 9999, m + 1: 9999, m - 61: 9999})
    r = estimate("AAPL.US", "2020-09-15", 80, inputs, series)
    assert r["cape_months"] == 35 and not r["dual"]
    series[m - 36] = 20
    r = estimate("AAPL.US", "2020-09-15", 80, inputs, series)
    assert r["cape_value"] == 80 and r["dual"]
    inputs["fcf"][2]["value"] = -1
    assert not estimate("AAPL.US", "2020-09-15", 80, inputs, series)["dcf"]


def test_market_cape_rank_uses_delayed_series(tmp_path):
    m = month("2020-12")
    data = "Date,PE10\n" + "".join(
        f"{i // 12}-{i % 12 + 1:02d}-01,{10 if i < m - 6 else 20 if i == m - 6 else 1}\n"
        for i in range(m - 246, m + 1)
    )
    (tmp_path / "sp.csv").write_text(data)
    assert market_ranks(tmp_path, ["2020-12-11"]) == {m: 1.0}
    with pytest.raises(ValueError):
        market_ranks(tmp_path, ["2018-01-01"])


def test_read_prices_checks_conflicts_and_local_exchange_day(tmp_path):
    name = "2513.HK_none_2026-01-01_2026-01-31.json"
    r = {"time": "2026-01-07T16:00:00Z", "open": 1, "close": 3}
    (tmp_path / name).write_text(json.dumps([r]))
    assert read_series(tmp_path, "2513.HK", "none", "2026-01-31") == {
        "2026-01-08": (1, 3)
    }
    with pytest.raises(ValueError, match="Missing cache window"):
        read_series(tmp_path, "2513.HK", "none", "2026-02-01", "2026-01-01")
    (tmp_path / name).write_text(json.dumps([r, {**r, "open": 5}]))
    with pytest.raises(ValueError, match="inconsistent"):
        read_series(tmp_path, "2513.HK", "none", "2026-01-31")


def signal(names):
    return {
        "stocks": {s: {"price": 20} for s in names},
        "rank": 0.20,
        "sentiment": 10,
        "temperature": 10,
    }


def test_full_sector_cannot_silently_sell_core():
    sectors = {s: ("tech" if s < "F" else s) for s in "ABCDEFGH"}
    r = signal(sectors)
    r["stocks"]["A"]["dual"] = 25
    baseline, _ = decision("equal", r, sectors)
    assert sum(baseline.values()) == pytest.approx(0.70)
    assert sum(baseline[s] for s in "ABCDE") == pytest.approx(0.30)
    protected, _ = decision("core_protected", r, sectors)
    assert protected == pytest.approx(baseline)
    rotated, _ = decision("core_combined", r, sectors)
    assert rotated["A"] > baseline["A"] and rotated["B"] < baseline["B"]
    assert max(rotated.values()) <= 0.15
    assert sum(allocate(["A", "B", "C"], 0.70, sectors).values()) == pytest.approx(0.30)


def test_tactical_budget_and_sentiment_are_independent():
    sectors = {s: s for s in "ABCDEFGHIJ"}
    r = signal(sectors)
    assert not decision("dual", r, sectors)[0]
    for s in "AB":
        r["stocks"][s].update(dual=25)
    w, speed = decision("core_protected", r, sectors)
    assert sum(w.values()) == pytest.approx(0.8) and speed == 0.5
    r.update(rank=0.90, sentiment=85)
    w, speed = decision("core_protected", r, sectors)
    assert sum(w.values()) == pytest.approx(0.75) and speed == 0.20
    assert w["C"] == pytest.approx(0.07)


def test_delayed_open_and_cash_accounting():
    days = ["2024-01-05", "2024-01-08", "2024-01-09", "2024-01-10"]
    bars = {"A": dict(zip(days, [(10, 10), (1, 2), (100, 110), (110, 120)]))}
    paths, orders, _ = simulate(
        days, {days[0]: signal(["A"])}, bars, {"A": "tech"}, "equal"
    )
    assert len(orders) == 1 and orders[0]["day"] == days[2]
    assert paths[1]["nav"] == 30000
    spent = orders[0]["usd"]
    assert spent <= 0.15 * 30000
    assert paths[-1]["nav"] == pytest.approx(30000 + spent * 0.2 - orders[0]["fee"])
    assert stats(paths, 30000)["end_nav"] == paths[-1]["nav"]


@pytest.mark.parametrize("capital", [0, -1, float("nan"), float("inf")])
def test_invalid_capital(capital):
    with pytest.raises(ValueError):
        simulate([], {}, {}, {}, "equal", capital=capital)


@pytest.mark.parametrize(
    "spot,end,credit,cash,time",
    [(100, 0, 0, 90, 75), (100, 90, 0, 0, 0), (100, 120, 20, 0, 0)],
)
def test_option_thresholds_are_not_assumed_premiums(spot, end, credit, cash, time):
    assert payoff_hurdle("put", spot, end)["minimum_credit_vs_stock"] == credit
    assert payoff_hurdle("put", spot, end)["minimum_credit_vs_cash"] == cash
    assert payoff_hurdle("call", spot, end)["max_time_value_vs_stock"] == time


def test_share_stress_is_not_cash_collateral():
    d = "2023-01-05"
    signals = {d: signal(["A"])}
    signals[d]["stocks"]["A"].update(price=33, dual=40, dual_low=36)
    records = option_checks(
        [d], signals, {}, {d: (30000, 15000, {"A": 1300})}, {"A": "x"}, 30000
    )
    put, call = records
    assert put["cash_for_strike"] == 2970
    assert put["risk_room"] == pytest.approx(3200)
    assert not put["fixed_size_possible"] and not call["growing_size_possible"]
    assert not put["executed"] and not call["verified_chain"]


def test_horizon_nonoverlap_and_maturity():
    days = [str(date(2020, 1, 1) + timedelta(days=d)) for d in range(200)]
    obs = {d: signal(["A"]) for d in days[:3]}
    for r in obs.values():
        r["stocks"]["A"].update(dcf=25)
    bars = {s: {d: (10, 11) for d in days} for s in ("A", "SPY.US")}
    rows = horizons(days, obs, bars)
    assert len(rows) == 3
    assert rows[0]["months"] == 6 and rows[0]["excess"] == 0
    assert rows[-1]["status"] == "pending"


def test_explicit_split_verification():
    before, after = "2026-11-19", "2026-11-20"
    adjusted = {before: (95, 94.395), after: (80, 79.24)}
    raw = {before: (760, 755.16), after: (80, 79.24)}
    validate_adjustment("SNDK.US", adjusted, raw)
    with pytest.raises(ValueError, match="corporate action"):
        validate_adjustment("OTHER.US", adjusted, raw)
    with pytest.raises(ValueError, match="corporate action"):
        validate_adjustment("SNDK.US", raw, raw)
    assert split_factor("SNDK.US", before, after) * 155_000_000 == 1_240_000_000


def test_mark_to_market_drift_is_disclosed_without_same_day_trades():
    days = ["2024-01-05", "2024-01-08", "2024-01-09"]
    prices = {"A": dict(zip(days, [(10, 10), (10, 10), (10, 110)]))}
    path, orders, _ = simulate(
        days, {days[0]: signal(["A"])}, prices, {"A": "tech"}, "equal"
    )
    assert len(orders) == 1
    assert stats(path, 30000)["stock_drift_days"] == 1
    assert stats(path, 30000)["sector_drift_days"] == 1
