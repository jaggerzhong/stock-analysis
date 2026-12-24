"""Full close-to-research pipeline. The official review and candidate remain separate."""

from collections import Counter
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from analysis.investment_policy import decision
from analysis.investment_thesis import _stamp
from analysis.investment_thesis import build as thesis
from analysis.investment_value import evaluate_value
from analysis.operating_paths import valuation
from analysis.z_hybrid import FundamentalInput, PROFILES as Z_PROFILES
from analysis.z_hybrid import evaluate as evaluate_z_hybrid
from harness.v28_daily import _signals
from harness.v212_current import STATES
from harness.v212_current import build as checked_close
from harness.valuation_experiment import table
from harness.valuation_history import write_json
from watchlist_utils import load_watchlist_full

FORMAT = "investment-close-1"


def _validate_scan(data, symbols):
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("symbols"), dict)
        or set(data["symbols"]) != symbols
        or not data.get("as_of")
    ):
        raise ValueError("缺少完整事件扫描")
    limit = _stamp(data["as_of"])
    for s, item in data["symbols"].items():
        if (
            not isinstance(item, dict)
            or not item.get("status")
            or not all(
                type(item.get(k)) is bool
                for k in ("review_required", "pause_execution")
            )
            or not all(
                isinstance(item.get(k), list)
                for k in ("verified", "earnings_calendar", "gaps")
            )
        ):
            raise ValueError(f"{s} 事件记录不完整")
        for e in item["verified"]:
            source = urlsplit(e.get("source", ""))
            if (
                not e.get("kind")
                or not e.get("impact")
                or not e.get("id")
                or not e.get("summary")
                or s not in e.get("symbols", [])
                or not e.get("published_at")
                or not e.get("verified_at")
                or source.scheme not in ("https", "http")
                or not source.hostname
                or not _stamp(e["published_at"]) <= _stamp(e["verified_at"]) <= limit
            ):
                raise ValueError(f"{s} 事件归属、来源或时点异常")


def _verify(snapshot, scan):
    market = snapshot["market"]
    symbols = set(snapshot["valuation"]["requested_symbols"]) - set(
        snapshot["valuation"]["skipped_symbols"]
    )
    _validate_scan(snapshot.get("monitor"), symbols)
    if scan is not None:
        _validate_scan(scan, symbols)
    cutoff = snapshot["monitor"]["as_of"]
    if (
        snapshot["issues"]
        or (market == "US" and snapshot.get("market_gaps"))
        or snapshot.get("session_check")
        != {"market": market, "close": snapshot["close"], "verified_at": cutoff}
    ):
        raise ValueError(f"{market} 收盘快照不完整")
    if scan is not None and (
        not scan.get("since")
        or not _stamp(scan["since"]) <= _stamp(cutoff) <= _stamp(scan["as_of"])
    ):
        raise ValueError("后续事件扫描范围或截止时间不完整")
    return {
        "day": snapshot["valuation"]["price_date"],
        "as_of": cutoff,
        "events_through": scan["as_of"] if scan else cutoff,
        "gaps": snapshot.get("market_gaps", []),
        "environment": (snapshot.get("environment") or {}).get("assessment"),
    }


def _hold(item):
    return item.get("status") != "ok" or bool(
        item.get("pause_execution")
        or item.get("review_required")
        or item.get("pending")
        or item.get("gaps")
        or any(
            e.get("status") == "reported_unverified"
            for e in item.get("earnings_calendar", [])
        )
    )


