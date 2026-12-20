import json

import pytest

from analysis.investment_thesis import build


@pytest.fixture
def inputs():
    symbols = ["NVDA.US", "QQQ.US", "2513.HK"]

    def snapshot(market, day, names):
        return {
            "market": market,
            "mode": "close",
            "close": day + "T16:00:00" + ("-05:00" if market == "US" else "+08:00"),
            "quotes": {s: {"symbol": s, "price_date": day, "last": 100} for s in names},
            "valuation": {
                "price_date": day,
                "date": "2026-12-19",
                "skipped_symbols": [s for s in names if s == "QQQ.US"],
            },
            "monitor": {
                "as_of": "2026-12-19T08:00:00Z",
                "symbols": {s: {"status": "ok"} for s in names},
            },
        }

    us = snapshot("US", "2026-12-18", symbols[:2])
    hk = snapshot("HK", "2026-12-17", symbols[2:])
    us["valuation"]["watchlist_assessments"] = [
        {
            "symbol": "NVDA.US",
            "financial_period": "Q3 2027",
            "inputs": {
                "cash_windows": {
                    "period": "Q3 2027",
                    "currency": "USD",
                    "quarter": {"revenue": 1e9},
                    "growth_inputs": {
                        "end": "2026-10-25",
                        "revenue_yoy": 0.27,
                        "margin": 0.5,
                        "fcf": 1e8,
                    },
                }
            },
        }
    ]
    us["valuation_lab"] = {
        "rows": [
            {
                "symbol": "NVDA.US",
                "operating": {
                    "status": "ok",
                    "period": "Q3 2027",
                    "available_at": "2026-12-19T01:00:00Z",
                    "review_by": "2027-02-17",
                    "sources": ["https://example.org/earnings"],
                    "quarters": [
                        {"period": "Q4 2027", "source": "guidance", "revenue_bn": 1.5}
                    ],
                },
            }
        ]
    }
    return [{"symbol": s} for s in symbols], us, hk


def test_multiple_roles_independent_market_dates_and_repeat(inputs):
    before = json.dumps(inputs)
    result = build(*inputs)
    assert result["execution"] is False
    assert result["industry"]["tracked"] == ["2513.HK", "NVDA.US"]
    assert "SNDK.US" in result["industry"]["missing"]
    assert "nand" in result["industry"]["uncovered_nodes"]
    rows = result["companies"]
    assert rows["NVDA.US"]["nodes"] == ["gpu", "export_controls"]
    assert "2027-02-17" in rows["NVDA.US"]["next_check"]
    assert rows["QQQ.US"]["watch_only"] and not rows["QQQ.US"]["facts"]
    assert rows["2513.HK"]["day"] == "2026-12-17" and rows["2513.HK"]["gaps"]
    assert all(
        r["driver"] and r["invalidate"] and not r["changes"] for r in rows.values()
    )
    assert build(*inputs, json.loads(json.dumps(result, allow_nan=False))) == result
    assert before == json.dumps(inputs)


def test_events_and_guidance_do_not_conflate_leads_with_facts(inputs):
    _, us, _ = inputs
    previous = build(*inputs)
    mon = us["monitor"]["symbols"]["NVDA.US"]
    mon["leads"] = [{"title": "新订单传闻"}]
    assert build(*inputs, previous) == previous
    mon["earnings_calendar"] = [{"date": "2027-01-10", "status": "scheduled"}]
    assert "预计披露" in build(*inputs)["companies"]["NVDA.US"]["next_check"]
    mon["verified"] = [
        {
            "id": "abc",
            "kind": "policy",
            "symbols": ["NVDA.US"],
            "summary": "测试公告",
            "impact": "复核销售假设",
            "source": "https://example.org/event",
            "published_at": "2026-12-18T23:00:00Z",
            "verified_at": "2026-12-19T03:00:00Z",
        }
    ]
    us["valuation_lab"]["rows"][0]["operating"]["quarters"][0]["revenue_bn"] = 1.65
    result = build(*inputs, previous)
    row = result["companies"]["NVDA.US"]
    assert row["review_required"] and row["next_check"].startswith("立即")
    assert "已核实待复核事件变化" in row["changes"]
    assert "Q4 2027 收入预测调整 +10.0%" in row["changes"]
    assert "https://example.org/event" in row["sources"]
    assert "gpu" in result["industry"]["changed_nodes"]
    mon["verified"][0]["verified_at"] = "2026-12-20T03:00:00Z"
    with pytest.raises(ValueError, match="事件时点"):
        build(*inputs)


def test_quarter_transition_and_signal_expiry(inputs):
    _, us, _ = inputs
    us["leading_signals"] = {
        "rows": [
            {
                "symbol": "NVDA.US",
                "day": "2026-12-18",
                "evidence": [
                    {
                        "signal": "rpo",
                        "change": 0.23,
                        "hit": True,
                        "source": {
                            "symbol": "NVDA.US",
                            "url": "https://example.org/orders",
                            "day": "2026-11-15",
                        },
                    }
                ],
            }
        ]
    }
    previous = build(*inputs)
    del us["leading_signals"], us["valuation_lab"]
    assessment = us["valuation"]["watchlist_assessments"][0]
    w = assessment["inputs"]["cash_windows"]
    w["period"] = assessment["financial_period"] = "Q4 2027"
    w["quarter"]["revenue"] = 1.8e9
    w["growth_inputs"].update(margin=0.51, fcf=-2e8)
    changes = build(*inputs, previous)["companies"]["NVDA.US"]["changes"]
    assert "本季收入相对上次留档预测 +20.0%" in changes
    assert "营业利润率 50.0% → 51.0%" in changes
    assert any("季度自由现金流" in v for v in changes)
    assert any("证据不再覆盖" in v for v in changes)


def test_block_lookahead_and_mixed_quotes(inputs):
    _, us, _ = inputs
    previous = build(*inputs)
    previous["companies"]["NVDA.US"]["as_of"] = "2027-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="以后"):
        build(*inputs, previous)
    us["quotes"]["QQQ.US"]["price_date"] = "2025-01-01"
    with pytest.raises(ValueError, match="收盘"):
        build(*inputs)


def test_share_changes_are_alerts_and_calendar_dates_are_tentative(inputs):
    _, us, _ = inputs
    previous = build(*inputs)
    us["valuation"]["watchlist_assessments"][0]["research_evidence"] = {
        "reported_share_basis": {"price_date": "2026-12-18", "shares_outstanding": 123},
        "corporate_actions": {
            "captured_at": "2026-12-19T05:00:00Z",
            "status": "available",
            "data": {
                "items": [
                    {
                        "act_type": "Stock Split",
                        "date": "20261218",
                        "act_desc": "测试拆股",
                    },
                    {"action": "ReportDate", "date": "20270114", "date_str": "01.13"},
                    {"action": "ReportDate", "date": "20270121", "date_str": "01.21"},
                ]
            },
        },
    }
    row = build(*inputs, previous)["companies"]["NVDA.US"]
    assert row["scheduled"] == "2027-01-21" and "预计" in row["next_check"]
    assert row["last_split"]["ex_date"] == "2026-12-18"
    assert any("行情股本" in change for change in row["changes"])
    assert any("拆股" in change for change in row["changes"])
    assert row["target"] == previous["companies"]["NVDA.US"]["target"]
