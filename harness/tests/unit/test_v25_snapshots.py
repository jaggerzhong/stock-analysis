"""Synthetic, account-free regression tests for same-target consensus changes."""

import json
from copy import deepcopy

import pytest

from harness import v25_snapshots as tool

EARLY = "2025-08-01T19:59:00Z"
LATE = "2025-08-08T20:01:00Z"
END = "2025-08-08T20:02:00Z"


def consensus(eps="1"):
    return {
        "currency": "USD",
        "current_period": "qf",
        "list": [
            {
                "fiscal_year": 2026,
                "fiscal_period": "1",
                "details": [
                    {"key": "eps", "estimate": eps, "actual": "", "is_released": False},
                    {"key": "revenue", "estimate": "1200", "actual": "", "is_released": False},
                ],
            }
        ],
    }


def snapshot(observed=EARLY, eps="1", symbol="X.US"):
    return {
        "schema": 1,
        "completed_at": observed,
        "stock_splits": {symbol: []},
        "rows": tool.extract(symbol, consensus(eps), observed),
    }


def test_cutoff_uses_completion_and_offsets():
    old = snapshot()
    new = snapshot(LATE, "1.5")
    new["completed_at"] = END
    assert not tool.compare([new, old], "2025-08-08T16:01:59-04:00")["rows"]
    result = tool.compare([new, old], END)
    assert result["summary"] == {
        "snapshots": 2,
        "pairs": 2,
        "up": 1,
        "down": 0,
        "flat": 1,
        "skipped_eps": 0,
        "late_stale_metrics": 0,
    }
    row = result["rows"][0]
    assert row["metric"] == "eps" and row["revision_fraction"] == 0.5
    assert row["available_at"] == "2025-08-08T20:02:00+00:00"
    assert not result["execution"]
    with pytest.raises(ValueError, match="time zone"):
        tool.compare([old], "2025-08-08T16:00:00")


@pytest.mark.parametrize(
    "field,value",
    [("symbol", "Y.US"), ("currency", "HKD"), ("fiscal_period", "2"), ("fiscal_year", 2027)],
)
def test_target_rollover_never_counts(field, value):
    new = snapshot(LATE)
    for row in new["rows"]:
        row[field] = value
    assert not tool.compare([snapshot(), new], END)["rows"]


def test_basis_is_distinct_and_splits_leave_dollar_metrics():
    new = snapshot(LATE)
    new["rows"][0]["metric"] = "normalized_eps"
    assert [r["metric"] for r in tool.compare([snapshot(), new], END)["rows"]] == ["revenue"]
    for days in (None, ["2025-08-08"]):
        new = snapshot(LATE)
        new["stock_splits"]["X.US"] = days
        result = tool.compare([snapshot(), new], END)
        assert result["summary"]["skipped_eps"] == 1
        assert [r["metric"] for r in result["rows"]] == ["revenue"]


def test_negative_zero_and_adjacent_only():
    old = snapshot(EARLY, "-2")
    middle = snapshot("2025-08-04T17:00:00+02:00", "0")
    new = snapshot(LATE, "-1")
    rows = tool.compare([new, middle, old, deepcopy(old)], END)["rows"]
    assert [(r["direction"], r["revision_fraction"]) for r in rows if r["metric"] == "eps"] == [
        ("up", 1.0),
        ("down", None),
    ]
    with pytest.raises(ValueError, match="Conflicting"):
        tool.compare([old, snapshot()], END)


@pytest.mark.parametrize(
    "changes",
    [
        {"is_released": True},
        {"actual": "0"},
        {"provider": "other"},
        {"endpoint": "forecast-eps"},
        {"observed_at": LATE},
        {"estimate": "NaN"},
        {"estimate": False},
        {"estimate": "Inf"},
        {"report_type": "af"},
        {"fiscal_period": "5"},
    ],
)
def test_invalid_archive_rejected(changes):
    snap = snapshot()
    snap["rows"][0].update(changes)
    with pytest.raises(ValueError):
        tool.compare([snap], END)


def test_duplicate_or_missing_revenue():
    raw = consensus()
    fields = raw["list"][0]["details"]
    fields.append(fields[0])
    with pytest.raises(ValueError, match="Duplicate"):
        tool.extract("X.US", raw, EARLY)
    fields.pop()
    fields.pop()
    assert tool.extract("X.US", raw, EARLY) == []
    new = snapshot()
    new["rows"].pop()
    with pytest.raises(ValueError, match="revenue"):
        tool.compare([new], END)


def test_old_or_mixed_targets_do_not_return():
    raw = consensus()
    stale = deepcopy(raw["list"][0])
    stale["fiscal_year"] = 2025
    raw["list"][0]["details"][0].update(actual="0", is_released=True)
    raw["list"].append(stale)
    assert tool.extract("X.US", raw, EARLY) == []


def test_cli_local_archive_immutable_and_partial(tmp_path, monkeypatch, capsys):
    calls = []

    def read(endpoint, symbol, *args):
        calls.append((endpoint, symbol))
        if symbol == "Y.US":
            return None
        return consensus() if endpoint == "consensus" else {"items": []}

    monkeypatch.setattr(tool, "read_command", read)
    watchlist = tmp_path / "input.json"
    watchlist.write_text(json.dumps({"watchlist": [{"symbol": "X.US"}, {"symbol": "Y.US"}]}))
    archive = ["--archive", str(tmp_path)]
    tool.main(["capture", *archive, "--watchlist", str(watchlist)])
    assert calls == [("consensus", "X.US"), ("corp-action", "X.US"), ("consensus", "Y.US")]
    assert "Y.US" in json.loads(capsys.readouterr().out)["excluded"]
    tool.main(["capture", *archive, "--symbols", "X.US", "X.US"])
    paths = sorted(tmp_path.glob("snapshot*.json"))
    assert len(paths) == 2 and len(calls) == 5
    out = tmp_path / "changes.json"
    cutoff = json.loads(paths[1].read_text())["completed_at"]
    args = ["compare", *archive, "--as-of", cutoff, "--out", str(out)]
    tool.main(args)
    assert json.loads(out.read_text())["summary"]["flat"] == 2 and len(calls) == 5
    with pytest.raises(FileExistsError):
        tool.main(args)
    with pytest.raises(ValueError):
        tool.capture(["--order"], tmp_path)


def test_late_arrival_cannot_rewrite_a_known_pair():
    early = snapshot(EARLY, "0.00000001")
    late = snapshot(LATE, "0.00000002")
    stale = snapshot("2025-08-05T19:00:00Z", "5")
    stale["completed_at"] = END
    known = tool.compare([early, late], LATE)
    result = tool.compare([stale, late, early], END)
    assert result["rows"] == known["rows"]
    assert result["rows"][0]["revision_fraction"] == 1.0
    assert result["summary"]["late_stale_metrics"] == 2