def _implied_growth(row, raw, candidate):
    """Compute market-implied 5-year revenue CAGR via investment_value Reverse DCF."""
    if not (raw and candidate and row.get("price") and row["price"] > 0):
        return None
    base = candidate.get("base") or {}
    sales = candidate.get("sales")
    shares = raw.get("shares")
    debt = raw.get("debt")
    opm = raw.get("reported_margin")
    target_opm = base.get("margin5")
    wacc = base.get("rate")
    t_roic = base.get("terminal_roic")
    stc = (raw.get("assumptions") or {}).get("sales_to_capital")
    if not all(
        isinstance(x, (int, float)) for x in (sales, shares, debt, opm, target_opm, wacc, t_roic, stc)
    ):
        return None
    if min(sales, shares, opm, target_opm, wacc, t_roic, stc) <= 0:
        return None
    inc_roic = max(0.08, min(1.0, target_opm * 0.80 * stc))
    g1 = max(-0.5, min(0.8, base.get("growth1", 0.10)))
    case = {
        "growth": g1,
        "target_margin": min(0.95, target_opm),
        "roic": inc_roic,
        "wacc": min(0.30, max(0.05, wacc)),
        "terminal_growth": 0.025,
        "terminal_roic": max(0.05, t_roic),
    }
    payload = {
        "currency": row["currency"] if row.get("currency") in ("USD", "HKD") else "USD",
        "unit": "millions",
        "revenue": float(sales),
        "net_debt": float(debt),
        "shares": float(shares),
        "price": float(row["price"]),
        "operating_margin": min(0.95, float(opm)),
        "tax_rate": 0.20,
        "scenarios": {"bear": case, "base": case, "bull": case},
    }
    try:
        rev = evaluate_value(payload)["reverse_dcf"]
        return round(rev["implied_growth"], 4) if rev["status"] == "solved" else None
    except ValueError:
        return None


def _z_hybrid_ref(symbol, price, day, assessment, candidate):
    """Compute strictly read-only Z-Hybrid odds reference (never affects gates/execution)."""
    if symbol not in Z_PROFILES or not isinstance(assessment, dict):
        return None
    inp = assessment.get("inputs")
    if not isinstance(inp, dict) or not inp:
        return None
    sh = inp.get("shares_outstanding")
    eps_ttm = inp.get("eps")
    rev = inp.get("revenue")
    op_inc = inp.get("operating_income")
    fcf = inp.get("free_cash_flow")
    cw = inp.get("cash_windows") or {}
    gi = cw.get("growth_inputs") or {}
    yoy = gi.get("revenue_yoy") if gi.get("revenue_yoy") is not None else inp.get("estimated_growth")
    opm = (
        op_inc / rev
        if isinstance(op_inc, (int, float)) and isinstance(rev, (int, float)) and rev > 0
        else gi.get("margin")
    )
    op_eps_run = (
        op_inc * 0.80 / sh
        if isinstance(op_inc, (int, float)) and isinstance(sh, (int, float)) and sh > 0
        else None
    )
    fcf_ps = (
        fcf / sh
        if isinstance(fcf, (int, float)) and isinstance(sh, (int, float)) and sh > 0
        else None
    )
    rev_ps = (
        rev / sh
        if isinstance(rev, (int, float)) and isinstance(sh, (int, float)) and sh > 0
        else None
    )
    fcf_conv = (
        fcf_ps / eps_ttm
        if isinstance(fcf_ps, (int, float)) and isinstance(eps_ttm, (int, float)) and eps_ttm > 0
        else None
    )
    eps_fwd = None
    fe = ((assessment.get("research_evidence") or {}).get("forecast_eps") or {}).get("data") or {}
    for item in reversed(fe.get("items") or []):
        raw_val = item.get("forecast_eps_median") or item.get("forecast_eps_mean")
        try:
            parsed = float(raw_val)
            if parsed > 0:
                eps_fwd = parsed
                break
        except (TypeError, ValueError):
            continue
    demand_ok = bool(candidate and candidate.get("mode") == "扩产兑现")
    breadth_ok = demand_ok and fcf_conv is not None and fcf_conv >= 0.50
    fi = FundamentalInput(
        symbol=symbol,
        as_of=day,
        eps_ttm=eps_ttm,
        eps_fwd=eps_fwd,
        op_eps_run=op_eps_run,
        fcf_per_share=fcf_ps,
        revenue_per_share=rev_ps,
        revenue_yoy=yoy,
        operating_margin=opm,
        fcf_conversion=fcf_conv,
        demand_confirmed=demand_ok,
        breadth_positive=breadth_ok,
    )
    zp = evaluate_z_hybrid(fi, price=price, calibration="z_prudent")
    za = evaluate_z_hybrid(fi, price=price, calibration="z_authentic")
    if zp.get("status") != "ok":
        return None
    return {
        "role": "odds_reference_only",
        "execution": False,
        "archetype": zp["archetype"],
        "z_prudent_mid": zp["v_mid"],
        "z_prudent_buy": zp["buy"],
        "z_prudent_fair": zp["fair"],
        "z_prudent_sell": zp["sell"],
        "z_prudent_zone": zp["zone"],
        "z_authentic_mid": za.get("v_mid"),
        "z_authentic_buy": za.get("buy"),
        "z_authentic_zone": za.get("zone"),
        "implied_eps_g5": zp.get("implied_g5"),
    }


