"""Guard issuer-specific mappings against cross-period and cross-issuer leakage."""

import json

import pytest

from harness.historical_valuation import ISSUERS, split_factor
from harness.issuer_history import (
    COHR,
    COSTS,
    INCOME,
    SALES,
    operating_facts,
    quarterly_facts,
)
from harness.sector_history import CFO, PRODUCTIVE, annual_records


def _row(value, **overrides):
    return {
        "accn": "0000107263-26-000036",
        "filed": "2026-11-02",
        "form": "10-Q",
        "fp": "Q3",
        "start": "2026-07-01",
        "end": "2026-09-30",
        "val": value,
        **overrides,
    }


def _usd(*rows):
    return {"units": {"USD": list(rows)}}


def _cache(path, cik, facts):
    data = {"cik": cik, "facts": {"us-gaap": facts}}
    (path / f"CIK{cik:010d}.json").write_text(json.dumps(data))


def test_reconstruct_operations_without_changing_raw_facts():
    facts = {tag: _usd(_row(v)) for tag, v in zip(COHR, (358754, 46330, 27218))}
    result = operating_facts("COHR.US", facts)
    assert INCOME not in facts
    assert result[INCOME]["units"]["USD"][0]["val"] == 377866
    assert operating_facts("MU.US", facts) == facts
    facts[INCOME] = _usd(_row(90))
    assert operating_facts("COHR.US", facts)[INCOME] == facts[INCOME]


@pytest.mark.parametrize(
    "difference",
    [
        {"accn": "amendment"},
        {"filed": "2026-11-03"},
        {"start": "2026-01-01"},
        {"val": None},
        {"form": "10-Q/A"},
    ],
)
def test_do_not_fill_incomplete_or_mixed_periods(difference):
    facts = {tag: _usd(_row(90)) for tag in COHR}
    facts[COHR[0]]["units"]["USD"][0].update(difference)
    assert not operating_facts("COHR.US", facts)[INCOME]["units"]["USD"]


def test_etn_sales_and_conflicts():
    facts = {
        tag: _usd(_row(v))
        for tag, v in zip((SALES[0], *COSTS), (8947, 5842, 238, 1278))
    }
    facts["Revenues"] = _usd(_row(0))
    result = operating_facts("ETN.US", facts)
    assert not result["Revenues"]["units"]["USD"]
    assert result[INCOME]["units"]["USD"][0]["val"] == 1589
    facts[COSTS[0]]["units"]["USD"].append(_row(5843))
    assert not operating_facts("ETN.US", facts)[INCOME]["units"]["USD"]


def test_cofiler_only_supplies_reviewed_williams_quarter(tmp_path):
    issuer = ISSUERS["WMB.US"]
    _cache(tmp_path, 107263, {})
    _cache(
        tmp_path,
        110019,
        {
            "Revenues": _usd(
                _row(3223),
                _row(100, accn="0000110019-26-000035"),
                _row(200, form="10-K"),
            )
        },
    )
    assert quarterly_facts(tmp_path, issuer, 107263)["Revenues"] == _usd(_row(3223))
    _cache(tmp_path, 107263, {"Revenues": _usd(_row(3300))})
    assert quarterly_facts(tmp_path, issuer, 107263)["Revenues"] == _usd(_row(3300))


def test_anet_annual_capex_and_stock_splits(tmp_path):
    date = {"start": "2025-01-01", "end": "2025-12-31", "form": "10-K", "fp": "FY"}
    _cache(
        tmp_path,
        1596532,
        {
            CFO: _usd(_row(4371.9, **date)),
            PRODUCTIVE: _usd(_row(119.5, **date)),
        },
    )
    (row,) = annual_records(tmp_path, "ANET.US")
    assert row["fcf"] == pytest.approx(4252.4)
    assert split_factor("ANET.US", "2021-11-17", "2024-12-04") == 16
    assert split_factor("ANET.US", "2021-11-18", "2024-12-03") == 1
    assert split_factor("AVGO.US", "2024-07-12", "2024-07-15") == 10


@pytest.mark.parametrize("symbol", ["TSM.US", "ASML.US"])
def test_foreign_filers_do_not_enter_usd_portfolio(symbol):
    assert ISSUERS[symbol]["exclude_facts"]


def test_micron_operating_cash_uses_continuing_operations(tmp_path):
    from harness.sector_history import CAPEX, CONTINUING

    date = {
        "start": "2015-09-04",
        "end": "2016-09-01",
        "filed": "2016-10-28",
        "form": "10-K",
        "fp": "FY",
        "accn": "0000723125-16-000269",
    }
    _cache(
        tmp_path,
        723125,
        {
            CONTINUING: _usd(_row(3168, **date)),
            CAPEX: _usd(_row(5817, **date)),
        },
    )
    (row,) = annual_records(tmp_path, "MU.US")
    assert row["fcf"] == -2649


def test_micron_2018_tag_change_needs_matching_direct_quarters():
    from harness.quarterly_history import _pair

    def entry(tag, sales, earnings):
        return {tag: {sales}, INCOME: {earnings}}

    q3 = {
        "accession": "0000723125-18-000065",
        "fp": "Q3",
        "cik": 723125,
        "end": "2018-05-31",
        "filed": "2018-06-25",
        "form": "10-Q",
        "facts": {
            ("2017-09-01", "2018-05-31"): entry("SalesRevenueNet", 21951, 10617),
            ("2016-09-02", "2017-06-01"): entry("SalesRevenueNet", 14184, 3366),
        },
    }
    fy = {
        "accession": "0000723125-18-000092",
        "fp": "FY",
        "cik": 723125,
        "end": "2018-08-30",
        "filed": "2018-10-15",
        "form": "10-K",
        "facts": {
            ("2017-09-01", "2018-08-30"): entry("Revenues", 30391, 14994),
            ("2016-09-02", "2017-08-31"): entry("Revenues", 20322, 5868),
            ("2018-06-01", "2018-08-30"): entry("Revenues", 8440, 4377),
            ("2017-06-02", "2017-08-31"): entry("Revenues", 6138, 2502),
        },
    }
    ends = {q3["end"]: q3}
    assert _pair(fy, ends, {})["revenue"] == 8440
    direct = fy["facts"]["2017-06-02", "2017-08-31"]
    direct[INCOME] = {2501}
    with pytest.raises(ValueError, match="差分冲突"):
        _pair(fy, ends, {})
    del direct[INCOME]
    with pytest.raises(ValueError, match="期间不匹配"):
        _pair(fy, ends, {})
