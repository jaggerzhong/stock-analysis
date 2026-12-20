"""Synthetic cash-flow identities, point-in-time evidence and funded tilts."""

from copy import deepcopy
from math import fsum, prod

import pytest

from analysis.v26_ceiling import INTEREST, TAX, ceiling
from analysis.v27_model import project, required, scores, study, transfer
from harness.tests.unit.test_v26_ceiling import sample


def test_flat_sales_perpetuity_net_debt_and_stress():
    model = ceiling(sample(), None)
    model["net_debt"] = 20
    model["horizons"]["5"].update(base_steps=[0.0] * 5, base_terminal_growth=0)
    original = deepcopy(model)
    earnings = 500 * 0.30 * (1 - TAX)
    for case, haircut in (("base", 1), ("stress", 0.9)):
        projection = project(model, case)
        ev = earnings * haircut / model["discount"]
        assert projection["year10_sales"] == 500
        assert projection["growth"] == 0
        assert projection["value"] == pytest.approx((ev - 20) / 10)
        assert projection["terminal"] == pytest.approx(
            ev / (1 + model["discount"]) ** 10 / 10
        )
        assert projection["explicit"] + projection["terminal"] == pytest.approx(ev / 10)
    assert original == model


def test_fade_reinvestment_and_per_share_dilution():
    model = ceiling(sample(), None)
    model["horizons"]["5"].update(base_steps=[0.12] * 5, base_terminal_growth=0.02)
    model["dilution"] = 0.03
    expected = [0.12] * 5 + [0.10, 0.08, 0.06, 0.04, 0.02]
    sales = [500 * prod(1 + v for v in expected[:i]) for i in range(11)]
    discount = (1 + model["discount"]) * 1.03
    net_margin = 0.30 * (1 - TAX)
    pv = fsum(
        (sales[t] * net_margin - (sales[t] - sales[t - 1]) / 3) / discount**t
        for t in range(1, 11)
    )
    year11 = sales[10] * (1.02 * net_margin - 0.02 / 3)
    out = project(model)
    assert out["year10_sales"] == pytest.approx(sales[10])
    assert out["explicit"] == pytest.approx(pv / 10)
    assert out["terminal"] == pytest.approx(
        year11 / (model["discount"] - 0.02) / discount**10 / 10
    )


def test_year_three_and_five_eps_use_fading_margins_and_diluted_shares():
    model = ceiling(sample(), None)
    model["net_debt"] = 100
    model["dilution"] = 0.03
    model["horizons"]["5"].update(base_steps=[0.1] * 5, base_margin=0.40)
    out = project(model)
    for year, margin in ((3, 0.36), (5, 0.4)):
        earnings = (500 * 1.1**year * margin - 100 * INTEREST) * (1 - TAX)
        assert out[f"eps{year}"] == pytest.approx(earnings / (10 * 1.03**year))


@pytest.mark.parametrize("scale", [0, -0.1, True, float("nan"), float("inf")])
def test_invalid_projection_scale(scale):
    with pytest.raises(ValueError):
        project(ceiling(sample(), None), scale=scale)


def test_invalid_cash_flow_paths():
    model = ceiling(sample(), None)
    with pytest.raises(ValueError):
        project(model, "bull")
    path = model["horizons"]["5"]
    path["base_terminal_growth"] = model["discount"]
    with pytest.raises(ValueError):
        project(model)
    path["base_terminal_growth"] = 0
    path["base_steps"] = [0.2] * 4
    with pytest.raises(ValueError):
        project(model)
    path["base_steps"].append(-1)
    with pytest.raises(ValueError):
        project(model)


def test_inverse_recovers_scaled_five_year_growth_or_returns_reason():
    model = ceiling(sample(), None)
    for scale in (0.95, 1, 1.05):
        expected = project(model, scale=scale)
        implied, status = required(model, expected["value"])
        assert status == "ok"
        assert implied == pytest.approx(expected["growth"], abs=1e-10)
    for price in (None, 0, -1, float("nan"), True):
        assert required(model, price) == (None, "missing_price")
    assert required(model, 1e12) == (None, "outside_search_range")
    model["reported_margin"] = -0.20
    assert required(model, 100) == (None, "not_monotone")
    model["horizons"]["5"]["base_incremental_roic"] = model["discount"]
    assert required(model, 100) == (None, "low_incremental_return")


