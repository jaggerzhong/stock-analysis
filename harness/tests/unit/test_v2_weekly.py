"""The evaluator consumes a separate external tape, never feeds it to pricing."""

from datetime import date, timedelta

import pytest

from harness import v2_weekly as study


def test_freeze_identity_counts_duplicate_and_different_share_class(tmp_path):
    rows = []
    for s, n in study.EXPECTED.items():
        for i in range(n):
            d = date(2025, 11, 30) + timedelta(weeks=i)
            rows.append(
                {
                    "published": f"{d}T03:23:10Z",
                    "topic": str(i),
                    "url": f"https://longbridge.cn/topics/{i}",
                    "member_id": "9198235",
                    "symbol": s,
                    **dict(zip(study.FIELDS, range(1, 7))),
                }
            )
    path = tmp_path / "observations.csv"
    study.table(path, rows)
    sample = study.references(path)
    assert len(sample) == 205
    assert sum(r["symbol"] not in study.SKIP for r in sample) == 159
    assert set(study.SKIP) == {"LITE.US", "GOOG.US"}
    for change in (
        {"member_id": "0"},
        {"buy_low": 20},
        {"symbol": "GOOGL.US"},
        rows[1],
    ):
        study.table(path, [{**rows[0], **change}, *rows[1:]])
        with pytest.raises(ValueError):
            study.references(path)


def test_inside_below_and_no_band_are_distinct():
    assert [study.locate(p, [10, 20]) for p in (9, 10, 20, 21)] == [
        "below",
        "inside",
        "inside",
        "above",
    ]
    assert study.locate(10, None) is None
    with pytest.raises(ValueError):
        study.locate(10, [20, 10])


def test_previous_close_next_open_no_cross_talk(monkeypatch):
    symbol = "SNDK.US"
    sessions = ["2026-02-13", "2026-02-17"]
    raw = {symbol: {sessions[0]: (101, 100), sessions[1]: (45, 50)}}
    ref = {
        "symbol": symbol,
        "url": "test",
        "published": "2026-02-15T08:15:00Z",
        "buy_low": 95,
        "buy_high": 110,
        "fair_low": 140,
        "fair_high": 160,
        "sell_low": 180,
        "sell_high": 200,
    }

    class Fixture:
        def inputs(self, s, day, *, v1=False):
            assert (s, day) == (symbol, sessions[0])
            return {"symbol": s, "day": day, "qs": [], "shares": 1, "context": {}}

    def evaluate(**kw):
        assert kw == Fixture().inputs(symbol, sessions[0])
        return {
            **kw,
            "execution": False,
            "band": [60, 120, 160],
            "buy": [90, 100],
            "eligible": False,
            "alert": True,
            "score": 3,
            "reasons": [],
            "state": "watch",
            "sell": None,
        }

    monkeypatch.setattr(study, "split_factor", lambda *a: 2)

    def observe():
        return study.observe(ref, Fixture(), raw, sessions, {symbol: []}, evaluate)

    first = observe()
    assert first["v1_mid"] is None and first["v1_open"] is None
    assert first["entry"] == "2026-02-17" and first["open_in_asof_units"] == 90
    assert first["z_close"] == "inside" and first["z_open"] == "below"
    assert not first["z_confirmed"]
    assert first["v2_confirmed"] and not first["v2_sim"]
    assert study.signals(first)["v2_only_inside"]
    assert study.signals(first)["z_below_v2_alert"]
    assert first["z_over_v2"] == 1.25
    assert first["v2_bias"] == pytest.approx(-0.2)
    ref["buy_low"] = 90
    ref["fair_high"] = 170
    second = observe()
    assert second["v2_mid"] == first["v2_mid"]
    assert second["z_confirmed"] and study.signals(second)["both_inside"]
    missing = study.signals({**second, "v2_open": None})
    assert not missing["z_only_inside"] and missing["z_inside_no_v2_zone"]


