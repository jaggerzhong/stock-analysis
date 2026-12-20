"""Dating, model isolation and implementable risk controls."""

from copy import deepcopy
from datetime import date, timedelta

import pytest

from analysis.v24_surprise import FULL, features, fit, predict, revision, tilt
from harness.v24_checks import issuer_control
from harness.v24_replay import holding, label


def sample():
    ends = ["2024-12-31", "2024-09-30", "2024-06-30", "2024-03-31"]
    d = "2025-02-28"
    qs = [
        {
            "end": e,
            "filed": str(date.fromisoformat(e) + timedelta(days=30)),
            "revenue": 110,
            "prior_revenue": 100,
            "operating": 11,
            "prior_operating": 5,
            "fcf": 10,
        }
        for e in ends
    ]
    cal = [str(date.fromisoformat(d) - timedelta(days=i)) for i in range(63, -1, -1)]
    tapes = {k: {x: (100, 100) for x in cal} for k in ("A.US", "SPY.US")}
    base = {"symbol": "A.US", "day": d, "qs": qs, "context": {}, "shares": 55}
    return base, {"symbol": "A.US", "day": d, "score": 3, "alert": True}, tapes, cal


def training():
    return [
        {
            **dict.fromkeys(FULL, i % 3),
            "symbol": "S" + str(i),
            "day": "2024-02-29",
            "target_end": "2024-03-31",
            "filed_target": "2024-04-30",
            "gap": 0.04 if i % 2 else -0.02,
        }
        for i in range(24)
    ]


def test_future_and_price_isolation():
    args = sample()
    f = features(*args)
    args[2]["A.US"]["2025-03-03"] = (1000, 2000)
    args[0]["context"].update(estimate=1e10, z=20)
    assert f == features(*args)
    args[0]["qs"][0]["filed"] = f["day"]
    with pytest.raises(ValueError):
        features(*args)
    assert f["margin_delta"] == pytest.approx(0.05)
    assert f["vol"] == 0


@pytest.mark.parametrize("bad", ["calendar", "exdate", "short", "invalid"])
def test_invalid_history(bad):
    a, old, tapes, cal = sample()
    if bad == "calendar":
        with pytest.raises(ValueError):
            features(a, old, tapes, cal[:-1])
    elif bad == "exdate":
        a["context"]["dates"] = [a["day"]]
        with pytest.raises(ValueError):
            features(a, old, tapes, cal)
    elif bad == "short":
        del tapes["A.US"][cal[0]]
        assert features(a, old, tapes, cal) is None
    else:
        a["qs"][1]["prior_revenue"] = 0
        assert features(a, old, tapes, cal) is None


def test_strict_validation_and_preliminary_announcement():
    f = features(*sample())
    docs = [
        {
            "filed": "2025-05-06",
            "end": "2025-03-29",
            "source": "example",
            "revenue": 113,
        }
    ]
    vendor = [
        {
            "end": "2025-03-31",
            "symbol": "A.US",
            "revenue": 113e6,
            "est_revenue": 110e6,
            "eps": 1.2,
            "est_eps": 1,
            "currency": "USD",
            "quarter": 1,
            "fy": 2025,
            "source": "fixture",
        }
    ]

    def outcome(entry="2025-03-03"):
        return label(f, docs, vendor, entry, ["2025-04-08"])

    got = outcome()
    assert got["public_by"] == "2025-04-08" and got["gap"] == pytest.approx(3 / 110)
    assert outcome("2025-03-30")["status"] == "invalid_timing_or_filing"
    vendor *= 2
    assert outcome()["status"] == "no_single_consensus"
    vendor.pop()
    vendor[0]["revenue"] = 11e6
    assert outcome()["status"] == "revenue_disagreement"
    vendor[0]["est_revenue"] = None
    assert outcome()["status"] == "missing_or_wrong_units"


def test_train_and_holdout_isolation():
    t = training()
    m = fit(t)
    f = features(*sample())
    pred = predict(m, f)
    assert pred == predict(m, {**f, "gap": -1.0, "estimate": 1, "target_price": 1000})
    assert 0 < pred["full"] < 1
    assert pred["risk_ok"] and not predict(m, {**f, "vol": 0.61})["risk_ok"]
    with pytest.raises(ValueError):
        predict(m, {**f, "day": "2024-12-31"})
    with pytest.raises(ValueError):
        fit(t + [t[0]])
    t[-1]["filed_target"] = "2025-01-01"
    with pytest.raises(ValueError):
        fit(t)


def test_one_quarter_only():
    f = features(*sample())
    assert revision(f, {"full_gap": 0.05}) == pytest.approx(
        0.05 * 2 * 0.4 * 0.8 / 1.11**0.25
    )
    assert revision({**f, "day": "2025-03-31"}, {"full_gap": 0.05}) is None
    assert revision({**f, "shares": None}, {"full_gap": 0.05}) is None


def test_daily_peak_vs_entry_and_fee():
    tape = {"2025-03-03": (100, 130), "2025-03-04": (128, 110)}
    x = holding(tape, list(tape), 0, 2)
    assert x["entry_loss"] == 0
    assert x["mdd"] == pytest.approx(110 * (1 - 0.0005) / 130 - 1)
    assert x["return"] == pytest.approx(110 * (1 - 0.0005) / 100.05 - 1)
    assert holding(tape, list(tape), 0, 3) is None


@pytest.mark.parametrize("mode", ["signal", "combined", "risk"])
def test_exposure_and_name_limits(mode):
    w = {"a": 0.4, "b": 0.25, "c": 0.1}
    before = deepcopy(w)
    info = {
        "a": {"full": 1, "vol": 0.1, "risk_ok": True},
        "d": {"full": 1, "vol": 0.1, "risk_ok": True},
    }
    weights = tilt(w, info, mode)
    assert w == before and set(weights) <= set(w)
    assert (
        sum(weights.values()) == pytest.approx(0.75)
        and max(weights.values()) <= 0.4000001
    )
    assert tilt(w, {}, mode) == w


def test_frozen_prior_does_not_learn_from_later_beats():
    sample_rows = [
        {
            "day": "2025-03-31",
            "gap": 0.01,
            "symbol": "S1",
            "status": "matched",
            "risk_ok": True,
            "holding": {"21": None, "63": None, "126": None},
        }
    ]
    before = issuer_control(training(), sample_rows)
    sample_rows[0]["gap"] = 4
    assert issuer_control(training(), sample_rows)["by_symbol"] == before["by_symbol"]
