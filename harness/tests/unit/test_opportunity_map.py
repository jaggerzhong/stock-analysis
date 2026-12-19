"""Offline checks for research leads and exact watchlist membership."""

import json
from copy import deepcopy

import pytest

from analysis.opportunity_map import CONFIG, enumerate_nodes
from watchlist_utils import load_watchlist


def _node(**overrides):
    return {
        "id": "parts",
        "branch": "制造",
        "role": "精密零件",
        "question": "认证会推迟量产吗？",
        "alternatives": ["自制"],
        "candidates": ["AB.US", "AB.HK", "ABC.US"],
        "demand": ["签约数量"],
        "supply": ["已验收数量"],
        "falsifier": "客户改用自制零件。",
        "next_check": "核对采购方验收记录。",
        **overrides,
    }


def test_cross_industry_extension_uses_exact_theme_and_market_without_mutating_inputs():
    schema = {
        "version": 1,
        "themes": {"机器人": [_node(), _node(id="motors", candidates=["AB.US"])]},
    }
    watchlist = [" ab.us ", "AB.US", "ABCD.US", ".SPX.US"]
    original = deepcopy((schema, watchlist))
    first, second = enumerate_nodes("机器人", watchlist, config=schema)
    assert first["tracked"] == second["tracked"] == ["AB.US"]
    assert first["missing"] == ["AB.HK", "ABC.US"]
    assert second["missing"] == []
    first["candidates"].clear()
    first["alternatives"].clear()
    assert (schema, watchlist) == original
    with pytest.raises(ValueError, match="theme"):
        enumerate_nodes("机器", watchlist, config=schema)


def test_curated_roles_distinguish_memory_fuel_power_and_customers():
    watchlist = ["DRAM.US", "SNDK.US", "BE.US", "CEG.US", "MSFT.US", "TSLA.US"]
    rows = enumerate_nodes("ai", watchlist)
    nodes = {r["id"]: r for r in rows}
    assert len(rows) == len(nodes)
    assert nodes["hbm"]["tracked"] == nodes["dram"]["tracked"] == []
    assert "MU.US" in nodes["hbm"]["missing"]
    assert nodes["nand"]["tracked"] == ["SNDK.US"]
    assert nodes["fuel_cell"]["tracked"] == ["BE.US"]
    assert nodes["nuclear_power"]["tracked"] == ["CEG.US"]
    assert nodes["battery"]["tracked"] == ["TSLA.US"]
    for role in ("gas_supply", "gas_pipeline", "uranium", "nuclear_fuel"):
        assert not nodes[role]["tracked"] and nodes[role]["missing"]
    for role in ("cloud", "funding", "enterprise"):
        assert "MSFT.US" in nodes[role]["tracked"]
    assert nodes["permits"]["candidates"] == []
    assert nodes["permits"]["next_check"]
    assert all(r["source"] == "curated_leads" and "score" not in r for r in rows)


def test_deterministic_order_and_complete_partition_across_watchlist_variants():
    watched = load_watchlist()
    snapshot = enumerate_nodes("ai", watched)
    again = enumerate_nodes(" AI ", list(reversed(watched)), config=str(CONFIG))
    assert json.dumps(snapshot, ensure_ascii=False) == json.dumps(
        again, ensure_ascii=False
    )
    empty = enumerate_nodes("ai", [])
    assert [r["id"] for r in empty] == [r["id"] for r in snapshot]
    for initial, row in zip(empty, snapshot):
        assert initial["tracked"] == []
        assert initial["missing"] == row["candidates"]
        assert row["tracked"] == [s for s in row["candidates"] if s in watched]
        assert row["missing"] == [s for s in row["candidates"] if s not in watched]
        assert row["question"] and row["falsifier"] and row["next_check"]
        assert row["supply"] and row["demand"] and row["alternatives"]


@pytest.mark.parametrize(
    "nodes",
    [
        [],
        [_node(), _node()],
        [_node(candidates=["AB.US", "ab.us"])],
        [_node(candidates=["AB"])],
        [_node(demand=[])],
        [_node(supply=[" "])],
        [_node(next_check=None)],
        [_node(alternatives="text")],
    ],
)
def test_bad_nodes_fail_before_returning_partial_lists(nodes):
    with pytest.raises(ValueError):
        enumerate_nodes("other", [], config={"version": 1, "themes": {"other": nodes}})


def test_invalid_watchlist_and_config_fail_explicitly():
    with pytest.raises(TypeError):
        enumerate_nodes("ai", "NVDA.US")
    with pytest.raises(ValueError):
        enumerate_nodes("ai", ["NVDA"])
    with pytest.raises(ValueError):
        enumerate_nodes("ai", [], config={"version": 2, "themes": {"ai": [_node()]}})
