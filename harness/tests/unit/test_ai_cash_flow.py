from datetime import date, timedelta

import pytest

from analysis.ai_cash_flow import classify, quarterly_windows
from analysis.sector_models import estimate
from harness.sector_backtest import quality_study


def flow(cfo, capex, revenue=100):
    return {"cfo": cfo, "capex": capex, "fcf": cfo - capex, "revenue": revenue}


def test_capex_and_bonus_are_independent():
    prior = flow(40, 10)
    good = classify(flow(55, 40), prior, margin=0.10)
    assert good["state"] == "investment" and good["bonus"] == 1
    assert good["fcf_delta"] == good["cfo_delta"] - good["capex_delta"]
    weak = classify(flow(55, 54), prior, margin=0.10)
    assert weak["state"] == "investment" and weak["bonus"] == 0
    assert classify(flow(-5, 1), prior, margin=0.1)["state"] == "operating_deficit"
    assert classify(flow(36, 12), prior, margin=0.10)["state"] == "operating_decline"
    assert classify(flow(55, 54), None, margin=0.10)["bonus"] is None
    assert classify(flow(55, 20), {**prior, "fcf": 10}, margin=0.1)["bonus"] is None


def test_funding_gap_and_recent_quarter_warn():
    prior = flow(50, 20)
    result = classify(flow(60, 90), prior, margin=0.1)
    assert result["bonus"] == 0 and result["flags"]
    result = classify(
        flow(60, 35), prior, margin=0.1, quarter=flow(-1, 2), prior_quarter=flow(6, 3)
    )
    assert result["bonus"] == 0 and len(result["flags"]) == 2


def test_no_capex_addback_and_no_premium():
    quality = classify(flow(40, 39), flow(20, 12), margin=0.1)
    args = ("GOOGL.US", 5, 1, 7, [5] * 3, [6] * 3)
    old = estimate(*args)
    new = estimate(*args, quality=quality)
    assert old["band"] is None
    assert (
        new["cash_case"] == old["cash_case"]
        and new["earnings_case"] == old["earnings_case"]
    )
    assert new["band"] is not None
    assert estimate(*args, quality={**quality, "bonus": 1})["band"] == new["band"]
    assert not estimate("GOOGL.US", 5, -1, 7, [5] * 3, [6] * 3, quality=quality)["zone"]


def series(field, amount):
    end = date(2026, 9, 30)
    return {
        "field": field,
        "name": field + "(USD)",
        "values": [
            {
                "period": f"Q{(2 - i) % 4 + 1} {2026 + (2 - i) // 4}",
                "fp_end": str(
                    (end - timedelta(days=91 * i) - date(1970, 1, 1)).days * 86400
                ),
                "value": str(amount),
            }
            for i in range(8)
        ],
    }


def test_compare_named_quarters_and_reject_wrong_dates():
    sales = series("OperatingRevenue", 100)
    cfo = series("NetOperateCashFlow", 40)
    capex = series("CapEx", -30)
    cfo["values"].insert(7, {"period": "Q 2025", "value": "101"})
    args = ([sales], [cfo, capex], "Q3 2026", "USD")
    assert quarterly_windows(*args)["prior"]["fcf"] == 40
    capex["values"][-1]["fp_end"] = capex["values"][-2]["fp_end"]
    assert quarterly_windows(*args) is None


@pytest.mark.parametrize("fault", ["missing", "duplicate", "currency", "sign"])
def test_inconsistent_reports_not_scored(fault):
    sales = series("OperatingRevenue", 100)
    cfo = series("NetOperateCashFlow", 40)
    capex = series("CapEx", -30)
    rows = capex["values"]
    if fault == "duplicate":
        rows.append(rows[0])
    elif fault == "sign":
        rows[0]["value"] = "30"
    elif fault == "currency":
        sales["name"] = "Revenue(HKD)"
    else:
        rows.pop()
    assert quarterly_windows([sales], [cfo, capex], "Q3 2026", "USD") is None


def test_quality_validation_one_per_fiscal_year_and_common_names():
    def sample(day, symbol, end, cash):
        return {
            "symbol": symbol,
            "day": day,
            "fiscal_end": end,
            "returns": {"1": 0.2},
            "benchmark": {"1": 0.1},
            "cash_quality": {"current": flow(50, cash), "prior": flow(30, 10)},
        }

    record = sample("2020-02-28", "GOOGL.US", "2019-12-31", 10)
    panel = quality_study(
        [
            record,
            record,
            sample("2021-02-28", "GOOGL.US", "2020-12-31", 48),
            sample("2020-02-28", "MSFT.US", "2019-12-31", 10),
        ]
    )
    assert panel["total"] == 3
    assert all(
        s["common"] == ["GOOGL.US"] and s["same_names"]["n"] == 1
        for s in panel["samples"]
    )
