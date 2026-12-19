"""The daily comparison is an offline view of archived per-share evidence."""

from copy import deepcopy

import pytest

from harness.valuation_changes import compare_valuations, render_changes


def report(day="2026-12-15", price=100):
    row = {
        "symbol": "TEST.US",
        "price_date": day,
        "current_price": price,
        "status": "fair",
        "action": "HOLD",
        "data_quality_clean": True,
        "data_quality_warnings": [],
        "financial_period": "Q3 2026",
        "inputs": {
            "price_source": "regular_session_close",
            "statement_currency": "USD",
            "free_cash_flow": 500,
            "cash_components": {"capex": 250},
            "market_cap": 1000 * price,
        },
        "valuation_review": {
            "issuer_check": {"matched": True},
            "earnings_bridge": {
                "forecast_period": "Q4 2026",
                "currency": "USD",
                "basis": "three actuals + one estimate",
                "next_normalized_eps": 2,
            },
        },
        "valuation_range": {
            "valuation_lower": 90,
            "valuation_mid": 100,
            "valuation_upper": 110,
        },
        "independent_pricing_families": ["cash_flow", "earnings"],
        "pricing_models": ["dcf", "cape"],
        "candidate_values": {"dcf": 100, "cape": 100},
        "continuity": {"state": "unassigned"},
        "research_evidence": {"stock_splits": []},
    }
    return {
        "date": day,
        "price_date": day,
        "assessment_date": day + "T17:00:00-05:00",
        "engine_version": "5.4-valuation-continuity",
        "watchlist_assessments": [row],
    }


def assessment(r):
    return r["watchlist_assessments"][0]


def compared(current, previous=None, review=()):
    return compare_valuations(current, previous, review)["rows"][0]


def test_first_capture_covers_whole_requested_list_and_never_fills_gaps():
    current = report()
    current["requested_symbols"] = ["QQQ.US", "TEST.US", "LOST.US"]
    current["skipped_symbols"] = ["QQQ.US"]
    original = deepcopy(current)
    changes = compare_valuations(current)
    assert changes["summary"] == {"total": 3, "available": 1, "frozen": 1, "skipped": 1}
    assert [r["symbol"] for r in changes["rows"]] == current["requested_symbols"]
    row = changes["rows"][1]
    assert row["midpoint_change_pct"] is row["zone_changed"] is None
    assert "首次记录" in render_changes(changes)
    assert current == original


def test_moving_quote_does_not_revise_the_model_or_operating_assumptions():
    previous, current = report("2026-12-14"), report(price=89)
    assessment(current).update(status="below_range", action="GET_ON_BOARD")
    changes = compare_valuations(current, previous)
    row = changes["rows"][0]
    assert row["price_change_pct"] == -11 and row["midpoint_change_pct"] == 0
    assert row["condition_changed"] and row["zone_changed"]
    assert row["recalculation_reasons"] == []
    assert "观察 → 复核买入条件" in render_changes(changes)
    assert compared(report(price=85), previous)["condition"] == "等待确认"
    assert compared(report(price=110), previous)["condition"] == "观察"
    assert compared(report(price=111), previous)["condition"] == "持仓复核减仓条件"


def test_new_filing_and_forecast_revisions_explained_separately_from_price():
    previous, current = report("2026-12-14"), report()
    row = assessment(current)
    row["financial_period"] = "Q4 2026"
    row["inputs"]["free_cash_flow"] = 300
    row["inputs"]["cash_components"]["capex"] = 300
    row["valuation_range"].update(
        valuation_lower=70, valuation_mid=80, valuation_upper=90
    )
    row["candidate_values"].update(dcf=80, cape=80)
    bridge = row["valuation_review"]["earnings_bridge"]
    bridge.update(forecast_period="Q1 2027", next_normalized_eps=4)
    result = compared(current, previous)
    assert result["price_change_pct"] == 0 and result["midpoint_change_pct"] == -20
    assert result["zone_changed"] and result["condition_changed"]
    assert "自由现金流变化 -40.00%" in result["recalculation_reasons"]
    assert "资本开支变化" in result["recalculation_reasons"]
    assert "财报期 Q3 2026 → Q4 2026" in result["recalculation_reasons"]
    assert "EPS 预期" not in render_changes(compare_valuations(current, previous))
    bridge["forecast_period"] = "Q4 2026"
    assert "EPS 预期 +100.00%" in render_changes(compare_valuations(current, previous))


