"""One archived US close links statements, outstanding shares and review time."""

from copy import deepcopy

import pytest

from analysis.analyze import LongbridgeDataFetcher
from analysis.v26_ceiling import ceiling
from harness import v2_current
from harness.tests.unit.test_inflection_review import DAY, snapshot
from harness.tests.unit.test_v2_current import accounts
from harness.v27_inputs import collect


def _capture(fields, currency="USD"):
    raw = {
        "list": {
            key: {"indicators": [{"accounts": values}]}
            for key, values in (("IS", fields[:2]), ("CF", fields[2:]))
        },
    }
    return LongbridgeDataFetcher._extract_financial_data(raw, currency=currency)


def test_capture_reuses_exact_quarters_and_preserves_cash_windows():
    fields = accounts()
    complete = _capture(fields)
    assert complete["v2_quarters"] == v2_current.reported_quarters(fields, "Q3 2026")
    fields[1]["values"].pop()
    partial = _capture(fields)
    assert partial["cash_windows"] == complete["cash_windows"]
    assert partial["v2_quarters"] is None
    assert _capture(accounts(), "EUR")["v2_quarters"] is None


def _filing():
    snap = snapshot("SNDK.US")
    row = snap["valuation"]["watchlist_assessments"][0]
    row["research_evidence"]["corporate_actions"]["captured_at"] = snap["monitor"][
        "as_of"
    ]
    return snap


def test_verified_release_survives_model_disagreement_without_mutation():
    snap = _filing()
    snap["valuation"].update(
        requested_symbols=["SNDK.US", "QQQ.US", "MSFT.US"], skipped_symbols=["QQQ.US"]
    )
    saved = deepcopy(snap)
    inputs, gaps = collect(snap)
    assert snap == saved
    assert gaps == {"QQQ.US": "只跟踪行情", "MSFT.US": "缺公司收盘快照"}
    data = inputs["SNDK.US"]
    assert set(data) == {"symbol", "day", "qs", "shares", "context"}
    assert data["shares"] == 1232
    assert ceiling(data, 90, allow_live=True)["status"] == "ok"


@pytest.fixture()
def reviewed(monkeypatch):
    snap = _filing()
    s = "AVGO.US"
    stamp = snap["monitor"]["as_of"]
    snap["monitor"]["symbols"][s] = deepcopy(snap["monitor"]["symbols"]["SNDK.US"])
    snap["quotes"][s] = dict(snap["quotes"]["SNDK.US"], symbol=s)
    rows = snap["valuation"]["watchlist_assessments"]
    row = deepcopy(rows[0])
    rows.append(row)
    captured = _capture(accounts())
    row.update(symbol=s, financial_period=captured["latest_period"])
    row["inputs"].update(
        captured["ttm_data"],
        shares_outstanding=1e9,
        cash_windows=captured["cash_windows"],
        v2_quarters=captured["v2_quarters"],
    )
    row["research_evidence"]["reported_share_basis"]["shares_outstanding"] = 1e9
    row["research_evidence"]["corporate_actions"]["data"]["items"] = []
    op = {
        "status": "ok",
        "symbol": s,
        "as_of": DAY,
        "price": 90,
        "available_at": stamp,
        "diluted_bn": 1,
        "period": "Q3 2026",
        "review_by": "2027-01-01",
    }
    snap["valuation_lab"] = {
        "price_date": DAY,
        "rows": [{"symbol": s, "operating": op}],
    }
    a = {
        "period": op["period"],
        "period_end": "2026-09-30",
        "review_by": op["review_by"],
        "ttm_revenue_bn": 0.4,
        "quarter_revenue_bn": 0.1,
        "diluted_bn": 1,
        "financial_debt": 0.1,
        "liquid": 0.2,
        "sources": [],
        "risks": [],
    }
    monkeypatch.setattr(
        v2_current,
        "_vintage",
        lambda *_: {
            "available_at": stamp,
            "amount_scale": 1e9,
            "currency": "USD",
            "companies": {s: a},
        },
    )
    return snap, row, op


def test_normalized_live_inputs_are_not_historical_evidence(reviewed, monkeypatch):
    snap, _, _ = reviewed
    monkeypatch.setattr(
        v2_current, "_current_guide", lambda *_: pytest.fail("读入了事后手工指引")
    )
    inputs, gaps = collect(snap)
    assert not gaps and set(inputs) == {"SNDK.US", "AVGO.US"}
    data = inputs["AVGO.US"]
    assert data["shares"] == 1000 and data["context"]["net_debt"] == -100
    assert ceiling(data, 90)["status"] == "live_snapshot_excluded"
    assert ceiling(data, 90, allow_live=True)["status"] == "ok"


@pytest.mark.parametrize(
    "fault",
    [
        "expired",
        "missing",
        "blocked",
        "wrong_issuer",
        "currency",
        "unverified",
        "split",
        "future",
        "event",
        "wrong_day",
        "prior",
        "prior_margin",
        "stale",
        "no_quarters",
    ],
)
def test_invalid_issuer_never_disables_other_rows(reviewed, fault):
    snap, row, op = reviewed
    s = row["symbol"]
    actions = row["research_evidence"]["corporate_actions"]
    if fault == "expired":
        op["review_by"] = DAY
    elif fault == "missing":
        del snap["valuation_lab"]
        row["inputs"].update(total_debt=1e8, cash=2e8)
    elif fault == "blocked":
        op["status"] = "blocked"
    elif fault == "wrong_issuer":
        op["symbol"] = "BE.US"
    elif fault == "currency":
        row["inputs"]["statement_currency"] = "EUR"
    elif fault == "unverified":
        row["valuation_review"]["issuer_check"]["matched"] = False
    elif fault == "split":
        actions["data"]["items"].append({"date": "20261201", "action": "StockSplit"})
    elif fault == "future":
        actions["captured_at"] = "2026-12-19T23:59:59+00:00"
    elif fault == "event":
        snap["monitor"]["symbols"][s]["pending"] = ["8-K"]
    elif fault == "wrong_day":
        snap["quotes"][s]["price_date"] = "2026-12-17"
    elif fault == "prior":
        row["inputs"]["v2_quarters"][1]["prior_revenue"] += 1
    elif fault == "prior_margin":
        row["inputs"]["v2_quarters"][0]["prior_operating"] += 1
    elif fault == "stale":
        row["inputs"]["v2_quarters"][1]["end"] = "2025-09-30"
    else:
        del row["inputs"]["v2_quarters"]
    inputs, gaps = collect(snap)
    assert set(inputs) == {"SNDK.US"}
    assert set(gaps) == {s} and not gaps[s].isascii()


@pytest.mark.parametrize("symbol", ["DUK.US", "COIN.US", "TSM.US"])
def test_out_of_scope_companies_are_explained(symbol):
    snap = _filing()
    snap["valuation"]["watchlist_assessments"][0]["symbol"] = symbol
    inputs, gaps = collect(snap)
    assert not inputs and ("核" in gaps[symbol] or "模型" in gaps[symbol])
