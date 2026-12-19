"""Offline checks for the dated evidence-to-decision path."""

import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime

import pytest

from analysis.investment_case import exposure, opportunity_cost, unit_bridge
from harness.investment_lab import (
    POLICY,
    REF,
    UTC,
    archive,
    compare,
    evaluate,
    load_archive,
    main,
    read,
    render,
    scan,
)

DAY = "2025-07-25"


@pytest.fixture
def demo():
    return read(REF / "investment-example.json")


@pytest.fixture
def evidence():
    return read(REF / "investment-evidence.json")


def one(book, when=DAY):
    return evaluate(book, when)["rows"][0]


def test_broadening_universe_is_not_permission():
    r = scan("ai", watchlist=["BE.US", "SNDK.US"])
    nodes = {n["id"]: n for n in r["nodes"]}
    assert "MU.US" in nodes["hbm"]["missing"]
    assert "BE.US" in nodes["fuel_cell"]["tracked"]
    assert "WMB.US" in nodes["gas_pipeline"]["missing"]
    assert r["candidates"] == len(r["tracked"]) + len(r["missing"])
    assert not r["execution"]


def test_marginal_profit_route_does_not_require_liquidity(demo):
    r = one(demo)
    assert r["status"] == "research_candidate"
    assert r["exposure"] == {"mix": 0.1, "incremental": 0.45}
    assert r["unit_economics"]["gross_profit"] == pytest.approx(45)
    assert (
        r["cash_quality"]["state"] == "investment" and r["cash_quality"]["bonus"] == 0
    )
    assert not r["liquidity_ok"] and not r["options_verified"]
    assert not r["execution"]
    assert r["value"]["policy_test"]["change_per_share"] < 0
    assert r["alternative_return"]["required_wealth"] == pytest.approx(15 * 1.07**3)
    assert one(demo, "2025-08-11") == r
    cancelled = one(demo, "2025-08-12")
    assert cancelled["status"] == "invalidated" and "value" not in cancelled
    assert (
        "unit_economics" not in cancelled and "incremental" not in cancelled["exposure"]
    )
    assert one(demo, "2025-12-31")["status"] == "invalidated"


def test_exposure_zero_or_negative_increment_and_thresholds():
    policy = read(POLICY)
    low = {"theme_revenue": 10, "revenue": 100}
    for change in (0, -10):
        assert (
            exposure(
                dict(
                    low, delta_gross_profit_24m=change, theme_delta_gross_profit_24m=10
                ),
                policy,
            )[1]
            is None
        )
    assert exposure({"theme_revenue": 25, "revenue": 100}, policy)[1] is True
    assert (
        exposure(
            dict(low, delta_gross_profit_24m=50, theme_delta_gross_profit_24m=20),
            policy,
        )[1]
        is True
    )
    assert (
        exposure(
            dict(low, delta_gross_profit_24m=50, theme_delta_gross_profit_24m=19),
            policy,
        )[1]
        is False
    )


def test_missing_quarter_no_bonus(demo):
    facts = demo["cases"][0]["events"][0]["facts"]
    facts["cash"]["current"].update(capex=75, fcf=125)
    assert one(demo)["cash_quality"]["bonus"] == 1
    del facts["cash"]["quarter"]
    assert one(demo)["cash_quality"]["bonus"] is None
    facts["cash"]["current"]["capex"] = -75
    with pytest.raises(ValueError):
        one(demo)


def test_no_double_counting_or_false_comparisons():
    b = {
        "basis": "unit",
        "currency": "USD",
        "method": "assigned",
        "assigned_units": 50,
        "price": 2,
        "unit_cost": 1,
    }
    assert unit_bridge(b)["gross_profit"] == 50
    with pytest.raises(ValueError):
        unit_bridge(dict(b, share=0.2))
    with pytest.raises(ValueError):
        opportunity_cost(
            {
                "years": 3,
                "annual_rate": 0.07,
                "name": "bond",
                "net_terminal_wealth": {},
            },
            15,
        )


