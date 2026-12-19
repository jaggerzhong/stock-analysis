"""Dated operating evidence. Selectors only receive facts available before the cut."""

import json
from datetime import date
from pathlib import Path

from analysis.growth_regime import choose, numeric

REF = Path(__file__).resolve().parents[1] / "references"
POLICY = json.loads((REF / "leading-policy.json").read_bytes())
FAMILIES = ("guidance", "capex", "orders")
VARIANTS = (
    "raise",
    "outlook",
    "seasonal",
    "guidance",
    "capex",
    "breadth",
    "bookings",
    "stock",
    "orders",
    "any",
    "two",
    "reserve",
)
TITLES = {
    "raise": "同财期指引上调",
    "outlook": "下一季指引跳升",
    "seasonal": "下一季环比与同比均跳升",
    "guidance": "两类指引取其一",
    "capex": "客户资本开支",
    "breadth": "至少两家已部署或签约客户扩张",
    "bookings": "新增签约",
    "stock": "在手订单或 RPO",
    "orders": "签约或订单存量",
    "any": "任一类领先信号",
    "two": "至少两类印证",
    "reserve": "仅补季度信号空缺",
    "growth": "原季度模型",
    "new": "年度估值",
    "equal": "同池等权",
    "old": "早期双估值",
    "dcf": "早期 DCF",
}


def _positive(value):
    return numeric(value) and value > 0


def _url(value):
    return isinstance(value, str) and value.startswith("https://") and len(value) > 10


def _date(day):
    d = date.fromisoformat(day)
    if d.isoformat() != day:
        raise ValueError("Require YYYY-MM-DD")
    return d


def stream(row):
    if "customer" in row:
        return "capex", row["customer"]
    if "target" in row:
        if row.get("period") not in {"quarter", "year"}:
            raise ValueError("Unsupported guidance horizon")
        return "guidance", row["period"]
    if row.get("kind") in {"bookings", "backlog", "rpo"}:
        return "orders", row["kind"]
    raise ValueError("Unknown evidence stream")


def measure(r, family):
    """No imputation from withheld guidance, missing comparables or nonpositive bases."""
    if not _url(r.get("url")):
        return None
    if family == "guidance":
        # A preliminary announcement retires the old outlook but is a result,
        # not a revision to a still-future period.
        if r.get("kind") == "preliminary" or r.get("comparable", True) is not True:
            return None
        if not _positive(r.get("mid")) or r.get("unit") != "USDm":
            return None
        if r.get("previous_same") is not None:
            if not (
                _positive(r["previous_same"])
                and _url(r.get("previous_url"))
                and r.get("previous_day")
                and _date(r["previous_day"]) < _date(r["day"])
            ):
                return None
            return "raise", r["mid"] / r["previous_same"] - 1
        if r["period"] == "quarter" and _positive(r.get("last_actual")):
            return "outlook", r["mid"] / r["last_actual"] - 1
        return None
    if family == "capex" and not (
        _url(r.get("link_url"))
        and r.get("link_day")
        and _date(r["link_day"]) <= _date(r["day"])
    ):
        return None
    if (
        family == "orders"
        and r.get("basis") == "reported_yoy"
        and numeric(r.get("reported_yoy"))
        and r["reported_yoy"] >= -1
    ):
        return r["kind"], r["reported_yoy"]
    if not (
        _url(r.get("prior_url"))
        and _positive(r.get("prior"))
        and numeric(r.get("value"))
        and r["value"] >= 0
    ):
        return None
    kind = r["kind"] if family == "orders" else "capex"
    return kind, r["value"] / r["prior"] - 1


def _same_quarter_actual(r, observations):
    """A guidance release labelled FYyQq reports the actual for the preceding quarter."""
    year, q = int(r["target"][2:6]), int(r["target"][-1])
    # The release three quarters ago contains last year's corresponding actual.
    source_target = f"FY{year if q == 4 else year - 1}Q{q % 4 + 1}"
    origins = [
        o
        for o in observations
        if o.get("target") == source_target
        and o.get("symbol") == r["symbol"]
        and o["day"] < r["day"]
        and o.get("unit") == r["unit"]
        and o.get("kind", "outlook") == "outlook"
        and o.get("comparable", True)
        and _positive(o.get("last_actual"))
        and _url(o.get("url"))
    ]
    if len(origins) != 1:
        return {}
    origin = origins[0]
    return {
        "yoy": r["mid"] / origin["last_actual"] - 1,
        "base_actual": origin["last_actual"],
        "base_day": origin["day"],
        "base_url": origin["url"],
    }


