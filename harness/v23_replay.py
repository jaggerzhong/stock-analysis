"""Replay the predeclared V2.3 panels against a fingerprinted V2.2 readout."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from analysis.forward_earnings import REF
from analysis.v22_operations import FOCUS
from analysis.v23_horizons import YEARS, G, fundamental, implied
from harness.v2_duration import stats
from harness.v2_history import History
from harness.v22_replay import run as replay_previous
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

MODELS = ("v20", "v21", "v22", "pe3", "pe5", "pe7", "d3", "d5", "d7", "close")


def read(p):
    return json.loads(p.read_bytes())


def locked_previous(source, inputs):
    lock = read(inputs / "v22-lock.json")
    with TemporaryDirectory() as tmp:
        prev = replay_previous(source, inputs, Path(tmp))
        if (
            prev["hashes"] != lock["files"]
            or sha(Path(tmp) / "results.json") != lock["prior_sha"]
        ):
            raise ValueError("Baseline, samples or historical outputs changed")
    return prev


def attach(model, close, target=None):
    return {
        "model": model,
        "close": close,
        "market": {str(n): implied(model, n, close) for n in YEARS},
        "author": {str(n): implied(model, n, target) for n in YEARS}
        if target is not None
        else None,
    }


def flat(row, model=None):
    result = {
        k: row[k]
        for k in (
            "symbol",
            "asof",
            "published",
            "topic",
            "url",
            "z_band",
            "z",
            "close",
            "v20",
            "v21",
            "v22",
            "fiscal",
            "v20_band",
            "v21_band",
            "v22_band",
        )
    }
    if (result["symbol"] in FOCUS) != (model is not None):
        raise ValueError("Do not silently replace a missing focus value")
    for n in YEARS:
        level = model["horizons"][str(n)] if model else None
        for key in ("pe", "d"):
            name = key + str(n)
            if level is None:
                value, band = row["v22"], row["v22_band"]
            elif key == "pe":
                value = round(level["pe_value"], 2)
                band = [round(r * level["pe_value"] / 7, 2) for r in (6, 7, 8)]
            else:
                band = [round(y, 2) for y in level["band"]]
                value = band[1]
            result[name] = value
            result[name + "_band"] = band
    if result["pe3"] != result["v22"]:
        raise ValueError("Three-year PE must match V2.2 exactly")
    return result


def score(rows):
    def unique(items, by):
        seen = {}
        for r in items:
            seen.setdefault((r["symbol"], str(r[by])), r)
        return list(seen.values())

    focus = [r for r in rows if r["symbol"] in FOCUS]
    groups = {
        "focus": focus,
        "unique": unique(focus, "z_band"),
        "quarter": unique(focus, "fiscal"),
        "focus_v20": [r for r in focus if r["v20"]],
        "all": rows,
        "all_v20": [r for r in rows if r["v20"]],
    }
    for sym in FOCUS:
        company = [r for r in focus if r["symbol"] == sym]
        groups[sym] = company
        groups[sym + "_unique"] = unique(company, "z_band")
    report = {}
    for group, items in groups.items():
        data = {}
        for k in MODELS:
            sub = [r for r in items if r[k] is not None]
            metrics = stats(sub, k)
            if sub:
                err = [abs(r[k] / r["z"] - 1) - abs(r["v22"] / r["z"] - 1) for r in sub]
                metrics.update(
                    better=sum(x < -1e-10 for x in err),
                    worse=sum(x > 1e-10 for x in err),
                )
                if k != "close":
                    metrics["overlap"] = sum(
                        r[k + "_band"][0] <= r["z_band"][1]
                        and r[k + "_band"][2] >= r["z_band"][0]
                        for r in sub
                    )
            data[k] = metrics
        report[group] = data
    return report


def followup(model, ledger, asof):
    """Post-event diagnostic. Fiscal Q2+Q3 were not filed by the July cutoff."""
    date = model["day"]
    upcoming = sorted(
        [
            r
            for r in ledger
            if r["symbol"] == model["symbol"] and date < r["filed"] < asof
        ],
        key=lambda r: r["end"],
    )
    if date != "2026-07-24" or len(upcoming) != 2:
        raise ValueError("Need exactly the next two filings")
    total = {
        k: sum(x[k] for x in upcoming) for k in ("cfo", "capex", "op", "sbc", "sales")
    }
    fcf = total["cfo"] - total["capex"]
    return {
        **total,
        "observed": fcf,
        "net_sbc": fcf - total["sbc"],
        "cash_margin": fcf / total["sales"],
        "naive": model["anchor"] * model["cash"]["fcf_margin"] / 2,
        "dates": [r["filed"] for r in upcoming],
        "prior_end": model["cash"]["quarters"][0]["end"],
    }


def check_latest(model, reference):
    if max(reference.get("revision", ""), reference["published"]) >= model["day"]:
        raise ValueError("No late evidence in earlier snapshots")
    if model["symbol"] == "BE.US":
        first = model["rows"][0]
        start = 2 * first["average_mw"] - first["capacity_mw"]
        return {
            "reference": reference,
            "availability_mw": [
                (start + t) * 0.5 * 0.82 for t in reference["end2027_mw"]
            ],
            "base_acceptance_mw": first["accepted_mw"],
        }
    if reference["years"] != [x["fy"] for x in model["rows"]]:
        raise ValueError("Unmatched forecast year")
    # Same terminal assumptions, explicit filing cash replaces the forecast only here.
    dcf = {}
    for n in YEARS:
        pv = model["horizons"][str(n)]["dcf"]["stub_pv"]
        rate = model["rate"]
        for i, r in enumerate(model["rows"][:n]):
            pv += reference["ufcf_incl_sbc"][i] / (1 + rate) ** r["end_time"]
        tv = (
            reference["op_incl_sbc"][n - 1]
            * 0.80
            * (1 + G)
            * (1 - G / model["roic"])
            / (rate - G)
        )
        pv += tv / (1 + rate) ** model["rows"][n - 1]["end_time"]
        dcf[str(n)] = (pv - model["cash"]["debt"]) / model["shares"]
    return {"reference": reference, "dcf": dcf}


def run(source, inputs, out):
    prev = locked_previous(source, inputs)
    history = History(source)
    ledger = read(REF / "v23-cash.json")
    prices = read(inputs / "closes.json")
    panels = {}
    diagnostics = {}
    after = {}
    for part, panel in prev["samples"].items():
        records = []
        for r in panel["rows"]:
            sym = r["symbol"]
            if r.get("excluded"):
                if sym != "LITE.US":
                    raise ValueError("Unexpected coverage change")
                continue
            model = None
            if sym in FOCUS:
                day = r["asof"]
                model = fundamental(history.inputs(sym, day), ledger)
                close = prices[sym][day]
                if close != r["close"]:
                    raise ValueError("Close differs from historical source")
                diagnostics[sym + "_" + day] = attach(model, close, r["z"])
                if day == "2026-07-24":
                    after[sym] = followup(model, ledger, "2026-12-18")
            records.append(flat(r, model))
        panels[part] = {
            "issues": panel["issues"],
            "source_rows": panel["total"],
            "scores": score(records),
            "rows": records,
        }
    if set(after) != set(FOCUS) or len(diagnostics) != 41:
        raise ValueError("Incomplete matching")
    checks = read(REF / "v23-crosschecks.json")
    current = {}
    for data in read(inputs / "latest.json"):
        symbol = data["symbol"]
        model = fundamental(data, ledger)
        current[symbol] = {
            **attach(model, prices[symbol][data["day"]]),
            "external": check_latest(model, checks[symbol]),
        }
    paths = [
        Path(__file__),
        REF.parent / "analysis/v23_horizons.py",
        REF / "v23-cash.json",
        REF / "v23-crosschecks.json",
        inputs / "v22-lock.json",
        inputs / "closes.json",
    ]
    result = {
        "version": "2.3",
        "primary": "d5",
        "execution": False,
        "eligible": False,
        "prior": sha(inputs / "v22-lock.json"),
        "hashes": {p.name: sha(p) for p in paths},
        "samples": panels,
        "diagnostics": diagnostics,
        "current": current,
        "followup": after,
    }
    write_json(out / "results.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "inputs", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    a = parser.parse_args()
    result = run(a.source, a.inputs, a.out)
    for name, panel in result["samples"].items():
        s = panel["scores"]["focus"]
        print(name, s["d5"]["n"], {k: round(s[k]["med"] * 100, 2) for k in MODELS[1:]})


if __name__ == "__main__":
    main()
