"""Independent checks of enterprise-to-equity valuation and reverse growth."""

import json
from copy import deepcopy

import pytest

from analysis.investment_value import evaluate_value


def scenario(growth, margin, roic, wacc, terminal_growth, terminal_roic):
    return {
        "growth": growth,
        "target_margin": margin,
        "roic": roic,
        "wacc": wacc,
        "terminal_growth": terminal_growth,
        "terminal_roic": terminal_roic,
    }


@pytest.fixture
def model():
    return {
        "currency": "USD",
        "unit": "millions",
        "revenue": 1000,
        "net_debt": 100,
        "shares": 100,
        "price": 15,
        "operating_margin": 0.20,
        "tax_rate": 0.21,
        "scenarios": {
            "bear": scenario(0.02, 0.17, 0.12, 0.11, 0.01, 0.10),
            "base": scenario(0.08, 0.21, 0.18, 0.10, 0.025, 0.13),
            "bull": scenario(0.14, 0.25, 0.24, 0.09, 0.03, 0.16),
        },
    }


def test_no_growth_reduces_to_perpetuity_and_net_debt_once(model):
    model["scenarios"]["base"] = scenario(0, 0.20, 0.12, 0.10, 0, 0.10)
    result = evaluate_value(model)
    b = result["scenarios"]["base"]
    # 1000 * 20% * (1 - 21%) = 158, as a perpetuity discounted at 10%.
    assert b["enterprise_value"] == pytest.approx(1580)
    assert b["equity_value"] == pytest.approx(1480)
    assert b["value_per_share"] == pytest.approx(14.8)
    assert b["terminal_share"] == pytest.approx(1 / 1.10**5)
    assert all(row["reinvestment"] == 0 for row in b["forecast"])
    cash_rich = evaluate_value(dict(model, net_debt=-100))["scenarios"]["base"]
    assert cash_rich["value_per_share"] == pytest.approx(16.8)


def test_growth_reinvests_and_constant_growth_matches_gordon(model):
    model["scenarios"]["base"] = scenario(0.03, 0.20, 0.12, 0.10, 0.03, 0.12)
    b = evaluate_value(model)["scenarios"]["base"]
    assert b["enterprise_value"] == pytest.approx(158 * 1.03 * 0.75 / 0.07)
    assert b["forecast"][0]["reinvestment"] == pytest.approx(158 * 1.03 * 0.25)
    assert b["terminal_fcff"] == pytest.approx(b["forecast"][-1]["fcff"] * 1.03)
    assert b["pv_explicit"] + b["pv_terminal"] == pytest.approx(b["enterprise_value"])


def test_margin_fade_discount_and_sensitivity(model):
    result = evaluate_value(model)
    cash = result["scenarios"]["base"]["forecast"]
    assert len(cash) == result["years"] == 5
    assert cash[0]["revenue"] == pytest.approx(1080)
    assert cash[0]["operating_margin"] == pytest.approx(0.202)
    assert cash[4]["operating_margin"] == pytest.approx(0.21)
    assert cash[4]["pv_fcff"] == pytest.approx(
        1000 * 1.08**5 * 0.21 * 0.79 * (1 - 0.08 / 0.18) / 1.10**5
    )
    checks = {
        (r["field"], r["shift"]): r["value_per_share"] for r in result["sensitivity"]
    }
    price = result["scenarios"]["base"]["value_per_share"]
    assert checks["wacc", 0.01] < price < checks["wacc", -0.01]
    assert checks["target_margin", -0.01] < price < checks["target_margin", 0.01]


def test_negative_growth_assumes_no_release_or_false_credit(model):
    model["scenarios"]["bear"]["growth"] = -0.4
    case = evaluate_value(model)["scenarios"]["bear"]
    assert all(row["reinvestment"] == 0 for row in case["forecast"])
    assert case["forecast"][0]["revenue"] == pytest.approx(600)


def test_external_financing_and_nonpositive_equity_are_visible(model):
    model["scenarios"]["bull"]["roic"] = 0.005
    result = evaluate_value(model)
    case = result["scenarios"]["bull"]
    assert case["reinvestment_rate"] > 1
    assert case["forecast"][0]["fcff"] < 0
    assert case["enterprise_value"] < 0 and case["terminal_share"] is None
    assert case["equity_value"] < 0 and case["raw_value_per_share"] < 0
    assert case["value_per_share"] == 0
    assert result["range"] == [0, result["scenarios"]["base"]["value_per_share"]]
    assert any("融资" in risk for risk in result["risks"])
    insolvent = evaluate_value(dict(model, net_debt=100000))
    assert insolvent["range"] == [0, 0]