def _assemble(
    row,
    raw,
    profile,
    monitor,
    extra,
    cape,
    market_gaps,
    *,
    events_through=None,
    assessment=None,
):
    s = row["symbol"]
    candidate = valuation(raw, row["fcf_ttm"]) if raw else None
    state = row["old_state"]
    reason = row["reason"]
    gate = row["legacy_state"]
    flags = list(row["legacy_reasons"])
    later = extra["symbols"].get(s) if extra else None
    profile["close_review"] = profile["review_required"]
    through = events_through or (extra or {}).get("as_of")
    zone = ZoneInfo("America/New_York" if s.endswith(".US") else "Asia/Hong_Kong")
    today = _stamp(through).astimezone(zone).date().isoformat() if through else None
    newly_due = [
        e["date"]
        for e in (later or {}).get("earnings_calendar", [])
        if e.get("status") == "scheduled"
    ]
    if newly_due:
        profile["later_scheduled"] = min(newly_due)
    due = bool(
        today
        and any(
            profile.get(k) and profile[k] <= today
            for k in ("review_by", "scheduled", "later_scheduled")
        )
    )
    hold = state != "tracking" and (
        due
        or profile["review_required"]
        or _hold(monitor)
        or (
            later is not None
            and (
                _hold(later)
                or any(
                    e["id"] not in profile["events"] for e in later.get("verified", [])
                )
            )
        )
    )
    if market_gaps and state != "tracking":
        flags.extend(market_gaps)
        gate = "frozen"
        if state == "conditional":
            state = "review"
    if hold:
        flags.append("公告、披露日期或事件覆盖需复核")
        gate = "frozen"
        if state == "conditional":
            state = "review"
    if later:
        profile["later_events"] = [
            {
                k: e[k]
                for k in ("id", "summary", "source", "published_at", "verified_at")
            }
            for e in later.get("verified", [])
        ]
        profile["later_gaps"] = later.get("gaps", [])
    if hold:
        profile["review_required"] = True
        profile["next_check"] = (
            "先核对新增事件、时点与原始披露。" + profile["next_check"]
        )
    # Only the existing, audited daily conditional range may be published.
    entry = row["old_entry"] if state == "conditional" else None
    if candidate:
        candidate = {
            k: v for k, v in candidate.items() if k not in ("entry", "old_entry")
        }
    # If the sole legacy freeze reason was deprecated model disagreement and the
    # upgraded operating_paths model converged cleanly, lift the stale freeze
    # while preserving original_gate for audit and keeping execution=False.
    resolved_disagreement = (
        state == "conditional"
        and gate == "frozen"
        and not hold
        and not market_gaps
        and flags == ["模型分歧过大"]
        and candidate is not None
        and candidate.get("quality") is True
        and isinstance(candidate.get("spread"), (int, float))
        and candidate["spread"] <= 1.5
    )
    if resolved_disagreement:
        gate = "available"
        flags = []
    # For conditional names outside the V2.12 sector table (e.g. TSM.US), derive
    # operating quality from audited positive FCF instead of blocking with None.
    fcf_ttm = row.get("fcf_ttm")
    fact_fcf = (profile.get("facts") or {}).get("fcf")
    cash_pos = (
        (isinstance(fcf_ttm, (int, float)) and fcf_ttm > 0)
        or (isinstance(fact_fcf, (int, float)) and fact_fcf > 0)
    )
    if candidate:
        quality = candidate["quality"]
    elif state == "conditional" and gate == "available" and cash_pos:
        quality = True
    else:
        quality = None
    implied_g5 = _implied_growth(row, raw, candidate)
    z_ref = _z_hybrid_ref(s, row["price"], row["day"], assessment, candidate)
    action_row = {
        "symbol": s,
        "price": row["price"],
        "currency": row["currency"],
        "state": state,
        "legacy_state": gate,
        "band": row["old_band"],
        "entry": entry,
        "quality": quality,
    }
    # Candidate quality belongs to the experiment. An untested rule cannot
    # authorize an account action or clear an existing hold.
    return {
        **action_row,
        "name": row["name"],
        "day": row["day"],
        "reason": reason,
        "original_gate": row["legacy_state"],
        "legacy_reasons": flags,
        "review_band": row["old_band"],
        "band": candidate["band"] if candidate else row["old_band"],
        "source": candidate["mode"]
        if candidate
        else ("原复核" if row["old_band"] else "—"),
        "estimate": candidate,
        "implied_growth_5y": implied_g5,
        "z_hybrid_ref": z_ref,
        "cape_risk": cape,
        "decision": decision(action_row),
        "execution": False,
        "actionable": False,
    }


