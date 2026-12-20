"""Synthetic filing dates, operating evidence and cash-flow identities for V2.8."""

from copy import deepcopy
from math import prod

import pytest

from analysis import v28_annual
from analysis import v28_model as model
from analysis.v26_ceiling import INTEREST, TAX
from analysis.v27_model import study as previous
from harness.tests.unit.test_v26_ceiling import sample


def _data(symbol="NVDA.US"):
    data = sample(symbol)
    for q in data["qs"]:
        q["prior_operating"] = 25.0
    return data


@pytest.fixture(autouse=True)
def filings(monkeypatch):
    # SEC annual facts are dollars, while the model's quarterly flows are millions.
    records = [
        {
            "cik": 999,
            "accession": f"0000000999-{year - 1999:02d}-000001",
            "start": f"{year}-01-01",
            "end": f"{year}-12-31",
            "filed": f"{year + 1}-01-30",
            "form": "10-K",
            "revenue_tag": "Revenues",
            "revenue": sales * 1_000_000,
            "operating": sales * 300_000,
        }
        for year, sales in zip(range(2021, 2025), (300, 330, 400, 500))
    ]
    archive = {
        "unit": "USD",
        "through": "2025-03-31",
        "records": {s: records for s in ("NVDA.US", "MU.US", "SNDK.US")},
    }
    monkeypatch.setattr(v28_annual, "_ARCHIVE", archive)
    return records


def _retained(data, reason):
    old = previous(data, 50, [])
    new = model.study(data, 50, [])
    assert new == {
        **old,
        "version": "2.8",
        "drivers": {"mode": reason},
        "actionable": False,
    }


def test_prices_and_future_guidance_do_not_change_earnings_or_cash_flows(filings):
    data = _data()
    guide = {
        "symbol": data["symbol"],
        "published": "2024-10-23",
        "end": "2024-12-31",
        "reported": data["day"],
        "mid": 100,
        "actual": 125,
        "url": "guidance",
        "actual_url": "first-report",
    }
    before = deepcopy((data, guide, filings))
    result = model.study(data, 50, [])
    assert result["drivers"]["mode"] == "anchored"
    assert result["version"] == "2.8" and not result["actionable"]
    assert not result["execution"] and result["guide_count"] == 0
    assert model.study(data, 50, [guide]) == result
    assert model.study(data, 50, [{**guide, "reported": "2025-03-03"}]) == result
    visible = model.study(data, 50, [{**guide, "reported": "2025-02-27"}])
    assert visible["guide_count"] == 1
    assert visible["execution_score"] > result["execution_score"]
    missing = model.study(data, None, [])
    assert not missing["active"] and missing["implied_status"] == "missing_price"
    expensive = model.study(data, 1e15, [])
    assert expensive["implied_status"] == "outside_search_range"
    assert expensive["gap"] is None and not expensive["active"]
    for row in (visible, missing, expensive):
        for key in ("base", "upper", "stress", "drivers", "eps3", "eps5"):
            assert row[key] == result[key]
    assert before == (data, guide, filings)


def test_amendments_are_visible_only_after_filing_and_must_match_quarters(filings):
    data = _data()
    first = model.study(data, 50, [])
    correction = {
        **filings[-1],
        "form": "10-K/A",
        "filed": data["day"],
        "accession": "0000000999-25-000002",
        "revenue": 700_000_000,
    }
    filings.append(correction)
    assert model.study(data, 50, []) == first
    data["day"] = "2025-03-03"
    _retained(data, "annual_mismatch")


@pytest.mark.parametrize(
    "field,delta,match",
    [
        ("revenue", 2_400_000, True),
        ("revenue", -2_600_000, False),
        ("operating", 2_000_000, True),
        ("operating", -2_010_000, False),
    ],
)
def test_annual_reconciliation_allows_only_reporting_rounding(
    filings, field, delta, match
):
    filings[-1][field] += delta
    if match:
        assert model.study(_data(), 50, [])["drivers"]["mode"] == "anchored"
    else:
        _retained(_data(), "annual_mismatch")


