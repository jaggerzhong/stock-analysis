"""Guard the dated screen against cross-period and currency contamination."""

import pytest

from harness import industry_hindsight as study


def fact(**changes):
    return dict(
        {
            "fy": 2022,
            "start": "2021-07-01",
            "end": "2022-06-30",
            "filed": "2022-07-28",
            "accn": "early",
            "val": 1000000,
            "form": "10-K",
        },
        **changes,
    )


def records(*rows):
    return {"units": {"USD": list(rows)}}


def test_evidence_before_outcome(monkeypatch):
    assert study.screen("SMCI.US")["status"] == "selected"
    assert study.screen("BE.US")["status"] == "excluded"
    assert study.screen("SNDK.US")["status"] == "unavailable"
    assert study.screen("UNKNOWN.US")["status"] == "unavailable"
    monkeypatch.setitem(study.BASE, "SMCI.US", ("2022-11-30", "future", "file", 2022))
    assert study.screen("SMCI.US")["status"] == "unavailable"


def test_restatement_and_quarter_are_not_evidence():
    r = records(
        fact(val=9999999, filed="2022-12-01"),
        fact(val=12345, start="2022-04-01"),
        fact(),
    )
    c = records(fact(val=-2000000))
    data = {"Revenues": r, "NetCashProvidedByUsedInOperatingActivities": c}
    row = study.annual(data, 2022, "USD", "early")
    assert row["revenue"] == 1 and row["cfo"] == -2 and row["operating_income"] is None
    assert study.annual(data, 2022, "CNY", "early") is None
    assert study.annual(data, 2022, "USD", "other") is None


@pytest.mark.parametrize(
    "changes",
    [
        {"filed": "2022-11-30"},
        {"accn": "restated"},
        {"form": "10-Q"},
        {"end": "2022-06-29"},
    ],
)
def test_mismatched_or_late_cash_flow_fails_closed(changes):
    data = {
        "Revenues": records(fact()),
        "NetCashProvidedByUsedInOperatingActivities": records(fact(**changes)),
    }
    assert study.annual(data, 2022, "USD", "early") is None


def test_group_metrics_do_not_include_unknown_companies(monkeypatch, tmp_path):
    monkeypatch.setattr(
        study, "load_valuation_watchlist", lambda: ["MSFT.US", "SNDK.US"]
    )
    f = [
        fact(accn=study.BASE["MSFT.US"][1]),
        fact(
            fy=2025,
            start="2024-07-01",
            end="2025-06-30",
            filed="2025-07-30",
            val=8000000,
        ),
    ]
    monkeypatch.setattr(
        study,
        "read_facts",
        lambda *_: {
            "Revenues": records(*f),
            "NetCashProvidedByUsedInOperatingActivities": records(*f),
        },
    )
    report = study.study(tmp_path)
    assert report["summary"]["selected"]["median_cagr_pct"] == pytest.approx(100)
    assert report["summary"]["unavailable"]["paired"] == 0
    assert "SNDK.US" in study.render(report)
