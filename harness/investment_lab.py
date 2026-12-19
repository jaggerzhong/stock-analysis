"""Evidence-at-date research CLI. All inputs local. Writes only with --archive."""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from analysis.investment_case import assess, day, validate_policy
from analysis.opportunity_map import enumerate_nodes
from harness.valuation_history import write_json
from watchlist_utils import load_valuation_watchlist

REF = Path(__file__).resolve().parents[1] / "references"
UTC = ZoneInfo("UTC")
POLICY = REF / "investment-policy.json"
VERSION = "investment-lab-1"
KINDS = {"illustration": "虚构示例", "reconstruction": "历史重建", "paper": "纸面跟踪"}
STATES = {
    "invalidated": "逻辑已失效",
    "risk_review": "风险待核",
    "below_screen": "未达条件",
    "incomplete": "证据待补",
    "research_candidate": "进入研究候选",
    "review_due": "到期复核",
}
GATES = {
    "commercial": "商业化",
    "material": "业务贡献",
    "pricing_power": "定价权",
    "visibility": "订单能见度",
    "financing": "融资与审计",
    "thesis_intact": "反证核验",
    "operating_cash_positive": "经营现金流",
}


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("Duplicate JSON key: " + k)
        result[k] = v
    return result


def read(path):
    obj = json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    json.dumps(obj, allow_nan=False)
    return obj


