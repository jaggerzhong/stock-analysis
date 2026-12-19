"""Enumerate curated research leads, including companies outside the watchlist.

Run python3 -m analysis.opportunity_map --theme ai [--config PATH].
Config v1 maps theme names to ordered node lists in the "themes" object.
The entries are hypotheses for verification, not historical constituents,
confirmed customer relationships, a market-wide scan, or a ranking.
"""

import argparse
import json
import re
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[1] / "references" / "opportunity-map.json"
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9_-]*(?:\.[A-Z0-9_-]+)*\.[A-Z]{2,5}")


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Expected nonempty text for {field}")
    return value.strip()


def _symbols(values, *, watchlist=False):
    if not isinstance(values, list):
        raise TypeError("Expected a list of market-qualified symbols")
    result = []
    for raw in values:
        symbol = _text(raw, "symbol").upper()
        # The local watchlist also contains benchmarks such as .SPX.US.
        code = symbol.removeprefix(".") if watchlist else symbol
        if not SYMBOL.fullmatch(code):
            raise ValueError(f"Invalid market-qualified symbol {symbol!r}")
        result.append(symbol)
    if not watchlist and len(result) != len(set(result)):
        raise ValueError("Duplicate candidate within one node")
    return result


def enumerate_nodes(theme: str, watchlist: list, *, config=None) -> list[dict]:
    """Partition each ordered node by exact ticker and exchange, without writes.

    Pass a v1 dict or a path to its UTF-8 JSON representation. A company may
    occupy multiple roles. Empty candidate lists keep unmapped roles visible.
    """
    if config is None:
        config = CONFIG
    if isinstance(config, (str, Path)):
        config = json.loads(Path(config).read_text(encoding="utf-8"))
    if (
        not isinstance(config, dict)
        or type(config.get("version")) is not int
        or config["version"] != 1
        or not isinstance(config.get("themes"), dict)
    ):
        raise ValueError("Expected opportunity map version 1 with a themes object")

    key = _text(theme, "theme").casefold()
    matches = [
        nodes
        for name, nodes in config["themes"].items()
        if _text(name, "theme").casefold() == key
    ]
    if len(matches) != 1 or not isinstance(matches[0], list) or not matches[0]:
        raise ValueError(f"Unknown, ambiguous or empty theme {theme!r}")

    tracked = set(_symbols(watchlist, watchlist=True))
    rows = []
    seen = set()
    for node in matches[0]:
        if not isinstance(node, dict):
            raise TypeError("Expected a research node object")
        row = {"theme": key, "source": "curated_leads"}
        for field in ("id", "branch", "role", "question", "falsifier", "next_check"):
            row[field] = _text(node.get(field), field)
        if row["id"] in seen:
            raise ValueError(f"Duplicate node {row['id']!r}")
        seen.add(row["id"])
        for field in ("alternatives", "demand", "supply"):
            values = node.get(field)
            if not isinstance(values, list) or not values:
                raise ValueError(f"Expected nonempty {field} list in {row['id']}")
            row[field] = [_text(v, field) for v in values]
        candidates = _symbols(node.get("candidates"))
        row["candidates"] = candidates
        row["tracked"] = [s for s in candidates if s in tracked]
        row["missing"] = [s for s in candidates if s not in tracked]
        rows.append(row)
    return rows


def main():
    from watchlist_utils import load_watchlist

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--theme", default="ai")
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    try:
        rows = enumerate_nodes(args.theme, load_watchlist(), config=args.config)
    except (TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
