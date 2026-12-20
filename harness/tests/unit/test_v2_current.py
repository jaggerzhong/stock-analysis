"""Current inputs and gates, entirely offline with synthetic statements."""

from copy import deepcopy

import pytest

from analysis.filing_balance import supplement
from analysis.forward_earnings import guide_bridge
from harness import v2_current as current
from harness.tests.unit.test_ai_cash_flow import series
from harness.tests.unit.test_filing_balance import close_row
from harness.tests.unit.test_inflection_review import DAY, snapshot


def accounts():
    return [
        series("OperatingRevenue", 100e6),
        series("OperatingIncome", 20e6),
        series("NetOperateCashFlow", 25e6),
        series("CapEx", -30e6),
    ]


def test_four_quarters_keep_negative_free_cash_and_actual_prior_column():
    fields = accounts()
    fields[1]["values"][4]["value"] = "-1250000"
    fields.append(series("EBIT", 999e6))
    qs = current.reported_quarters(fields, "Q3 2026")
    assert len(qs) == 4 and all(q["filed"] is None for q in qs)
    assert qs[0] == {
        "end": "2026-09-30",
        "filed": None,
        "operating": 20,
        "revenue": 100,
        "prior_operating": -1.25,
        "prior_revenue": 100,
        "fcf": -5,
    }


@pytest.mark.parametrize("fault", ["duplicate", "currency", "end", "missing"])
def test_quarterly_conflicts_fail_closed(fault):
    fields = accounts()
    rows = fields[1]["values"]
    if fault == "duplicate":
        rows.append(rows[3])
    elif fault == "currency":
        fields[2]["name"] = "CFO(EUR)"
    elif fault == "end":
        rows[5]["fp_end"] = rows[4]["fp_end"]
    else:
        rows.pop(6)
    with pytest.raises(ValueError):
        current.reported_quarters(fields, "Q3 2026")


def close():
    s = "SNDK.US"
    snap = snapshot(s)
    snap["valuation_coverage"] = {
        "price_date": DAY,
        "rows": [
            {"symbol": s, "state": "conditional", "entry": [60, 70], "execution": False}
        ],
    }
    report = snap["valuation"]
    report.update(requested_symbols=[s, "QQQ.US"], skipped_symbols=["QQQ.US"])
    snap["quotes"]["QQQ.US"] = dict(snap["quotes"][s], symbol="QQQ.US")
    return snap


def test_frozen_gate_split_once_and_quote_only_stay_separate():
    snap = close()
    saved = deepcopy(snap)
    result = current.review(snap)
    r, etf = result["rows"]
    assert snap == saved
    assert not result["execution"] and not r["actionable"] and not r["execution"]
    assert r["research_gate"]["state"] == "frozen"
    assert r["v1"]["entry"] == [60, 70] and r["buy"] != r["v1"]["entry"]
    assert r["shares"] == 1232 and r["input_audit"]["splits"] == {"2026-11-20": 8}
    assert r["net_debt"] == -5136 and r["balance_filed"] == "2026-10-29"
    assert etf["state"] == "quote_only" and etf["band"] is None
    r["v1"]["entry"].clear()
    assert snap == saved


@pytest.mark.parametrize(
    "fault", ["new_split", "quote_date", "pending", "event", "prior_scan"]
)
def test_broken_gates_never_unlock_research(fault):
    snap = close()
    s = "SNDK.US"
    row = snap["valuation"]["watchlist_assessments"][0]
    events = {
        "market": "US",
        "mode": "events",
        "issues": [],
        "monitor": deepcopy(snap["monitor"]),
    }
    if fault == "new_split":
        row["research_evidence"]["corporate_actions"]["data"]["items"].append(
            {"action": "StockSplit", "date": "20261201"}
        )
    elif fault == "quote_date":
        snap["quotes"][s]["price_date"] = "2026-12-17"
    elif fault == "pending":
        row["research_gate"]["pending"] = ["8-K"]
    elif fault == "event":
        events["monitor"]["symbols"][s]["pause_execution"] = True
    else:
        events["monitor"]["as_of"] = "2026-12-17T21:00:00Z"
    r = current.review(snap, events=events)["rows"][0]
    assert r["band"] is r["buy"] is r["sell"] is None
    assert r["reasons"] and not r["execution"]


def test_no_consensus_or_stale_quarter_balance_survives_live_refresh():
    fields = accounts()
    w = current.quarterly_windows(fields, fields, "Q3 2026", "USD")
    row = {
        "financial_period": "Q3 2026",
        "inputs": {
            "cash_windows": w,
            "statement_currency": "USD",
            "operating_income": 80e6,
            "revenue": 400e6,
            "free_cash_flow": -20e6,
        },
    }
    snap = close()
    data = {
        "qs": [{"end": "2026-06-30"}],
        "shares": 1,
        "context": {"next_sales": [900, 900], "net_debt": 40, "annual_eps": [10]},
    }
    stamp = snap["monitor"]["as_of"]
    current._current_quarters(snap, row, (stamp, fields, "raw"), data, {})
    assert data["shares"] is None and data["context"]["verified_live"]
    assert data["qs"][0]["filed"] is None
    assert "next_sales" not in data["context"] and "net_debt" not in data["context"]
    with pytest.raises(ValueError):
        current._current_quarters(
            snap, row, ("2026-12-20T01:00:00Z", fields, "raw"), {"qs": []}, {}
        )