def fingerprint(obj):
    raw = json.dumps(
        obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def scan(theme, *, config=None, watchlist=None):
    universe = sorted(load_valuation_watchlist() if watchlist is None else watchlist)
    nodes = enumerate_nodes(theme, universe, config=config)
    names = {s for r in nodes for s in r["candidates"]}
    return {
        "engine": VERSION,
        "mode": "map",
        "theme": theme,
        "nodes": nodes,
        "watchlist": universe,
        "candidates": len(names),
        "tracked": sorted(names.intersection(universe)),
        "missing": sorted(names.difference(universe)),
        "execution": False,
    }


def evaluate(book, as_of, policy=None):
    day(as_of)
    p = read(POLICY) if policy is None else policy
    validate_policy(p)
    kind = book["kind"]
    if book["version"] != 1 or kind not in KINDS or not book["thesis"].strip():
        raise ValueError("Unknown case format or missing thesis")
    if day(book["known_on"]) > as_of:
        raise ValueError("Thesis unavailable on this date")
    if kind == "paper" and as_of != datetime.now(UTC).date().isoformat():
        raise ValueError(
            "New paper observations require today's UTC date. Use reconstruction for history."
        )
    if not isinstance(book["cases"], list) or not book["cases"]:
        raise ValueError("Supply at least one case")
    rows = []
    seen = set()
    for c in book["cases"]:
        if day(c["known_on"]) > as_of:
            continue
        key = (c["symbol"], c["node"])
        if key in seen or not re.fullmatch(r"[A-Z0-9.-]+\.[A-Z]{2}", key[0]):
            raise ValueError("Duplicate or invalid security/node: " + str(key))
        seen.add(key)
        if not all(
            c[k].strip()
            for k in (
                "node",
                "buyer",
                "mechanism",
                "alternative",
                "invalid_if",
                "next_check",
            )
        ):
            raise ValueError(f"Missing causal chain for {key}")
        if day(c["review_by"]) < c["known_on"] or c["known_on"] < book["known_on"]:
            raise ValueError(f"Invalid review dates for {key}")
        result = assess(c, as_of, p, kind)
        result["known_on"] = c["known_on"]
        rows.append(result)
    rows.sort(key=lambda x: (x["symbol"], x["node"]))
    return {
        "engine": VERSION,
        "mode": "cases",
        "kind": kind,
        "as_of": as_of,
        "policy": p,
        "thesis": book["thesis"],
        "known_on": book["known_on"],
        "rows": rows,
        "counts": dict(Counter(r["status"] for r in rows)),
        "execution": False,
    }


def archive(report, root):
    # Content addressing keeps concurrent reruns identical and corrections separate.
    digest = fingerprint(report)
    path = (
        Path(root)
        / report["mode"]
        / report.get("as_of", "inventory")
        / (digest + ".json")
    )
    now = datetime.now(UTC)
    if report.get("kind") == "paper" and report["as_of"] != now.date().isoformat():
        raise ValueError("Paper date changed before publication")
    try:
        write_json(path, {**report, "captured_at": now.isoformat()}, immutable=True)
    except FileExistsError:
        if fingerprint(load_archive(path)) != digest:
            raise ValueError("Archive content conflict")
    return path


def load_archive(path):
    doc = read(path)
    stamp = datetime.fromisoformat(doc.pop("captured_at"))
    if not stamp.tzinfo or fingerprint(doc) != Path(path).stem:
        raise ValueError("Check archive checksum and timestamp")
    if (
        doc.get("kind") == "paper"
        and doc["as_of"] != stamp.astimezone(UTC).date().isoformat()
    ):
        raise ValueError("Mismatched paper observation")
    return doc


def compare(previous, current):
    """Compare frozen decisions, keeping rule and universe changes explicit."""
    if (
        previous.get("mode") != "cases"
        or previous.get("engine") != current["engine"]
        or previous["kind"] != current["kind"]
        or previous["thesis"] != current["thesis"]
        or day(previous["as_of"]) >= current["as_of"]
    ):
        raise ValueError("Need an earlier archive for the same thesis, kind and engine")
    changes = []

    def index(report):
        return {(r["symbol"], r["node"]): r for r in report["rows"]}

    before, after = index(previous), index(current)
    for key in sorted(before.keys() | after.keys()):
        a, b = before.get(key, {}), after.get(key, {})
        old, new = a.get("evidence", {}), b.get("evidence", {})
        fields = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
        exp = sorted(set(b.get("expired", [])) - set(a.get("expired", [])))
        if a != b:
            changes.append(
                {
                    "symbol": key[0],
                    "node": key[1],
                    "before": a.get("status"),
                    "after": b.get("status"),
                    "changed_evidence": fields,
                    "newly_expired": exp,
                }
            )
    return {
        "previous": fingerprint(previous),
        "as_of": previous["as_of"],
        "policy_changed": previous["policy"] != current["policy"],
        "changes": changes,
    }


def clean(value):
    return " ".join(str(value).split()).replace("|", "／")


def render(report):
    if report["mode"] == "map":
        lines = [
            f"# {clean(report['theme'])} · 产业节点与名单外线索",
            (
                f"共 {len(report['nodes'])} 个节点，去重 {report['candidates']} 个代码，"
                f"观察表内 {len(report['tracked'])} 个，表外 {len(report['missing'])} 个。预置研究线索，未经业务核验。"
            ),
            "",
            "| 分支 / 角色 | 观察表内 | 表外待查 | 核心问题 | 下次核对 |",
            "|---|---|---|---|---|",
        ]
        for r in report["nodes"]:
            lines.append(
                "| "
                + " | ".join(
                    map(
                        clean,
                        [
                            r["branch"] + " / " + r["role"],
                            "、".join(r["tracked"]) or "—",
                            "、".join(r["missing"]) or "—",
                            r["question"],
                            r["next_check"],
                        ],
                    )
                )
                + " |"
            )
        return "\n".join(lines)
    lines = [
        f"# {report['as_of']} · {KINDS[report['kind']]} · {clean(report['thesis'])}",
        "",
        f"研究规则 {report['policy']['version']}。仅供研究，不产生交易权限。",
    ]
    if "comparison" in report:
        d = report["comparison"]
        lines.append(
            f"与 {d['as_of']} 比较，规则{'变更' if d['policy_changed'] else '相同'}，变化 {len(d['changes'])} 项。"
        )
        for row in d["changes"]:
            lines.append(
                f"- {row['symbol']} / {row['node']}　{STATES.get(row['before'], '未列入')} → {STATES.get(row['after'], '未列入')}，更新 {'、'.join(row['changed_evidence']) or '—'}，过期 {'、'.join(row['newly_expired']) or '—'}"
            )
    for row in report["rows"]:
        lines.extend(
            [
                "",
                f"## {row['symbol']} · {row['node']} · {STATES[row['status']]}",
                f"买方为 {clean(row['buyer'])}。{clean(row['mechanism'])}",
                f"替代情景　{clean(row['alternative'])}",
                f"证伪条件　{clean(row['invalid_if'])}",
                f"下次复核　{row['review_by']} {'（已到期）' if row['review_due'] else ''}{clean(row['next_check'])}",
            ]
        )
        for field, tag in [
            ("failed", "未通过"),
            ("missing", "待补"),
            ("expired", "已过期"),
        ]:
            if row[field]:
                lines.append(
                    f"- {tag}　" + "、".join(GATES.get(k, k) for k in row[field])
                )
        if row["milestone"]:
            m = row["milestone"]
            label = {None: "待验证", True: "已达到", False: "未达到"}[m["met"]]
            op = "≤" if m["direction"] == "at_most" else "≥"
            lines.append(
                f"- 里程碑　{m['metric']} {op} {m['limit']}{m['unit']}，实际 {m.get('actual', '—')}，{label}"
            )
        if row["exposure"]:
            lines.append(
                "- 业务贡献　"
                + "，".join(
                    ("当前收入" if k == "mix" else "未来两年新增毛利假设") + f" {v:.1%}"
                    for k, v in row["exposure"].items()
                )
            )
        for basis, bom in row.get("bom", {}).items():
            mix = "、".join(
                f"{clean(k)} {v['fraction']:.1%}" for k, v in bom["items"].items()
            )
            lines.append(
                f"- {clean(basis)}物料成本　{bom['total']:,.2f} {bom['currency']}。{mix}。未拆分 {bom['unallocated'] / bom['total']:.1%}。"
            )
        if "unit_economics" in row:
            u = row["unit_economics"]
            lines.append(
                f"- {u['basis']}　预计新增收入 {u['revenue']:,.2f}，毛利 {u['gross_profit']:,.2f} {u['currency']}"
            )
        cash = row["cash_quality"]
        if row["liquidity_ok"] is not None or row["options_verified"] is not None:
            tags = {True: "通过初筛", False: "未通过", None: "未核验"}
            lines.append(
                f"- 交易条件　流动性{tags[row['liquidity_ok']]}，期权{tags[row['options_verified']]}。仍须独立复核价格与账户。"
            )
        if cash.get("label"):
            lines.append(
                f"- 现金流　{cash['label']}，加分 {cash['bonus'] if cash['bonus'] is not None else '未评'}"
            )
        if "value" in row:
            v = row["value"]
            iv = " / ".join(
                f"{v['scenarios'][s]['value_per_share']:.2f}"
                for s in ("bear", "base", "bull")
            )
            rg = v["reverse_dcf"]
            implied = (
                f"{rg['implied_growth']:.2%}"
                if rg["status"] == "solved"
                else ("多解" if rg["status"] == "ambiguous" else "范围内无解")
            )
            lines.append(
                f"- 每股价值情景（悲观 / 基准 / 乐观）　{iv} {v['currency']}，价格位置为{v['diagnostic']}。基准假设下隐含收入年增速 {implied}。"
            )
            if "policy_test" in v:
                lines.append(
                    f"- 政策单因素情景　每股变化 {v['policy_test']['change_per_share']:+.2f} {v['currency']}，原值保持。"
                )
            if "alternative_return" in row:
                alt = row["alternative_return"]
                differences = " / ".join(
                    f"{alt['excess_wealth'][k]:+.2f}" for k in ("bear", "base", "bull")
                )
                lines.append(
                    f"- 机会成本　{alt['years']} 年后与{alt['name']}持平需要每股 {alt['required_wealth']:.2f} {v['currency']}。三种退出假设下每股多得或少得 {differences}。"
                )
            lines.extend("- " + risk for risk in v["risks"])
        citations = {}
        for k, e in row["evidence"].items():
            citations.setdefault((e["known_on"], e["source"], e["note"]), []).append(k)
        for (when, url, note), keys in sorted(citations.items()):
            source = f"[{when}]({url})" if url != "synthetic" else when + " 示例"
            lines.append(
                f"- {source}　{clean(note)}"
                + "（已过期）" * (set(keys) <= set(row["expired"]))
            )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    m = modes.add_parser("map")
    m.add_argument("--theme", default="ai")
    m.add_argument("--config", type=Path)
    c = modes.add_parser("cases")
    c.add_argument("book", type=Path)
    c.add_argument("--as-of", required=True)
    c.add_argument("--policy", type=Path, default=POLICY)
    c.add_argument("--previous", type=Path)
    replay = modes.add_parser("replay")
    replay.add_argument("file", type=Path)
    replay.add_argument("--json", action="store_true")
    for sub in (m, c):
        sub.add_argument("--archive", type=Path)
        sub.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.mode == "replay":
            report = load_archive(args.file)
        elif args.mode == "map":
            report = scan(args.theme, config=read(args.config) if args.config else None)
        else:
            report = evaluate(read(args.book), args.as_of, read(args.policy))
            if args.previous:
                report["comparison"] = compare(load_archive(args.previous), report)
        text = (
            json.dumps(
                report, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2
            )
            if args.json
            else render(report)
        )
        if getattr(args, "archive", None):
            print(archive(report, args.archive), file=sys.stderr)
        print(text)
    except (
        OSError,
        ArithmeticError,
        ValueError,
        KeyError,
        AttributeError,
        TypeError,
    ) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
