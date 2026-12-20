"""Read-only V2.12 research on reviewed closes. Never promote a legacy gate."""

import argparse
import csv
import json
from math import fsum, isclose, isfinite
from pathlib import Path

from harness.v27_inputs import collect
from harness.valuation_coverage import LABELS, evaluate
from watchlist_utils import load_valuation_disabled_symbols, load_watchlist_full

STATES = {**LABELS, "tracking": "只跟踪行情"}
SOURCES = {"v212": "V2.12", "legacy": "沿用原复核", "tracking": "只跟踪行情"}


def _coverage(snapshot, market, names, tracking):
    report = snapshot["valuation"]
    requested = report["requested_symbols"]
    saved = snapshot["valuation_coverage"]
    rows = {r["symbol"]: r for r in saved["rows"]}
    if (
        snapshot["market"] != market
        or snapshot["mode"] != "close"
        or set(requested) != names
        or len(requested) != len(names)
        or set(report["skipped_symbols"]) != names & tracking
        or set(rows) != names - tracking
        or len(rows) != len(saved["rows"])
        or saved != evaluate(snapshot)
    ):
        raise ValueError(f"{market} 观察列表或原始收盘复核结果不一致")
    for s in names:
        q = snapshot["quotes"][s]
        if (
            q["symbol"] != s
            or q["price_date"] != report["price_date"]
            or q["price_source"] != "regular_session_close"
            or not isfinite(q["last"])
            or q["last"] <= 0
            or (s in rows and rows[s].get("price", q["last"]) != q["last"])
        ):
            raise ValueError(f"{s} 收盘报价或日期不符")
    return rows


def _estimates(us):
    from analysis.v212_valuation import estimate

    report = us["valuation"]
    research = us["v28_research"]
    rows = research["rows"]
    if (
        research["version"] != "2.8"
        or research["day"] != report["price_date"]
        or research["execution"] is not False
        or research["actionable"] is not False
        or [r["symbol"] for r in rows] != report["requested_symbols"]
        or (research["status"] != "research" and any(r["status"] == "ok" for r in rows))
    ):
        raise ValueError("缺少同次收盘的 V2.8 研究快照")
    inputs, _ = collect(us)
    estimates = {}
    for r in rows:
        if r["status"] != "ok":
            continue
        s = r["symbol"]
        x = inputs.get(s)
        if (
            not x
            or x["symbol"] != s
            or not x["day"] == r["day"] == research["day"]
            or us["quotes"][s]["last"] != r["price"]
            or x["shares"] != r["shares"]
            or len(x["qs"]) != 4
            or x["qs"][0]["end"] != r["fiscal_end"]
        ):
            raise ValueError(f"{s} V2.8 与复核后的财报、股本或收盘不一致")
        cash = [q["fcf"] for q in x["qs"]]
        # collect() already expresses each quarter in USD millions.
        ttm = None if None in cash else fsum(cash)
        model = estimate(r, ttm)
        if model is not None:
            sales = fsum(q["revenue"] for q in x["qs"])
            operating = fsum(q["operating"] for q in x["qs"])
            if (
                sales <= 0
                or not isclose(sales, model["sales"])
                or not isclose(operating / sales, r["reported_margin"])
            ):
                raise ValueError(f"{s} 近四季经营口径不一致")
        estimates[s] = model, ttm
    return estimates


def _row(item, quote, old, model, ttm):
    old_state = old["state"]
    state, reason = old_state, old["reason"]
    band = old.get("band")
    entry = old.get("entry") if old_state == "conditional" else None
    source = "tracking" if state == "tracking" else "legacy"
    if model is not None:
        source, band = "v212", model["band"]
        # Never export hypothetical entry levels on a blocked issuer.
        model = {
            k: v
            for k, v in model.items()
            if not k.endswith("_entry")
            or (k == "new_entry" and old_state == "conditional")
        }
        if old_state != "conditional":
            model.pop("relief", None)
        if old_state == "conditional":
            entry = model["new_entry"]
            if entry is None:
                state = "review"
                reason = f"V2.12 暂无条件区，{reason}"
    return {
        "symbol": item["symbol"],
        "name": item["name"],
        "price": quote["last"],
        "day": quote["price_date"],
        "currency": "点"
        if item["sector"] == "Index"
        else ("HKD" if item["symbol"].endswith(".HK") else "USD"),
        "state": state,
        "reason": reason,
        "legacy_state": old.get("legacy_state"),
        "legacy_reasons": old.get("legacy_reasons", []),
        "old_state": old_state,
        "old_band": old.get("band"),
        "old_entry": old.get("entry"),
        "estimate": model,
        "fcf_ttm": ttm,
        "source": source,
        "band": band,
        "entry": entry,
        "execution": False,
        "actionable": False,
    }


def build(us, hk):
    """Preserve watchlist order and each exchange's own closing date."""
    items = load_watchlist_full()["watchlist"]
    names = {x["symbol"] for x in items}
    if len(names) != len(items):
        raise ValueError("观察列表有重复标的")
    tracking = load_valuation_disabled_symbols()
    coverage, quotes = {}, {}
    for market, snapshot in (("US", us), ("HK", hk)):
        symbols = {s for s in names if s.endswith("." + market)}
        coverage.update(_coverage(snapshot, market, symbols, tracking))
        quotes.update({s: snapshot["quotes"][s] for s in symbols})
    estimates = _estimates(us)
    result = []
    for item in items:
        s = item["symbol"]
        if s in tracking:
            old = {"state": "tracking", "reason": "仅作行情参考，停用公司估值"}
            result.append(_row(item, quotes[s], old, None, None))
        else:
            result.append(
                _row(item, quotes[s], coverage[s], *estimates.get(s, (None, None)))
            )
    return result


def _summary(row):
    def fmt(band):
        return " / ".join(f"{v:.2f}" for v in band) if band else ""

    model = row["estimate"] or {}
    return {
        "代码": row["symbol"],
        "名称": row["name"],
        "收盘日": row["day"],
        "单位": row["currency"],
        "收盘价": row["price"],
        "估值来源": SOURCES[row["source"]],
        "估值低中高": fmt(row["band"]),
        "复核状态": STATES[row["state"]],
        "条件上车区（仅研究）": fmt(row["entry"]),
        "复核说明": row["reason"],
        "原估值低中高": fmt(row["old_band"]),
        "原条件区": fmt(row["old_entry"]),
        "行业倍数交叉估值": model.get("check"),
        "分歧倍数": model.get("spread"),
        "折扣放宽": f"{model['relief']:.1%}" if model.get("relief") is not None else "",
        "原交易状态": {"frozen": "冻结", "available": "可用"}.get(
            row["legacy_state"], ""
        ),
        "原冻结原因": "、".join(row["legacy_reasons"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("us", "hk", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    rows = build(json.loads(args.us.read_bytes()), json.loads(args.hk.read_bytes()))
    payload = json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False)
    summaries = [_summary(r) for r in rows]
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / "current.json").write_text(payload + "\n", encoding="utf-8")
    with (args.out / "current.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summaries[0]))
        writer.writeheader()
        writer.writerows(summaries)


if __name__ == "__main__":
    main()
