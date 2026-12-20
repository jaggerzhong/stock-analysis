"""Publish a complete local research report from explicit, immutable inputs."""

import argparse
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.investment_current import build, export
from harness.investment_replay import replay
from harness.v24_replay import read
from harness.valuation_experiment import sha
from harness.valuation_history import write_json

ARCHIVE = Path(__file__).resolve().parent / "data" / "investment-close"


def _last_report():
    # Within a trading date HK closes before US, so the directory order is UTC order.
    return max(
        (
            p
            for market in ("HK", "US")
            for p in ARCHIVE.glob("????-??-??-" + market)
            if p.is_dir()
        ),
        default=None,
    )


def _scheduled(args):
    """Check the trigger exchange only. Each publication covers both markets."""
    from harness.research_run import BEIJING, latest_close

    now = datetime.now(BEIJING)
    close = latest_close(now, args.market)
    if close.astimezone(BEIJING).date() != now.date():
        print(f"跳过 {args.market}，北京时间今天没有新的已完成收盘")
        return False
    args.day = close.date().isoformat()
    args.out = ARCHIVE / f"{args.day}-{args.market}"
    args.previous = _last_report()
    if args.previous:
        _check_close(args.previous)
        if args.previous >= args.out:
            print(f"跳过 {args.market}，该时段或更新的报告已归档 {args.previous}")
            return False
    args.mode = "refresh"
    return True


def _check_close(folder):
    saved = read(folder / "manifest.json")
    if saved["mode"] != "close" or saved["output"]["current.json"] != sha(
        folder / "current.json"
    ):
        raise ValueError("上期报告校验失败")


def _published(out, market):
    _check_close(out)
    print(f"跳过 {market}，该时段已归档 {out}")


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
        from harness.investment_delta import write_changes

        source = {"us": args.us, "hk": args.hk}
        for key in ("events_us", "events_hk"):
            if getattr(args, key):
                source[key] = getattr(args, key)
        previous = None
        if args.previous:
            source["previous"] = args.previous / "current.json"
        before = {k: sha(v) for k, v in source.items()}
        if args.previous:
            _check_close(args.previous)
            previous = read(source["previous"])
        data = build(
            read(args.us),
            read(args.hk),
            previous,
            events_us=_events(args.events_us, "US"),
            events_hk=_events(args.events_hk, "HK"),
        )
        if before != {k: sha(v) for k, v in source.items()}:
            raise ValueError("采集证据在计算期间发生变化")
        if hasattr(args, "market") and data["markets"][args.market]["day"] != args.day:
            raise ValueError("触发市场的收盘日已变化，请重新运行")
        export(data, folder)
        write_changes(data, previous, folder)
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
    scheduled = modes.add_parser("scheduled", help="指定市场收盘后更新全表并对比上期")
    scheduled.add_argument("--market", required=True, choices=("US", "HK"))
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
    timed = args.mode == "scheduled"
    if timed and not _scheduled(args):
        return
    out = args.out
    if timed and out.is_dir():
        return _published(out, args.market)
    if out.exists() or out.is_symlink():
        raise FileExistsError("请使用新的报告目录")
    if args.mode == "refresh":
        _refresh(args)
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        folder = Path(tmp) / "staging"
        folder.mkdir()
        _run(args, folder)
        if timed and _last_report() != args.previous:
            if out.is_dir():
                return _published(out, args.market)
            raise ValueError("取数期间已有其他收盘报告发布，请重试")
        try:
            folder.rename(out)
        except OSError:
            if not timed or not out.is_dir():
                raise
            return _published(out, args.market)
    print(out.resolve() / "report.html")
    if timed:
        print("上期归档", args.previous or "无，首次建立基准")
        print(out.resolve() / "changes.md")
        print(out.resolve() / "changes.csv")


if __name__ == "__main__":
    main()
