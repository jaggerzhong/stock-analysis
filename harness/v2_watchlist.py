"""Render a complete V1/V2 watchlist without promoting experimental levels."""

import argparse
import json
from pathlib import Path

from analysis.forward_earnings import REF
from harness.v2_weekly import locate
from harness.valuation_experiment import table


def span(values):
    return f"{values[0]:.2f}–{values[-1]:.2f}" if values else ""


def build(current, snapshots, names):
    rows = current["rows"]
    if len(rows) != len(names) or set(names) != {x["symbol"] for x in rows}:
        raise ValueError("Watchlist changed since close")
    prices = {s: q for snap in snapshots for s, q in snap["quotes"].items()}
    labs = {
        x["symbol"]: x
        for snap in snapshots
        for x in (snap.get("valuation_lab") or {}).get("rows", [])
    }
    result = []
    for r in rows:
        s = r["symbol"]
        if (
            r["execution"]
            or r["actionable"]
            or prices[s]["last"] != r["price"]
            or prices[s]["price_date"] != r["day"]
        ):
            raise ValueError("Inconsistent close")
        v1 = r.get("v1") or {}
        band = r.get("band")
        gate = (r.get("research_gate") or {}).get("state")
        quote = r["state"] == "quote_only"
        entry = v1.get("entry") if v1.get("state") == "conditional" else None
        position = {None: "", "inside": "区内", "above": "高于", "below": "跌破"}[
            locate(r["price"], r.get("buy"))
        ]
        cape = labs.get(s, {}).get("cape") or {}
        if cape.get("day") != r["day"]:
            cape = {}
        risks = list(
            dict.fromkeys([*r["reasons"], v1.get("reason"), *r.get("risks", [])])
        )
        result.append(
            {
                "代码": s,
                "公司或品种": names[s],
                "日期": r["day"],
                "币种": r["currency"],
                "常规收盘": r["price"],
                "V1估值": span(v1.get("band")),
                "V1条件上车复核区": span(entry),
                "V1复核区位置": {
                    None: "",
                    "above": "高于",
                    "inside": "区内",
                    "below": "跌破",
                }[locate(r["price"], entry)],
                "V2估值": span(band),
                "V2中枢": band[1] if band else None,
                "V2研究买区": span(r.get("buy")),
                "收盘对研究买区": position,
                "V2研究卖区": span(r.get("sell")),
                "V2状态": "仅行情"
                if quote
                else r["state"]
                if band
                else "缺口或专用模型",
                "V2模拟资格_未计价格": ("是" if r["eligible"] else "否")
                if band
                else "",
                "收盘复核": {"frozen": "暂停", "available": "可复核"}.get(
                    gate, "仅行情" if quote else "待核"
                ),
                "可执行": "否",
                "十年CAPE_仅风险参考": round(cape["cape"], 2)
                if cape.get("cape")
                else None,
                "DCF": round(r["dcf"], 2) if r.get("dcf") is not None else None,
                "前瞻盈利法": round(r["earnings"], 2)
                if r.get("earnings") is not None
                else None,
                "两者倍差": round(r["spread"], 3) if r.get("spread") else None,
                "盈利法权重": r.get("earnings_weight"),
                "预测收入_百万美元": r.get("first_sales"),
                "预测营业利润_百万美元": r.get("first_op"),
                "财季": r.get("financial_period"),
                "财报信号": "、".join(r.get("evidence", [])),
                "限制或复核项": "。".join(x for x in risks if x),
                "V1下沿": v1["band"][0] if v1.get("band") else None,
                "V1上沿": v1["band"][-1] if v1.get("band") else None,
                "V1条件下沿": entry[0] if entry else None,
                "V1条件上沿": entry[1] if entry else None,
                **{
                    f"V2{k}{side}": r[key][i] if r.get(key) else None
                    for key, k in (("band", "估值"), ("buy", "买区"), ("sell", "卖区"))
                    for i, side in ((0, "下沿"), (-1, "上沿"))
                },
            }
        )
    return result


def run(current, snapshot_dir, output):
    names = {
        r["symbol"]: r["name"]
        for r in json.loads((REF / "watchlist.json").read_bytes())["watchlist"]
    }
    snaps = [
        json.loads((snapshot_dir / f"{market}-result.json").read_bytes())
        for market in ("US", "HK")
    ]
    result = build(json.loads(current.read_bytes()), snaps, names)
    table(output, result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ("current", "snapshot-dir", "output"):
        p.add_argument("--" + k, type=Path, required=True)
    run(**vars(p.parse_args()))