def _prior(previous, markets):
    if previous is None:
        return None
    if previous.get("format") != FORMAT or any(
        previous["markets"][k]["day"] > m["day"]
        or _stamp(previous["markets"][k]["as_of"]) > _stamp(m["as_of"])
        or _stamp(previous["markets"][k]["events_through"])
        > _stamp(m["events_through"])
        for k, m in markets.items()
    ):
        raise ValueError("不得向前一期带入未来信息")
    t = previous["thesis"]
    return {
        **t,
        "companies": {
            s: {**c, "review_required": c.get("close_review", c["review_required"])}
            for s, c in t["companies"].items()
        },
    }


def build(us, hk, previous=None, *, events_us=None, events_hk=None):
    snaps = {"US": us, "HK": hk}
    extra = {"US": events_us, "HK": events_hk}
    markets = {m: _verify(snap, extra[m]) for m, snap in snaps.items()}
    raw = checked_close(us, hk)
    records = _signals(us, us["v27_research"])
    if records != us["v28_research"]["rows"]:
        raise ValueError("收盘预测与原始经营序列重算不一致")
    evidence = {r["symbol"]: r for r in records}
    risk = {r["symbol"]: r["cape_risk"] for r in us["valuation_lab"]["rows"]}
    profile = thesis(
        load_watchlist_full()["watchlist"], us, hk, _prior(previous, markets)
    )
    assessments = {
        a["symbol"]: a
        for snap in snaps.values()
        for a in (snap.get("valuation") or {}).get("watchlist_assessments", [])
        if isinstance(a, dict) and a.get("symbol")
    }
    previous_rows = {r["symbol"]: r for r in previous["rows"]} if previous else {}
    rows = []
    for item in raw:
        s = item["symbol"]
        m = s.rsplit(".", 1)[1]
        company = profile["companies"][s]
        record = _assemble(
            item,
            evidence.get(s),
            company,
            snaps[m]["monitor"]["symbols"].get(s, {}),
            extra[m],
            risk.get(s),
            markets[m]["gaps"],
            events_through=markets[m]["events_through"],
            assessment=assessments.get(s),
        )
        prior = previous_rows.get(s)
        if prior:
            last = previous["thesis"]["companies"][s]
            for field, label in (
                ("later_events", "后续披露"),
                ("later_gaps", "事件覆盖"),
                ("later_scheduled", "后续日历"),
            ):
                if (company.get(field) or None) != (last.get(field) or None):
                    company["changes"].append(label + "变化")
            if (
                company["review_required"] != last["review_required"]
                and "事件或复核期限状态变化" not in company["changes"]
            ):
                company["changes"].append("事件或复核期限状态变化")
            for key, label in (
                ("entry", "日常条件区"),
                ("band", "研究估值"),
                ("source", "估值口径"),
                ("legacy_state", "复核限制"),
            ):
                if prior[key] != record[key]:
                    company["changes"].append(f"{label}变化")
        rows.append(record)
    for n in profile["industry"]["nodes"]:
        n["changed_symbols"] = [
            s for s in n["tracked"] if profile["companies"][s]["changes"]
        ]
    profile["industry"]["changed_nodes"] = [
        n["id"] for n in profile["industry"]["nodes"] if n["changed_symbols"]
    ]
    return {
        "format": FORMAT,
        "execution": False,
        "markets": markets,
        "thesis": profile,
        "rows": rows,
        "states": dict(Counter(r["state"] for r in rows)),
        "sources": dict(Counter(r["source"] for r in rows)),
    }