def snapshot(observations, day, policy=POLICY):
    """One issuer only. A weak or missing subsequent print retires a positive one."""
    cut = _date(day)
    latest = {}
    for r in observations:
        seen = _date(r["day"])
        if seen >= cut:
            continue
        key = stream(r)
        end = _date(r["end"]) if key[0] != "guidance" else seen
        if end > seen or (
            end == seen and key[0] != "guidance" and r.get("kind") != "backlog"
        ):
            raise ValueError("Impossible period end")
        current = latest.get(key)
        if not current or (end, seen) > current[:2]:
            latest[key] = (end, seen, r)
        elif (end, seen) == current[:2] and current[2] != r:
            # An issuer can give preliminary results and its next outlook
            # together. Targets are canonical FYyyyyQn or FYyyyy.
            if key[0] == "guidance" and r["target"] != current[2]["target"]:
                if r["target"] > current[2]["target"]:
                    latest[key] = (end, seen, r)
                continue
            raise ValueError(f"Conflicting observations for {key} on {seen}")
    evidence = []
    for (family, _), (end, seen, r) in sorted(latest.items()):
        if (cut - seen).days > policy["max_age_days"] or (cut - end).days > policy[
            "max_period_days"
        ]:
            continue
        if family == "capex":
            if policy.get("confirmed_links_only") and r.get("link_strength") not in {
                "medium",
                "high",
            }:
                continue
            if r.get("link_until") and _date(r["link_until"]) <= cut:
                continue
            if r.get("link_day") and (cut - _date(r["link_day"])).days > r.get(
                "link_max_age_days", 1461
            ):
                continue
            r = {k: v for k, v in r.items() if k not in ("link_until", "until_url")}
        result = measure(r, family)
        if result is None:
            continue
        kind, change = result
        level = policy[kind if family == "guidance" else family]
        extra = _same_quarter_actual(r, observations) if kind == "outlook" else {}
        if "yoy" in extra:
            extra["yoy_hit"] = extra["yoy"] + 1e-10 >= level
        evidence.append(
            {
                "family": family,
                "signal": kind,
                "change": change,
                "hit": change + 1e-10 >= level,
                "source": r,
                **extra,
            }
        )
    hits = {x["family"] for x in evidence if x["hit"]}
    signals = {x["signal"] for x in evidence if x["hit"]}
    known = {x["family"] for x in evidence}
    return {
        "day": day,
        "version": policy["version"],
        "execution": False,
        "families": sorted(hits),
        "signals": sorted(signals),
        "unknown": sorted(set(FAMILIES) - known),
        "evidence": evidence,
    }


def triggered(state, variant):
    if variant == "seasonal":
        return any(
            e["signal"] == "outlook" and e["hit"] and e.get("yoy_hit")
            for e in state["evidence"]
        )
    if variant == "breadth":
        return (
            len(
                {
                    e["source"]["customer"]
                    for e in state["evidence"]
                    if e["hit"]
                    and e["family"] == "capex"
                    and e["source"].get("link_strength") in ("medium", "high")
                }
            )
            >= 2
        )
    if variant in ("any", "reserve"):
        return bool(state["families"])
    if variant == "two":
        return len(state["families"]) >= 2
    if variant == "stock":
        return bool(set(state["signals"]) & {"backlog", "rpo"})
    if variant in FAMILIES:
        return variant in state["families"]
    if variant in ("outlook", "raise", "bookings"):
        return variant in state["signals"]
    raise ValueError(variant)


def select(rows, variant):
    """Keep value seat and the original fallback. No returns or CAPE in ranking."""
    base = choose(rows, growth=True)
    if not base:
        return []
    others = [x for x in rows if x["symbol"] != base[0]]
    if variant == "reserve" and any(x["growth"]["eligible"] for x in others):
        return base
    candidates = [x for x in others if triggered(x["leading"], variant)]
    if not candidates:
        return base

    def key(x):
        # Single-family experiments must never borrow another family's score.
        flags = x["leading"]["families"] if variant in ("any", "two", "reserve") else []
        return (
            -len(flags),
            "guidance" not in flags,
            "orders" not in flags,
            not x["growth"]["eligible"],
            -x["new"] / x["price"],
            x["symbol"],
        )

    return [base[0], min(candidates, key=key)["symbol"]]