def test_three_year_anchor_lowers_credibility_and_gaps_stop_the_series(filings):
    data = _data()
    first = model.study(data, 50, [])["drivers"]
    assert first["credibility"] == 1
    assert first["annual"]["cagr"] == pytest.approx((500 / 300) ** (1 / 3) - 1)
    filings.pop(0)
    short = model.study(data, 50, [])["drivers"]
    assert short["credibility"] == pytest.approx(2 / 3)
    assert short["annual"]["cagr"] == pytest.approx((500 / 330) ** 0.5 - 1)
    filings[1]["cik"] = 998
    _retained(data, "no_annual_anchor")
    filings.pop(1)
    _retained(data, "no_annual_anchor")


@pytest.mark.parametrize(
    "change",
    [
        {"filed": "2025-02-28"},
        {"end": "2025-01-01"},
        {"observations": 2},
    ],
)
def test_invalid_anchor_cannot_override_a_current_quarter(monkeypatch, change):
    anchor = {"filed": "2025-01-30", "end": "2024-12-31", "observations": 4}
    monkeypatch.setattr(model, "anchor", lambda *args: {**anchor, **change})
    with pytest.raises(ValueError, match="annual evidence"):
        model.study(_data(), 50, [])


def test_prior_data_and_return_gates_run_before_annual_evidence(monkeypatch):
    def forbidden(*args):
        pytest.fail("A prior rejection cannot be repaired with annual inputs")

    monkeypatch.setattr(model, "anchor", forbidden)
    for field, value, reason in (
        ("filed", "2025-02-28", "unavailable"),
        ("fcf", None, "incomplete_history"),
        ("prior_revenue", None, "incomplete_history"),
    ):
        data = _data()
        data["qs"][0][field] = value
        _retained(data, reason)
    data = _data()
    for q in data["qs"]:
        q["operating"] = 5.625
    _retained(data, "return_below_cost")
    data = _data()
    data["context"]["dates"] = [data["day"]]
    _retained(data, "unavailable")


def test_missing_prior_margin_or_unfunded_path_preserves_prior(monkeypatch):
    data = _data()
    data["qs"][2]["prior_operating"] = None
    _retained(data, "no_comparable_margins")
    original = model.project

    def unfunded(m, case):
        result = original(m, case)
        if case == "base":
            result["value"] = -1
        return result

    monkeypatch.setattr(model, "project", unfunded)
    _retained(_data(), "unfunded_scenario")


def test_breadth_fcf_and_confirmed_demand_shift_support_without_double_counting():
    data = _data()
    data["qs"][0]["fcf"] = -5
    data["qs"][1]["prior_operating"] = 35
    data["context"].update(orders=True, customer=True)
    partial = model.study(data, 50, [])["drivers"]
    assert partial["sales_breadth"] == 1
    assert partial["margin_breadth"] == partial["positive_fcf"] == 0.75
    assert not partial["demand"]
    assert partial["strength"] == pytest.approx(0.45 + 0.25 * 0.75 + 0.2 * 0.75)
    data["context"]["supply"] = True
    confirmed = model.study(data, 50, [])["drivers"]
    assert confirmed["demand"]
    assert confirmed["strength"] == pytest.approx(partial["strength"] + 0.1)
    assert confirmed["incremental_margin"] == pytest.approx((150 - 110) / 100)
    assert confirmed["base"]["steps"][0] > partial["base"]["steps"][0]


@pytest.mark.parametrize("symbol", ["MU.US", "SNDK.US"])
def test_memory_preserves_first_year_and_has_no_fixed_cost_credit(symbol):
    data = _data(symbol)
    prior = previous(data, 50, [])
    result = model.study(data, 50, [])
    for case, cap, margin in (("base", 0.05, 0.20), ("upper", 0.08, 0.30)):
        evidence = result["drivers"][case]
        assert evidence["target"] <= cap
        assert evidence["incremental_margin_credit"] == 0
        field = "first_growth" if case == "base" else "upper_first_growth"
        assert evidence["steps"][0] == pytest.approx(prior["assumptions"][field])
        assert result[case]["op5"] / result[case]["sales5"] == pytest.approx(margin)


def test_contraction_keeps_negative_first_year_and_cannot_create_leverage():
    data = _data()
    for q in data["qs"]:
        q.update(prior_revenue=155, prior_operating=46.5)
    result = model.study(data, 50, [])
    signal = result["drivers"]
    assert signal["incremental_margin"] is None
    assert signal["base"]["steps"][0] == pytest.approx(125 / 155 - 1)
    assert result["base"]["sales5"] < 500
    assert signal["base"]["incremental_margin_credit"] == 0
    for q in data["qs"]:
        q.update(prior_revenue=120, prior_operating=36)
    assert model.study(data, 50, [])["drivers"]["incremental_margin"] is None


