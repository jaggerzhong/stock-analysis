"""Growth horizon selection is a dated research check, never an execution gate."""

from datetime import date, timedelta

import pytest

from analysis.forward_earnings import project, sales_path
from analysis.growth_duration import evaluate, persistence, watch

DAY = "2026-02-01"


def announcement(buyer, days, symbol="BE.US"):
    return {
        "symbol": symbol,
        "kind": "customer",
        "filed": (date.fromisoformat(DAY) - timedelta(days=days)).isoformat(),
        "buyer": buyer,
        "source": "https://example.org/filing",
    }


@pytest.mark.parametrize(
    "days,confirmed", [(90, True), (91, False), (0, False), (-1, False)]
)
def test_independent_customers_only_before_cutoff(days, confirmed):
    events = [
        announcement("a", 10),
        announcement("a", 5),
        announcement("b", days),
        announcement("c", 1, "MRVL.US"),
    ]
    result = watch("BE.US", DAY, events)
    assert result["confirmed"] is confirmed
    assert result["buyers"] == (["a", "b"] if confirmed else ["a"])
    assert result["execution"] is False


def test_ramp_needs_a_reported_segment_at_threshold():
    row = announcement(None, 1, "MRVL.US")
    for kind, growth, ok in [
        ("plan", 0.5, False),
        ("ramp", 0.1499, False),
        ("ramp", 0.15, True),
    ]:
        assert (
            watch("MRVL.US", DAY, [{**row, "kind": kind, "segment_yoy": growth}])[
                "confirmed"
            ]
            is ok
        )


@pytest.fixture
def quarters():
    return [
        {
            "end": end,
            "filed": filed,
            "revenue": 115,
            "prior_revenue": 100,
            "operating": 23,
            "fcf": 1,
        }
        for end, filed in [
            ("2025-12-31", "2026-01-30"),
            ("2025-09-30", "2025-10-30"),
            ("2025-06-30", "2025-07-30"),
            ("2025-03-31", "2025-04-30"),
        ]
    ]


def forecast(qs, symbol="MRVL.US"):
    return project(
        symbol,
        DAY,
        qs,
        20,
        {"next_sales": [150, 180], "orders": True, "supply": True, "demand": True},
    )


@pytest.mark.parametrize("index", range(4))
@pytest.mark.parametrize("late", ["2026-02-01", "2026-02-02"])
def test_invisible_filing_rejected(quarters, index, late):
    row = forecast(quarters)
    quarters[index]["filed"] = late
    with pytest.raises(ValueError):
        persistence(row, quarters)


def test_incomplete_or_stale_data_cannot_extend_horizon(quarters):
    row = forecast(quarters)
    with pytest.raises(ValueError):
        persistence({**row, "dates": [DAY]}, quarters)
    assert persistence(row, quarters[:3])["years"] == 1
    assert persistence({**row, "day": "2026-06-20"}, quarters)["years"] == 1
    assert persistence({**row, "end": quarters[1]["end"]}, quarters)["years"] == 1
    assert persistence(row, [quarters[0], *quarters[:3]])["years"] == 1


@pytest.mark.parametrize("weak,years", [((), 3), ((1,), 3), ((0,), 1), ((2, 3), 1)])
def test_three_growth_quarters_including_latest(quarters, weak, years):
    for i in weak:
        quarters[i]["prior_revenue"] = 101
    assert persistence(forecast(quarters), quarters)["years"] == years


@pytest.mark.parametrize("now,prior,years", [(18, 20, 3), (17.99, 20, 1), (0, -1, 1)])
def test_half_year_operating_margin_threshold(quarters, now, prior, years):
    for i, q in enumerate(quarters):
        q["operating"] = q["revenue"] * (now if i < 2 else prior) / 100
    assert persistence(forecast(quarters), quarters)["years"] == years


@pytest.mark.parametrize(
    "cash,orders,supply,years",
    [
        (0, True, True, 3),
        (0, True, False, 1),
        (-1, False, True, 1),
        (None, False, False, 1),
        (1, False, False, 3),
    ],
)
def test_funding_or_two_sided_support(quarters, cash, orders, supply, years):
    for q in quarters:
        q["fcf"] = cash
    row = {**forecast(quarters), "orders": orders, "supply": supply}
    assert persistence(row, quarters)["years"] == years


def test_five_year_case_only_and_prior_reconciliation(quarters):
    row = forecast(quarters)
    result = evaluate(row, quarters)
    scenarios = result["scenarios"]
    assert scenarios["prior"]["prices"] == row["band"]
    assert result["eligible"] and not result["execution"]
    assert result["band"] == scenarios["3"]["prices"] != scenarios["5"]["prices"]
    assert result["sales"][0] == row["first_sales"]
    blocked = evaluate({**row, "eligible": False}, quarters)
    assert not blocked["eligible"] and blocked["stress"] is None
    with pytest.raises(ValueError):
        evaluate({**row, "band": [1, 2, 3]}, quarters)


def test_cycle_never_extends_peak(quarters):
    result = evaluate(forecast(quarters, "SNDK.US"), quarters)
    assert result["years"] == 1 and not result["eligible"]
    assert result["stress"] is None
    assert all(x == result["scenarios"]["prior"] for x in result["scenarios"].values())


@pytest.mark.parametrize(
    "duration,expected",
    [
        (None, [0.20, 0.16, 0.12, 0.08, 0.04]),
        (1, [0.20, 0.04, 0.04, 0.04, 0.04]),
        (3, [0.20, 0.20, 0.20, 0.12, 0.04]),
        (5, [0.20, 0.20, 0.20, 0.20, 0.20]),
    ],
)
def test_sales_fade_and_legacy_default(duration, expected):
    args = ({"growth": [0, 0.04, 0.08]}, "ramp", 120, 100, 1)
    path = sales_path(*args, duration=duration)
    if duration is None:
        assert path == sales_path(*args)
    rates = [v / p - 1 for v, p in zip(path, [100, *path])]
    assert rates[:5] == pytest.approx(expected)
    assert len(path) == 10 and rates[-1] == pytest.approx(0.02)
    with pytest.raises(ValueError):
        sales_path(*args, duration=2)
