"""Issuer-neutral operating changes and separate CAPE risk context."""

import json
import math
from datetime import date
from pathlib import Path

RULES = json.loads(
    (Path(__file__).resolve().parents[1] / "references/growth-policy.json").read_bytes()
)


def numeric(v):
    return type(v) in (int, float) and math.isfinite(v)


def growth_signal(q, day, rules=RULES):
    """No price, market multiple or outcome determines the operating signal."""
    info = {
        "execution": False,
        "stage": "missing",
        "eligible": False,
        "cash_positive": False,
        "period": (q or {}).get("end"),
        "version": rules["version"],
    }
    if not q or q.get("ok") is not True:
        return {**info, "reasons": (q or {}).get("reasons") or ["缺可比季度"]}
    try:
        cutoff = date.fromisoformat(day)
        end = date.fromisoformat(q["end"])
        filed = date.fromisoformat(q["filed"])
        if not end < filed < cutoff or (cutoff - end).days > rules["max_age_days"]:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return {**info, "reasons": ["财报日期无效、过期或披露时点未到"]}
    return _classify(q, info, rules, q["filed"])


def live_signal(row, day):
    """Only the current scan knows these reported numbers. Never invent a filing date."""
    w = (row.get("inputs") or {}).get("cash_windows") or {}
    q = w.get("growth_inputs") or {}
    try:
        age = (date.fromisoformat(day) - date.fromisoformat(q.get("end"))).days
        if (
            0 < age <= RULES["max_age_days"]
            and w.get("currency") == "USD"
            and w.get("period") == row["financial_period"]
            and row.get("data_quality_clean") is True
            and not row.get("data_quality_warnings")
        ):
            return _classify(
                q,
                {
                    "period": q["end"],
                    "execution": False,
                    "stage": "missing",
                    "eligible": False,
                    "version": RULES["version"],
                    "as_of": day,
                },
                RULES,
                None,
            )
    except (KeyError, TypeError, ValueError):
        pass
    return growth_signal(None, day)


def _classify(q, info, rules, filing):
    g, last, m, pm = [
        q.get(k) for k in ("revenue_yoy", "prev_revenue_yoy", "margin", "prior_margin")
    ]
    if not all(numeric(x) for x in (g, last, m, pm)):
        return {**info, "reasons": ["缺本季或上季同比和同期营业利润率"]}
    cash = q.get("fcf")
    change = m - pm
    acceleration = g - last
    levels = rules["revenue_yoy"]
    failed = []
    if g + 1e-10 < levels:
        failed.append("收入增速未达标")
    if m + 1e-10 < rules["min_margin"]:
        failed.append("营业利润率未达标")
    if change + 1e-10 < rules["min_expansion"]:
        failed.append("利润率扩张不足")
    if last + 1e-10 < levels and acceleration + 1e-10 < rules["min_acceleration"]:
        failed.append("尚无连续增长或明显加速")
    stage = (
        "ordinary"
        if failed
        else ("sustained" if last + 1e-10 >= levels else "accelerating")
    )
    return {
        **info,
        "stage": stage,
        "eligible": not failed,
        "revenue_yoy": g,
        "acceleration": acceleration,
        "margin": m,
        "margin_change": change,
        "filed": filing,
        "cash_positive": numeric(cash) and cash > 0,
        "fcf": cash if numeric(cash) else None,
        "reasons": failed,
    }


def cape_context(cape, band=None):
    """A historical comparison, never a veto, valuation input, or rank modifier."""
    cape = cape or {}
    out = {
        "role": "risk_only",
        "rank": cape.get("rank"),
        "execution": False,
        "flags": [],
    }
    ref = cape.get("band")
    if not ref or not cape.get("stable") or (cape.get("good_n") or 0) < 36:
        out["flags"].append("历史盈利不可比或稳定月份不足")
        return out
    if numeric(out["rank"]) and out["rank"] >= 80:
        out["flags"].append("历史分位较高")
    if band and (band[2] < ref[0] or band[0] > ref[2]):
        out["flags"].append("经营与历史盈利区间不重叠")
    return out


def choose(rows, model="new", growth=False):
    """One value leader plus at most one operating-growth name. Equal weight."""
    if len(rows) < 3:
        return []
    ranked = sorted(rows, key=lambda r: (-r[model] / r["price"], r["symbol"]))
    other = ranked[1]
    if growth:
        candidates = [r for r in ranked[1:] if r["growth"]["eligible"]]
        if candidates:

            def priority(r):
                info = r["growth"]
                return (
                    info["stage"] != "sustained",
                    not info["cash_positive"],
                    -info["revenue_yoy"],
                    -r[model] / r["price"],
                    r["symbol"],
                )

            other = min(candidates, key=priority)
    return [ranked[0]["symbol"], other["symbol"]]
