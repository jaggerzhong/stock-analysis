from copy import deepcopy

import pytest

from harness.ab_bridge import _VINTAGES, bridge


def _row(day, year=2021, q1=False):
    annual, quarter, filed = {
        2020: ("0001652044-21-000010", "0001652044-21-000020", "2021-02-03"),
        2021: ("0001652044-22-000019", "0001652044-22-000029", "2022-02-02"),
    }[year]
    return {
        "symbol": "GOOGL.US",
        "day": day,
        "filed": filed,
        "accession": annual,
        "quarter_key": quarter if q1 else annual,
        "growth": {
            "stage": "missing",
            "period": f"{year + 1}-03-31" if q1 else f"{year}-12-31",
            "eligible": False,
        },
        "leading": {"signals": ["rpo"]},
    }


@pytest.mark.parametrize(
    "year,q1,filing,after,next_filing,replaced",
    [
        (2020, False, "2021-02-03", "2021-02-04", "2021-04-28", "2021-04-29"),
        (2020, True, "2021-04-28", "2021-04-29", "2021-07-28", "2021-07-29"),
        (2021, False, "2022-02-02", "2022-02-03", "2022-04-27", "2022-04-28"),
        (2021, True, "2022-04-27", "2022-04-28", "2022-07-27", "2022-07-28"),
    ],
)
def test_strict_filing_cutoffs(year, q1, filing, after, next_filing, replaced):
    rows = [_row(day, year, q1) for day in (filing, after, next_filing, replaced)]
    updated, audit = bridge(rows)
    assert [c["day"] for c in audit["changes"]] == [after, next_filing]
    assert updated[0] == rows[0] and updated[-1] == rows[-1]
    assert updated[1]["growth"]["filed"] == filing


def test_reconcile_with_original_disclosures_and_apply_existing_growth_rules():
    rows = [
        _row("2021-02-26", 2020),
        _row("2021-04-30", 2020, True),
        _row("2022-02-28"),
        _row("2022-04-29", q1=True),
    ]
    original = deepcopy(rows)
    updated, audit = bridge(rows)
    assert rows == original
    assert audit["changed"] == 4 and audit["execution"] is False
    assert audit["sources"]["2021"]["release"]["url"].endswith(
        "googexhibit991q42021.htm"
    )
    assert [r["growth"]["eligible"] for r in updated] == [False, True, False, False]
    assert all(r["growth"]["execution"] is False for r in updated)
    assert [r["growth"]["fcf"] for r in updated] == [
        x * 1_000_000 for x in (17198, 13347, 18551, 15320)
    ]
    assert updated[0]["growth"]["acceleration"] == pytest.approx(
        56898 / 46075 - 46173 / 40499
    )
    assert updated[1]["growth"]["acceleration"] == pytest.approx(
        55314 / 41159 - 56898 / 46075
    )
    assert updated[2]["growth"]["margin_change"] == pytest.approx(
        21885 / 75325 - 15651 / 56898
    )
    assert updated[2]["growth"]["acceleration"] == pytest.approx(
        75325 / 56898 - 65118 / 46173
    )
    assert updated[3]["growth"]["acceleration"] == pytest.approx(
        68011 / 55314 - 75325 / 56898
    )
    assert bridge(updated)[1]["changed"] == 0
    updated[0]["leading"]["signals"].clear()
    assert rows == original


def test_no_cross_issuer_or_vintage_fallback():
    r = _row("2022-02-28")
    rows = [
        {**r, "symbol": "AAPL.US"},
        {**r, "accession": "amended"},
        {**r, "quarter_key": "amended"},
        {**r, "filed": "2022-03-01"},
        {**r, "growth": {**r["growth"], "stage": "ordinary"}},
        {**r, "growth": {**r["growth"], "period": "2019-12-31"}},
    ]
    updated, audit = bridge(rows)
    assert updated == rows and audit["changed"] == 0


def test_reject_nonmatching_8k_or_late_evidence(monkeypatch):
    vintage = _VINTAGES[2021]
    monkeypatch.setitem(vintage, "release", (75325, 21885, 56898, 15652))
    with pytest.raises(ValueError, match="8-K"):
        bridge([_row("2022-02-28")])
    monkeypatch.setitem(vintage["sources"]["release"], "filed", "2023-02-02")
    with pytest.raises(ValueError, match="filing sequence"):
        bridge([_row("2022-02-28")])
