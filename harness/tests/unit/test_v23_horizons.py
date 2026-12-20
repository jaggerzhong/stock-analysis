"""Temporal visibility, score pairing and valuation mechanics."""

import json
from copy import deepcopy

import pytest

from analysis.forward_earnings import REF
from analysis.v22_operations import evaluate
from analysis.v23_horizons import YEARS, _dcf, cash_history, fundamental, implied
from harness.v23_replay import attach, check_latest, flat, score


def fixture(sym="BE.US"):
    ledger = json.loads((REF / "v23-cash.json").read_bytes())
    items = [x for x in ledger if x["symbol"] == sym][-4:][::-1]
    qs = [
        {
            "end": x["end"],
            "filed": x["filed"],
            "operating": x["op"],
            "revenue": x["sales"],
            "prior_revenue": x["sales"] * 0.65,
            "prior_operating": 0.5 * x["op"],
            "fcf": x["cfo"] - x["capex"],
        }
        for x in items
    ]
    ctx = {
        "dates": [items[0]["filed"]],
        "supply": True,
        "orders": True,
        "customer": True,
        "demand": True,
        "net_debt": 500,
        "next_sales": [1347.744, 1547.744],
        "backlog": 6000,
        "realized": 3052.256,
        "year_sales": [5163.064, 5363.064],
        "metrics": {},
    }
    if sym == "MRVL.US":
        ctx.update(
            next_sales=[3705, 4095],
            gross=[0.553, 0.563],
            metrics={"next_gaap_opex_usdm": 1126},
        )
    return {
        "symbol": sym,
        "day": "2026-12-18",
        "qs": qs,
        "shares": 324 if sym == "BE.US" else 922,
        "context": ctx,
    }, ledger


@pytest.mark.parametrize("sym", ["MRVL.US", "BE.US"])
def test_reproduction_and_no_label_leak(sym):
    data, ledger = fixture(sym)
    snap = deepcopy(data)
    model = fundamental(data, ledger)
    assert data == snap
    assert not model["eligible"] and not model["execution"]
    assert model["horizons"]["3"]["pe_value"] == pytest.approx(
        evaluate(data)["paths"]["base"]["value"]
    )
    data["context"].update(price=998, z_mid=1, cape=999)
    future = {
        **ledger[-1],
        "symbol": sym,
        "filed": data["day"],
        "end": data["qs"][0]["end"],
        "sbc": 1e6,
    }
    assert fundamental(data, [future, *reversed(ledger)]) == model
    first = attach(model, 90, 150)
    second = attach(model, 110, 175)
    assert first["model"] == second["model"] and first["market"] != second["market"]
    assert attach(model, 90, 5)["market"] == first["market"]


@pytest.mark.parametrize("n", YEARS)
def test_cash_and_inversion(n):
    data, ledger = fixture("MRVL.US")
    m = fundamental(data, ledger)
    result = m["horizons"][str(n)]
    dcf = result["dcf"]
    assert len(dcf["cashflows"]) == n
    assert dcf["cashflows"] == m["horizons"]["7"]["dcf"]["cashflows"][:n]
    assert dcf["ev"] == pytest.approx(
        dcf["terminal_pv"] + dcf["stub_pv"] + sum(x["pv"] for x in dcf["cashflows"])
    )
    assert dcf["value"] == (dcf["ev"] - 500) / 922
    assert result["band"][0] < dcf["value"] < result["band"][2]
    price = _dcf(m, n, growth=0.25)
    assert implied(m, n, price)["growth"] == pytest.approx(0.25)
    assert implied(m, n, price)["repriced"] == pytest.approx(price)
    assert implied(m, n, 1e7)["growth"] is None
    with pytest.raises(ValueError):
        implied(m, n, 0)
    m["rate"] = 0.03
    with pytest.raises(ValueError):
        _dcf(m, n)


def test_bloom_capacity_sbc_and_timing():
    data, ledger = fixture()
    m = fundamental(data, ledger)
    assert max(r["capacity_mw"] for r in m["rows"]) <= 5000
    assert all(r["accepted_mw"] <= r["available_mw"] for r in m["rows"])
    assert m["cash"]["fcf"] == pytest.approx(436.704)
    assert m["cash"]["owner_proxy"] == pytest.approx(436.704 - 200.454 + 16)
    q = next(x for x in ledger if x["end"] == "2026-09-30")
    q["sbc"] += 100
    changed = fundamental(data, ledger)
    assert changed["horizons"]["5"]["band"][1] < m["horizons"]["5"]["band"][1]
    assert changed["horizons"]["5"]["pe_value"] == m["horizons"]["5"]["pe_value"]
    with pytest.raises(ValueError):
        check_latest(m, {"published": m["day"]})


@pytest.mark.parametrize(
    "bad", ["late", "duplicate", "disagree", "missing", "nan", "decline"]
)
def test_fail_closed(bad):
    data, ledger = fixture()
    q = next(x for x in ledger if x["end"] == "2026-09-30")
    if bad == "late":
        q["filed"] = data["day"]
    elif bad == "duplicate":
        ledger.append(q)
    elif bad == "disagree":
        q["cfo"] += 1
    elif bad == "nan":
        q["sbc"] = float("nan")
    elif bad == "decline":
        data["qs"][0]["prior_revenue"] = 1e6
    else:
        ledger.remove(q)
    with pytest.raises(ValueError):
        cash_history(data, ledger)


def test_cohorts_never_zero_fill():
    data, ledger = fixture()
    m = fundamental(data, ledger)
    mid = round(m["horizons"]["3"]["pe_value"], 2)
    r = {
        "symbol": data["symbol"],
        "asof": data["day"],
        "published": data["day"],
        "url": "",
        "topic": "1",
        "fiscal": "2026-09-30",
        "v20": None,
        "v21": 63,
        "v22": mid,
        "close": 90,
        "z": 120,
        "z_band": [100, 140],
        "v20_band": None,
        "v21_band": [54, 63, 72],
        "v22_band": [mid - 10, mid, mid + 10],
    }
    with pytest.raises(ValueError):
        flat(r)
    f = flat(r, m)
    scores = score([f, f])
    assert scores["focus"]["v20"]["n"] == 0
    assert scores["focus"]["d5"]["n"] == 2
    assert scores["unique"]["d5"]["n"] == 1
    assert scores["quarter"]["d5"]["n"] == 1