def test_sales_growth_respects_capacity_and_falling_profit_can_erase_margin_credit():
    data = _data()
    data["context"]["metrics"] = {"capacity_mw": 100, "target_capacity_mw": 110}
    for q in data["qs"]:
        q["prior_operating"] = 50
    result = model.study(data, 50, [])
    assert "capacity_proxy" in result["flags"]
    assert result["drivers"]["incremental_margin"] == pytest.approx(-0.5)
    for case in ("base", "upper"):
        signal = result["drivers"][case]
        assert signal["steps"][0] == pytest.approx(0.1)
        assert signal["incremental_margin_credit"] == pytest.approx(0)


def test_leverage_dilution_and_inverse_all_follow_the_revised_path():
    data = _data()
    data["context"].update(net_debt=300, annual_dilution=0.03)
    result = model.study(data, 50, [])
    drivers = result["drivers"]
    assert drivers["mode"] == "anchored"
    assert all(
        b <= u for b, u in zip(drivers["base"]["steps"], drivers["upper"]["steps"])
    )
    for index, (case, cap) in enumerate((("base", 0.08), ("upper", 0.14))):
        evidence = drivers[case]
        assert 0 < evidence["incremental_margin_credit"] <= cap + 1e-12
        target = evidence["margin"]
        path = result[case]
        assert path["value"] == pytest.approx(
            path["explicit"] + path["terminal"] - 300 / 10
        )
        for year in (3, 5):
            sales = 500 * prod(1 + g for g in evidence["steps"][:year])
            margin = 0.3 + (target - 0.3) * year / 5
            shares = 10 * 1.03**year
            eps = (sales * margin - 300 * INTEREST) * (1 - TAX) / shares
            assert path[f"op{year}"] == pytest.approx(sales * margin)
            assert result[f"eps{year}"][index] == pytest.approx(eps)
            if year == 3:
                normalized = (sales * target - 300 * INTEREST) * (1 - TAX) / shares
                assert result["normalized_eps3"][index] == pytest.approx(normalized)
    solved = model.study(data, result["base"]["value"], [])
    assert solved["active"] and solved["implied_status"] == "ok"
    assert solved["implied_growth"] == pytest.approx(
        result["base"]["growth"], abs=1e-10
    )
    assert solved["gap"] == pytest.approx(0.0, abs=1e-10)
    assert previous(data, result["base"]["value"], [])["gap"] != pytest.approx(0)


def test_interpolation_cannot_borrow_the_upper_financing_budget(filings):
    data = _data()
    for q, m in zip(data["qs"], (0.25, 0.05, 0.05, 0.05)):
        q.update(operating=m * q["revenue"], prior_operating=0, prior_revenue=60)
    filings[-1]["operating"] = 50e6
    out = model.study(data, 50, [])
    base = out["drivers"]["base"]
    limit = base["old_margin"] * (1 - TAX) * 3 + 0.15
    assert out["drivers"]["upper"]["steps"][0] > limit
    assert base["steps"][0] == pytest.approx(limit)


def test_exploratory_margin_needs_both_spreads(filings):
    annual = {"sources": filings}
    assert model._confirmed_credit(annual, 0.65, 0.3, 2) == pytest.approx(0)
    filings[-1]["operating"] = 200e6
    assert model._confirmed_credit(annual, 0.2, 0.3, 2) == 0
    assert model._confirmed_credit(annual, None, 0.3, 2) == 0
    assert model._confirmed_credit(annual, 0.4, 0.3, 2) == pytest.approx(0.05)


def test_exploratory_operating_evidence_does_not_unlock_a_missing_share_count():
    data = _data()
    data["context"]["share_basis"] = "annual_proxy"
    result = model.challenger(data, 50, [])
    assert result["drivers"]["mode"] == "anchored"
    assert not result["active"] and not result["actionable"] and result["exploratory"]
    assert result["drivers"]["base"]["steps"][-1] == pytest.approx(
        result["drivers"]["base"]["target"]
    )
    data["qs"].pop()
    assert model.challenger(data, 50, [])["drivers"]["mode"] == "incomplete_history"
