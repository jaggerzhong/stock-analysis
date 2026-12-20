"""Post-study sensitivity to removing one more issuer from the ex-SNDK pool."""

from analysis.v29_recovery import signals
from analysis.v29_selection import budget
from analysis.v210_recovery import calendars
from analysis.v211_selection import allocate
from harness.ab_turnover import simulate
from harness.v25_replay import END, align_stats
from harness.v210_replay import _orders


def omissions(restricted, tapes, panel):
    sessions = sorted(tapes["SPY.US"])
    idx = {d: i for i, d in enumerate(sessions)}
    results = []
    names = sorted({s for p in restricted for s in p["pool"]})
    if "SNDK.US" in names:
        raise ValueError("Expected ex-SNDK base pool")
    stops = [p["asof"] for p in restricted[1:]] + [END]
    for exclude in names:
        plans = []
        for p, stop in zip(restricted, stops):
            day = p["asof"]
            pool = [s for s in p["pool"] if s != exclude]
            rows = [r for r in p["updated"] if r["symbol"] != exclude]
            _, _, prior, risk = budget(rows, tapes, sessions, day)
            data = {"updated": rows, "new_risk": risk, "asof": day, "pool": pool}
            w = allocate(
                data,
                tapes,
                sessions,
                {s: panel[s][day] for s in pool},
                models=("v211",),
            )[0]
            args = (
                tapes,
                sessions,
                idx[p["entry"]],
                idx[stop],
                [s for s in pool if s not in risk["short"]],
            )
            events = signals(*args) if risk["defensive"] else []
            paths = calendars(*args, events)
            plans.append(
                {
                    "pool": pool,
                    "asof": day,
                    "entry": p["entry"],
                    "paths": paths,
                    "weights": {
                        "watchlist": dict.fromkeys(pool, 1 / len(pool)),
                        "v210": prior,
                        **w,
                    },
                }
            )
        stats = {}
        for rule, keys in (
            ("monthly", ("watchlist",)),
            ("confirmed", ("v210", "v211")),
        ):
            orders = _orders(plans, tapes, 0.0005, rule, {k: k for k in keys})
            m, _, daily = simulate(orders, END, tapes, 0.0005, models=keys)
            align_stats(m, daily, len(plans))
            stats.update(m)
        row = {"also_removed": exclude}
        for k, x in stats.items():
            row[k + "_cagr"] = x["cagr"]
            row[k + "_mdd"] = x["mdd"]
            if k != "watchlist":
                row[k + "_excess"] = x["cagr"] - stats["watchlist"]["cagr"]
                row[k + "_dd_gain"] = x["mdd"] - stats["watchlist"]["mdd"]
                row[k + "_pass"] = min(row[k + "_excess"], row[k + "_dd_gain"]) > 1e-10
        results.append(row)
    return results