@pytest.mark.parametrize(
    "patch",
    [
        {"status": "model_disagreement"},
        {"data_quality_clean": False},
        {"data_quality_warnings": ["stale"]},
        {"valuation_review": {"issuer_check": {"matched": False}}},
        {
            "valuation_review": {
                "issuer_check": {"matched": True},
                "hold_reason": "nonpositive_cash_flow",
            }
        },
        {
            "continuity": {
                "state": "review_due",
                "review_reasons": ["等待新报表"],
                "discount_levels": {"20": 80},
            }
        },
        {"continuity": {"state": "incomparable"}},
        {"pricing_models": ["dcf"], "cross_check_models": ["multiple"]},
        {"independent_pricing_families": ["earnings", "earnings"]},
        {"candidate_values": {"dcf": 30, "cape": 110}},
        {
            "valuation_range": {
                "valuation_lower": 0,
                "valuation_mid": 100,
                "valuation_upper": 110,
            }
        },
        {
            "valuation_range": {
                "valuation_lower": 90,
                "valuation_mid": 120,
                "valuation_upper": 110,
            }
        },
        {"current_price": float("nan")},
        {"price_date": "2026-12-14"},
        {
            "inputs": {
                "price_source": "regular_session_close",
                "statement_currency": "CNY",
            }
        },
        {"inputs": {"price_source": "live", "statement_currency": "USD"}},
        {"research_evidence": {"stock_splits": [{"date": "20261215"}]}},
    ],
)
def test_untrusted_conditions_never_fall_back_to_previous_or_research_prices(patch):
    previous, current = report("2026-12-14"), report(price=85)
    assessment(current).update(action="BUY", status="below_range")
    assessment(current).update(patch)
    row = compared(current, previous)
    assert row["state"] == "frozen" and row["review_reasons"]
    assert row["band"] is row["previous_band"] is row["midpoint_change_pct"] is None
    assert row["zone_changed"] is row["condition_changed"] is None
    assert "复核买入条件" not in render_changes(compare_valuations(current, previous))


def test_pending_event_overrides_clean_report_and_never_mutates_archive():
    previous, current = report("2026-12-14"), report()
    original = deepcopy(current)
    result = compared(current, previous, ["TEST.US"])
    assert result["band"] is None
    assert "有未关闭的研究事件" in result["review_reasons"]
    assert current == original
    assert compared(current, previous, ["OTHER.US"])["band"] == [90, 100, 110]


def test_version_and_split_evidence_gate_historical_comparisons():
    previous, current = report("2026-12-14"), report(price=120)
    previous["engine_version"] = "older"
    result = compared(current, previous)
    assert result["price_change_pct"] == 20
    assert result["midpoint_change_pct"] is result["condition_changed"] is None
    del assessment(current)["research_evidence"]
    assert compared(current, previous)["price_change_pct"] is None
    assessment(current)["continuity"].update(
        state="tracking", split_dates=["2024-06-10"]
    )
    assert compared(current, previous)["price_change_pct"] == 20


def test_information_day_can_follow_close_but_not_precede_it():
    current = report()
    current.update(date="2026-12-16", assessment_date="2026-12-16T16:41:07+08:00")
    assert compared(current)["band"]
    current["assessment_date"] = "2026-12-16T09:00:00+08:00"
    assert compared(current)["band"] is None
    assert compared(report(), report())["band"] is None
    assert compared(report(), report("2026-12-16"))["band"] is None
    current = report()
    current["assessment_date"] = "2026-12-15T10:00:00-05:00"
    assert compared(current)["band"] is None


def test_duplicate_symbol_causes_explicit_failure():
    current = report()
    current["watchlist_assessments"].append(assessment(current))
    with pytest.raises(ValueError, match="Duplicate"):
        compare_valuations(current)


@pytest.mark.parametrize(
    "gate",
    [{"state": "frozen", "pending": []}, {"state": "available", "pending": ["event"]}],
)
def test_event_holds_follow_their_capture_and_clear_without_backfilling_prior_prices(
    gate,
):
    previous, current = report("2026-12-14"), report(price=75)
    assessment(previous)["research_gate"] = gate
    restored = compared(current, previous)
    assert restored["band"] and restored["previous_band"] is None
    assert restored["midpoint_change_pct"] is restored["zone_changed"] is None
    assert "本次恢复展示价带" in restored["reasons"]
    assert compared(current, previous, "TEST.US")["band"] is None
    assessment(current)["research_gate"] = gate
    assert compared(current)["band"] is None


def test_gate_with_only_market_gaps_keeps_historical_model_comparable():
    previous = report("2026-12-14")
    assessment(previous)["research_gate"] = {
        "state": "available",
        "pending": [],
        "gaps": ["market"],
    }
    assert compared(report(), previous)["midpoint_change_pct"] == 0


def test_same_session_earnings_refresh_does_not_invent_a_quote_return():
    previous, current = report(), report()
    previous["assessment_date"] = "2026-12-15T21:30:00Z"
    assessment(current)["inputs"]["free_cash_flow"] = 750
    result = compared(current, previous)
    assert result["price_change_pct"] == 0 and not result["zone_changed"]
    assert "自由现金流变化 +50.00%" in result["recalculation_reasons"]
    assessment(current)["current_price"] = 95
    assert compared(current, previous)["band"] is None


def test_exchange_local_quote_date_for_hong_kong():
    current = report()
    current["assessment_date"] = "2026-12-15T16:30:00+08:00"
    row = assessment(current)
    row["symbol"] = "1234.HK"
    row["inputs"]["statement_currency"] = "HKD"
    assert compared(current)["currency"] == "HKD" and compared(current)["band"]
    current["assessment_date"] = "2026-12-15T11:00:00+08:00"
    current["date"] = "2026-12-14"
    assert compared(current)["band"] is None
