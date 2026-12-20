"""Publish a complete local research report from explicit, immutable inputs."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.investment_current import build, export
from harness.investment_replay import replay
from harness.v24_replay import read
from harness.valuation_experiment import sha
from harness.valuation_history import write_json


def _events(path, market):
    if not path:
        return None
    item = read(path)
    if "monitor" not in item:
        return item
    if item.get("mode") != "events" or item.get("market") != market:
        raise ValueError("事件快照不属于指定市场")
    return item["monitor"]


def _run(args, folder):
    from harness.investment_report import render

    if args.mode == "close":
        source = {"us": args.us, "hk": args.hk}
        for key in ("events_us", "events_hk"):
            if getattr(args, key):
                source[key] = getattr(args, key)
        if args.previous:
            source["previous"] = args.previous / "current.json"
            saved = read(args.previous / "manifest.json")
            if saved["mode"] != "close" or saved["output"]["current.json"] != sha(
                source["previous"]
            ):
                raise ValueError("上期报告校验失败")
        before = {k: sha(v) for k, v in source.items()}
        data = build(
            read(args.us),
            read(args.hk),
            read(source["previous"]) if args.previous else None,
            events_us=_events(args.events_us, "US"),
            events_hk=_events(args.events_hk, "HK"),
        )
        if before != {k: sha(v) for k, v in source.items()}:
            raise ValueError("采集证据在计算期间发生变化")
        export(data, folder)
    else:
        data = replay(args.archive, args.previous, args.baseline, folder)
        before = {
            "protocol": data["protocol"],
            "archive": sha(args.archive / "evidence.json"),
            "observations": sha(args.previous / "observations.csv"),
            "benchmark": sha(args.baseline / "results.json"),
        }
    render(args.mode, data, folder / "report.html")
    write_json(
        folder / "manifest.json",
        {
            "mode": args.mode,
            "inputs": before,
            "output": {p.name: sha(p) for p in sorted(folder.iterdir()) if p.is_file()},
        },
    )


def _refresh(args):
    """Capture both regular sessions using the existing close and pending-event workflow."""
    from datetime import datetime

    from harness.research_run import latest_close, run

    for market in ("US", "HK"):
        path, snapshot = run(market)
        if snapshot["issues"]:
            raise ValueError(f"{market} 本次取数不完整，请复核 {path}")
        setattr(args, market.lower(), path.with_suffix(".json"))
    for market in ("US", "HK"):
        path = getattr(args, market.lower())
        if datetime.fromisoformat(read(path)["close"]) != latest_close(market=market):
            raise ValueError("两市采集期间出现新收盘，请重跑")
    args.mode = "close"
    args.events_us = args.events_hk = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    refresh = modes.add_parser("refresh", help="采集两个市场的最新收盘并汇总")
    refresh.add_argument("--out", type=Path, required=True)
    refresh.add_argument("--previous", type=Path)
    for mode in ("close", "replay"):
        p = modes.add_parser(mode)
        p.add_argument("--out", type=Path, required=True)
        p.add_argument("--previous", type=Path, required=mode == "replay")
        for k in ("us", "hk") if mode == "close" else ("archive", "baseline"):
            p.add_argument("--" + k, type=Path, required=True)
        if mode == "close":
            for k in ("events-us", "events-hk"):
                p.add_argument("--" + k, type=Path)
    args = parser.parse_args(argv)
    out = args.out
    if out.exists() or out.is_symlink():
        raise FileExistsError("请使用新的报告目录")
    if args.mode == "refresh":
        _refresh(args)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "staging"
        folder.mkdir()
        _run(args, folder)
        folder.rename(out)
    print(out.resolve() / "report.html")


if __name__ == "__main__":
    main()
