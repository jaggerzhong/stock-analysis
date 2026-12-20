"""Ablations of the V2.10 stock score. Gross exposure and trading dates stay fixed."""

from math import fsum, isclose

from analysis.v25_delivery import clip, valid
from analysis.v26_risk import RISK_CAP, _estimate, _history
from analysis.v27_model import transfer
from analysis.v27_risk import constrain
from analysis.v28_risk import _rank
from analysis.v29_selection import _repair

PRIMARY_SET = (
    "revision",
    "delivery",
    "analyst",
    "v211",
    "both_eps",
    "agreement",
    "half",
)
# Post-study attribution only. Remove exactly the legacy weight displaced by
# the new signal, in the same covered rows. Keep the original research trials.
DIAGNOSTICS = ("less_growth", "less_execution", "neutral_pair", "neutral_eps")
TRIALS = PRIMARY_SET + DIAGNOSTICS


def scores(rows, base, evidence):
    items = {x["symbol"]: x for x in rows}
    if set(items) != set(base) or set(items) != set(evidence):
        raise ValueError("Mixed universes")
    eligible = sorted(s for s in base if "ranks" in base[s])
    fields = {}
    for k in ("revision", "delivery"):
        values = {s: evidence[s][k] for s in eligible if evidence[s].get(k) is not None}
        if not all(valid(v) for v in values.values()):
            raise ValueError("Invalid operating signal")
        fields[k] = {s: _rank(values, s) for s in values} if len(values) >= 4 else {}
    out = {}
    for s, row in items.items():
        r, x = base[s], evidence[s]
        if "ranks" not in r:
            out[s] = dict.fromkeys(TRIALS, 0.0)
            continue
        rank = r["ranks"]
        rr, dr = (fields[k].get(s) for k in ("revision", "delivery"))
        mom = (rank["mom126"] + rank["mom252"]) / 2
        original = (
            0.35 * rank["growth"]
            + 0.25 * rank["delivery"]
            + 0.30 * mom
            + 0.10 * rank["value"]
        )
        if x.get("eps") is not None and not valid(x["eps"]):
            raise ValueError("Invalid consensus change")
        eps = 0.0 if x.get("eps") is None else 0.10 * (clip(x["eps"] / 0.05) - mom)
        rev = 0.0 if rr is None else 0.20 * (rr - rank["growth"])
        done = 0.0 if dr is None else 0.15 * (dr - rank["delivery"])
        less_growth = 0.0 if rr is None else -0.20 * rank["growth"]
        less_execution = 0.0 if dr is None else -0.15 * rank["delivery"]
        less_mom = 0.0 if x.get("eps") is None else -0.10 * mom

        def limit(raw, item=row, high=r["above_upper"]):
            if item["execution_score"] <= 0:
                return min(raw, 0.0)
            return raw / 2 if raw > 0 and high else raw

        if not isclose(limit(original), r["combined"], abs_tol=1e-12):
            raise ValueError("Changed V2.10 control")
        agree = (
            rr is not None
            and dr is not None
            and all(x[k] * original > 0 for k in ("revision", "delivery"))
        )
        out[s] = {
            "revision_rank": rr,
            "delivery_rank": dr,
            "revision": limit(original + rev),
            "delivery": limit(original + done),
            "analyst": limit(original + eps),
            "v211": limit(original + rev + done),
            "both_eps": limit(original + rev + done + eps),
            "agreement": r["combined"] if agree else 0.0,
            "half": limit(original + rev + done),
            "less_growth": limit(original + less_growth),
            "less_execution": limit(original + less_execution),
            "neutral_pair": limit(original + less_growth + less_execution),
            "neutral_eps": limit(original + rev + done + less_mom),
        }
    return out


def allocate(plan, tapes, sessions, evidence, *, models=TRIALS):
    rows, risk = plan["updated"], plan["new_risk"]
    names = sorted(plan["pool"])
    day, gross = plan["asof"], risk["gross"]
    if any(row["day"] != day for row in rows) or risk["day"] != day:
        raise ValueError("Inconsistent risk date")
    table = scores(rows, risk["signals"], evidence)
    cov, corr, mature, _ = _estimate(_history(names, tapes, sessions, day))
    blocked = {
        s
        for i, s in enumerate(names)
        if not mature[i] or risk["equal_variance_share"][s] >= RISK_CAP
    }
    args = (rows, names, day, cov, corr, mature)
    weights, diagnostics = {}, {}
    for model in models:
        entries = {s: {"combined": table[s][model]} for s in names}
        goal = transfer(
            entries, blocked=blocked, tilt=0.225 if model == "half" else 0.45
        )
        approved, check = constrain(*args, goal)
        repaired, count = _repair(names, cov, entries, goal, approved, check)
        if count:
            extra, report = constrain(*args, repaired)
            if fsum((extra[s] - approved[s]) * table[s][model] for s in names) > 1e-12:
                approved, check = extra, report
        eq = 1 / len(names)
        weights[model] = {s: gross * approved[s] for s in names}
        if (
            not isclose(fsum(weights[model].values()), gross, abs_tol=1e-10)
            or any(approved[s] > eq + 1e-10 for s in blocked)
            or any(
                not min(eq, goal[s]) - 1e-10 <= approved[s] <= max(eq, goal[s]) + 1e-10
                for s in names
            )
        ):
            raise ArithmeticError("Unexpected equity allocation")
        diagnostics[model] = {
            k: check[k]
            for k in (
                "tracking_error",
                "active_share",
                "max_weight",
                "max_variance_share",
                "inherited",
            )
        }
    return weights, table, diagnostics
