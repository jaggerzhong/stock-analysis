"""Verify the same comparison is delivered to the reader and the CSV export."""

import csv
from copy import deepcopy

import pytest

from harness.investment_delta import write_changes


def _close(day="2026-12-18", symbol="A.US", split=None, **fields):
    row = {
        "symbol": symbol,
        "name": "A | B",
        "day": day,
        "price": 100,
        "currency": "USD",
        "band": [70, 90, 115],
        "source": "原复核",
        "entry": [60, 80],
        "state": "conditional",
        "legacy_state": "frozen",
        "decision": {"action": "交易冻结"},
        **fields,
    }
    return {
        "rows": [row],
        "thesis": {"companies": {symbol: {"last_split": split}}},
        "markets": {"US": {"day": day}, "HK": {"day": "2026-12-18"}},
    }


def _compare(folder, current, previous=None):
    inputs = deepcopy((current, previous))
    write_changes(current, previous, folder)
    assert inputs == (current, previous)
    text = (folder / "changes.md").read_text(encoding="utf-8")
    with (folder / "changes.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        assert " | ".join(x.replace("|", r"\|") for x in row.values()) in text
    return rows


def test_price_and_ranges_change_independently(tmp_path):
    new = _close("2026-12-21", entry=[64, 78], price=78, band=[76, 100, 117])
    (row,) = _compare(tmp_path, new, _close())
    assert row["收盘"] == "100.00 → 78.00"
    assert row["研究估值"] == "70.00–115.00 → 76.00–117.00"
    assert row["中枢"] == "90.00 → 100.00"
    assert row["条件上车区（原复核）"] == "60.00–80.00 → 64.00–78.00"
    assert "-22.00%" in row["价格与区间变化"]
    assert "收盘入区" in row["价格与区间变化"]
    assert "交易冻结" in row["状态与限制"]
    markdown = (tmp_path / "changes.md").read_text(encoding="utf-8")
    assert "美股 2026-12-18 → 2026-12-21" in markdown
    assert "港股 2026-12-18 → 2026-12-18" in markdown


@pytest.mark.parametrize(
    "old,new,label",
    [
        (90, 60, "收盘入区"),
        (60, 59, "收盘离区"),
        (59, 85, "跨过条件区"),
        (60, 60, "未变"),
    ],
)
def test_close_positions(tmp_path, old, new, label):
    (row,) = _compare(tmp_path, _close("2026-12-21", price=new), _close(price=old))
    assert label in row["价格与区间变化"]


def test_review_withdrawal_is_not_a_price_crossing(tmp_path):
    held = _close(state="review", decision={"action": "估值待复核"})
    (row,) = _compare(tmp_path, held, _close(price=70))
    assert row["条件上车区（原复核）"] == "60.00–80.00 → —"
    assert "估值待复核" in row["状态与限制"]
    assert "离区" not in row["价格与区间变化"]
    assert "同日收盘修订" in row["价格与区间变化"]
    (row,) = _compare(tmp_path, held, held)
    assert row["价格与区间变化"] == "无新收盘，未变"


@pytest.mark.parametrize(
    "change", [{"currency": "HKD"}, {"split": {"ex_date": "2026-12-21"}}]
)
def test_noncomparable_values_do_not_imply_losses(tmp_path, change):
    (row,) = _compare(tmp_path, _close("2026-12-21", price=50, **change), _close())
    assert "不可比" in row["价格与区间变化"] and "%" not in row["价格与区间变化"]
    assert row["收盘"] == "50.00"


def test_baseline_addition_and_removal(tmp_path):
    new = _close(symbol="B.HK", price=0.515, currency="HKD", state="missing", band=None)
    (first,) = _compare(tmp_path, new)
    assert first["价格与区间变化"] == "首次记录"
    added, removed = _compare(tmp_path, new, _close())
    assert added["收盘"] == "0.515" and added["单位"] == "HKD"
    assert added["研究估值"] == added["条件上车区（原复核）"] == "—"
    assert added["价格与区间变化"] == "新加入"
    assert removed["价格与区间变化"] == "已移出"
    assert removed["本期收盘日"] == "—" and removed["收盘"].endswith("→ —")
