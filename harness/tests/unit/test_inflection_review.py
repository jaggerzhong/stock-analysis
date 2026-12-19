"""No private snapshot or connection required for quarterly review."""

import json

import pytest

from harness import inflection_review as ir

DAY = "2026-12-18"


def snapshot(symbol):
    book = json.loads((ir.REF / f"inflection-{symbol.split('.')[0]}.json").read_bytes())
    qs = [q for q in book["rows"] if q["filed"] < DAY][-4:]
    total = {k: sum(q[k] for q in qs) * 1e6 for k in ir.CASH}
    current = {k: qs[-1][k] * 1e6 for k in ir.CASH}
    splits = (
        [{"action": "StockSplit", "date": "20261120"}] if symbol == "SNDK.US" else []
    )
    splits.append({"action": "FinancialReport", "date": qs[-1]["filed"]})
    spot = {"BE.US": 294527346, "SNDK.US": 1138314920, "MRVL.US": 876900000}[symbol]
    stamp = DAY + "T17:00:00-05:00"
    source = "regular_session_close"
    row = {
        "symbol": symbol,
        "current_price": 90,
        "price_date": DAY,
        "financial_period": "Q",
        "data_quality_clean": True,
        "data_quality_warnings": [],
        "valuation_review": {"issuer_check": {"matched": True}},
        "research_gate": {"state": "frozen", "gaps": [], "pending": [], "as_of": stamp},
        "research_evidence": {
            "reported_share_basis": {"price_date": DAY, "shares_outstanding": spot},
            "corporate_actions": {"status": "available", "data": {"items": splits}},
        },
        "inputs": {
            "revenue": total["revenue"],
            "free_cash_flow": total["fcf"],
            "shares_outstanding": spot,
            "statement_currency": "USD",
            "price_source": source,
            "cash_windows": {
                "currency": "USD",
                "period": "Q",
                "growth_inputs": {"end": qs[-1]["end"]},
                "quarter": current,
                "current": total,
            },
        },
    }
    return {
        "market": "US",
        "mode": "close",
        "close": DAY + "T16:00:00-05:00",
        "market_gaps": [],
        "issues": [],
        "quotes": {
            symbol: {
                "symbol": symbol,
                "last": 90,
                "close": "90",
                "price_date": DAY,
                "price_source": source,
            }
        },
        "valuation": {
            "watchlist_assessments": [row],
            "price_date": DAY,
            "date": DAY,
            "assessment_date": stamp,
            "reviewed_at": stamp,
        },
        "monitor": {
            "as_of": stamp,
            "symbols": {
                symbol: {
                    "gaps": [],
                    "pending": [],
                    "pause_execution": False,
                    "status": "ok",
                    "review_required": False,
                }
            },
        },
    }


def target(snapshot):
    symbol = next(iter(snapshot["quotes"]))
    result = ir.review(snapshot)
    assert result["execution"] is False
    return next(row for row in result["rows"] if row["symbol"] == symbol)


def test_split_as_known_and_implied_sales():
    s = target(snapshot("SNDK.US"))
    assert s["execution"] is False and s["shares"] == 1232
    assert s["timeline"][-1]["day"] == "2026-10-30"
    assert s["timeline"][-1]["shares"] == 154
    b = target(snapshot("BE.US"))
    assert b["implied"] and b["next_sales"] == pytest.approx([1347.744, 1547.744])
    assert b["next_seq"] == pytest.approx(1447.744 / 1235.837 - 1)
    result = ir.review(snapshot("MRVL.US"))
    assert "压力测试" in "\n".join(ir.describe(result))
    m = target(snapshot("MRVL.US"))
    assert m["qualified"] and not m["implied"] and m["next_sales"] == [3705, 4095]


@pytest.mark.parametrize(
    "error", ["date", "end", "shares", "cash", "income", "split", "report"]
)
def test_fail_closed(error):
    data = snapshot("SNDK.US")
    row = data["valuation"]["watchlist_assessments"][0]
    inputs = row["inputs"]
    if error == "date":
        data["quotes"]["SNDK.US"]["price_date"] = "2026-12-17"
    elif error == "end":
        inputs["cash_windows"]["growth_inputs"]["end"] = "2027-01-01"
    elif error == "shares":
        inputs["shares_outstanding"] /= 8
    elif error == "cash":
        inputs["cash_windows"]["current"]["cfo"] += 1000
    elif error == "income":
        inputs["revenue"] += 1000
    elif error == "report":
        row["research_evidence"]["corporate_actions"]["data"]["items"].append(
            {"action": "FinancialReport", "date": "20261217"}
        )
    else:
        row["research_evidence"]["corporate_actions"]["data"]["items"].pop(0)
    r = target(data)
    assert not r["qualified"] and not r["band"] and not r["discount"] and r["reason"]


def test_no_future_quarter_or_reordering(tmp_path, monkeypatch):
    data = snapshot("MRVL.US")
    book = ir.REF / "inflection-MRVL.json"
    body = json.loads(book.read_bytes())
    expected = target(data)
    body["rows"].append(dict(body["rows"][-1], filed=DAY, source="future"))
    monkeypatch.setattr(ir, "REF", tmp_path)
    path = tmp_path / book.name
    path.write_text(json.dumps(body))
    assert target(data) == expected
    body["rows"].reverse()
    path.write_text(json.dumps(body))
    assert target(data)["band"] is None
    path.unlink()
    assert target(data)["band"] is None
