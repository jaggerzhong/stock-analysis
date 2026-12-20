"""Synthetic counterfactuals for the V2.1 research model and data split."""

import csv
from copy import deepcopy

import pytest

from analysis.v2_duration import GUIDES, Calibration, forecast, forward_pe, prepare
from analysis.v2_model import evaluate
from harness.tests.unit.test_v2_model import fixture
from harness.v2_duration import asof, comparison, fit, invert, refs


def test_growth_horizon_and_exit_are_separate():
    assert forward_pe(0, 0.2, 0.1, 15) == 15
    assert forward_pe(1, 0.2, 0.1, 15) == pytest.approx((0.5 + 15 * 1.2) / 1.1)
    for n in (-1, 6, 2.5):
        with pytest.raises(ValueError):
            forward_pe(n, 0.2, 0.1, 10)
    with pytest.raises(ValueError):
        Calibration(2.0, 1, 1.0)


def test_no_mutation_or_targets_in_valuation():
    raw = fixture()
    before = deepcopy(raw)
    s = prepare(raw)
    assert raw == before and s["original"] == evaluate(**raw)
    raw["context"].update(z_mid=9999, price=0.01, pe=500)
    assert prepare(raw) == s
    a = forecast(s["signal"], Calibration(1.3, 1, 1.0))
    assert not a["execution"] and not a["eligible"]
    assert a["years"] == 1 and a["cap"] == 1
    assert a["net_income"] == pytest.approx(a["eps"] * 157)
    assert a["adjusted_run"] == 52
    assert a["eps"] != 52


def test_no_lookahead_in_own_or_peer_guidance():
    raw = fixture()
    own = next(g for g in GUIDES if g["published"] == "2026-01-29")
    same_day = {**own, "published": raw["day"], "eps": [500, 600]}
    assert prepare(raw, [same_day]) == prepare(raw, [])
    assert prepare(raw, [own, same_day]) == prepare(raw, [own])
    with pytest.raises(ValueError):
        prepare(raw, [own, own])
    with pytest.raises(ValueError):
        prepare(raw, [{**own, "actual_sales": 42}])
    raw["day"] = "2026-03-18"
    assert prepare(raw)["signal"]["peer_date"] is None
    raw["day"] = "2026-03-19"
    assert prepare(raw)["signal"]["peer_date"] == "2026-03-18"


def test_gaps_and_adjusted_eps_do_not_fill_in_gaap():
    raw = fixture()
    raw["qs"] = raw["qs"][:-1]
    assert prepare(raw)["signal"] is None
    assert forecast(None, Calibration()) is None
    own = next(g for g in GUIDES if g["published"] == "2026-01-29")
    a = prepare(fixture(), [own])["signal"]
    b = prepare(fixture(), [{**own, "adjusted": [500, 600]}])["signal"]
    assert a["base_eps"] == b["base_eps"] and a["adjusted_run"] != b["adjusted_run"]


def test_inverse_multiple_years_no_year_and_income_units():
    e = {
        "eps": 10,
        "shares": 150,
        "pe": 20,
        "curve": [10, 15, 20, 25, 30, 35],
        "cap": 1,
        "exit_pe": 10,
    }
    out = invert(e, [150, 200])
    assert out["years"] == [1, 2] and out["within_cap"] == [1]
    assert out["required_eps"] == [7.5, 10] and out["required_pe"] == [15, 20]
    assert out["required_income"] == [1125, 1500]
    assert invert(e, [600, 900])["years20"] == []
    assert invert(e, [360, 420])["years20"] == [4, 5]


def test_split_identity_and_utc_dates(tmp_path):
    head = [
        "published",
        "topic",
        "symbol",
        "url",
        "member_id",
        "fair_low",
        "fair_high",
        "buy_low",
        "buy_high",
        "sell_low",
        "sell_high",
    ]
    row = [
        "2026-03-29T10:00:00Z",
        "123",
        "NVDA.US",
        "https://longbridge.cn/topics/123",
        "9198235",
        100,
        135,
        50,
        70,
        140,
        190,
    ]
    f = tmp_path / "sample.csv"
    with f.open("w") as stream:
        csv.writer(stream).writerows([head, row])
    assert refs(f, "test")[0]["fair"] == [100, 135]
    with pytest.raises(ValueError):
        refs(f, "fit")
    with pytest.raises(ValueError):
        refs(f, "test", ["123"])
    with f.open("a") as stream:
        csv.writer(stream).writerow(row)
    with pytest.raises(ValueError):
        refs(f, "test")
    assert asof(["2026-03-27", "2026-03-30"], "2026-03-30T03:00:00Z") == "2026-03-27"


def test_repeated_table_does_not_dominate_fit_or_paired_scores():
    signal = prepare(fixture())["signal"]
    a = {
        "symbol": "SNDK.US",
        "fiscal": signal["end"],
        "signal": signal,
        "z_band": [600, 800],
        "z": 700,
    }
    b = {**a, "z_band": [1200, 1600], "z": 1400}
    assert fit([a, b]) == fit([a, a, b])
    c = forecast(signal, Calibration())
    row = {
        **a,
        "topic": "1",
        "candidate": c,
        "new": c["band"][1],
        "old": 700,
        "old_band": [600, 700, 800],
        "z_buy": None,
    }
    paired = comparison([row, {**row, "old": None}], [])["common"]
    assert paired["new"]["n"] == paired["old"]["n"] == 1 and paired["old"]["med"] == 0