def test_month_end_holiday_censoring_paired_costs_and_drawdown():
    dates = ["2026-01-30", "2026-02-02", "2026-02-27", "2026-03-02"]
    tape = {
        "A": dict(zip(dates, [(100, 120), (120, 60), (60, 105), (105, 110)])),
        study.SPY: dict.fromkeys(dates, (50, 50)),
    }
    r = study.label(tape, dates, "A", dates[0], 1)
    assert r["target"] == "2026-02-28" and r["exit"] == "2026-03-02"
    ratio = (1 - study.FEE) / (1 + study.FEE)
    assert r["net_return"] == pytest.approx(1.1 * ratio - 1)
    assert r["spy_return"] == pytest.approx(ratio - 1)
    assert r["excess"] == pytest.approx(0.1 * ratio)
    assert r["mdd"] == pytest.approx(-0.5)
    assert r["spy_mdd"] == pytest.approx(ratio - 1)
    c = study.label(tape, dates, "A", dates[0], 3)
    assert c["status"] == "censored" and "excess" not in c
    del tape["A"][dates[1]]
    with pytest.raises(KeyError):
        study.label(tape, dates, "A", dates[0], 1)


def test_reentry_only_after_terminal_close_and_independent_of_returns():
    rows = [
        {"symbol": s, "entry": d, "exit": e, "status": "complete", "excess": x}
        for s, d, e, x in [
            ("A", "01", "15", -0.5),
            ("A", "15", "29", 1),
            ("B", "15", "29", 1),
            ("A", "16", "30", -0.5),
        ]
    ]
    assert study.nonoverlap(list(reversed(rows))) == [rows[0], rows[2], rows[3]]


def test_closeness_uses_only_paired_vintages():
    base = {
        "v1_mid": 10,
        "v1_bias": -0.9,
        "z_over_v1": 10,
        "v2_mid": 90,
        "v2_bias": -0.1,
        "z_over_v2": 100 / 90,
        "annual_mid": None,
    }
    summary = study.summary(
        [base, {**base, "v1_mid": None, "v2_bias": 2, "z_over_v2": 1 / 3}]
    )
    assert summary["matched"] == summary["v2_closer"] == 1
    assert summary["v2_n"] == 2 and summary["v2_matched_abs_bias"] == 0.1
    assert summary["v2_median_abs_bias"] == 1.05


def test_repeated_weeks_keep_zero_signal_counts_and_right_censoring():
    rows, labels = [], {}
    for day in ("2025-12-01", "2025-12-08"):
        row = {
            "symbol": "A",
            "entry": day,
            "asof": day,
            "published": day,
            "z_close": "below",
            "z_open": "inside",
            "z_confirmed": False,
            "annual_mid": None,
        }
        for m in ("v1", "v2"):
            row.update(
                {
                    m + "_close": None,
                    m + "_open": None,
                    m + "_confirmed": None,
                    m + "_mid": None,
                    m + "_eligible": False,
                    m + "_alert": True,
                    m + "_sim": False,
                }
            )
        row["flags"] = [k for k, v in study.signals(row).items() if v]
        rows.append(row)
        for m in study.HORIZONS:
            labels["A", day, m] = {
                "symbol": "A",
                "entry": day,
                "exit": "2026-02-01",
                "status": "censored" if m == 6 else "complete",
                "excess": 0.1,
                "net_return": 0.12,
                "spy_return": 0.02,
                "mdd": -0.2,
                "spy_mdd": -0.14,
                "mdd_minus_spy": -0.06,
            }
    _, counts, stats = study.summarize(rows, labels)
    lookup = {r["signal"]: r for r in counts if r["symbol"] == "A"}
    assert lookup["v2_sim"]["n"] == 0 and lookup["v2_sim"]["first_entry"] is None
    assert lookup["v2_alert"]["seen_at_start"] is True
    assert lookup["z_inside_no_v2_zone"]["n"] == 2
    assert lookup["z_only_inside"]["n"] == 0
    obs = {
        r["horizon"]: r
        for r in stats
        if r["symbol"] == "A"
        and r["signal"] == "z_open_inside"
        and r["mode"] == "nonoverlap"
    }
    assert obs[1]["n"] == 1 and obs[1]["overlaps_removed"] == 1
    assert obs[6]["n"] == 0 and obs[6]["censored"] == 2 and "wins" not in obs[6]
