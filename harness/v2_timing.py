"""Daily signal audit. This does not rebalance the portfolio or change the model."""

import argparse
from pathlib import Path

from analysis.forward_earnings import project
from analysis.v2_model import evaluate
from harness.historical_valuation import read_series, split_factor, validate_adjustment
from harness.v2_history import History
from harness.v2_weekly import SPY, label, locate
from harness.valuation_experiment import table


def decision(s, day, entry, raw, inputs, prior):
    if (s, day) != (inputs["symbol"], inputs["day"]):
        raise ValueError("Mismatched point-in-time inputs")
    close = raw[day][1]
    start = raw[entry][0] * split_factor(s, day, entry)
    result = {
        "symbol": s,
        "day": day,
        "entry": entry,
        "close": close,
        "open_in_signal_units": start,
        "execution": False,
    }
    for name, fn, zone in (("v1", project, "stress"), ("v2", evaluate, "buy")):
        data = prior if name == "v1" else inputs
        model = fn(s, day, data["qs"], data["shares"], data["context"])
        if model["execution"] is not False:
            raise ValueError("Research only")
        inside = locate(close, model[zone]) == "inside"
        both = inside and locate(start, model[zone]) == "inside"
        ok = model["alert"] and model["eligible"]
        for k, v in {
            "alert": model["alert"],
            "eligible_alert": ok,
            "band": model["band"],
            "buy": model[zone],
            "close_inside": inside,
            "both_inside": both,
            "qualifies": both and ok,
            "why": model.get("reasons", model.get("reason")),
        }.items():
            result[f"{name}_{k}"] = v
    return result


def run(source, symbol, out):
    h = History(source)
    tapes = {s: read_series(h.cache, s, "forward", h.end) for s in [SPY, symbol]}
    sessions = sorted(tapes[SPY])
    raw = read_series(h.cache, symbol, "none", h.end)
    validate_adjustment(symbol, tapes[symbol], raw)
    daily = []
    for day, entry in zip(sessions, sessions[1:]):  # noqa: RUF007 - Python 3.9
        if day not in raw or entry not in raw:
            continue
        daily.append(
            decision(
                symbol,
                day,
                entry,
                raw,
                h.inputs(symbol, day),
                h.inputs(symbol, day, v1=True),
            )
        )
    if not daily:
        raise ValueError("No covered sessions")
    first = []
    for name in ("v1", "v2"):
        for event in (
            "alert",
            "eligible_alert",
            "close_inside",
            "both_inside",
            "qualifies",
        ):
            matched = [r for r in daily if r[f"{name}_{event}"]]
            record = {
                "symbol": symbol,
                "model": name,
                "event": event,
                "days": len(matched),
            }
            if matched:
                x = matched[0]
                record.update(x)
                for m in (1, 3, 6):
                    later = label(tapes, sessions, symbol, x["entry"], m)
                    record.update({f"{m}m_{k}": v for k, v in later.items()})
            first.append(record)
    out.mkdir(parents=True, exist_ok=False)
    table(out / "daily.csv", daily)
    table(out / "first.csv", first)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, required=True)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    run(args.source, args.symbol, args.out)


if __name__ == "__main__":
    main()
