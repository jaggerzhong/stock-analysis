"""Synthetic close snapshots only. Keep model candidates outside trade gates."""

import csv
import json
from copy import deepcopy

import pytest

from analysis import v212_valuation
from harness import v212_current as current

MODEL = {
    "sales": 100,
    "band": [75, 100, 120],
    "new_entry": [70, 90],
    "check": 95,
    "spread": 1.05,
    "relief": 0.1,
}
STATES = {
    "MSFT.US": "conditional",
    "NVDA.US": "review",
    "SNDK.US": "scenario",
    "DUK.US": "conditional",
    ".SPX.US": "tracking",
    "2513.HK": "missing",
}


def _snapshot(market, day):
    symbols = [s for s in STATES if s.endswith("." + market)]
    skipped = [s for s in symbols if STATES[s] == "tracking"]
    return {
        "market": market,
        "mode": "close",
        "valuation": {
            "requested_symbols": symbols,
            "skipped_symbols": skipped,
            "price_date": day,
        },
        "quotes": {
            s: {
                "symbol": s,
                "price_date": day,
                "price_source": "regular_session_close",
                "last": 80,
            }
            for s in symbols
        },
        "valuation_coverage": {
            "rows": [
                {
                    "symbol": s,
                    "state": STATES[s],
                    "reason": "复核交付",
                    "legacy_state": "frozen",
                    "legacy_reasons": ["模型分歧过大"],
                    "entry": [60, 70] if STATES[s] == "conditional" else None,
                    "band": None if STATES[s] == "missing" else [65, 85, 110],
                }
                for s in symbols
                if s not in skipped
            ],
        },
    }


@pytest.fixture
def closes(monkeypatch):
    us, hk = _snapshot("US", "2025-01-31"), _snapshot("HK", "2025-01-28")
    items = [
        {
            "symbol": s,
            "name": s,
            "sector": "Index" if s.startswith(".") else "Technology",
        }
        for s in STATES
    ]
    monkeypatch.setattr(current, "load_watchlist_full", lambda: {"watchlist": items})
    monkeypatch.setattr(current, "load_valuation_disabled_symbols", lambda: {".SPX.US"})
    monkeypatch.setattr(current, "evaluate", lambda snap: snap["valuation_coverage"])
    day = us["valuation"]["price_date"]
    rows, inputs = [], {}
    for s in us["valuation"]["requested_symbols"]:
        ok = s not in ("DUK.US", ".SPX.US")
        block = {"symbol": s, "day": day, "shares": 13}
        rows.append(
            dict(
                **block,
                price=80,
                reported_margin=0.2,
                status="ok" if ok else "无模型",
                fiscal_end="2024-12-31",
            )
        )
        if ok:
            inputs[s] = dict(
                **block,
                qs=[
                    {"fcf": v, "revenue": 25, "operating": 5, "end": "2024-12-31"}
                    for v in (5, -1, 4, 2)
                ],
            )
    us["v28_research"] = {
        "version": "2.8",
        "status": "research",
        "execution": False,
        "actionable": False,
        "day": day,
        "rows": rows,
    }
    monkeypatch.setattr(current, "collect", lambda snap: (inputs, {}))
    monkeypatch.setattr(v212_valuation, "estimate", lambda r, ttm: MODEL)
    return us, hk


def test_research_never_clears_a_freeze_or_promotes_scenarios(closes):
    saved = deepcopy(closes)
    rows = current.build(*closes)
    assert closes == saved
    assert [r["symbol"] for r in rows] == list(STATES)
    msft, nvda, sndk, duk, index, hk = rows
    assert msft["entry"] == [70, 90] and msft["old_entry"] == [60, 70]
    assert msft["fcf_ttm"] == 10
    assert msft["legacy_state"] == "frozen" and msft["legacy_reasons"] == [
        "模型分歧过大"
    ]
    assert all(not r["execution"] and not r["actionable"] for r in rows)
    for r in (nvda, sndk):
        assert r["state"] == STATES[r["symbol"]] and r["reason"] == "复核交付"
        assert (
            "new_entry" not in r["estimate"]
            and "relief" not in r["estimate"]
            and r["band"] == MODEL["band"]
            and r["entry"] is None
        )
    assert duk["source"] == "legacy" and duk["entry"] == [60, 70]
    assert index["state"] == "tracking" and index["currency"] == "点"
    assert hk["currency"] == "HKD" and hk["day"] == "2025-01-28" and hk["band"] is None


def test_veto_distinct_from_missing_model(monkeypatch, closes):
    monkeypatch.setattr(
        v212_valuation, "estimate", lambda r, ttm: dict(MODEL, new_entry=None)
    )
    row = current.build(*closes)[0]
    assert row["state"] == "review" and row["entry"] is None
    assert row["old_entry"] == [60, 70] and "复核交付" in row["reason"]
    monkeypatch.setattr(v212_valuation, "estimate", lambda r, ttm: None)
    row = current.build(*closes)[0]
    assert row["state"] == "conditional" and row["entry"] == [60, 70]
    assert row["source"] == "legacy" and row["band"] == row["old_band"]


@pytest.mark.parametrize("key", ["shares", "price", "day", "fiscal_end"])
def test_rejects_mixed_vintages(key, closes):
    closes[0]["v28_research"]["rows"][0][key] = None
    with pytest.raises(ValueError, match="MSFT.US"):
        current.build(*closes)


def test_cli_exports_full_snapshot_and_never_overwrites(tmp_path, closes):
    args = []
    for snap in closes:
        market = snap["market"].lower()
        path = tmp_path / (market + ".json")
        path.write_text(json.dumps(snap), encoding="utf-8")
        args.extend(["--" + market, str(path)])
    out = tmp_path / "output"
    args.extend(["--out", str(out)])
    current.main(args)
    assert json.loads((out / "current.json").read_bytes()) == current.build(*closes)
    with (out / "current.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(STATES)
    assert rows[1]["条件上车区（仅研究）"] == ""
    assert rows[0]["原交易状态"] == "冻结"
    with pytest.raises(FileExistsError):
        current.main(args)


def test_rejects_stale_ttm_margin(closes):
    closes[0]["v28_research"]["rows"][0]["reported_margin"] = 0.47
    with pytest.raises(ValueError, match="MSFT.US"):
        current.build(*closes)
