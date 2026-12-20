"""Build a dated research tape, or read a frozen tape for the US close."""

import argparse
import json
import os
import time
from collections import defaultdict
from datetime import date
from pathlib import Path
from urllib.request import Request, urlopen

from analysis.leading_signals import POLICY, REF, TITLES, snapshot
from harness.valuation_experiment import read, sha
from harness.valuation_history import HISTORY, write_json
from watchlist_utils import load_watchlist

BOOK = HISTORY.parent / "leading-signals" / "evidence.json"
NAMES = {**TITLES, "rpo": "剩余履约义务", "backlog": "在手订单"}


def refresh_sec(cache, symbols):
    """Fetch SEC inputs into a new study cache. No network during replay."""
    issuers = read(REF / "history-issuers.json")
    customers = read(REF / "customer-links.json")["customers"]
    ciks = {x["cik"] for x in customers.values()}
    for s in symbols:
        company = issuers.get(s, {})
        if not company.get("exclude_facts"):
            ciks.update(company.get("ciks", []))
            ciks.update(company.get("cofiled_quarters", {}).values())
    agent = os.environ.get(
        "SEC_USER_AGENT", "stock-analysis/1.0 historical equity research"
    )
    for cik in sorted(ciks):
        dest = cache / f"CIK{cik:010d}.json"
        if dest.is_file():
            continue
        req = Request(
            "https://data.sec.gov/api/xbrl/companyfacts/" + dest.name,
            headers={"User-Agent": agent},
        )
        with urlopen(req, timeout=60) as response:
            doc = json.load(response)
        if int(doc["cik"]) != cik or not doc.get("facts"):
            raise ValueError(f"Invalid SEC data for {cik}")
        write_json(dest, doc, immutable=True)
        time.sleep(0.25)


def build(cache, symbols):
    from harness.customer_capex import customer_history
    from harness.guidance_history import validate
    from harness.order_history import order_history

    symbols = [s for s in symbols if s.endswith(".US")]
    events = [
        x
        for x in read(REF / "guidance-observations.json")["rows"]
        if x["symbol"] in symbols
    ]
    validate(events)
    events.extend(customer_history(cache, symbols))
    events.extend(order_history(cache, symbols))
    return sorted(
        events,
        key=lambda x: (
            x["day"],
            x["symbol"],
            x.get("customer", ""),
            x.get("kind", ""),
            x.get("target", ""),
        ),
    )


def group(events):
    out = defaultdict(list)
    for row in events:
        out[row["symbol"]].append(row)
    return out


def capture(events, day, symbols):
    by_symbol = group(events)
    return {
        "version": POLICY["version"],
        "as_of": day,
        "execution": False,
        "rows": [{"symbol": sym, **snapshot(by_symbol[sym], day)} for sym in symbols],
    }


def monitor(day, symbols, book=BOOK):
    try:
        return capture(read(book), day, symbols)
    except (ValueError, AttributeError, KeyError, TypeError, OSError):
        return {
            "as_of": day,
            "execution": False,
            "rows": [],
            "issue": "缺少有效的领先证据快照，本次未评估。",
        }


def describe(result):
    lines = ["", "### 领先信号研究（不调整估值、买卖区间或仓位）"]
    if result.get("issue"):
        return [*lines, result["issue"]]
    rows = result["rows"]
    lines.append(
        "有效可比公司数，"
        + "，".join(
            f"{TITLES[k]} {sum(k not in r['unknown'] for r in rows)}/{len(rows)}"
            for k in ("guidance", "capex", "orders")
        )
        + "。缺失或过期保留未知。"
    )
    for r in rows:
        if r["families"]:
            highlights = []
            for e in r["evidence"]:
                if e["hit"]:
                    src = e["source"]
                    name = src.get("customer", "") + " " + NAMES[e["signal"]]
                    if src.get("link_strength") == "low":
                        name += "（仅计划）"
                    if e["signal"] == "outlook":
                        name += (
                            f"（同比 {e['yoy']:+.1%}）"
                            if "yoy" in e
                            else "（同比待核）"
                        )
                    highlights.append(
                        f"[{name.strip()} {e['change']:+.1%}，{src['day']}]({src['url']})"
                    )
            lines.append(f"- {r['symbol']}　" + "，".join(highlights))
    lines.append(
        "仅列近期披露的变化，须复核目标财期和最新公告。客户总开支不能直接归属供应商。未履约余额与新增签约分列。新季指引与上季实报比较。"
    )
    return lines


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument(
        "--download-sec",
        action="store_true",
        help="Download missing company facts in this cache",
    )
    parser.add_argument(
        "--activate",
        action="store_true",
        help="Install a local copy for future US close reports",
    )
    args = parser.parse_args()
    symbols = list(load_watchlist())
    if args.download_sec:
        refresh_sec(args.cache, symbols)
    events = [
        e for e in build(args.cache, symbols) if e["day"] <= args.as_of.isoformat()
    ]
    if not events:
        parser.error("No evidence")
    captured = capture(events, args.as_of.isoformat(), symbols)
    write_json(args.output, events, immutable=True)
    if args.activate and args.output.resolve() != BOOK.resolve():
        write_json(BOOK, events)
    print(sha(args.output), args.output)
    print("\n".join(describe(captured)))


if __name__ == "__main__":
    main()