def test_timeline_without_future_disclosures(evidence):
    earlier = evaluate(evidence, DAY)
    assert all(
        r["status"] != "research_candidate" and "value" not in r
        for r in earlier["rows"]
    )
    assert "55 天" not in render(earlier)
    assert "BE.US" not in render(evaluate(evidence, "2025-07-23"))
    assert one(evidence)["milestone"]["met"] is None
    later = evaluate(evidence, "2026-04-13")
    assert later["rows"][0]["milestone"]["met"] is True
    assert "55 天" in render(later)
    diffs = compare(earlier, later)
    assert any("milestone" in x["changed_evidence"] for x in diffs["changes"])
    assert not diffs["policy_changed"]
    assert not later["execution"]


def test_late_or_mismatched_evidence(evidence):
    event = evidence["cases"][1]["events"][1]
    event["facts"]["milestone"]["unit"] = "小时"
    with pytest.raises(ValueError, match="metric"):
        evaluate(evidence, "2026-04-13")
    event["facts"]["milestone"].update(unit="天", value=95)
    assert one(evidence, "2026-04-13")["status"] == "risk_review"
    event["known_on"] = "2025-07-24"
    with pytest.raises(ValueError):
        evaluate(evidence, DAY)


@pytest.mark.parametrize(
    "payload",
    [
        {"symbol": "OTHER.US"},
        {"verified_on": "2025-07-27"},
        {"published_on": "2026-01-01"},
        {"facts": {"valuation": {"period_end": DAY, "price_date": "2025-07-26"}}},
        {
            "facts": {
                "cash": {"period_end": DAY, "current": {"period_end": "2026-01-01"}}
            }
        },
        {"facts": {"unsupported": 1}},
    ],
)
def test_date_and_issuer_consistency(evidence, payload):
    evidence["cases"][0]["events"][0].update(payload)
    with pytest.raises(ValueError):
        evaluate(evidence, DAY)


def test_no_backfilled_paper(evidence):
    evidence["kind"] = "paper"
    with pytest.raises(ValueError, match="UTC"):
        evaluate(evidence, DAY)


def test_paper_freeze(evidence, tmp_path):
    today = datetime.now(UTC).date().isoformat()
    evidence["kind"] = "paper"
    for case in evidence["cases"]:
        for event in case["events"]:
            event["verified_on"] = today
            event["known_on"] = today
            event["valid_through"] = today
    evidence["cases"] = evidence["cases"][2:3]
    report = evaluate(evidence, today)
    p = archive(report, tmp_path)
    assert read(p)["captured_at"].startswith(today)
    assert load_archive(p) == report


def test_snapshot_is_replayable_and_immutable(demo, tmp_path, capsys):
    r = evaluate(demo, DAY)
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = set(pool.map(lambda _: archive(r, tmp_path), range(10)))
    assert len(paths) == 1
    path = paths.pop()
    assert load_archive(path) == r
    assert main(["replay", str(path)]) == 0
    assert capsys.readouterr().out.strip() == render(r)
    edited = deepcopy(r)
    edited["policy"]["version"] = "other"
    assert archive(edited, tmp_path) != path
    path.write_text(json.dumps(dict(read(path), thesis="tampered")))
    with pytest.raises(ValueError):
        load_archive(path)
    with pytest.raises(ValueError):
        archive(r, tmp_path)


def test_unknown_evidence_and_revisions(demo, tmp_path):
    d = tmp_path / "d.json"
    d.write_text('{"x":2,"x":3}')
    with pytest.raises(ValueError):
        read(d)
    demo["cases"][0]["events"] *= 2
    with pytest.raises(ValueError):
        evaluate(demo, DAY)


def test_bom_bases_and_unallocated_costs(demo):
    result = one(demo)["bom"]
    assert result["单个虚构散热模块"]["unallocated"] == 60000
    assert result["单套虚构系统"]["items"]["外购散热模块"]["fraction"] == 0.2


@pytest.mark.parametrize(
    "override", [{"quantity": 20}, {"currency": "CNY"}, {"basis": "单卡"}]
)
def test_mixed_or_overallocated_bom(demo, override):
    demo["cases"][0]["events"][0]["facts"]["bom"][0]["items"][0].update(override)
    with pytest.raises(ValueError):
        one(demo)
