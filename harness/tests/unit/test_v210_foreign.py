"""Native-currency observations never enter the USD weight universe."""

import json
from datetime import date, timedelta

import pytest

from harness import v210_foreign as archive


def _rows(asof):
    items = archive.foreign_rows(asof)
    assert len(items) == 6
    return {row["symbol"]: row for row in items}


def test_reported_currency_and_period_priority_are_explicit():
    rows = _rows("2026-11-30")
    assert all(not row["portfolio_eligible"] for row in rows.values())
    assert all(row["unit"] == "millions" for row in rows.values())
    assert {
        s: (r["currency"], r["period"], r["revenue"], r["operating"])
        for s, r in rows.items()
    } == {
        "BABA.US": ("CNY", "Q", 271519, 29116),
        "SBSW.US": ("ZAR", "H1", 89977, None),
        "TSM.US": ("TWD", "Q", 1494243, 876445),
        "ASML.US": ("EUR", "Q", 11662, 5172.8),
        "SPCX.US": ("USD", "Q", 14575, 2791),
        "2513.HK": ("CNY", "H1", 953.892, -2146.552),
    }
    mining = rows["SBSW.US"]
    assert mining["status"] == "partial" and mining["reason"]
    assert mining["cost_of_sales"] == 60453
    assert mining["gross_profit"] == 29524
    assert rows["BABA.US"]["start"] == "2026-07-01"
    assert rows["BABA.US"]["periods"][-2]["period"] == "H1"
    assert all(any(x["period"] == "FY" for x in r["periods"]) for r in rows.values())


def test_historical_series_never_precedes_issuance_or_disclosure():
    raw = json.loads(archive.REF.read_bytes())
    for symbol, issuer in raw["issuers"].items():
        for record in issuer["records"]:
            filed = record["filed"]
            before = _rows(filed)[symbol]
            assert all(x["filed"] < filed for x in before["periods"])
            available = max(filed, issuer.get("listed", filed))
            after = str(date.fromisoformat(available) + timedelta(days=1))
            assert record in _rows(after)[symbol]["periods"]


@pytest.mark.parametrize(
    "symbol,day",
    [("SPCX.US", "2026-06-11"), ("SPCX.US", "2026-06-12"), ("2513.HK", "2026-01-07")],
)
def test_no_prelisting_data_or_recycled_ticker(symbol, day):
    row = _rows(day)[symbol]
    assert row["status"] == "unavailable" and row["reason"]
    assert not row["periods"]
    assert row["revenue"] is row["operating"] is row["source"] is None


def test_revisions_only_apply_after_their_filing_day():
    initial = _rows("2026-05-12")["TSM.US"]
    revised = _rows("2026-05-13")["TSM.US"]
    assert initial["preliminary"] and initial["operating"] == 658966
    assert not revised["preliminary"] and revised["operating"] == 658966.142
    assert initial["end"] == revised["end"] == "2026-03-31"
    assert len(initial["periods"]) == len(revised["periods"])


def test_bad_archive_or_wrong_source_is_detected(monkeypatch, tmp_path):
    with pytest.raises(ValueError, match="Changed Companyfacts"):
        (tmp_path / "CIK0001577552.json").write_text("{}")
        archive.verify_frozen(tmp_path)
    raw = json.loads(archive.REF.read_bytes())
    raw["issuers"]["BABA.US"]["currency"] = "USD"
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(raw))
    monkeypatch.setattr(archive, "REF", path)
    with pytest.raises(ValueError, match="currency"):
        archive.foreign_rows("2026-11-30")
