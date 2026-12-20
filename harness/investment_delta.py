"""Compare published closes without recalculating prices or eligibility."""

from harness.v212_current import STATES
from harness.valuation_experiment import table


def _range(values):
    return f"{values[0]:.2f}–{values[-1]:.2f}" if values else "—"


def _values(row):
    price, band = row["price"], row["band"]
    entry = row["entry"] if row["state"] == "conditional" and band else None
    position = "—"
    if entry:
        position = (
            "低于" if price < entry[0] else "高于" if price > entry[1] else "区内"
        )
    status = [STATES[row["state"]], row["decision"]["action"]]
    if row["legacy_state"] == "frozen":
        status.append("交易冻结")
    return {
        "单位": row["currency"],
        "收盘": f"{price:.2f}" if round(price, 2) == price else str(price),
        "研究估值": _range(band),
        "中枢": f"{band[1]:.2f}" if band else "—",
        "估值来源": row["source"],
        "条件上车区（原复核）": _range(entry),
        "收盘相对条件区": position,
        "状态与限制": "、".join(dict.fromkeys(status)),
    }


def _diff(row, old, previous, company):
    if not row:
        return {
            k: f"{v} → —" if v != "—" else v for k, v in _values(old).items()
        }, "已移出"
    now = _values(row)
    if not old:
        return now, "新加入" if previous else "首次记录"
    prior = previous["thesis"]["companies"][row["symbol"]]
    if row["currency"] != old["currency"]:
        return now, "单位变化，不可比，仅列本期"
    if company["last_split"] != prior["last_split"]:
        return now, "拆股记录变化，不可比，仅列本期"

    before = _values(old)
    changed = []
    for key, value in now.items():
        if before[key] == value:
            continue
        now[key] = f"{before[key]} → {value}"
        if key == "收盘":
            label = "同日收盘修订" if row["day"] == old["day"] else "价格"
            changed.append(f"{label} {row['price'] / old['price'] - 1:+.2%}")
        elif key == "收盘相对条件区":
            if "—" in (before[key], value):
                continue
            if value == "区内":
                changed.append("收盘入区")
            elif before[key] == "区内":
                changed.append("收盘离区")
            else:
                changed.append("跨过条件区")
        else:
            changed.append(key + "变化")
    if not changed:
        changed.append("未变")
    if row["day"] == old["day"]:
        changed.insert(0, "无新收盘")
    return now, "，".join(changed)


def write_changes(current, previous, folder):
    """Write one row per current symbol, then any removals, using the same table twice."""
    companies = current["thesis"]["companies"]
    old = {r["symbol"]: r for r in previous["rows"]} if previous else {}
    new = {r["symbol"]: r for r in current["rows"]}
    rows = []
    for symbol in dict.fromkeys([*new, *old]):
        row, prior = new.get(symbol), old.get(symbol)
        values, note = _diff(row, prior, previous, companies.get(symbol))
        rows.append(
            {
                "代码": symbol,
                "公司": (row or prior)["name"],
                "上期收盘日": prior["day"] if prior else "—",
                "本期收盘日": row["day"] if row else "—",
                **values,
                "价格与区间变化": note,
            }
        )
    table(folder / "changes.csv", rows)
    lines = ["# 观察列表收盘变化", ""]
    for market, name in (("US", "美股"), ("HK", "港股")):
        last = previous["markets"][market]["day"] if previous else "—"
        lines.append(f"- {name} {last} → {current['markets'][market]['day']}")
    lines.extend(
        [
            "",
            "各列按上期 → 本期显示。可比时单值代表未变。— 代表无对应数据。",
            "入区和离区只比较两次收盘与各自条件区的相对位置。触及需复核，冻结仍有效。",
            "",
        ]
    )
    if rows:
        lines.extend(["| " + " | ".join(rows[0]) + " |", "|---" * len(rows[0]) + "|"])
        for row in rows:
            cells = (v.replace("|", r"\|").replace("\n", " ") for v in row.values())
            lines.append("| " + " | ".join(cells) + " |")
    (folder / "changes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
