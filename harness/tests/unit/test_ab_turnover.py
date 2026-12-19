import pytest

from harness.ab_turnover import MODELS, simulate, trade


def test_unchanged_target_and_liquidation():
    assert trade(0, {"A": 0.6, "B": 0.4}, {"A": 0.6, "B": 0.4}, 0.1) == (
        0,
        {"A": 0.6, "B": 0.4},
        0,
        0,
    )
    cash, held, gross, fee = trade(0.5, {"A": 0.5}, {}, 0.01)
    assert not held and gross == 0.5 and fee == 0.005 and cash == pytest.approx(0.995)


def test_net_turnover_including_cash_and_post_cost_weight():
    cash, held, gross, fee = trade(
        0.1, {"A": 0.2, "B": 0.7}, {"A": 0.4, "B": 0.4}, 0.005
    )
    assert gross == pytest.approx(0.5)
    assert fee == pytest.approx(0.0025)
    assert cash == pytest.approx(0.2 * (1 - fee))
    assert held["A"] == held["B"] == pytest.approx(0.4 * (1 - fee))
    for invalid in ({"A": 1.1}, {"B": -0.1}, {"A": float("nan")}):
        with pytest.raises(ValueError):
            trade(1, {}, invalid, 0.005)


def test_unchanged_position_not_sold_until_terminal_close():
    days = ["2020-01-31", "2020-02-03", "2020-02-28", "2020-03-02", "2020-03-31"]
    tapes = {
        "SPY.US": dict.fromkeys(days, (1, 1)),
        "A": dict(zip(days, [(1, 1), (100, 110), (115, 100), (120, 115), (120, 150)])),
    }
    plans = [
        {
            "asof": x,
            "qualified": [],
            "pool": ["A"],
            "weights": {k: {"A": 1.0} for k in MODELS},
        }
        for x in days[::2][:2]
    ]
    stats, months, nav = simulate(plans, days[-1], tapes, 0.01)
    assert months[0]["priced_return"] == pytest.approx(1.2 / 1.01 - 1)
    assert months[1]["priced_fee"] == pytest.approx(0.01 * 1.5 / 1.01)
    assert (
        nav[-1]["priced"]
        == stats["priced"]["final"]
        == pytest.approx(1.5 * 0.99 / 1.01)
    )
    assert stats["priced"]["close_max"] == 1
    assert nav[0]["day"] == days[1]
