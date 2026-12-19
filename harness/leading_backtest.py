"""Paired tests of leading evidence on frozen monthly watchlist inputs."""

import argparse
from collections import Counter
from functools import partial
from math import prod
from pathlib import Path
from random import Random

from analysis.growth_regime import RULES
from analysis.leading_signals import POLICY, VARIANTS, select, snapshot, triggered
from harness.growth_backtest import (
    COMMON,
    FREE,
    candidate_outcomes,
    event_stats,
    events,
    observed,
)
from harness.leading_monitor import build, group
from harness.quarterly_history import quarterly_panel
from harness.valuation_experiment import portfolios, read, sha, table, validated_prices
from harness.valuation_history import write_json
from watchlist_utils import load_watchlist


def attach(records, book, policy=POLICY):
    data = group(book)
    return [
        {**r, "leading": snapshot(data[r["symbol"]], r["day"], policy)} for r in records
    ]


def experiment(
    records, months, tapes, drop=(), common=False, fee=RULES["fee"], delay=1
):
    selectors = {
        **(COMMON if common else FREE),
        **{v: partial(select, variant=v) for v in VARIANTS},
    }
    summary, holdings, nav = portfolios(
        months,
        records,
        tapes,
        fee,
        drop,
        delay,
        selectors=selectors,
        eligible=None if common else lambda r: bool(r["new"]),
    )
    for item in summary:
        model = item["model"]
        if model in selectors:
            changed = [p for p in holdings if p["growth"] != p[model]]
            item.update(
                changed=len(changed),
                better=sum(p[model + "_return"] > p["growth_return"] for p in changed),
                worse=sum(p[model + "_return"] < p["growth_return"] for p in changed),
            )
    return summary, holdings, nav


