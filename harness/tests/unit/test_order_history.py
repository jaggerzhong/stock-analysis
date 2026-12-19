"""Exercise SEC publication timing and the issuer-reported bookings sample."""

import json

import pytest

from harness.order_history import RPO, order_history


def _row(end, day, value, **extra):
    return {
        "end": end,
        "filed": day,
        "val": value,
        "fp": "Q1",
        "form": "10-Q",
        "accn": day + "-001",
        **extra,
    }


def _ledger(tmp_path, rows, assets=()):
    facts = {
        RPO: {"units": {"USD": rows}},
        "Assets": {"units": {"USD": assets}},
        "Revenues": {"units": {"USD": [_row("2022-04-30", "2022-05-10", 900)]}},
    }
    (tmp_path / "CIK0001045810.json").write_text(
        json.dumps({"cik": 1045810, "facts": {"us-gaap": facts}})
    )
    return order_history(tmp_path, ["NVDA.US", "NVDA.US"])


def test_prior_uses_only_known_same_period_same_issuer(tmp_path):
    old = _row("2022-05-01", "2022-05-26", 652)
    new = _row("2023-04-30", "2023-05-26", 639)
    late = _row("2022-05-01", "2023-08-01", 400, form="10-Q/A")
    rows = _ledger(tmp_path, [new, late, old, old])
    assert rows[0]["prior"] is None
    assert rows[1]["prior"] == 652
    assert rows[1]["value"] == 639
    assert rows[1]["prior_url"] == rows[0]["url"]
    assert rows[1]["day"] == "2023-05-26"
    assert len(rows) == 3
    assert _ledger(tmp_path, [dict(old, fp="Q2"), new])[1]["prior"] is None
    assert _ledger(tmp_path, [late, new])[0]["prior"] is None


def test_comparative_and_acquisition_not_used_as_organic_growth(tmp_path):
    first = _row("2019-04-28", "2019-05-24", 294)
    second = _row("2020-04-26", "2020-05-22", 389)
    third = _row("2021-05-02", "2021-05-26", 680)
    rows = _ledger(tmp_path, [first, second, third])
    assert rows[1]["prior"] == 294
    assert rows[2]["prior"] is None  # Mellanox closed on 2020-04-27.
    changed = dict(second, end=first["end"], val=250)
    rows = _ledger(tmp_path, [first, second, changed])
    assert len(rows) == 2 and rows[1]["prior"] is None
    assert _ledger(tmp_path, [changed], [second]) == []


def test_rejects_invalid_scope_and_conflicting_values(tmp_path):
    r = _row("2023-04-30", "2023-05-26", 639)
    assert _ledger(tmp_path, [dict(r, form="8-K"), dict(r, start="2023-01-30")]) == []
    with pytest.raises(ValueError, match="Conflicting RPO"):
        _ledger(tmp_path, [r, dict(r, val=700)])


def test_direct_reports_separate_balances_and_growth_rates(tmp_path):
    rows = order_history(tmp_path, ["MSFT.US", "BE.US"])
    assert all(r["day"] >= r["end"] and r["url"] == r["prior_url"] for r in rows)
    bookings = {r["end"]: r for r in rows if r["kind"] == "bookings"}
    assert bookings["2023-06-30"]["reported_yoy"] == -0.02  # Q4, not FY +3%.
    assert bookings["2024-12-31"]["reported_yoy"] == 0.67  # USD, not +75% FX-neutral.
    assert all(
        r["basis"] == "reported_yoy" and r["prior"] is r["value"] is None
        for r in bookings.values()
    )
    backlog = [r for r in rows if r["kind"] == "backlog"]
    assert backlog[0]["scope"] == "total"
    assert backlog[1]["scope"] == "current_product_approx"
    assert backlog[1]["day"] == backlog[1]["end"] == "2026-02-05"
    assert backlog[1]["prior"] == 2_500_000_000
