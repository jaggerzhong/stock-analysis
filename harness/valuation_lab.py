"""Offline side-by-side US valuation. All outputs are diagnostics, never executable."""

import argparse
from datetime import date, datetime
from pathlib import Path

from analysis.cape_history import cape_at, cape_series
from analysis.growth_regime import cape_context, live_signal
from analysis.operating_forecast import operating_forecast
from analysis.paired_valuation import combine, compare
from analysis.sessions import SESSIONS
from harness.historical_valuation import month, split_factor
from harness.valuation_continuity import positive, split_dates
from harness.valuation_experiment import entry_band, read, sha
from harness.valuation_history import HISTORY, MARKET_TIME, write_json

DEFAULT_PANEL = HISTORY.parent / "valuation-lab" / "panel.json"
CPI_DIR = Path(__file__).resolve().parents[1] / "data" / "cpi"


def prepare(panel_path, day, cpi_path):
    """Only prior completed month features. Never read a later panel or current return labels."""
    panel = read(panel_path)
    if (
        not panel["months"]
        or panel["months"] != sorted(set(panel["months"]))
        or len({d[:7] for d in panel["months"]}) != len(panel["months"])
        or panel["months"][-1] > panel["end"]
        or panel["end"] > day
        or month(day) - month(panel["months"][-1]) != 1
    ):
        raise ValueError("请用最新完整月份的年报和股价重建面板")
    last = panel["months"][-1]
    selected = []
    latest = {}
    for item in panel["rows"]:
        if not 1 <= month(day) - month(item["day"]) <= 60:
            continue
        row = {k: item[k] for k in ("day", "symbol", "price", "sector", "years")}
        if row["day"] not in panel["months"] or any(
            y["filed"] >= row["day"] for y in row["years"]
        ):
            raise ValueError("面板包含尚未公开的财报")
        selected.append(row)
        if row["day"] == last:
            latest[row["symbol"]] = row
    meta = {"last_month": last, "panel_sha256": sha(panel_path)}
    if cpi_path is None:
        cpi_path = next(
            (
                p
                for p in sorted(CPI_DIR.glob("CPIAUCNS-????-??-??.json"), reverse=True)
                if p.stem[-10:] <= day
            ),
            None,
        )
    cpi = {}
    if cpi_path is not None:
        try:
            if date.fromisoformat(cpi_path.stem[-10:]) > date.fromisoformat(day):
                raise ValueError("CPI 文件晚于收盘日")
            cpi = read(cpi_path)
            if not isinstance(cpi, dict):
                raise TypeError("CPI 格式不符")
            meta.update(cpi=cpi_path.name, cpi_sha256=sha(cpi_path))
        except (ValueError, TypeError, OSError) as exc:
            cpi = {}
            meta["cape_gap"] = str(exc)
    return latest, cape_series({"rows": selected}, cpi), cpi, meta


