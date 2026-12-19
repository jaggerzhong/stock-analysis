"""Test the screener, historical comparison and daily accounting independently."""


import pytest

from analysis.ai_cash_flow import quarterly_windows
from analysis.growth_regime import cape_context, choose, growth_signal, live_signal
from harness.growth_backtest import COMMON, annual_errors, events, quality
from harness.tests.unit.test_ai_cash_flow import series
from harness.valuation_experiment import BENCH, portfolios

DAY = "2023-08-31"


def q(**kwargs):
    return {
        "end": "2023-07-30",
        "filed": "2023-08-28",
        "revenue_yoy": 0.2,
        "prev_revenue_yoy": 0.10,
        "margin": 0.10,
        "prior_margin": 0.08,
        "ok": True,
        "fcf": None,
        **kwargs,
    }


def test_screen_invariant_to_outcomes_and_industry_and_cape():
    a = growth_signal(q(), DAY)
    assert a["eligible"] and not a["execution"] and not a["cash_positive"]
    assert a == growth_signal(q(symbol="SYNTH", price=1e6, cape=9999, ret=93), DAY)
    assert a["stage"] == "accelerating"
    assert growth_signal(q(prev_revenue_yoy=0.22), DAY)["stage"] == "sustained"
    assert not growth_signal(q(prev_revenue_yoy=0.17), DAY)["eligible"]
    assert not growth_signal(q(prior_margin=0.081), DAY)["eligible"]
    assert not growth_signal(q(margin=0.099, prior_margin=-0.2), DAY)["eligible"]
    assert not growth_signal(q(revenue_yoy=0.19, prev_revenue_yoy=-0.1), DAY)[
        "eligible"
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"filed": DAY},
        {"filed": "2023-07-30"},
        {"prev_revenue_yoy": None},
        {"margin": float("nan")},
        {"end": "2023-01-01"},
        {"ok": False},
    ],
)
def test_future_and_gaps(bad):
    g = growth_signal(q(**bad), DAY)
    assert not g["eligible"] and g["stage"] == "missing"


def test_reference_independent_of_selection():
    def item(symbol, value, change, flow=None):
        return {
            "symbol": symbol,
            "old": value,
            "pure": value,
            "new": value,
            "price": 100,
            "growth": growth_signal(q(revenue_yoy=change, fcf=flow), DAY),
        }

    rows = [
        item("A", 123, 0),
        item("B", 110, 0.1),
        item("C", 60, 0.4),
        item("D", 35, 0.3, 42),
    ]
    assert choose(rows) == ["A", "B"]
    assert choose(rows, growth=True) == ["A", "D"]
    for r in rows:
        r["risk"] = cape_context(
            {"band": [1, 2, 3], "good_n": 51, "stable": True, "rank": 99}, [10, 11, 12]
        )
        assert len(r["risk"]["flags"]) == 2
    assert choose(rows, growth=True) == ["A", "D"]
    rows.pop()
    assert choose(rows, growth=True) == ["A", "C"]
    assert choose(rows[:2], growth=True) == []


def test_live_aligned_windows_and_missing_data():
    income = series("OperatingRevenue", 100)
    operating = series("OperatingIncome", 8)
    income["values"][0]["value"] = 130
    operating["values"][0]["value"] = 19.5
    cash = [series("NetOperateCashFlow", 20), series("CapEx", -2)]

    def compute():
        w = quarterly_windows([income, operating], cash, "Q3 2026", "USD")
        assert w["quarter"]["fcf"] == 18
        row = {
            "inputs": {"cash_windows": w},
            "financial_period": "Q3 2026",
            "data_quality_clean": True,
        }
        return live_signal(row, "2026-11-01")

    g = compute()
    assert g["eligible"] and g["margin_change"] == pytest.approx(0.07)
    assert g["filed"] is None
    operating["values"][0]["fp_end"] = 1
    assert compute()["stage"] == "missing"


def test_same_positioning_costs_and_independent_eligibility():
    a, b, c = "2023-08-31", "2023-09-01", "2023-09-29"
    rows = [
        {
            "symbol": s,
            "day": a,
            "price": 100,
            "new": 150 - i,
            "old": 120 if i != 2 else None,
            "growth": growth_signal(q(revenue_yoy=0.5 if i == 2 else 0), a),
        }
        for i, s in enumerate("ABC")
    ]
    t = {s: dict.fromkeys([a, b, c], (100, 100)) for s in ("A", "B", "C", *BENCH)}
    t["C"][c] = (100, 140)
    _, common, _ = portfolios([a, c], rows, t, selectors=COMMON)
    assert common[0]["growth"] == []
    _, free, _ = portfolios(
        [a, c],
        rows,
        t,
        selectors={"new": choose, "growth": COMMON["growth"]},
        eligible=lambda r: bool(r["new"]),
    )
    assert free[0]["growth"] == ["A", "C"]
    assert free[0]["growth_return"] == pytest.approx(1.2 * 0.9995 / 1.0005 - 1)


def test_no_repeat_windows_and_annual_first_vintage():
    rows = [
        {"symbol": "A", "asof": "2023-08-31", "exit": "2024-08-30", "eligible": True},
        {"symbol": "A", "asof": "2023-09-29", "exit": "2024-09-30", "eligible": True},
        {"symbol": "A", "asof": "2024-08-30", "exit": "2025-08-29", "eligible": True},
    ]
    assert events(rows[::-1]) == [rows[0], rows[2]]

    def obs(year, day, sales):
        return {
            "symbol": "A",
            "day": day,
            "years": [
                {
                    "year": year,
                    "end": f"{year}-01-31",
                    "accession": day,
                    "filed": f"{year}-02-15",
                    "revenue": sales,
                }
            ],
        }

    panel = {
        "rows": [
            obs(2023, "2023-02-28", 100),
            obs(2024, "2024-03-31", 300),
            obs(2024, "2024-02-29", 200),
        ]
    }
    recs = [{**r, "annual_revenue_forecast": 120} for r in panel["rows"]]
    data, summary = annual_errors(panel, recs)
    assert summary["scored"] == 1 and summary["mape"] == pytest.approx(0.4)
    assert data[0]["actual"] == 200 and summary["naive_mape"] == 0.5
    assert all(s["recall"] is None for s in quality([]))