def test_matched_company_bridge_keeps_minority_and_preferred_claims(monkeypatch):
    s = "WMB.US"
    snap = snapshot("BE.US")
    stamp = snap["monitor"]["as_of"]
    snap["valuation_lab"] = {
        "rows": [
            {
                "symbol": s,
                "operating": {"status": "ok", "available_at": stamp, "diluted_bn": 1},
            }
        ]
    }
    w = current.quarterly_windows(accounts(), accounts(), "Q3 2026", "USD")
    row = snap["valuation"]["watchlist_assessments"][0]
    row.update(symbol=s, financial_period="Q3 2026")
    row["inputs"].update(
        cash_windows=w, revenue=400e6, free_cash_flow=-20e6, shares_outstanding=1e9
    )
    a = {
        "period": "Q3 2026",
        "period_end": "2026-09-30",
        "review_by": "2027-01-01",
        "ttm_revenue_bn": 0.4,
        "quarter_revenue_bn": 0.1,
        "diluted_bn": 1,
        "financial_debt": 33.934,
        "liquid": 1.756,
        "preferred": 0.035,
        "noncontrolling": 5.761,
        "sources": [],
        "risks": [],
        "consensus_bn": {"Q4 2026": 999},
    }
    monkeypatch.setattr(
        current,
        "_vintage",
        lambda *_: {
            "available_at": stamp,
            "currency": "USD",
            "amount_scale": 1e9,
            "companies": {s: a},
        },
    )
    data = {
        "day": DAY,
        "shares": 1000,
        "qs": current.reported_quarters(accounts(), "Q3 2026"),
        "context": {"net_debt": None},
    }
    current._bridge(snap, row, data, {}, [])
    assert data["context"]["net_debt"] == pytest.approx(37974)
    assert "next_sales" not in data["context"]
    a["period_end"] = "2026-06-30"
    with pytest.raises(ValueError):
        current._bridge(snap, row, data, {}, [])


def test_cofiler_requires_exact_group_and_accession():
    row = supplement(close_row("CEG.US"))
    raw = {
        "cik": 1168165,
        "entity": "Constellation Energy Corporation",
        "url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0001168165.json",
        "facts": {"Revenues": []},
    }
    data = {"qs": [{"end": "2026-06-30"}, {}, {}, {"end": "2025-09-30"}]}
    with pytest.raises(ValueError, match="标签冲突"):
        current._cofiled(row, data, raw, {})
    raw["entity"] = "Subsidiary"
    with pytest.raises(ValueError, match="母公司"):
        current._cofiled(row, data, raw, {})


def guided(symbol="MU.US"):
    g = current.GUIDES["companies"][symbol]
    row = {"symbol": symbol, "financial_period": g["period"], "price_date": DAY}
    data = {
        "symbol": symbol,
        "day": DAY,
        "qs": [{"end": g["period_end"]}],
        "context": {
            "next_sales": [sum(g["revenue"]) / 2] * 2,
            "metrics": {},
            "dates": [],
            "sources": [],
        },
    }
    audit = {"balance_basis": "reviewed", "sources": [g["url"]]}
    return row, data, current._stamp("2026-12-19T11:49:27+00:00"), audit


@pytest.mark.parametrize(
    ("s", "sales", "profit"),
    [
        ("MU.US", [66500, 69500], 56520),
        ("NVDA.US", [126100, 133900], 81950),
        ("MSFT.US", [96000, 97100], 45200),
    ],
)
def test_live_gaap_guidance_uses_issuer_ranges_and_excludes_adjusted_expenses(
    s, sales, profit
):
    row, data, now, audit = guided(s)
    current._current_guide(row, data, now, audit)
    c = data["context"]
    assert c["next_sales"] == sales
    assert guide_bridge(sales, c["gross"], c["metrics"]["next_gaap_opex_usdm"])[
        1
    ] == pytest.approx(profit)
    assert c["dates"][0] < DAY and audit["current_guide"]["url"] == c["sources"][0]
    # Returned values never mutate the dated input book.
    c["next_sales"][0] = 0
    assert current.GUIDES["companies"][s]["revenue"] == sales


@pytest.mark.parametrize(
    "fault",
    [
        "day",
        "scan",
        "unverified",
        "quarter",
        "period_end",
        "source",
        "sales",
        "release",
    ],
)
def test_no_live_guide_leaks_to_different_snapshots_or_periods(fault, monkeypatch):
    row, data, now, audit = guided()
    before = deepcopy(data)
    if fault == "day":
        row["price_date"] = "2026-12-17"
    elif fault == "scan":
        now = current._stamp("2026-12-18T21:00:00Z")
    elif fault == "unverified":
        audit.clear()
    elif fault == "quarter":
        row["financial_period"] = "Q2 2027"
    elif fault == "period_end":
        data["qs"][0]["end"] = "2026-09-03"
    elif fault == "source":
        audit["sources"] = []
    elif fault == "sales":
        data["context"]["next_sales"] = [70000, 70000]
    else:
        monkeypatch.setitem(current.GUIDES["companies"]["MU.US"], "published", DAY)
    if fault in ("day", "scan", "unverified"):
        current._current_guide(row, data, now, audit)
        assert data == before
    else:
        with pytest.raises(ValueError):
            current._current_guide(row, data, now, audit)
