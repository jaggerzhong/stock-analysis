"""V2.1 research-only forward equity valuation. USD per share, financials in millions.

Only issuer evidence and the global, frozen training policy enter the model.
The inverse problem (published valuations) lives entirely in the replay harness.
"""

import json
from copy import deepcopy
from dataclasses import dataclass

from analysis.forward_earnings import PROFILES, REF, age, midpoint, positive
from analysis.v2_model import POLICY, evaluate, zones

GUIDES = json.loads((REF / "v2-historical-guides.json").read_text())
MEMORY = {"SNDK.US": "MU.US", "MU.US": "SNDK.US"}


@dataclass(frozen=True)
class Calibration:
    exit_scale: float = 1.0
    duration_shift: int = 0
    continuation: float = 0.5

    def __post_init__(self):
        if (
            self.exit_scale not in (0.85, 1.0, 1.15, 1.30)
            or type(self.duration_shift) is not int
            or self.duration_shift not in (-1, 0, 1)
            or self.continuation not in (0.0, 0.5, 1.0)
        ):
            raise ValueError("Unregistered calibration")


def forward_pe(years, growth, rate, exit_pe):
    """High-growth distributions and a normal forward P/E applied to EPS[years+1]."""
    if (
        type(years) is not int
        or not 0 <= years <= 5
        or not 0 < rate < 1
        or not 0 <= growth <= 0.35
        or not positive(exit_pe)
    ):
        raise ValueError("Invalid two-stage assumptions")
    payout = 1 - growth / 0.40
    ratio = (1 + growth) / (1 + rate)
    return (
        payout * sum(ratio**i for i in range(years)) / (1 + rate)
        + exit_pe * ratio**years
    )


def _disclosures(symbol, end, day, guides):
    # Filter on availability before selecting a release or comparison.
    relevant = [
        g
        for g in guides
        if g["symbol"] in (symbol, MEMORY.get(symbol))
        and g["published"] < day
        and 0 < age(day, g["published"]) <= 120
    ]
    for g in relevant:
        if not 0 < age(g["published"], g["end"]) <= 95 or not g.get(
            "url", ""
        ).startswith("https://"):
            raise ValueError("Invalid dated guidance")
    own = [g for g in relevant if g["symbol"] == symbol and g["end"] == end]
    if len(own) > 1:
        raise ValueError("Conflicting quarterly guidance")
    if not own:
        return {}, None
    peers = [
        g
        for g in relevant
        if g["symbol"] == MEMORY.get(symbol)
        and g["published"] > own[0]["published"]
        and age(day, g["published"]) <= 60
    ]
    peer = max(peers, key=lambda g: g["published"], default=None)
    if (
        peer
        and positive(peer.get("actual_sales"))
        and midpoint(peer["sales"]) / peer["actual_sales"] >= 1.10
    ):
        return own[0], peer
    return own[0], None


