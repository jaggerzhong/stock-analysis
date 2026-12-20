"""Forecast vintages cannot be rewritten by a later filing or a target change."""

from copy import deepcopy
from datetime import date, timedelta

import pytest

from analysis.v211_forecasts import analyst, track
from harness.v211_metrics import skill


def series():
    rows = []
    for i in range(7):
        end = date(2020, 3, 31) + timedelta(days=91 * i)
        rows.append(
            {
                "end": str(end),
                "filed": str(end + timedelta(days=30)),
                "revenue": 100,
                "operating": 10,
                "prior_revenue": 100,
                "prior_operating": 10,
            }
        )
    rows[4].update(revenue=120, operating=24)
    return [
        (
            str(date.fromisoformat(rows[i]["filed"]) + timedelta(days=3)),
            False,
            deepcopy(rows[i - 3 : i + 1][::-1]),
        )
        for i in range(3, 7)
    ]


def test_actuals_settle_prior_forecasts_on_same_seasonal_anchor():
    data = series()
    panel, events = track("X", data)
    a, b, c = (panel[v[0]] for v in data[:3])
    assert a["prior_op"] is None
    assert b["prior_op"] == 10
    assert b["new_op"] == pytest.approx(110 * 0.125)
    assert b["revision"] == pytest.approx(0.0375)
    assert events[1]["prior_op"] == 10 and events[1]["anchor"] == b["anchor"]
    assert events[1]["forecast_op"] == b["new_op"]
    assert b["delivery"] == pytest.approx(0.1 / 3)
    assert c["count"] == 2
    assert skill(events)["n"] == 2
    with pytest.raises(ValueError):
        skill(events + events)


def test_filing_restatement_does_not_alter_a_closed_forecast():
    data = series()
    panel, closed = track("X", data)
    d, _, q = data[1]
    extra = str(date.fromisoformat(d) + timedelta(days=20))
    changed = deepcopy(q)
    changed[0]["operating"] = -100
    more, events = track("X", data[:2] + [(extra, False, changed)] + data[2:])
    assert more[extra] == panel[d]
    assert closed == events
    data[-1][2][0]["operating"] = 1e6
    again, events = track("X", data)
    assert all(panel[x[0]] == again[x[0]] for x in data[:-1])
    assert events[:-1] == closed[:-1]


def test_different_anchor_or_missing_quarter_blocks_update():
    data = series()
    data[1][2][-1]["revenue"] = 200
    panel, _ = track("X", data)
    assert panel[data[1][0]]["revision"] is None
    panel, ev = track("X", [data[0], *data[2:]])
    assert panel[data[2][0]]["prior_op"] is None
    assert len(ev) == 1


def test_missing_comparator_does_not_remove_actual_loss():
    data = series()
    data[1][2][0].update(prior_revenue=None, operating=-100)
    panel, events = track("X", data)
    assert panel[data[1][0]] == {}
    assert events[0]["actual_op"] == -100
    assert events[0]["op_error"] == -1.1


def test_no_same_day_or_out_of_order_inputs():
    data = series()
    with pytest.raises(ValueError):
        track("X", data + data)
    data[1][2][0]["filed"] = data[1][0]
    with pytest.raises(ValueError):
        track("X", data)


def test_pending_and_late_filings_cannot_start_forecasts():
    d, _, q = series()[0]
    stale = str(date.fromisoformat(q[0]["end"]) + timedelta(days=80))
    assert track("X", [(d, True, q), (stale, False, q)]) == ({d: {}, stale: {}}, [])


@pytest.mark.parametrize(
    "day,entry,eligible",
    [
        ("2023-01-05", "2023-01-06", False),
        ("2023-01-26", "2023-01-27", True),
        ("2023-01-27", "2023-01-28", False),
        ("2023-01-26", "2023-01-30", False),
    ],
)
def test_analyst_publication_freshness_and_preannouncement_execution(
    day, entry, eligible
):
    r = {
        "symbol": "X",
        "published": "2023-01-05",
        "release": "2023-01-30",
        "revision": 0,
        "url": "example",
    }
    assert ("eps" in analyst([r], "X", day, entry)) == eligible
    assert not analyst([r], "Y", day, entry)
    if eligible:
        with pytest.raises(ValueError):
            analyst([r, r], "X", day, entry)
    with pytest.raises(ValueError):
        analyst([r], "X", day, day)


def test_new_sources_are_dated_and_have_the_right_release():
    import json

    from analysis.v25_delivery import days
    from harness.v28_replay import REF

    calendar = json.loads((REF / "v2-earnings.json").read_bytes())
    records = json.loads((REF / "v211-revisions.json").read_bytes())
    assert len(records) == len({(r["symbol"], r["release"]) for r in records}) == 24
    for row in records:
        assert row["release"] in calendar[row["symbol"]]
        assert row["url"].startswith("https://")
        assert 0 < days(row["release"], row["published"]) <= 14
        assert row["note"]
