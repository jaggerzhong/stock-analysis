"""Point-in-time tests use only a small synthetic SEC cache."""

import json

import pytest

from harness import customer_capex as capex


def _facts():
    records = []
    for i, (fp, end, filed, cash, prior) in enumerate(
        [
            ("Q1", "03-31", "2023-04-30", 30, 20),
            ("Q2", "06-30", "2023-07-31", 80, 50),
            ("Q3", "09-30", "2023-10-31", 110, 70),
            ("FY", "12-31", "2024-01-31", 135, 85),
        ]
    ):
        for year, val in [(2023, cash), (2022, prior)]:
            records.append(
                {
                    "form": "10-K" if fp == "FY" else "10-Q",
                    "fp": fp,
                    "accn": f"0001652044-23-00000{i}",
                    "filed": filed,
                    "start": f"{year}-01-01",
                    "end": f"{year}-{end}",
                    "val": val,
                }
            )
    return records


def _run(path, records, unit="USD", cik=1652044):
    facts = {capex.CAPEX: {"units": {unit: records}}}
    (path / "CIK0001652044.json").write_text(
        json.dumps({"cik": cik, "facts": {"us-gaap": facts}})
    )
    return capex.customer_history(path, ["NVDA.US", "NVDA.US"])


def test_same_accession_comparatives_and_quarterly_cash(tmp_path):
    rows = _run(tmp_path, _facts())
    assert [(r["value"], r["prior"]) for r in rows] == [
        (30, 20),
        (50, 30),
        (30, 20),
        (25, 15),
    ]
    assert all(r["url"] == r["prior_url"] and r["basis"] == "quarter" for r in rows)
    assert rows[0]["subtract_url"] is None
    assert rows[-1]["subtract_url"] == rows[-2]["url"]
    assert rows[-1]["day"] == "2024-01-31"
    assert rows[-1]["customer"] == "GOOGL.US"


def test_no_future_backfill_or_stale_link(tmp_path, monkeypatch):
    book = json.loads(capex.LINKS.read_text())
    link = next(
        l
        for l in book["links"]
        if l["customers"] == ["GOOGL.US"] and l["symbol"] == "NVDA.US"
    )
    book["links"] = [dict(link, day="2023-07-01", until="2023-10-31")]
    path = tmp_path / "links.json"
    path.write_text(json.dumps(book))
    monkeypatch.setattr(capex, "LINKS", path)
    (row,) = _run(tmp_path, _facts())
    assert row["day"] == "2023-07-31" and row["link_until"] == "2023-10-31"
    assert row["link_max_age_days"] == book["max_link_age_days"]
    book["max_link_age_days"] = 29
    path.write_text(json.dumps(book))
    assert _run(tmp_path, _facts()) == []


def test_missing_or_conflicting_data_do_not_create_observations(tmp_path):
    assert capex.customer_history(tmp_path, ["NVDA.US"]) == []
    assert _run(tmp_path, _facts(), unit="EUR") == []
    with pytest.raises(ValueError, match="Wrong CIK"):
        _run(tmp_path, _facts(), cik=1)
    rows = _facts()
    # A Q3 filing cannot replace a missing Q2, nor be treated as single-quarter cash.
    assert _run(tmp_path, rows[4:6]) == []
    assert _run(tmp_path, rows[:3]) == _run(tmp_path, rows[:2])
    assert _run(tmp_path, rows[:2] + [dict(rows[0], val=99)]) == []
    assert _run(tmp_path, [rows[0], dict(rows[1], val=0)]) == []
    assert _run(
        tmp_path, rows[:4] + [dict(rows[2], start="2023-04-01", val=10)]
    ) == _run(tmp_path, rows[:2])


def test_restatements_cannot_rewrite_first_observation(tmp_path):
    original = _facts()
    amendment = dict(
        original[0], form="10-Q/A", accn="later", filed="2023-05-15", val=1
    )
    assert _run(tmp_path, original + [amendment]) == _run(tmp_path, original)