def _observation(row, day, as_of, last, history, cpi, *, verified_close=None):
    symbol = row["symbol"]
    notes = []
    op = operating_forecast(row, as_of, verified_close=verified_close)
    result = {
        "symbol": symbol,
        "execution": False,
        "operating": op,
        "cape": None,
        "annual": None,
        "legacy_intersection": None,
        "band": None,
        "paper_discount": None,
        "notes": notes,
        "growth": live_signal(row, day),
    }
    if op:
        notes.extend(op["warnings"] + op["reasons"])
        if op.get("verified_close"):
            notes.append("跨纽约日期复核，已核实仍为最近完成的交易日")
    inputs = row.get("inputs") or {}
    gate = row.get("research_gate") or {}
    issuer = (row.get("valuation_review") or {}).get("issuer_check") or {}
    if not (
        row.get("price_date") == day
        and positive(row.get("current_price"))
        and inputs.get("price_source") == "regular_session_close"
        and not inputs.get("price_warning")
        and issuer.get("matched") is True
        and inputs.get("statement_currency") == "USD"
    ):
        notes.append("收盘价、币种或发行人身份待核")
        return result
    price = row["current_price"]
    result["gate_state"] = gate.get("state")
    basis_changed = False
    if last:
        fiscal = last["years"][-1]
        fiscal_years = [y.get("year") for y in inputs.get("annual_fcf_history") or []]
        later = any(isinstance(y, int) and y > fiscal["year"] for y in fiscal_years)
        evidence = row.get("research_evidence") or {}
        actions = evidence.get("corporate_actions") or {}
        effective = split_dates(actions.get("data"))
        events = evidence.get("stock_splits", [])
        if (
            later
            or actions.get("status") != "available"
            or effective is None
            or any(last["day"] < d <= day for d in effective)
            or split_factor(symbol, last["day"], day) != 1
            or any(
                last["day"].replace("-", "")
                < str(e.get("date", "")).replace("-", "")
                <= day.replace("-", "")
                for e in events
            )
        ):
            basis_changed = True
            notes.append("月末后财报年度或拆股口径待核")
        else:
            cape = cape_at(history, last["years"], day, price, cpi)
            annual = compare(dict(last, price=price, day=day), cape)
            result.update(
                cape=cape,
                annual=annual,
                annual_end=fiscal["end"],
                filed=fiscal["filed"],
            )
    else:
        notes.append("缺当月可比的美国年报历史")
    # A blocked dated model cannot silently turn into the annual proxy.
    basis = op if op is not None else (result.get("annual") or {}).get("new")
    result["cape_risk"] = cape_context(result["cape"], (basis or {}).get("band"))
    notes.extend(result["cape_risk"]["flags"])
    if not basis:
        return result
    result["method"] = "fcff" if op else basis["method"]
    if not basis["band"]:
        if not op:
            notes.extend(basis["reasons"])
        return result
    joint = combine(basis, result["cape"] or {})
    result.update(band=basis["band"], legacy_intersection=joint)
    if not row.get("data_quality_clean") or row.get("data_quality_warnings"):
        notes.append("报表质量待核")
    elif (
        gate.get("state") not in ("frozen", "available")
        or gate.get("pending") != []
        or gate.get("gaps") != []
        or (row.get("valuation_review") or {}).get("hold_reason")
        or basis_changed
        or (row.get("continuity") or {}).get("state") in {"incomparable", "review_due"}
    ):
        notes.append("存在未核事项，暂停折价测算")
    elif op and not op["observation_frozen"]:
        result["paper_discount"] = entry_band(symbol, basis["band"])
        if gate.get("state") == "frozen":
            notes.append("主模型冻结")
    return result


def _check_cutoff(snapshot, row):
    """Use only the exchange-session verification archived with this scan."""
    report = snapshot["valuation"]
    monitor = snapshot["monitor"]
    gate = row["research_gate"]
    item = monitor["symbols"][row["symbol"]]
    start, assessed, scanned = (
        datetime.fromisoformat(v.replace("Z", "+00:00"))  # noqa: FURB162 - Python 3.9
        for v in (snapshot["close"], report["assessment_date"], monitor["as_of"])
    )
    if not (
        all(t.tzinfo for t in (start, assessed, scanned))
        and start <= assessed <= scanned
        and start.astimezone(MARKET_TIME).date().isoformat() == report["price_date"]
        and assessed.astimezone(MARKET_TIME).date().isoformat() == report["date"]
        and report["reviewed_at"] == monitor["as_of"] == gate["as_of"]
        and snapshot["mode"] == "close"
    ):
        raise ValueError("收盘日、数据采集及复核时间不符")
    if (
        snapshot["market_gaps"]
        or item["gaps"]
        or item["pending"]
        or item["pause_execution"]
    ):
        raise ValueError("市场数据、公告或事件仍待核实")
    if report["date"] == report["price_date"]:
        return None

    # A later NY calendar date need not mean a new trading session. Only a
    # completed-session check made by the collector can establish that here.
    # Old snapshots without this evidence keep their original date warning.
    check = snapshot.get("session_check")
    local = start.astimezone(MARKET_TIME)
    if not (
        isinstance(check, dict)
        and check.get("market") == snapshot["market"] == report.get("market") == "US"
        and check.get("close") == snapshot["close"]
        and check.get("verified_at") == monitor["as_of"]
        and local.hour * 100 + local.minute in SESSIONS["US"][2:]
        and local.second == local.microsecond == 0
        and scanned.astimezone(MARKET_TIME).date().isoformat() == report["date"]
        and row["price_date"] == report["price_date"]
        and snapshot.get("issues") == snapshot["market_gaps"] == []
        and item.get("status") == "ok"
        and item.get("review_required") is False
        and item["pause_execution"] is False
        and item["gaps"] == item["pending"] == []
    ):
        return None
    try:
        since = datetime.fromisoformat(monitor["since"].replace("Z", "+00:00"))  # noqa: FURB162
    except (KeyError, AttributeError, TypeError, ValueError):
        return None
    return local if since.tzinfo and since <= start else None


