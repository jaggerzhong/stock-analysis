"""Signal time, missing data, research-only isolation and ex-issuer re-ranking."""

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from analysis.leading_signals import VARIANTS, select, snapshot, triggered
from harness.leading_backtest import attach, block_check, experiment, verify
from harness.leading_monitor import capture, describe, monitor

URL = "https://example.com/issuer"
DAY = "2023-05-31"


def guide(**extra):
    return {
        "symbol": "X.US",
        "day": "2023-05-24",
        "target": "FY2024Q2",
        "period": "quarter",
        "mid": 120,
        "last_actual": 100,
        "previous_same": None,
        "unit": "USDm",
        "url": URL,
        **extra,
    }


def order(**extra):
    return {
        "symbol": "X.US",
        "day": "2023-05-25",
        "end": "2023-04-30",
        "kind": "rpo",
        "value": 130,
        "prior": 100,
        "prior_url": URL,
        "url": URL,
        **extra,
    }


def client(**extra):
    data = order(
        customer="A.US",
        link_day="2023-01-01",
        link_url=URL,
        link_strength="medium",
    )
    del data["kind"]
    data.update(extra)
    return data


def row(s, fair, info=None, eligible=False):
    return {
        "day": DAY,
        "symbol": s,
        "price": 100,
        "new": fair,
        "old": fair,
        "growth": {
            "eligible": eligible,
            "cash_positive": True,
            "revenue_yoy": 0.5,
            "stage": "sustained",
        },
        "leading": info or snapshot([], DAY),
    }


def test_strict_cut_and_supersession():
    old = guide()
    assert not snapshot([old], old["day"])["families"]
    assert snapshot([old], DAY)["signals"] == ["outlook"]
    assert not snapshot([old], "2023-09-07")["signals"]
    for replacement in (
        guide(day="2023-05-26", mid=99),
        guide(day="2023-05-26", mid=None),
        guide(day="2023-05-26", kind="preliminary"),
    ):
        assert not snapshot([replacement, old], DAY)["families"]
    assert snapshot([old], DAY) == snapshot(
        [old, guide(day=DAY, mid=88), guide(day="2024-01-01")], DAY
    )
    assert not snapshot([guide(comparable=False)], DAY)["families"]
    with pytest.raises(ValueError, match="Conflicting"):
        snapshot([old, guide(mid=121)], DAY)


def test_new_guidance_is_not_a_raise_and_prior_evidence_required():
    rev = guide(previous_same=120, mid=126, previous_url=URL, previous_day="2023-04-24")
    assert snapshot([rev], DAY)["signals"] == ["raise"]
    for bad in [
        {"previous_day": DAY},
        {"previous_url": None},
        {"previous_same": 0},
        {"unit": "JPY"},
    ]:
        assert "guidance" in snapshot([{**rev, **bad}], DAY)["unknown"]
    assert not snapshot([guide(period="year")], DAY)["families"]
    preliminary = guide(kind="preliminary", target="FY2024Q1")
    assert (
        snapshot([guide(), preliminary], DAY)
        == snapshot([preliminary, guide()], DAY)
        == snapshot([guide()], DAY)
    )


def test_independent_channels_and_expiring_links():
    two = [client(), client(customer="B.US")]
    state = snapshot(two, DAY)
    assert triggered(state, "breadth") and not triggered(state, "two")
    assert not triggered(
        snapshot([*two[:1], client(customer="B.US", link_strength="low")], DAY),
        "breadth",
    )
    for invalid in [
        client(link_url=None),
        client(link_day=DAY),
        client(link_until=DAY),
        client(link_max_age_days=3),
        client(prior=0),
    ]:
        assert "capex" in snapshot([invalid], DAY)["unknown"]
    assert snapshot([client(link_until="2024-05-31")], DAY) == snapshot([client()], DAY)
    assert triggered(snapshot([*two, guide()], DAY), "two")
    # A subsequent weak print for the same customer overrides an older one.
    assert not snapshot([client(), client(day="2023-05-26", value=98)], DAY)["families"]