def block_check(holdings, repeats=1500):
    """Paired circular 12-month blocks preserve within-block serial dependence."""
    n = len(holdings)
    rng = Random(20230524)
    models = ["growth", *VARIANTS]
    blocks = {
        m: [
            prod(1 + holdings[(start + i) % n][m + "_return"] for i in range(12))
            for start in range(n)
        ]
        for m in models
    }
    samples = {m: [] for m in VARIANTS}
    for _ in range(repeats):
        starts = [rng.randrange(n) for _ in range((n + 11) // 12)]
        gains = {
            m: prod(blocks[m][s] for s in starts) ** (1 / len(starts)) for m in models
        }
        for m in VARIANTS:
            samples[m].append(gains[m] - gains["growth"])
    return [
        {
            "model": m,
            "p05": sorted(s)[int(0.05 * repeats)],
            "p95": sorted(s)[int(0.95 * repeats)],
            "fraction_positive": sum(x > 1e-12 for x in s) / repeats,
        }
        for m, s in samples.items()
    ]


def diagnostics(records, months, tapes, holdings, focus):
    """Twelve-month returns are joined after the replay. Outside-pool alerts count too."""
    labeled = candidate_outcomes(records, months, tapes, holdings, RULES["fee"])
    states = {(r["symbol"], r["day"]): r["leading"] for r in records}
    for x in labeled:
        state = states[x["symbol"], x["asof"]]
        x.update(
            families=state["families"],
            unknown=state["unknown"],
            signals=state["signals"],
            evidence=state["evidence"],
        )
    scores = []
    cases = []
    for v in ("growth", *VARIANTS):
        if v == "reserve":
            continue  # this only changes priority, it is not a different alert
        selected = [
            {**x, "quarterly_eligible": x["eligible"], "eligible": True}
            for x in labeled
            if (
                x["eligible"]
                if v == "growth"
                else triggered(states[x["symbol"], x["asof"]], v)
            )
        ]
        mature = events(selected)
        cases.extend(
            {"model": v, **x, "eligible": x["quarterly_eligible"], "alert_hit": True}
            for x in mature
        )
        for ex in [False, True]:
            pool = [x for x in mature if not ex or x["symbol"] != focus]
            scores.append(
                {"model": v, "exclude": focus if ex else "", **event_stats(pool)}
            )
    return labeled, scores, cases


def summary_focus(holdings, focus, start, end):
    segment = [p for p in holdings if start <= p["entry"] <= end]
    rows = []
    for model in ("new", "growth", *VARIANTS):
        used = [p for p in segment if focus in p[model]]
        rows.append(
            {
                "model": model,
                "start": start,
                "end": end,
                "first_entry": used[0]["entry"] if used else None,
                "months_held": len(used),
                "entries": [p["entry"] for p in used],
                "basket_return": prod(1 + p[model + "_return"] for p in segment) - 1
                if segment
                else None,
            }
        )
    return rows


def coverage(panel, records):
    for item in panel["coverage"]:
        sym = item["symbol"]
        rows = [x for x in records if x["symbol"] == sym]
        counts = Counter()
        for r in rows:
            for e in {e["signal"] for e in r["leading"]["evidence"]}:
                counts[e] += 1
        yield {
            "symbol": sym,
            "months": len(rows),
            "eligible": sum(bool(x["new"]) for x in rows),
            "common": sum(bool(x["new"] and x["old"]) for x in rows),
            "reason": item["reason"],
            **{
                k + "_known": counts[k]
                for k in ("raise", "outlook", "capex", "bookings", "rpo", "backlog")
            },
            **{
                v + "_hit": sum(triggered(r["leading"], v) for r in rows)
                for v in VARIANTS
                if v != "reserve"
            },
        }


def verify(stats, prior):
    prev = {(s["case"], s["model"]): s for s in prior["portfolios"]}
    checked = 0
    for s in stats:
        if s["model"] in VARIANTS:
            continue
        ref = prev[s["case"], s["model"]]
        if any(
            s[k] != ref[k]
            for k in ("cagr", "months", "mdd", "total", "active", "start", "end")
        ):
            raise ValueError("Original portfolio differs from archived baseline")
        checked += 1
    return checked


def concentration(records, months, tapes, focus):
    """Diagnostic controls only. These are never offered as selectable models."""

    def forced(rows):
        basket = FREE["growth"](rows)
        if basket and focus not in basket and any(r["symbol"] == focus for r in rows):
            return [basket[0], focus]
        return basket

    result, _, _ = portfolios(
        months,
        records,
        tapes,
        RULES["fee"],
        selectors={"forced": forced},
        eligible=lambda r: bool(r["new"]),
    )
    controls = [{"drop": "", "model": "forced", **result[0]}]
    for other in sorted({r["symbol"] for r in records if r["new"]} - {focus}):
        stats, _, _ = experiment(records, months, tapes, (focus, other))
        old = next(r["cagr"] for r in stats if r["model"] == "growth")
        controls.extend(
            {"drop": f"{focus} + {other}", **s, "delta": s["cagr"] - old} for s in stats
        )
    return controls


def run(
    panel_path,
    cpi_path,
    cache,
    out,
    previous=None,
    tape=None,
    focus="NVDA.US",
    start="2023-01-01",
    end="2024-12-31",
):
    panel = read(panel_path)
    symbols = list(load_watchlist())
    if [x["symbol"] for x in panel["coverage"]] != symbols or focus not in symbols:
        raise ValueError("Panel and current watchlist differ or missing focus")
    if out.exists() and any(out.iterdir()):
        raise ValueError("Use a fresh output directory")
    if previous:
        prior = read(previous)
        if prior["focus"] != focus or prior["input_hashes"] != {
            "panel": sha(panel_path),
            "cpi": sha(cpi_path),
        }:
            raise ValueError("Different sample or focal issuer in previous study")
    if start > end:
        raise ValueError("Inverted focus interval")
    months = panel["months"]
    q = quarterly_panel(
        cache,
        {"rows": [{"symbol": x["symbol"], "day": x["day"]} for x in panel["rows"]]},
    )
    base = observed(panel, read(cpi_path), q)
    book = read(tape) if tape else build(cache, symbols)
    if not book:
        raise ValueError("Missing evidence")
    records = attach(base, book)
    _, tapes = validated_prices(panel, records, cache, cache)
    out.mkdir(exist_ok=True, parents=True)
    write_json(out / "evidence.json", book)
    table(out / "evidence.csv", book)
    table(out / "coverage.csv", list(coverage(panel, records)))
    stats = []
    stresses = []
    uncertainty = []
    by_name = []
    for case, common, drop in [
        ("independent", False, ()),
        ("independent_without_focus", False, (focus,)),
        ("common", True, ()),
        ("without_focus", True, (focus,)),
    ]:
        summary, holdings, nav = experiment(records, months, tapes, drop, common)
        stats.extend({"case": case, **s} for s in summary)
        table(out / (case + "_holdings.csv"), holdings)
        table(out / (case + "_nav.csv"), nav)
        if case == "common":
            matched = holdings
        if common:
            continue
        if not drop:
            table(out / "focus.csv", summary_focus(holdings, focus, start, end))
        uncertainty.extend({"case": case, **s} for s in block_check(holdings))
        for m in VARIANTS:
            for p in holdings:
                if p["growth"] != p[m]:
                    by_name.append(
                        {
                            "case": case,
                            "model": m,
                            "asof": p["asof"],
                            "entry": p["entry"],
                            "added": p[m][1],
                            "removed": p["growth"][1],
                            "delta": p[m + "_return"] - p["growth_return"],
                        }
                    )
        for name, days, fee, delay, policy in [
            ("cost20bp", months, 0.002, 1, POLICY),
            ("delay2", months, RULES["fee"], 2, POLICY),
            ("fresh45", months, RULES["fee"], 1, {**POLICY, "max_age_days": 45}),
            (
                "deployed",
                months,
                RULES["fee"],
                1,
                {**POLICY, "confirmed_links_only": True},
            ),
            (
                "since2021",
                [d for d in months if d >= "2020-12-01"],
                RULES["fee"],
                1,
                POLICY,
            ),
            (
                "low",
                months,
                RULES["fee"],
                1,
                dict(
                    POLICY,
                    **{"raise": 0.03, "outlook": 0.15, "capex": 0.25, "orders": 0.25},
                ),
            ),
            (
                "high",
                months,
                RULES["fee"],
                1,
                dict(
                    POLICY,
                    **{"raise": 0.10, "outlook": 0.25, "capex": 0.40, "orders": 0.40},
                ),
            ),
        ]:
            if len(days) < 2:
                continue
            study = records if policy is POLICY else attach(base, book, policy)
            result, _, _ = experiment(study, days, tapes, drop, fee=fee, delay=delay)
            stresses.extend({"case": case, "test": name, **s} for s in result)
    checked = verify(stats, read(previous)) if previous else 0
    table(out / "concentration.csv", concentration(records, months, tapes, focus))
    labeled, scores, cases = diagnostics(records, months, tapes, matched, focus)
    table(out / "alerts.csv", labeled)
    table(out / "mature.csv", cases)
    table(out / "scores.csv", scores)
    table(out / "switches.csv", by_name)
    table(out / "paired_blocks.csv", uncertainty)
    table(out / "sensitivity.csv", stresses)
    table(out / "portfolios.csv", stats)
    results = {
        "policy": POLICY,
        "watchlist": symbols,
        "panel": sha(panel_path),
        "cpi": sha(cpi_path),
        "previous": sha(previous) if previous else None,
        "evidence": sha(out / "evidence.json"),
        "baseline_checks": checked,
        "focus": focus,
        "portfolios": stats,
        "scores": scores,
        "sensitivity": stresses,
        "paired_blocks": uncertainty,
        "cache": {f.name: sha(f) for f in sorted(cache.glob("*.json"))},
    }
    write_json(out / "results.json", results)
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("panel_path", "cpi_path", "cache", "out"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--tape", type=Path)
    parser.add_argument("--focus", default="NVDA.US")
    parser.add_argument("--start", default="2023-01-01")
    parser.add_argument("--end", default="2024-12-31")
    result = run(**vars(parser.parse_args()))
    for s in result["portfolios"]:
        if s["case"].startswith("independent"):
            print(
                s["case"],
                s["model"],
                f"{s['cagr']:.2%}",
                f"{s['mdd']:.2%}",
                s.get("changed"),
            )
