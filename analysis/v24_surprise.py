"""Point-in-time revenue-surprise research. No trades or analyst inputs at prediction."""

import math
from datetime import date
from statistics import stdev

import numpy as np

from analysis.ab_risk import RULES, _capped
from analysis.forward_earnings import midpoint, numeric, positive

START = "2025-01-01"
THRESHOLD = 0.02
OLD = ("old_score", "old_alert")
FUND = (
    *OLD,
    "growth",
    "accel",
    "margin",
    "margin_delta",
    "cash_margin",
    "cash_missing",
    "guidance",
    "guided",
)
FULL = (*FUND, "rs21", "rs63", "vol", "peak_gap")
SETS = {"score": OLD, "fund": FUND, "full": FULL}
PENALTY = 10.0


def days(a, b):
    return (date.fromisoformat(a) - date.fromisoformat(b)).days


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def features(data, old, tapes, calendar):
    """Return None for an unobservable input. The last tape date is the signal close."""
    s, d, q = data["symbol"], data["day"], data["qs"]
    if len(q) != 4 or not 0 < days(d, q[0]["end"]) <= 125:
        return None
    if (
        old["symbol"] != s
        or old["day"] != d
        or any(x >= d for x in data["context"].get("dates", ()))
    ):
        raise ValueError("Mismatched or future disclosure")
    if any(not r["end"] < r["filed"] < d for r in q):
        raise ValueError("Same-day or future report")
    if any(not 80 <= days(q[i - 1]["end"], q[i]["end"]) <= 102 for i in range(1, 4)):
        return None
    if any(
        not positive(r.get("revenue")) or not numeric(r.get("operating")) for r in q
    ):
        return None
    if any(not positive(r.get("prior_revenue")) for r in q[:2]) or not numeric(
        q[0].get("prior_operating")
    ):
        return None
    if len(calendar) != 64 or calendar[-1] != d or calendar != sorted(set(calendar)):
        raise ValueError("Need 64 strictly increasing sessions ending at the signal")

    def prices(symbol):
        vals = [tapes[symbol].get(t, (None, None))[1] for t in calendar]
        return vals if all(positive(v) for v in vals) else None

    market = prices("SPY.US")
    sec = prices(s)
    if not sec or not market:
        return None
    growth = [r["revenue"] / r["prior_revenue"] - 1 for r in q[:2]]
    margin = q[0]["operating"] / q[0]["revenue"]
    missing = any(not numeric(r.get("fcf")) for r in q)
    cm = 0 if missing else sum(r["fcf"] for r in q) / sum(r["revenue"] for r in q)
    supplied = data["context"].get("next_sales")
    guide = midpoint(supplied) if supplied is not None else None
    flag = positive(guide)

    def relative(n):
        return (sec[-1] / sec[-n - 1]) / (market[-1] / market[-n - 1]) - 1

    return {
        "symbol": s,
        "day": d,
        "end": q[0]["end"],
        "filed": q[0]["filed"],
        "old_score": old.get("score") or 0,
        "old_alert": int(old.get("alert") or 0),
        "growth": clamp(growth[0], -1, 2),
        "accel": clamp(growth[0] - growth[1], -1, 1),
        "margin": clamp(margin, -1, 1),
        "margin_delta": clamp(
            margin - q[0]["prior_operating"] / q[0]["prior_revenue"], -1, 1
        ),
        "cash_margin": clamp(cm, -1, 1),
        "cash_missing": int(missing),
        "guidance": clamp(guide / q[0]["revenue"] - 1, -1, 1) if flag else 0,
        "guided": int(flag),
        "rs21": clamp(relative(21), -1, 2),
        "rs63": clamp(relative(63), -1, 2),
        "vol": stdev(sec[i] / sec[i - 1] - 1 for i in range(1, 64)) * math.sqrt(252),
        "peak_gap": sec[-1] / max(sec) - 1,
        "sales_base": guide if flag else q[0]["revenue"],
        "shares": data.get("shares"),
    }


def _sigmoid(x):
    return 1 / (1 + np.exp(-np.clip(x, -30, 30)))


