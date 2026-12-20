"""Offline first-vintage four-quarter forecasts. Outcomes never enter selection.

Run against the same frozen source as v2_backtest. The main comparison
requires all three forecasts at the very same monthly observation. The
larger V2-vs-TTM comparison is reported separately.
"""

import argparse
from collections import Counter
from pathlib import Path
from statistics import mean, median

from analysis.forward_earnings import age, numeric, project
from analysis.v2_model import evaluate
from harness.forward_backtest import FOCUS, usd_millions
from harness.forward_inputs import book
from harness.inflection_backtest import shift, window
from harness.quarterly_history import _filings
from harness.v2_backtest import CASES, _validate_inputs
from harness.v2_history import History
from harness.valuation_experiment import sha, table
from harness.valuation_history import write_json

MODELS = ("ttm", "v1", "v2")


def origins(h, s):
    """Keep one decision per quarter even when a forecast could not be made."""
    seen = set()
    for day in h.months[:-1]:
        if h.price(s, day) is None:
            continue
        data = h.inputs(s, day)
        qs = data["qs"]
        if not qs or qs[0]["end"] in seen:
            continue
        end = qs[0]["end"]
        seen.add(end)
        row = {
            "symbol": s,
            "day": day,
            "end": end,
            "filed": qs[0]["filed"],
            "quarter_count": len(qs),
            "ttm_sales": None,
            "ttm_op": None,
        }
        if len(qs) == 4:
            for label, k in (("sales", "revenue"), ("op", "operating")):
                if all(numeric(q[k]) for q in qs):
                    row["ttm_" + label] = sum(q[k] for q in qs)
        prior = h.inputs(s, day, v1=True)
        v1 = project(s, day, prior["qs"], prior["shares"], prior["context"])
        v2 = evaluate(**data)
        for name, result in (("v1", v1), ("v2", v2)):
            row[name + "_sales"] = result.get("first_sales")
            row[name + "_op"] = result.get("first_op")
            row[name + "_valued"] = bool(result.get("band"))
        row.update(state=v2["state"], alert=v2["alert"], eligible=v2["eligible"])
        yield row


def first_reports(cache, symbol, cutoff):
    """Use the first public vintage per end, never substitute later restatements."""
    docs = _filings(cache, symbol)
    seen = {}
    for i, doc in enumerate(docs):
        end = doc["end"]
        if doc["filed"] > cutoff or end in seen:
            continue
        row = {"end": end, "filed": doc["filed"], "source": doc["accession"]}
        # Keep missing first reports as gaps. A later amendment cannot fill them.
        qs = window(symbol, shift(doc["filed"], 1), docs[: i + 1])
        if (
            qs
            and qs[0]["accession"] == doc["accession"]
            and not doc["form"].endswith("/A")
        ):
            q = usd_millions(qs[0])
            row.update(start=q["start"], revenue=q["revenue"], operating=q["operating"])
        seen[end] = row
    if symbol in FOCUS:
        for q in sorted(book(symbol, "inflection"), key=lambda x: x["filed"]):
            end = q["end"]
            if q["filed"] > cutoff or end in seen and seen[end]["filed"] < q["filed"]:
                continue
            seen[end] = {
                k: q[k] for k in ("end", "filed", "source", "revenue", "operating")
            }
    return [seen[k] for k in sorted(seen)]


def label(row, reports, cutoff):
    """Only fully reported future fiscal quarters whose ends were still ahead."""
    d, prev = row["day"], row["end"]
    future = [q for q in reports if q["end"] > prev and q["filed"] <= cutoff][:4]
    for q in future:
        if q["end"] <= d or q["filed"] <= d:
            return {"outcome": "already_ended"}
        if not (
            80 <= age(q["end"], prev) <= 102
            and prev < q["end"] < q["filed"]
            and (not q.get("start") or age(q["start"], prev) == 1)
            and numeric(q.get("revenue"))
            and q["revenue"] > 0
            and numeric(q.get("operating"))
        ):
            return {"outcome": "gap"}
        prev = q["end"]
    if len(future) != 4:
        return {"outcome": "pending" if age(cutoff, row["end"]) < 455 else "gap"}
    return {
        "outcome": "reported",
        "actual_sales": sum(q["revenue"] for q in future),
        "actual_op": sum(q["operating"] for q in future),
        "actual_ends": [q["end"] for q in future],
        "actual_filed": [q["filed"] for q in future],
        "actual_sources": [q["source"] for q in future],
    }


