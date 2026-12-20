"""Quarter mapping, disclosure timing and matched forecast comparisons."""

import pytest

from harness import v26_outcomes as study


def reports():
    return [
        {"end": e, "filed": f, "source": e, "revenue": 100, "operating": -2}
        for e, f in (
            ("2022-12-31", "2023-02-01"),
            ("2023-03-31", "2023-05-01"),
            ("2023-06-30", "2023-08-01"),
            ("2023-09-30", "2023-11-01"),
        )
    ]


def label(rows, cutoff="2024-12-31"):
    return study._actual("2020-09-30", 3, "2020-12-31", rows, cutoff)


def test_fiscal_alignment_and_cutoff():
    assert label(reports(), "2023-10-31")["outcome"] == "pending"
    r = label(reports(), "2023-11-01")
    assert r["actual_op"] == -8 and r["actual_sales"] == 400
    assert r["actual_filed"][-1] == "2023-11-01"
    assert r["actual_ends"][0] == "2022-12-31"
    assert study._shift("2020-02-29", 12) == "2023-02-28"


@pytest.mark.parametrize(
    "change",
    [
        {"operating": None},
        {"revenue": 0},
        {"start": "2023-01-05"},
        {"end": "2023-05-31"},
        {"filed": "2025-01-01"},
    ],
)
def test_no_bridging_or_restating_bad_quarters(change):
    rows = reports()
    rows[1].update(change)
    assert label(rows)["outcome"] == "gap"
    assert label(reports() + [reports()[-1]])["outcome"] == "gap"


def test_same_target_counted_once_with_separate_horizon_and_flat_control(monkeypatch):
    class History:
        symbols = ("A", "B")
        months = ("2020-11-30", "2020-12-31", "2021-12-31")
        cache = None
        end = "2024-12-31"

        def price(self, s, d):
            return 15 if s == "A" else None

        def inputs(self, s, d):
            return {"qs": [{"end": "2020-09-30", "operating": -2, "revenue": 90}]}

    path = {
        "base_sales": 400,
        "upper_sales": 410,
        "base_margin": 0.1,
        "upper_margin": 0.12,
        "base_eps": 7,
    }
    monkeypatch.setattr(study, "first_reports", lambda *args: reports())
    monkeypatch.setattr(
        study,
        "ceiling",
        lambda *args: {"status": "ok", "horizons": {"3": path, "5": path}},
    )
    result = study.evaluate(History())
    short, long = result["summary"]["3"], result["summary"]["5"]
    assert len(result["rows"]) == 4
    assert short["n"] == short["duplicates"] == 1
    assert short["full_ttm"]["n"] == 0
    assert short["flat"]["op_mae_usdm"] == 0
    assert short["base"]["op_mae_usdm"] == 48
    assert result["rows"][0]["base_eps_proxy"] == 7
    assert long["pending"] == 2 and not long["n"]