def test_no_future_filings_guides_or_price_in_forward_estimates():
    data = sample()
    expected = study(data, 120, [])
    assert expected["active"] and not expected["execution"]
    guides = [
        {"symbol": data["symbol"], "reported": d, "actual": 1e20}
        for d in (data["day"], "2025-03-01")
    ]
    assert study(data, 120, guides) == expected
    raised = study(data, 135, guides)
    assert raised["gap"] < expected["gap"]
    for key in ("eps3", "eps5", "base", "upper", "stress", "execution_score"):
        assert raised[key] == expected[key]
    for key in ("eps3", "eps5"):
        assert raised[key] == [raised["base"][key], raised["upper"][key]]
    data["qs"][0]["filed"] = data["day"]
    assert not study(data, 120, [])["active"]
    assert not study(sample(count=2), 120, [])["active"]
    assert not study(sample(), None, [])["active"]
    assert not study(sample("DUK.US"), 120, [])["active"]


def _rows():
    rows = [
        {
            "symbol": s,
            "day": "2025-01-02",
            "active": True,
            "gap": g,
            "execution_score": q,
        }
        for s, g, q in zip("abcd", (0.1, 0.1, 0.5, -0.2), (0.5, 0.5, 0.2, -0.5))
    ]
    rows.append({"symbol": "e", "day": "2025-01-02", "active": False})
    return rows


def test_cross_section_midranks_ties_and_inactive_names():
    rows = _rows()
    raw = scores(rows)
    relative = scores(rows, relative=True)
    assert raw == scores(rows[::-1], relative=False)
    assert relative == scores(rows[::-1], relative=True)
    for s in "abcde":
        assert raw[s]["growth"] == relative[s]["growth"]
        assert raw[s]["rank"] == relative[s]["rank"]
    assert raw["a"] == raw["b"]
    assert relative["a"] == relative["b"]
    assert raw["a"]["rank"] == 0
    assert raw["a"]["combined"] == pytest.approx(0.75 * 0.5)
    assert relative["a"]["quality"] == pytest.approx(2 / 3)
    assert relative["a"]["combined"] == pytest.approx(0.5)
    assert relative["c"]["combined"] == pytest.approx(0)
    assert relative["d"]["combined"] == -1
    assert relative["e"]["rank"] is None and relative["e"]["combined"] == 0
    assert all(r["combined"] == 0 for r in scores(rows[1:], relative=True).values())


@pytest.mark.parametrize("relative", [True, False])
def test_nonpositive_raw_delivery_never_funds_an_overweight(relative):
    rows = _rows()
    for row, value in zip(rows[:4], (-0.2, -0.2, 0.0, -0.8)):
        row["execution_score"] = value
    table = scores(rows, relative=relative)
    assert all(v["combined"] <= 0 for v in table.values())
    assert transfer(table) == dict.fromkeys("abcde", 0.2)
    assert transfer(table, "quality") == dict.fromkeys("abcde", 0.2)


def test_mixed_dates_duplicate_names_and_invalid_active_scores_rejected():
    rows = _rows()
    for bad in ([], [*rows, rows[0]], [*rows[1:], {**rows[0], "day": "2025-01-03"}]):
        with pytest.raises(ValueError):
            scores(bad)
    for field, value in (
        ("gap", float("nan")),
        ("execution_score", float("inf")),
        ("execution_score", 2),
    ):
        with pytest.raises(ValueError):
            scores([*rows[1:], {**rows[0], field: value}])


def test_transfer_budget_and_blocked_demand_preserve_equal_neutrals():
    table = {s: {"combined": v} for s, v in zip("abcd", (1, 0.5, -1, 0))}
    w = transfer(table)
    assert w == pytest.approx({"a": 0.30, "b": 0.275, "c": 0.175, "d": 0.25})
    assert fsum(w.values()) == pytest.approx(1.0)
    assert transfer(table, blocked={"a"}) == pytest.approx(
        {"a": 0.25, "b": 0.2875, "c": 0.2125, "d": 0.25}
    )
    assert transfer(table, blocked={"a", "b"}) == dict.fromkeys(table, 0.25)


def test_impossible_sizing_inputs_rejected():
    for table in (
        {},
        {"a": {"combined": float("nan")}},
        {"a": {"combined": 2}, "b": {"combined": -2}},
    ):
        with pytest.raises(ValueError):
            transfer(table)