def test_market_price_does_not_change_intrinsic_value_or_mutate_input(model):
    original = deepcopy(model)
    result = evaluate_value(model)
    assert model == original
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    expensive = evaluate_value(dict(model, price=1e8))
    assert result["scenarios"] == expensive["scenarios"]
    assert expensive["reverse_dcf"]["status"] == "out_of_range"
    assert expensive["reverse_dcf"]["implied_growth"] is None
    assert not expensive["reverse_dcf"]["solutions"]


def test_coherent_share_and_dollar_scale_invariance(model):
    other = dict(model, unit="ones")
    for key in ("revenue", "net_debt", "shares"):
        other[key] *= 1_000_000
    a, b = evaluate_value(model), evaluate_value(other)
    assert a["range"] == pytest.approx(b["range"])
    assert a["reverse_dcf"]["solutions"] == pytest.approx(b["reverse_dcf"]["solutions"])


@pytest.mark.parametrize("growth", [-0.07, 0, 0.08, 0.6])
def test_reverse_recovers_prespecified_growth_including_kink(model, growth):
    model["scenarios"]["base"].update(roic=0.30, growth=growth)
    model["price"] = evaluate_value(model)["scenarios"]["base"]["value_per_share"]
    reverse = evaluate_value(model)["reverse_dcf"]
    assert reverse["status"] == "solved"
    assert reverse["implied_growth"] == pytest.approx(growth)
    assert len(reverse["solutions"]) == 1


def test_two_solutions_on_same_side_are_not_collapsed_to_endpoint(model):
    model["scenarios"]["base"]["roic"] = 0.13
    model["price"] = 18
    reverse = evaluate_value(model)["reverse_dcf"]
    assert reverse["status"] == "ambiguous"
    assert reverse["implied_growth"] is None
    assert len(reverse["solutions"]) == 2 and min(reverse["solutions"]) > 0
    for root in reverse["solutions"]:
        model["scenarios"]["base"]["growth"] = root
        assert evaluate_value(model)["scenarios"]["base"][
            "value_per_share"
        ] == pytest.approx(18)


def test_invalid_sensitivity_point_is_not_clamped(model):
    model["scenarios"]["base"].update(wacc=0.03, target_margin=0.995)
    points = evaluate_value(model)["sensitivity"]
    assert [(x["field"], x["shift"]) for x in points if x["status"] == "invalid"] == [
        ("wacc", -0.01),
        ("target_margin", 0.01),
    ]
    assert all(x["value_per_share"] is None for x in points if x["status"] == "invalid")


@pytest.mark.parametrize(
    "key,value",
    [
        ("currency", "usd"),
        ("unit", "USD"),
        ("tax_rate", 1),
        ("operating_margin", 0),
        ("revenue", True),
        ("price", 0),
        ("shares", -1),
        ("net_debt", float("inf")),
        ("price", "99"),
        ("shares", float("nan")),
        ("revenue", 10**400),
        ("scenarios", {"base": {}}),
    ],
)
def test_invalid_company_inputs(model, key, value):
    with pytest.raises(ValueError):
        evaluate_value({**model, key: value})


@pytest.mark.parametrize(
    "key,value",
    [
        ("growth", -1),
        ("growth", float("nan")),
        ("growth", 1e90),
        ("target_margin", 1.1),
        ("wacc", 0),
        ("roic", 0),
        ("terminal_growth", 0.10),
        ("terminal_growth", -0.02),
        ("terminal_roic", 0.025),
        ("target_margin", False),
        ("wacc", None),
    ],
)
def test_invalid_driver_rejects_entire_report(model, key, value):
    model["scenarios"]["base"][key] = value
    with pytest.raises(ValueError):
        evaluate_value(model)


def test_missing_company_or_scenario_fields_not_filled(model):
    for field in model:
        with pytest.raises(ValueError):
            evaluate_value({k: v for k, v in model.items() if k != field})
    for field in model["scenarios"]["bear"]:
        changed = deepcopy(model)
        del changed["scenarios"]["bear"][field]
        with pytest.raises(ValueError):
            evaluate_value(changed)
