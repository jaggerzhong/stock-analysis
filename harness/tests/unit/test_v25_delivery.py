"""Regression tests for point-in-time inputs, regime changes and peak attribution."""

from math import fsum

import pytest

from analysis.v25_delivery import (
    ALL,
    adjustment,
    delivery,
    features,
    issuer_prior,
    operations,
    risk_target,
    visible_revision,
    weights,
)
from harness.ab_turnover import simulate
from harness.v25_replay import align_stats, coverage, month_returns
from harness.v25_risk import attribution, downside_target

SYM = "X.US"
GUIDE = {
    "symbol": SYM,
    "published": "2024-10-23",
    "end": "2024-12-31",
    "reported": "2025-01-25",
    "low": 90,
    "high": 110,
    "actual": 111,
    "url": "initial",
    "actual_url": "report",
}
ARTICLE = {
    "symbol": SYM,
    "published": "2025-01-27",
    "release": "2025-02-05",
    "eps": 1.1,
    "revision": 0.1,
    "url": "preview",
}
REPORT = {
    "end": "2024-12-31",
    "filed": "2025-01-25",
    "revenue": 111,
    "prior_revenue": 100,
    "operating": 15,
    "prior_operating": 10,
    "fcf": 4,
}
DATA = {"symbol": SYM, "day": "2025-01-31", "qs": [REPORT], "shares": 55}


def test_joint_availability_winsorization_and_expiration():
    assert delivery([GUIDE], SYM, "2025-01-25")["gap"] is None
    assert delivery([GUIDE], SYM, "2025-01-26")["gap"] == pytest.approx(0.01)
    assert delivery([GUIDE], SYM, "2027-02-01")["gap"] is None
    assert delivery([{**GUIDE, "mid": 120}], SYM, "2025-01-26")["gap"] == pytest.approx(
        -0.01
    )
    with pytest.raises(ValueError):
        delivery([GUIDE, GUIDE], SYM, "2025-01-26")


@pytest.mark.parametrize("key", ["public_by", "filed_target"])
def test_frozen_prior(key):
    row = {
        "symbol": SYM,
        "public_by": "2024-10-20",
        "filed_target": "2024-10-21",
        "gap": 0.02,
        "target_end": "2024-09-30",
        "status": "matched",
    }
    assert issuer_prior([row])[SYM]["hits"] == 0
    with pytest.raises(ValueError):
        issuer_prior([{**row, key: "2025-01-01"}])
    with pytest.raises(ValueError):
        issuer_prior([row, row])


def test_day_of_news_or_earnings_is_not_tradable():
    assert visible_revision([ARTICLE], SYM, ARTICLE["published"]) is None
    assert visible_revision([ARTICLE], SYM, ARTICLE["release"]) is None
    assert visible_revision([ARTICLE], SYM, "2025-01-31") == ARTICLE
    a = features(DATA, {}, [], [ARTICLE], None, entry="2025-02-05")
    assert a["revision"] is None and a["analyst"] == 0
    a = features(DATA, {}, [], [{**ARTICLE, "revision": 0}], None, entry="2025-02-03")
    assert a["revision"] == 0 and a["article"] is not None
    with pytest.raises(ValueError):
        features(DATA, {}, [], [], None, entry=DATA["day"])


def test_fresh_operations_only():
    assert operations([REPORT], "2025-03-16")["growth"] == pytest.approx(0.11)
    assert operations([REPORT], "2025-03-17")["growth"] is None
    assert operations([REPORT], "2025-02-01")["cash_positive"] is None
    with pytest.raises(ValueError):
        operations([REPORT], "2025-01-25")


def test_valuation_never_adds_both_quarter_corrections():
    a = adjustment(DATA, [], [ARTICLE], 10)
    assert a["delta25"] == pytest.approx(0.10 / 1.11**0.25)
    assert adjustment(DATA, [], [{**ARTICLE, "eps": -0.5}], 10)["delta25"] == 10
    assert adjustment(DATA, [], [{**ARTICLE, "revision": -1}], 10)["delta25"] == 10
    g = adjustment(DATA, [GUIDE], [], 0)
    assert g["guide_delta"] == pytest.approx(
        444 * 0.01 * 0.40 * 0.80 / 55 * (0.5 / 1.11**2 + 0.25 / 1.11**3)
    )


def test_name_limit_and_gross():
    row = dict.fromkeys(ALL, 0.0)
    rows = [dict(row, symbol=str(i)) for i in range(10)]
    rows[-1].update(dict.fromkeys(ALL, 1.0))
    targets = weights(rows, 0.7)
    assert max(targets.values()) == pytest.approx(0.15 * 0.7)
    assert fsum(targets.values()) == pytest.approx(0.7)
    assert weights(rows[:1]) == {"0": 1.0}
    with pytest.raises(ValueError):
        weights(rows + rows)


def test_hysteresis():
    assert risk_target(1.0, [100] * 199 + [91]) == 0.7
    assert risk_target(0.7, [80] * 198 + [100, 94]) == 0.7
    assert risk_target(0.7, [80] * 198 + [100, 96]) == 1.0
    with pytest.raises(ValueError):
        risk_target(1.0, [100] * 199)


def test_two_orders_one_calendar_month_and_pnl():
    ds = ["2025-01-31", "2025-02-03", "2025-02-04", "2025-02-05"]
    tape = dict(zip(ds, [(100, 100), (100, 110), (104, 98), (97, 80)]))
    tapes = {SYM: tape, "SPY.US": tape}
    plans = [
        {"asof": d, "weights": {"active": {SYM: w}}, "pool": [SYM], "qualified": []}
        for d, w in zip(ds[:2], [1.0, 0.7])
    ]
    stats, _, daily = simulate(plans, ds[-1], tapes, 0.0005, models=("active",))
    align_stats(stats, daily, 1)
    v = stats["active"]
    assert v["orders"] == 2 and v["months"] == 1
    assert v["cagr"] == pytest.approx(v["final"] ** 12 - 1)
    assert month_returns(daily, "active") == pytest.approx([v["final"] - 1])
    pnl = attribution(plans, "active", 0.0005, tapes, daily, ds[1], ds[-1])
    assert fsum(pnl.values()) == pytest.approx(v["mdd"])
    assert pnl["fees"] < 0


def test_downside_cap_and_missing_new_listing():
    dates = list(range(64))
    tapes = {
        "A": {i: (100, 100 - i) for i in dates},
        "B": {i: (100, 100) for i in dates},
    }
    equal = {"A": 0.5, "B": 0.5}
    assert downside_target({"A": 0.9, "B": 0.1}, equal, tapes, dates) == 0.7
    tapes["B"] = {}
    assert downside_target({"A": 0.9, "B": 0.1}, equal, tapes, dates) == pytest.approx(
        1.0
    )


def test_last_target_includes_non_month_end_change():
    base = {
        "symbol": SYM,
        "regular": True,
        "growth": None,
        "guide_n": 0,
        "revision": None,
        "day": "2025-01-31",
        "entry": "2025-02-03",
        "target": 1.0,
    }
    records = [
        base,
        {
            **base,
            "day": "2025-02-07",
            "entry": "2025-02-10",
            "regular": False,
            "target": 0.7,
        },
    ]
    x = coverage(
        {"by_symbol": {SYM: {"reason": "", "in_panel": True}}},
        [],
        {},
        {"rows": []},
        {},
        records,
    )[0]
    assert (
        x["months"] == 1
        and x["latest_weight"] == 0.7
        and x["target_entry"] == "2025-02-10"
    )