def evaluate(snapshot, panel_path=DEFAULT_PANEL, cpi_path=None):
    report = snapshot["valuation"]
    day = report["price_date"]
    output = {
        "version": "valuation-lab-2",
        "price_date": day,
        "execution": False,
        "rows": [],
        "gaps": [],
    }
    if snapshot.get("market") != "US":
        output["gaps"].append("仅适用于美股美元报表")
        return output
    try:
        latest, series, cpi, meta = prepare(panel_path, day, cpi_path)
        output.update(meta)
        if meta.get("cape_gap"):
            output["gaps"].append("席勒风险参考缺口（" + meta["cape_gap"] + "）")
    except (
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        OSError,
        ArithmeticError,
        IndexError,
    ) as exc:
        output["gaps"].append(f"历史面板不可用（{exc}），暂停历史比较")
        latest, series, cpi = {}, {}, {}
    for row in report["watchlist_assessments"]:
        symbol = row["symbol"]
        try:
            verified_close = _check_cutoff(snapshot, row)
            obs = _observation(
                row,
                day,
                report["date"],
                latest.get(symbol),
                series.get(symbol, {}),
                cpi,
                verified_close=verified_close,
            )
            if (snapshot.get("issues") or not output.get("last_month")) and obs.get(
                "paper_discount"
            ):
                obs["paper_discount"] = None
                obs["notes"].append("快照或财报面板校验未通过，暂停折价测算")
        except (
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            ArithmeticError,
            IndexError,
        ) as exc:
            obs = {
                "symbol": symbol,
                "execution": False,
                "notes": [f"研究模型输入无效（{exc}）"],
            }
        output["rows"].append(obs)
    return output


def _band(values):
    return " / ".join(f"{n:.2f}" for n in values) if values else "—"


def describe(lab):
    lines = [
        "",
        "## 经营预测与历史盈利复核（仅研究）",
        "",
        (
            "美元每股按低、中、高排列。FCFF 为前瞻经营假设，年报模型只使用已公开的年度数据。"
            "折价测算只使用一次中枢折扣，不能解除收盘冻结或触发交易。"
        ),
        *lab["gaps"],
        "",
        "| 公司 | 模型 | 估值敏感性 | 稳定月数 | CAPE 参照 | 折价测算 | 限制 |",
        "|---|---|---|---:|---|---|---|",
    ]
    for row in lab["rows"]:
        cape = row.get("cape") or {}
        method = {
            "operating_equity": "年报现金流",
            "fcff": "FCFF",
            "cycle": "周期均值",
            "dividend": "股息",
        }.get(row.get("method"), "—")
        note = "，".join(row["notes"]).replace("|", "／").replace("\n", " ")
        lines.append(
            f"| {row['symbol']} | {method} | {_band(row.get('band'))} | {cape.get('good_n', '—')} | "
            f"{_band(cape.get('band'))} | {_band(row.get('paper_discount'))} | {note} |"
        )
    if lab.get("version") == "valuation-lab-2":
        lines += [
            "",
            "席勒估值只提示风险。盈利结构改变、样本不足和估值分歧均不改变经营估值或成长筛选。",
            "季度信号只提示优先复查订单、毛利及回款，不能直接用于交易。",
        ]
        for row in lab["rows"]:
            g = row.get("growth") or {}
            if g.get("eligible"):
                stage = "连续高增长" if g["stage"] == "sustained" else "收入加速"
                lines.append(
                    f"- {row['symbol']} {stage}，收入同比 {g['revenue_yoy']:+.1%}，"
                    f"营业利润率同比 {g['margin_change'] * 100:+.1f} 个百分点。"
                )
        gaps = [
            r["symbol"]
            for r in lab["rows"]
            if (r.get("growth") or {}).get("stage", "missing") == "missing"
        ]
        if gaps:
            lines.append("季度信号暂不可核实的公司包括" + "、".join(gaps) + "。")
    return lines + [""]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--panel", type=Path, default=DEFAULT_PANEL)
    parser.add_argument("--cpi", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("请使用新文件名，保留原始存档")
    lab = evaluate(read(args.snapshot), args.panel, args.cpi)
    write_json(args.output, lab, immutable=True)
    print("\n".join(describe(lab)))
