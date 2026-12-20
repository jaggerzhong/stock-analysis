"""Post-hoc checks kept separate from the predeclared V2.4 study."""

import argparse
from pathlib import Path
from statistics import mean

from analysis.v2_model import evaluate
from analysis.v24_surprise import START, THRESHOLD, days, features, tilt
from harness.ab_turnover import simulate
from harness.v2_backtest import _csv, _validate_inputs, plans_for_case
from harness.v2_history import History
from harness.v24_replay import FEE, WINDOWS, auc, holding, performance, read, validate
from harness.valuation_experiment import sha
from harness.valuation_history import write_json


def selection(items):
    selected = [r for r in items if r["status"] == "matched"]
    results = {"n": len(selected), "hits": sum(x["gap"] > THRESHOLD for x in selected)}
    results["precision"] = results["hits"] / len(selected) if selected else None
    results["windows"] = {
        str(n): performance(
            [r["holding"][str(n)] for r in items if r["holding"][str(n)]]
        )
        for n in WINDOWS
    }
    return results


def split(items):
    return {
        key: selection(
            [
                x
                for x in items
                if x["old_alert"] and (flag is None or flag == x["risk_ok"])
            ]
        )
        for key, flag in (("old", None), ("kept", True), ("blocked", False))
    }


def issuer_control(train, test):
    # Fit company intercepts using only earlier results and one year of prior mass.
    if any(r["filed_target"] >= START for r in train):
        raise ValueError("Training label leak")
    base = mean(row["gap"] > THRESHOLD for row in train)
    sample = [x for x in test if x["status"] == "matched"]
    lookup = {}
    for sym in sorted({r["symbol"] for r in test}):
        past = [r["gap"] > THRESHOLD for r in train if r["symbol"] == sym]
        lookup[sym] = (sum(past) + 4 * base) / (len(past) + 4)
    compare = [{**r, "prior": lookup[r["symbol"]]} for r in sample]
    # Exploratory majority rule. Names were fixed before opening test outcomes.
    picks = [r for r in test if lookup[r["symbol"]] > 0.5]
    scores = {}
    for year in ("2025", "2026"):
        period = [r for r in compare if r["day"].startswith(year)]
        scores[year] = {
            "auc": auc(period, "prior"),
            "stats": selection([r for r in period if r["prior"] > 0.5]),
        }
    return {
        "by_symbol": lookup,
        "picked": selection(picks),
        "guarded": selection([r for r in picks if r["risk_ok"]]),
        "years": scores,
        "without_leaders": auc(
            [
                r
                for r in compare
                if r["symbol"] not in ("SNDK.US", "NVDA.US", "SMCI.US")
            ],
            "prior",
        ),
        "auc": auc(compare, "prior"),
        "brier": mean((x["prior"] - (x["gap"] > THRESHOLD)) ** 2 for x in compare),
    }


def run(source, inputs, out):
    validate(inputs)
    m = read(out / "results.json")
    history = History(source)
    _, raw, tapes = _validate_inputs(source)
    sessions = sorted(tapes["SPY.US"])
    signals, flags = {}, {}
    take = set()
    early = []
    for d in history.months:
        if d >= START or d == history.months[-1]:
            continue
        ix = sessions.index(d)
        signals[d] = {}
        flags[d] = {}
        for s in sorted(history.symbols):
            price = history.price(s, d)
            if price is None:
                continue
            data = history.inputs(s, d)
            old = evaluate(**data)
            signals[d][s] = {**old, "price": price}
            f = features(data, old, tapes, sessions[ix - 63 : ix + 1])
            if not f:
                continue
            # No probabilities, labels, weights or parameters learned from later periods.
            ok = f["vol"] <= 0.60 and f["peak_gap"] >= -0.20 and f["rs21"] <= 0.20
            flags[d][s] = {"vol": f["vol"], "risk_ok": ok}
            if days(d, f["end"]) > 75 or (s, f["end"]) in take:
                continue
            take.add((s, f["end"]))
            entry = ix + 1
            path = {
                str(n): holding(tapes[s], sessions, entry, n)
                if sessions[entry + n - 1] < START
                else None
                for n in WINDOWS
            }
            early.append(
                {**f, "status": "historical_price_only", "risk_ok": ok, "holding": path}
            )
    # Last pre-test decision at November close. Liquidate before January 2025.
    dates = sorted(signals)
    end = dates[-1]
    rows = [r for r in _csv(source / "portfolio/full_monthly.csv") if r["asof"] < end]
    plans = plans_for_case(rows, {d: signals[d] for d in dates[:-1]}, raw, sessions, [])
    for p in plans:
        w = p["weights"]
        w["risk"] = tilt(w["v2"], flags[p["asof"]], "risk")
    portfolio, _, _ = simulate(
        plans, end, tapes, FEE, 1, models=("watchlist", "v2", "risk")
    )
    rows = m["holdout"]
    risk_scores = {}
    for flag in ("old_alert", "full_flag", "guarded", "risk_ok"):
        subset = [x for x in rows if x[flag] and x["status"] == "matched"]
        risk_scores[flag] = {}
        for key, beat in (("beat", True), ("miss", False)):
            risk_scores[flag][key] = selection(
                [x for x in subset if (x["gap"] > THRESHOLD) == beat]
            )
    result = {
        "source": sha(out / "results.json"),
        "test_split": split(rows),
        "earlier_split": split(early),
        "early_portfolio": portfolio,
        "early_rows": early,
        "issuer_only": issuer_control(m["train"], rows),
        "beat_split": risk_scores,
    }
    write_json(out / "diagnostic.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "inputs", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    x = run(args.source, args.inputs, args.out)
    print([(k, v["cagr"], v["mdd"]) for k, v in x["early_portfolio"].items()])
    for group in ("test_split", "earlier_split"):
        for k, xs in x[group].items():
            print(group, k, xs["n"], xs["hits"], xs["windows"]["63"])


if __name__ == "__main__":
    main()
