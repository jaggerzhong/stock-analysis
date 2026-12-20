"""Read dated V2 model inputs from a frozen V1 research directory, offline.

All financial flows and shares are in millions. Annual EPS is in USD per
share as of the requested day. No return labels or prices enter inputs().
"""

import json
from collections import defaultdict
from copy import deepcopy
from datetime import date
from pathlib import Path

from analysis.leading_signals import snapshot
from harness.forward_backtest import FOCUS, balance_index, usd_millions
from harness.forward_inputs import augment, book, generic
from harness.historical_valuation import ISSUERS, filings, read_series, split_factor
from harness.inflection_backtest import denominator, diluted, window
from harness.quarterly_history import _filings
from harness.sector_history import annual_years
from harness.v2_asof import lease_balances, supplement

QUARTER_FIELDS = (
    "end",
    "filed",
    "revenue",
    "prior_revenue",
    "operating",
    "prior_operating",
    "fcf",
)


def _continuous(sec, releases, day, latest):
    """Resolve one row per fiscal end before computing any seasonal inputs."""
    merged = {q["end"]: q for q in sec}
    seen = {}
    for row in releases:
        if row["filed"] >= day:
            continue
        if row["end"] >= row["filed"]:
            raise ValueError("Invalid fiscal period")
        key = row["end"], row["filed"]
        if seen.setdefault(key, row) != row:
            raise ValueError("Conflicting same-day quarter releases")
    chosen = {}
    for key, row in sorted(seen.items()):
        chosen[key[0]] = row
    merged.update(chosen)
    ends = sorted(merged, reverse=True)
    # An invalid new SEC report cannot resurrect a stale earlier release.
    if not ends or ends[0] < latest:
        return [], []
    valid = []
    starts = {q["end"]: q["start"] for q in sec}
    for end in ends[:4]:
        if valid:
            newer = valid[-1]
            delta = (date.fromisoformat(newer) - date.fromisoformat(end)).days
            if not 80 <= delta <= 102:
                break
            if (
                newer in starts
                and (date.fromisoformat(starts[newer]) - date.fromisoformat(end)).days
                != 1
            ):
                break
        valid.append(end)
    return (
        [q for q in sec if q["end"] in valid],
        [chosen[end] for end in reversed(valid) if end in chosen],
    )


class History:
    """The source owns its snapshots. Per-instance caches only avoid parsing twice."""

    def __init__(self, source):
        self.source = Path(source)
        self.cache = self.source / "cache"
        panel = json.loads((self.source / "inputs/panel.json").read_bytes())
        self.end = panel["end"]
        self.months = panel["months"]
        self.symbols = tuple(r["symbol"] for r in panel["coverage"] if r["rows"])
        self.sessions = set(read_series(self.cache, "SPY.US", "forward", self.end))
        self._prices = {}
        self._data = {}
        self._leases = {}
        self._events = defaultdict(list)
        for event in json.loads((self.source / "study/evidence.json").read_bytes()):
            self._events[event["symbol"]].append(event)

    def price(self, symbol, day):
        """Raw close, not an adjusted historical share price."""
        if symbol not in self._prices:
            self._prices[symbol] = read_series(self.cache, symbol, "none", self.end)
        return self._prices[symbol].get(day, (None, None))[1]

    def _issuer(self, s):
        if s not in self._data:
            self._data[s] = (
                _filings(self.cache, s),
                diluted(self.cache, s),
                balance_index(self.cache, s),
                filings(self.cache, s),
                book(s, "inflection") if s in FOCUS else [],
                book(s, "forward") if s in FOCUS else [],
            )
        return self._data[s]

    def inputs(self, symbol, day, *, v1=False):
        """Use only disclosures strictly before day, independent of call order."""
        s = symbol
        if day not in self.sessions:
            raise ValueError(f"Not a cached US session: {day}")
        if s not in self.symbols or self.price(s, day) is None:
            raise ValueError(f"No listed session for {s} on {day}")
        data = self.disclosures(s, day)
        if v1:
            return data
        if s == "MU.US" and s not in self._leases:
            self._leases[s] = lease_balances(self.cache, s)
        return supplement(data, self._leases.get(s, {}))

    def disclosures(self, symbol, day):
        """Query the frozen filings alone. The caller supplies any current quote."""
        s = symbol
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError("Require YYYY-MM-DD")
        if s not in self.symbols or ISSUERS.get(s, {}).get("exclude_facts"):
            raise ValueError(f"No compatible US issuer history for {s}")
        if day < ISSUERS[s].get("since", ""):
            raise ValueError(f"Pre-listing observation for {s}")
        docs, shares, debt, annual, releases, events = self._issuer(s)
        visible = [x for x in docs if x["filed"] < day]
        latest = max((x["end"] for x in visible), default="")
        sec, releases = _continuous(window(s, day, visible), releases, day, latest)
        count = basis = None
        if sec:
            count, basis = denominator(s, day, sec[0], shares)
            if count:
                count /= 1e6
        qs = [usd_millions(q) for q in sec]
        evidence = [a for a in self._events[s] if a["day"] < day]
        ctx = generic(s, day, qs, snapshot(evidence, day), evidence)
        if qs:
            q = qs[0]
            ctx["net_debt"] = debt.get((q["accession"], q["end"], q["filed"]))
        if s in FOCUS:
            qs, count, ctx = augment(s, day, qs, count, ctx, releases, events)
        if any(d >= day for d in ctx["dates"]) or any(q["filed"] >= day for q in qs):
            raise ValueError("Undisclosed evidence")
        ctx.setdefault("net_debt", None)
        sec_by_end = {row["end"]: row for row in sec}
        ctx["quarter_sources"] = [
            {
                "end": row["end"],
                "filed": row["filed"],
                "accession": sec_by_end.get(row["end"], {}).get("accession"),
                "sec_filed": sec_by_end.get(row["end"], {}).get("filed"),
                "source": row.get("source"),
            }
            for row in qs
        ]
        factor = None
        if qs and count:
            q = qs[0]
            factor = split_factor(s, q["filed"], day)
            if q.get("diluted_shares"):
                basis = "release_diluted"
            forward = ctx["metrics"].get("next_gaap_shares_m")
            if forward and count == forward * factor:
                basis = "next_gaap"
        ctx["share_basis"] = basis if count else None
        ctx["share_split_factor"] = factor
        ctx["annual_eps"] = [y["eps"] for y in reversed(annual_years(s, annual, day))]
        return {
            "symbol": s,
            "day": day,
            "qs": [{k: q.get(k) for k in QUARTER_FIELDS} for q in qs],
            "shares": count,
            "context": deepcopy(ctx),
        }