def summary(row, c):
    def pair(b):
        return "–".join(f"{v:.2f}" for v in (b[0], b[-1])) if b else ""

    v = row["estimate"] or {}
    cap = row.get("cape_risk") or {}
    z = row.get("z_hybrid_ref") or {}
    return {
        "代码": row["symbol"],
        "公司": row["name"],
        "收盘日": row["day"],
        "单位": row["currency"],
        "收盘": row["price"],
        "估值来源": row["source"],
        "研究区间": pair(row["band"]),
        "研究中枢": row["band"][1] if row["band"] else None,
        "原日常区间": pair(row["review_band"]),
        "条件上车区（原复核）": pair(row["entry"]),
        "至上沿所需跌幅": f"{max(0, 1 - row['entry'][1] / row['price']):.2%}"
        if row["entry"]
        else "",
        "估值状态": STATES[row["state"]],
        "原执行限制": "、".join(row["legacy_reasons"]),
        "目前判断": row["decision"]["action"],
        "依据": row["reason"],
        "财期": c.get("period"),
        "利润来源假设": c["driver"],
        "证伪条件": c["invalidate"],
        "复核时点": c["next_check"],
        "本期变化": "。".join(c["changes"]),
        "资料缺口": "、".join(c.get("gaps", [])),
        "CAPE风险参考": "、".join(cap.get("flags", [])),
        "CAPE分位": cap.get("rank"),
        "估值分歧倍数": v.get("spread"),
        "隐含五年增速": f"{row['implied_growth_5y']:.1%}"
        if row.get("implied_growth_5y") is not None
        else "",
        "Z-Prudent中枢": z.get("z_prudent_mid"),
        "Z-Prudent买区": pair(z.get("z_prudent_buy")),
        "Z-Prudent定位": z.get("z_prudent_zone") or "",
        "三年收入（百万美元）": v.get("base", {}).get("sales3"),
        "五年收入（百万美元）": v.get("base", {}).get("sales5"),
        "五年营业利润率": v.get("base", {}).get("margin5"),
        "一手来源": " | ".join(c.get("sources", [])),
    }


def export(result, out):
    write_json(out / "current.json", result)
    table(
        out / "current.csv",
        [
            summary(r, result["thesis"]["companies"][r["symbol"]])
            for r in result["rows"]
        ],
    )
    table(out / "industry.csv", result["thesis"]["industry"]["nodes"])
