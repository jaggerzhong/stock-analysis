"""An as-filed signal can only be labelled after its eligibility has been fixed."""

import json
from datetime import date, timedelta

import pytest

from harness import decision_replay as replay
from harness import sector_history


def annual(end, filed, cfo=50, capex=20, revenue=150):
    return {
        "end": end,
        "filed": filed,
        "accession": filed,
        "eps": 1,
        "shares": 1,
        "cfo": cfo,
        "capex": capex,
        "fcf": cfo - capex,
        "revenue": revenue,
    }


def reports():
    return [
        annual("2022-12-31", "2023-02-01", 30, 10, 120),
        annual("2023-12-31", "2024-01-19"),
    ]


@pytest.fixture
def prices(monkeypatch):
    start = date(2023, 12, 1)
    days = [
        (start + timedelta(days=i)).isoformat()
        for i in range(500)
        if (start + timedelta(days=i)).weekday() < 5
    ]
    spy = dict.fromkeys(days, (100, 110))
    bars = dict.fromkeys(days, (90, 100))
    bars["2024-02-01"] = (200, 130)  # The signal must survive a large opening gap.
    bars["2025-01-31"] = (145, 150)
    raw = dict(bars)

    def read(_cache, symbol, kind, end, start=None):
        data = spy if symbol == "SPY.US" else raw if kind == "none" else bars
        return {k: v for k, v in data.items() if k <= end}

    monkeypatch.setattr(replay, "read_series", read)
    monkeypatch.setattr(replay, "annual_records", lambda *_: reports())
    monkeypatch.setattr(
        replay, "AI_CASH", {"symbols": ["MSFT.US", "BABA.US"], "margin": 0.10}
    )
    monkeypatch.setattr(
        replay, "load_valuation_watchlist", lambda: ["MSFT.US", "BABA.US"]
    )
    return spy, raw, bars


def audit(tmp_path, start="2024-01-01", end="2025-02-12"):
    return replay.audit_history(tmp_path, start, end)


def test_signals_do_not_use_opening_price_to_reject_a_loss(tmp_path, prices):
    result = audit(tmp_path)
    assert result["coverage"]["months"] == 13
    assert result["coverage"]["by_symbol"]["BABA.US"]["reason"]
    (row,) = result["observations"]
    assert row["day"] == "2024-01-31" and row["entry_day"] == "2024-02-01"
    assert row["exit_day"] == "2025-01-31"
    assert row["bonus"] == 1 and row["stock"] == -0.25
    assert row["benchmark"] == pytest.approx(0.10) and row["excess"] == pytest.approx(
        -0.35
    )
    assert result["groups"]["bonus"]["wins"] == 0
    assert result["groups"]["median_excess_gap"] is None
    assert json.loads(json.dumps(result, allow_nan=False)) == audit(tmp_path)
    prices[2][row["entry_day"]] = (50, 130)
    changed = audit(tmp_path)
    assert changed["observations"][0]["bonus"] == 1
    assert changed["observations"][0]["stock"] == 2
    assert changed["input_sha256"] != result["input_sha256"]


def test_left_boundary_and_later_amendment_do_not_create_fresh_signal(
    tmp_path, prices, monkeypatch
):
    amended = [*reports(), annual("2023-12-31", "2024-03-01", cfo=-50)]
    monkeypatch.setattr(replay, "annual_records", lambda *_: amended)
    assert audit(tmp_path)["observations"][0]["bonus"] == 1
    late = audit(tmp_path, start="2024-02-01")
    assert late["observations"] == []
    assert late["coverage"]["exclusions"] == {"left_censored": 1}
    assert late["top_winner"] is None


def test_filed_on_the_close_waits_for_next_month_and_exactly_one_entry(
    tmp_path, prices, monkeypatch
):
    source = reports()
    source[-1]["filed"] = "2024-01-31"
    monkeypatch.setattr(replay, "annual_records", lambda *_: source)
    result = audit(tmp_path, end="2025-03-10")
    (event,) = result["observations"]
    assert event["day"] == "2024-02-29" and event["entry_day"] == "2024-03-01"
    assert event["exit_day"] == "2025-02-28"


@pytest.mark.parametrize(
    "which,day,reason",
    [
        (1, "2024-01-31", "missing_signal_close"),
        (2, "2024-02-01", "missing_entry_open"),
        (2, "2025-01-31", "missing_exit_close"),
    ],
)
def test_missing_prices_do_not_roll_forward(tmp_path, prices, which, day, reason):
    prices[which].pop(day)
    result = audit(tmp_path)
    assert result["observations"] == []
    assert result["coverage"]["exclusions"] == {reason: 1}
    assert result["excluded"][0]["day"] == "2024-01-31"


def test_inconsistent_spy_calendar_cannot_move_entry(tmp_path, prices):
    prices[0].pop("2024-02-01")
    with pytest.raises(ValueError, match="SPY calendar conflict"):
        audit(tmp_path)


def test_cutoff_before_month_end_and_missing_financials_are_not_zero_returns(
    tmp_path, prices, monkeypatch
):
    unfinished = audit(tmp_path, end="2025-01-30")
    assert unfinished["coverage"]["exclusions"] == {"not_mature": 1}
    bad = reports()
    bad[0]["fcf"] = None
    monkeypatch.setattr(replay, "annual_records", lambda *_: bad)
    result = audit(tmp_path)
    assert result["coverage"]["exclusions"] == {"incomplete_cash_flow": 1}
    assert result["groups"]["no_bonus"]["n"] == 0


def test_leave_one_out_and_common_issuer_checks():
    rows = [
        {"symbol": s, "day": str(i), "bonus": b, "excess": e}
        for i, (s, b, e) in enumerate(
            [("A", 1, 0.1), ("A", 0, 0.3), ("B", 1, 0.5), ("B", 1, 0.9)]
        )
    ]
    stats = replay._checks(rows)
    assert stats["groups"]["median_excess_gap"] == pytest.approx(0.2)
    assert stats["without_top_winner"]["bonus"]["n"] == 2
    assert stats["without_top_issuer"]["bonus"]["n"] == 1
    assert stats["same_issuers"]["median_excess_gap"] == pytest.approx(-0.2)
    assert stats["within_issuer"]["median_gap"] == pytest.approx(-0.2)
    assert list(stats["within_issuer"]["by_symbol"]) == ["A"]


def test_utility_consolidated_sales_take_precedence(tmp_path):
    def fact(value):
        return {
            "units": {
                "USD": [
                    {
                        "form": "10-K",
                        "filed": "2026-02-26",
                        "start": "2025-01-01",
                        "end": "2025-12-31",
                        "accn": "DUK",
                        "val": value,
                    }
                ]
            }
        }

    tags = {
        "RegulatedAndUnregulatedOperatingRevenue": fact(32237),
        "RevenueFromContractWithCustomerIncludingAssessedTax": fact(31741),
        sector_history.CFO: fact(12330),
        sector_history.CAPEX: fact(14024),
    }
    (tmp_path / "CIK0001326160.json").write_text(
        json.dumps({"cik": 1326160, "facts": {"us-gaap": tags}})
    )
    (row,) = sector_history.annual_records(tmp_path, "DUK.US")
    assert row["revenue"] == 32237