def fit(rows):
    """One fixed training cut. No data-dependent selection of hyperparameters."""
    if not rows or any(
        not (r["day"] < r["target_end"] < r["filed_target"] < START)
        or not numeric(r["gap"])
        for r in rows
    ):
        raise ValueError(
            "Training labels must already be observable before the holdout"
        )
    if len({(r["symbol"], r["target_end"]) for r in rows}) != len(rows):
        raise ValueError("Duplicate training label")
    residual = np.array([r["gap"] for r in rows], dtype=float)
    y = (residual > THRESHOLD).astype(float)
    if min(y.sum(), len(y) - y.sum()) < 5:
        raise ValueError("Insufficient outcomes")
    model = {
        "training": len(rows),
        "prevalence": float(y.mean()),
        "cut": START,
        "models": {},
    }
    for name, keys in SETS.items():
        raw = np.array([[r[k] for k in keys] for r in rows], dtype=float)
        if not np.all(np.isfinite(raw)):
            raise ValueError("Invalid inputs")
        mu, sd = raw.mean(axis=0), raw.std(axis=0)
        sd[sd < 1e-8] = 1
        x = np.column_stack((np.ones(len(y)), np.clip((raw - mu) / sd, -4, 4)))
        beta = np.zeros(x.shape[1])
        penalty = np.diag([0] + [PENALTY] * len(keys))
        for _ in range(60):
            prob = _sigmoid(x @ beta)
            gradient = x.T @ (prob - y) + penalty @ beta
            update = np.linalg.solve(
                (x.T * (prob * (1 - prob))) @ x + penalty, gradient
            )
            beta -= update
            if max(abs(update)) < 1e-10:
                break
        else:
            raise ArithmeticError("No convergence")
        ridge = np.linalg.solve(x.T @ x + penalty, x.T @ np.clip(residual, -0.1, 0.1))
        model["models"][name] = {
            "keys": list(keys),
            "mean": mu.tolist(),
            "sd": sd.tolist(),
            "beta": beta.tolist(),
            "ridge": ridge.tolist(),
            "cutoff": float(np.quantile(_sigmoid(x @ beta), 0.75)),
        }
    return model


def predict(model, features):
    if features["day"] < model["cut"]:
        raise ValueError("Scoring would predate the training cutoff")
    result = {}
    for name, m in model["models"].items():
        raw = np.array([features[k] for k in m["keys"]], dtype=float)
        if not np.all(np.isfinite(raw)):
            raise ValueError("Invalid feature")
        x = np.r_[1, np.clip((raw - m["mean"]) / m["sd"], -4, 4)]
        p = float(_sigmoid(x @ m["beta"]))
        result[name] = p
        result[name + "_flag"] = p >= m["cutoff"]
        result[name + "_gap"] = clamp(float(x @ m["ridge"]), -0.05, 0.05)
    result["risk_ok"] = (
        features["vol"] <= 0.60
        and features["peak_gap"] >= -0.20
        and features["rs21"] <= 0.20
    )
    result["guarded"] = result["full_flag"] and result["risk_ok"]
    return result


def revision(f, prediction):
    """Single-quarter earnings sensitivity, never multiply a one-off beat by a PE."""
    if not f or not positive(f.get("shares")) or not positive(f.get("sales_base")):
        return None
    if not 0 < days(f["day"], f["end"]) <= 75:
        return None
    return (
        f["sales_base"]
        * prediction["full_gap"]
        * 0.40
        * 0.80
        / f["shares"]
        / 1.11**0.25
    )


def tilt(weights, available, mode):
    """Allocate a 15% sleeve strictly within the prior holdings at constant exposure."""
    if mode not in ("signal", "risk", "combined"):
        raise ValueError("Unknown tilt")
    total = math.fsum(weights.values())
    cap = RULES["max_weight"]
    if total > 1 + 1e-10 or any(not 0 <= v <= cap + 1e-10 for v in weights.values()):
        raise ValueError("Invalid input weights")
    if not total:
        return dict(weights)
    sleeve = {}
    for s, weight in weights.items():
        r = available.get(s)
        if not r or not weight or (mode != "signal" and not r["risk_ok"]):
            continue
        prob = 1 if mode == "risk" else r["full"]
        risk = 1 if mode == "signal" else max(0.10, r["vol"])
        sleeve[s] = weight * prob / risk
    if not sleeve:
        return dict(weights)
    share = 0.15
    scale = sum(sleeve.values())
    desired = {
        s: (1 - share) * v / total + share * sleeve.get(s, 0) / scale
        for s, v in weights.items()
    }
    out = {s: total * v for s, v in _capped(desired, cap / total).items()}
    if (
        not math.isclose(sum(out.values()), total, abs_tol=1e-10)
        or max(out.values()) > cap + 1e-10
    ):
        raise ValueError("Exposure drift")
    return out