def prepare(data, guides=None):
    """Build common inputs once for a guidance-only control and the candidate."""
    original = evaluate(**data)
    qs, sym, day = data["qs"], data["symbol"], data["day"]
    result = {"original": original, "guided": original, "signal": None}
    if not qs or not original.get("shares"):
        return result
    # shares is assigned by V2 only after it passed its time, debt and quarter checks.
    # A negative DCF may still allow a separately flagged EPS-only diagnostic.
    if not original["band"] and original["reasons"] != ["股权锚存在非正值"]:
        return result
    g, peer = _disclosures(sym, qs[0]["end"], day, GUIDES if guides is None else guides)
    enriched = deepcopy(data)
    ctx = enriched["context"]
    if g.get("sales"):
        if "actual_sales" in g and g["actual_sales"] != qs[0]["revenue"]:
            raise ValueError("Guidance issuer/period mismatch")
        ctx.update(next_sales=g["sales"], gross=g["gross"])
        ctx.setdefault("metrics", {})["next_gaap_opex_usdm"] = g["gaap_opex"]
        ctx.setdefault("dates", []).append(g["published"])
    v = evaluate(**enriched)
    result["guided"] = v
    if not v.get("shares") or (not v["band"] and v["reasons"] != ["股权锚存在非正值"]):
        return result
    p = PROFILES[sym]
    bridge = v.get("guide_margin") is not None
    guided_op = v["guide_margin"] * v["guide"] * 4 if bridge else v["first_op"]
    # Never add a new contract a second time. When guidance is a full fiscal
    # year, the synthetic sequential change is seasonal, not a demand shock.
    seasonal = bool(ctx.get("year_sales") and ctx.get("implied"))
    if seasonal:
        recent_opm = sum(q["operating"] for q in qs[:2]) / sum(
            q["revenue"] for q in qs[:2]
        )
        guided_op = v["first_sales"] * (v["margin"] + recent_opm) / 2
    tax = g.get("tax", POLICY["tax"])
    if not 0 < tax < 1:
        raise ValueError("Invalid forecast tax")
    eps = (guided_op - 0.04 * v["net_debt"]) * (1 - tax) / v["shares"]
    basis = "季度营业指引推算" if bridge else "四季营业预测推算"
    if seasonal:
        basis = "年度收入与近期利润率推算"
    if g.get("eps"):
        eps = 4 * midpoint(g["eps"])
        basis = "季度GAAP每股指引"
    if not positive(eps):
        return result
    growth = v["first_sales"] / v["ttm_sales"] - 1
    normal = p["growth"][1]
    strong = v["state"] in ("增长兑现", "供需共振") or (
        seasonal and growth >= 0.15 and v["spot"] > 0
    )
    decline = v["state"] == "下行" and not seasonal
    confirmed = bool(v["confirmed"] or (bridge and v["step"] >= 0.10 and v["backed"]))
    evidence = (
        int(strong)
        + int(strong and confirmed)
        + int(strong and v["order_coverage"] >= 0.5)
    )
    if strong and peer:
        evidence += 1
    # Hottest cyclical margins cannot be compounded for the entire five years.
    margin = v["guide_margin"] if bridge else v["margin"]
    cap = 5
    if p["basis"] == "cycle":
        if margin >= 3 * POLICY["cycle_margin"]:
            cap = 0
        elif margin >= 2 * POLICY["cycle_margin"]:
            cap = 1
    hot = 0.0 if decline else max(0, min(0.35, normal + max(0, growth - normal) / 2))
    step = (
        max(0, min(v["step"], 0.25))
        if strong and bridge and not seasonal and cap
        else 0.0
    )
    result["signal"] = {
        "symbol": sym,
        "day": day,
        "end": qs[0]["end"],
        "shares": v["shares"],
        "basis": basis,
        "base_eps": eps,
        "step": step,
        "growth": hot,
        "rate": v["discount"],
        "neutral_pe": p["exit_pe"][1],
        "evidence": evidence,
        "cap": cap,
        "guide_date": g.get("published"),
        "guide_url": g.get("url"),
        "peer_date": peer["published"] if peer else None,
        "peer_url": peer["url"] if peer else None,
        "adjusted_run": 4 * midpoint(g["adjusted"]) if g.get("adjusted") else None,
        "adjusted_fy": midpoint(g["adjusted_fy"]) if g.get("adjusted_fy") else None,
        "fy": g.get("fy"),
        "dcf": v["dcf"],
        "original_available": bool(original["band"]),
    }
    return result


def forecast(signal, policy):
    """Value the first four quarters and separately price growth persistence."""
    if not signal:
        return None
    eps = signal["base_eps"] * (1 + signal["step"] * policy.continuation)
    if not positive(eps):
        raise ValueError("Invalid forward EPS")
    years = (
        min(signal["cap"], max(0, signal["evidence"] + policy.duration_shift))
        if signal["evidence"]
        else 0
    )
    scale = signal["neutral_pe"] * policy.exit_scale
    curve = [forward_pe(y, signal["growth"], signal["rate"], scale) for y in range(6)]
    center = eps * curve[years]
    dcf = signal["dcf"]
    flags = []
    if not signal["original_available"]:
        flags.append("原模型无估值")
    if not positive(dcf):
        flags.append("现金流折现非正")
    elif max(center / dcf, dcf / center) > 3:
        flags.append("与现金流折现相差超过三倍")
    if signal["cap"] < 5:
        flags.append("周期高利润率限制外推")
    price = zones(center)
    if not all(positive(x) for band in price.values() for x in band):
        raise ValueError("Below display precision")
    return {
        **signal,
        **price,
        "eps": eps,
        "net_income": eps * signal["shares"],
        "pe": curve[years],
        "years": years,
        "curve": curve,
        "flat": eps * signal["neutral_pe"],
        "exit_pe": scale,
        "adjusted_case": curve[years]
        * (signal["adjusted_run"] or signal["adjusted_fy"])
        if signal["adjusted_run"] or signal["adjusted_fy"]
        else None,
        "alerts": flags,
        "execution": False,
        "eligible": False,
    }