def matched(row, models):
    return row["outcome"] == "reported" and all(
        numeric(row.get(m + "_" + k)) for m in models for k in ("sales", "op")
    )


def score(rows, model):
    sales = [r[model + "_sales"] - r["actual_sales"] for r in rows]
    profit = [r[model + "_op"] - r["actual_op"] for r in rows]
    sales_ape = [abs(x) / r["actual_sales"] for x, r in zip(sales, rows)]
    op_rate = [abs(x) / r["actual_sales"] for x, r in zip(profit, rows)]
    return {
        "model": model,
        "n": len(rows),
        "companies": len({r["symbol"] for r in rows}),
        "sales_mdape": median(sales_ape),
        "sales_mape": mean(sales_ape),
        "sales_wape": sum(map(abs, sales)) / sum(r["actual_sales"] for r in rows),
        "sales_mae_usdm": mean(map(abs, sales)),
        "op_mae_usdm": mean(map(abs, profit)),
        "op_median_ae_usdm": median(map(abs, profit)),
        "op_median_ae_over_sales": median(op_rate),
        "op_mean_ae_over_sales": mean(op_rate),
        "sales_low": sum(x < 0 for x in sales),
        "op_low": sum(x < 0 for x in profit),
        "nonpositive_actual_op": sum(r["actual_op"] <= 0 for r in rows),
    }


def summaries(rows):
    for group, models in (("paired", MODELS), ("v2_vs_ttm", ("ttm", "v2"))):
        paired = [r for r in rows if matched(r, models)]
        samples = {
            case: [r for r in paired if r["symbol"] not in drop]
            for case, drop in CASES.items()
        }
        samples["priced"] = [
            r
            for r in paired
            if r["v2_valued"] and ("v1" not in models or r["v1_valued"])
        ]
        samples["alert"] = [r for r in paired if r["alert"]]
        samples["eligible"] = [r for r in paired if r["eligible"]]
        for s in sorted({r["symbol"] for r in paired}):
            samples[s] = [r for r in paired if r["symbol"] == s]
        for case, sample in samples.items():
            if sample:
                for model in models:
                    yield {"group": group, "case": case, **score(sample, model)}


def run(source, out):
    source, out = Path(source), Path(out)
    _validate_inputs(source)
    history = History(source)
    rows = []
    for s in sorted(history.symbols):
        forecasts = list(origins(history, s))
        actual = first_reports(history.cache, s, history.end)
        for row in forecasts:
            row.update(label(row, actual, history.end))
            row["paired"] = matched(row, MODELS)
            rows.append(row)
    summary = list(summaries(rows))
    out.mkdir(parents=True, exist_ok=False)
    table(out / "forecasts.csv", rows)
    table(out / "summary.csv", summary)
    write_json(
        out / "results.json",
        {
            "cutoff": history.end,
            "source": sha(source / "study/results.json"),
            "origins": len(rows),
            "status": dict(Counter(r["outcome"] for r in rows)),
            "summary": summary,
            "outputs": {p.name: sha(p) for p in sorted(out.glob("*.csv"))},
        },
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    for x in run(args.source, args.out):
        if x["case"] == "full":
            print(
                x["group"],
                x["model"],
                x["n"],
                x["companies"],
                f"{x['sales_mdape']:.2%}",
                f"{x['op_mae_usdm']:.2f}",
                f"{x['op_median_ae_over_sales']:.2%}",
            )