def test_order_stock_and_flow_stay_distinct():
    bookings = order(
        kind="bookings", basis="reported_yoy", value=None, prior=None, reported_yoy=0.31
    )
    stock = snapshot([order()], DAY)
    assert triggered(stock, "stock") and not triggered(stock, "bookings")
    both = snapshot([order(), bookings], DAY)
    assert triggered(both, "bookings") and not triggered(both, "two")
    assert not snapshot([order(prior=None)], DAY)["signals"]
    assert snapshot([order(value=0)], DAY)["unknown"] == ["capex", "guidance"]
    assert not snapshot([order(end="2022-05-01")], DAY)["families"]


def test_selector_preserves_value_and_isolates_ablations():
    base = [row("A", 200), row("B", 150), row("C", 100, eligible=True), row("D", 80)]
    for v in VARIANTS:
        assert select(base, v) == ["A", "C"]
    base[-1].update(leading=snapshot([guide(), order()], DAY), cape=1e8, ret=-1)
    assert select(base, "any") == select(base, "two") == ["A", "D"]
    assert select(base, "reserve") == select(base, "capex") == ["A", "C"]
    base[1]["leading"] = snapshot([guide()], DAY)
    assert select(base, "guidance") == ["A", "B"]
    assert select(base[:2], "any") == []


def test_exclusion_is_prior_to_ranking_and_later_labels_are_unused():
    rows = [row("A", 200), row("B", 150), row("C", 100), row("X.US", 80)]
    records = attach(rows, [guide()])
    days = [DAY, "2023-06-01", "2023-06-30"]
    tapes = {
        s: {d: (100, 100) for d in days}
        for s in ["A", "B", "C", "X.US", "QQQ.US", "SPY.US"]
    }
    _, full, _ = experiment(records, days[::2], tapes)
    assert full[0]["any"] == ["A", "X.US"]
    stats, ex, _ = experiment(records, days[::2], tapes, ("X.US",))
    assert ex[0]["any"] == ex[0]["growth"] == ["A", "B"]
    assert all(x["p05"] == x["p95"] == 0 for x in block_check(ex, 10))
    s = {"case": "independent", **stats[0]}
    with pytest.raises(ValueError, match="differs"):
        verify([s], {"portfolios": [{**s, "months": 25}]})


def test_close_monitor_does_not_refresh_on_render(tmp_path):
    path = tmp_path / "book.json"
    assert monitor(DAY, ["X.US"], path)["issue"]
    path.write_text(json.dumps([guide(), order()]))
    captured = monitor(DAY, ["X.US"], path)
    text = describe(captured)
    path.unlink()
    assert captured == capture([guide(), order()], DAY, ["X.US"])
    assert not captured["execution"] and not captured["rows"][0]["execution"]
    assert text == describe(captured) and "下一季" in "".join(text)


def test_real_next_quarter_outlook():
    path = Path(__file__).resolve().parents[3] / "references/guidance-observations.json"
    rows = [
        r for r in json.loads(path.read_bytes())["rows"] if r["symbol"] == "NVDA.US"
    ]
    day = date.fromisoformat("2023-05-24")
    assert not snapshot(rows, str(day))["families"]
    state = snapshot(rows, str(day + timedelta(days=1)))
    assert state["signals"] == ["outlook"]
    assert state["evidence"][0]["change"] == pytest.approx(11000 / 7192 - 1)


def test_year_over_year_does_not_read_future_actuals():
    source = guide(day="2022-08-01", target="FY2023Q3", last_actual=100)
    future = guide(day="2024-01-01", target="FY2023Q3", last_actual=500)
    assert triggered(snapshot([guide(), source, future], DAY), "seasonal")
    assert not triggered(snapshot([guide(), future], DAY), "seasonal")
    assert not triggered(
        snapshot([guide(), {**source, "last_actual": 119}], DAY), "seasonal"
    )
    q4 = guide(target="FY2024Q4")
    assert triggered(snapshot([q4, {**source, "target": "FY2024Q1"}], DAY), "seasonal")


def test_plans_only_are_not_deployments():
    from analysis.leading_signals import POLICY

    observations = [client(link_strength="low")]
    assert triggered(snapshot(observations, DAY), "capex")
    assert not triggered(
        snapshot(observations, DAY, {**POLICY, "confirmed_links_only": True}), "capex"
    )
