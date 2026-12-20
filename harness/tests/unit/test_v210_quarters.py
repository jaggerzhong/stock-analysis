"""Only synthetic filings are needed to exercise the as-filed repairs."""

from copy import deepcopy

import pytest

from analysis.v210_quarters import BRIDGES, RELEASES, supplement


class History:
    def __init__(self, *docs):
        self.docs = list(docs)

    def _issuer(self, _symbol):
        return (self.docs,)


def company(symbol, end, filed, asof, basis=None, shares=None):
    return {
        "symbol": symbol,
        "day": asof,
        "qs": [{"end": end, "filed": filed}] * 4,
        "context": {
            "quarter_sources": [{"end": end, "filed": filed}] * 4,
            "share_basis": basis,
        },
        "shares": shares,
    }


def test_shares_strict_release_split_and_idempotence():
    s, end = "GOOGL.US", "2022-03-31"
    release = RELEASES[s, end]
    row = company(s, end, release["reported"], release["reported"])
    assert supplement(None, row) == (row, {})
    row["day"] = "2022-07-15"
    pre = deepcopy(row)
    current, details = supplement(None, row)
    assert row == pre and current is not row
    assert current["shares"] == 667.551
    assert details["shares"]["source"] == release["source"]
    assert supplement(None, current) == (current, {})
    row["day"] = "2022-07-18"
    current, details = supplement(None, row)
    assert current["shares"] == 13351.02
    assert details["shares"]["split_factor"] == 20
    assert current["context"]["share_basis"] == "release_diluted"


def test_proxy_replace_only_and_no_live_or_pending():
    row = company(
        "NVDA.US", "2024-01-28", "2024-02-21", "2024-02-29", "annual_proxy", 2494
    )
    assert supplement(None, row)[0]["shares"] == 2490
    for key in ("pending_8k", "verified_live"):
        x = deepcopy(row)
        x["context"][key] = True
        assert supplement(None, x) == (x, {})
    row["context"]["share_basis"] = "quarter"
    assert supplement(None, row) == (row, {})
    row["context"]["share_basis"] = "annual_proxy"
    row["shares"] = 24940
    with pytest.raises(ValueError, match="share units"):
        supplement(None, row)


def test_matched_quarter_revenue_bridge_requires_both_columns():
    s, end = "GOOGL.US", "2021-12-31"
    annual, nine, _ = BRIDGES[s, end]
    short = "RevenueFromContractWithCustomerExcludingAssessedTax"

    def op(tag, r, i):
        return {tag: {r * 10**6}, "OperatingIncomeLoss": {i * 10**6}}

    q3 = {
        "accession": nine,
        "fp": "Q3",
        "form": "10-Q",
        "end": "2021-09-30",
        "filed": "2021-10-27",
        "cik": 1652044,
        "facts": {
            ("2021-01-01", "2021-09-30"): op(short, 182312, 56829),
            ("2020-01-01", "2020-09-30"): op(short, 125629, 25573),
        },
    }
    fy = {
        "accession": annual,
        "fp": "FY",
        "form": "10-K",
        "end": end,
        "filed": "2022-02-02",
        "cik": 1652044,
        "facts": {
            ("2021-01-01", end): op("Revenues", 257637, 78714),
            ("2020-01-01", "2020-12-31"): op("Revenues", 182527, 41224),
        },
    }
    new = {
        "end": "2022-03-31",
        "filed": "2022-04-27",
        "cik": 1652044,
        "fp": "Q1",
        "facts": {("2022-01-01", "2022-03-31"): op(short, 68011, 20094)},
    }
    history = History(q3, fy, new)
    row = company(s, "2022-09-30", "2022-10-26", "2022-10-31")
    row["qs"] = [
        row["qs"][0],
        {"end": "2022-06-30", "filed": "2022-07-27"},
        {"end": new["end"], "filed": new["filed"]},
    ]
    row["context"]["quarter_sources"] = deepcopy(row["qs"])
    old = deepcopy(history.docs)
    current, ev = supplement(history, row)
    assert history.docs == old and len(row["qs"]) == 3
    assert current["qs"][-1]["revenue"] == 75325
    assert current["qs"][-1]["prior_operating"] == 15651
    assert ev["quarters"][0]["filed"] == "2022-02-02"
    assert current["context"]["quarter_sources"][-1]["accession"] == annual
    q3["facts"]["2020-01-01", "2020-09-30"][short] = {125628000000}
    with pytest.raises(ValueError, match="disagree"):
        supplement(history, row)


@pytest.mark.parametrize(
    "symbol,end,filed,asof,proxy,expected",
    [
        ("AAPL.US", "2024-09-28", "2024-11-01", "2024-11-29", 15408.095, 15242.853),
        ("AVGO.US", "2024-11-03", "2024-12-20", "2024-12-31", 4778, 4828),
        ("VRT.US", "2024-12-31", "2025-02-21", "2025-02-28", 386.325058, 386.473586),
    ],
)
def test_share_scales_are_millions(symbol, end, filed, asof, proxy, expected):
    row = company(symbol, end, filed, asof, "annual_proxy", proxy)
    current, details = supplement(None, row)
    assert details["shares"]["previous"] == proxy
    assert current["shares"] == expected
    assert details["shares"]["reported"] < asof


def test_sandisk_carveout_is_visible_only_with_same_filing_and_reconciled_q2():
    def period(rev, income):
        return {"Revenues": {rev * 10**6}, "OperatingIncomeLoss": {income * 10**6}}

    doc = {
        "cik": 2023554,
        "accession": "0002023554-25-000004",
        "end": "2024-12-27",
        "filed": "2025-03-07",
        "facts": {
            ("2024-06-29", "2024-12-27"): period(3759, 486),
            ("2024-09-28", "2024-12-27"): period(1876, 195),
            ("2023-07-01", "2023-12-29"): period(3198, -732),
            ("2023-09-30", "2023-12-29"): period(1665, -245),
        },
    }
    h = History(doc)
    q = {
        "end": doc["end"],
        "filed": doc["filed"],
        "revenue": 1876,
        "operating": 195,
        "prior_revenue": 1665,
        "prior_operating": -245,
    }
    row = {
        "symbol": "SNDK.US",
        "day": doc["filed"],
        "qs": [q],
        "shares": None,
        "context": {"quarter_sources": [{"end": doc["end"]}]},
    }
    assert supplement(h, row) == (row, {})
    row["day"] = "2025-03-31"
    amended, details = supplement(h, row)
    q1 = amended["qs"][-1]
    assert (q1["end"], q1["revenue"], q1["operating"]) == ("2024-09-27", 1883, 291)
    assert (q1["prior_revenue"], q1["prior_operating"], q1["fcf"]) == (1533, -487, None)
    assert details["quarters"][0]["accession"] == doc["accession"]
    assert amended["shares"] is None
    assert supplement(h, amended) == (amended, {})
    q["operating"] = 194
    with pytest.raises(ValueError, match="Conflicting carve"):
        supplement(h, row)
