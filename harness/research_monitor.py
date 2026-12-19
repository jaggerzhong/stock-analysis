"""Read-only industry and issuer monitoring. Never change watchlists or fair values.

Only manually checked primary evidence goes in references/research-monitor.json
events. Each event needs id, symbols, kind (policy/customer/earnings/industry),
summary, impact, source URL, published_at and verified_at. Add reviewed_at only
after reviewing the impact on assumptions. Optional lead_ids links the provider
IDs addressed in that review, e.g. ["filing:123", "calendar:456"].
"""

import json
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from analysis.longbridge_data import number
from analysis.sessions import SESSIONS
from harness.close_session import read_command

CONFIG = Path(__file__).resolve().parents[1] / "references" / "research-monitor.json"
LIMIT = 50
PERIODIC = re.compile(r"^(?:10-[QK]|[24]0-F)\b", re.IGNORECASE)
PROVIDER_IDS = ("filing:", "calendar:", "news:", "period:")
TOPICS = {
    "earnings": r"earnings|results|guidance|业绩|業績|季报|年报|财报|盈利",
    "policy": r"regulat|sanction|tariff|license|ban\b|export|监管|关税|许可|禁令|出口",
    "customer": r"customer|contract|order|deal\b|客户|合同|订单|采购|中标",
}


def _time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("An explicit timezone is required")
    return value.astimezone(timezone.utc)


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _url(value):
    if not _nonempty(value):
        return False
    parsed = urlsplit(value)
    return parsed.scheme in ("https", "http") and bool(parsed.hostname)


def _symbol(value):
    return (
        _nonempty(value)
        and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]*\.[A-Z]{2}", value)
        and value.rsplit(".", 1)[-1] in SESSIONS
    )


def _validate(config):
    if not isinstance(config, dict) or any(
        not isinstance(config.get(k), list) for k in ("themes", "events")
    ):
        raise ValueError("Invalid research monitor configuration")
    for key in ("themes", "events"):
        seen = set()
        for row in config[key]:
            if (
                not isinstance(row, dict)
                or not _nonempty(row.get("id"))
                or row["id"] in seen
                or not isinstance(row.get("symbols"), list)
                or not row["symbols"]
                or not all(_symbol(s) for s in row["symbols"])
            ):
                raise ValueError(f"Invalid or duplicate research {key} entry")
            seen.add(row["id"])
    for theme in config["themes"]:
        if (
            not all(
                _nonempty(theme.get(k)) for k in ("question", "verify", "falsifier")
            )
            or not isinstance(theme.get("indicators"), list)
            or not theme["indicators"]
            or not all(_nonempty(s) for s in theme["indicators"])
        ):
            raise ValueError(f"Missing research criteria for {theme['id']}")
    for event in config["events"]:
        if (
            event["id"].startswith(PROVIDER_IDS)
            or event.get("kind") not in (*TOPICS, "industry")
            or not _url(event.get("source"))
            or not all(_nonempty(event.get(field)) for field in ("summary", "impact"))
            or not isinstance(event.get("lead_ids", []), list)
            or not all(
                _nonempty(s) and s.startswith(PROVIDER_IDS)
                for s in event.get("lead_ids", [])
            )
        ):
            raise ValueError(f"Missing verification evidence for {event['id']}")
        verified = _time(event.get("verified_at"))
        if (
            _time(event.get("published_at")) > verified
            or _time(event.get("reviewed_at", verified)) < verified
        ):
            raise ValueError(f"Invalid evidence chronology for {event['id']}")


def _request(reader, *args):
    try:
        return reader(*args)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return None


def _scan(symbols, start, end, reader):
    # Calendar CLI accepts at most ten explicit symbols. Group dates may differ
    # from ext.local_date by one day and the provider may ignore --end.
    feeds = {}
    for i in range(0, len(symbols), 10):
        group = symbols[i : i + 10]
        args = [part for symbol in group for part in ("--symbol", symbol)]
        calendar = _request(
            reader,
            "finance-calendar",
            "report",
            *args,
            "--start",
            str(start.date() - timedelta(days=1)),
            "--end",
            str(end.date() + timedelta(days=15)),
        )
        for symbol in group:
            feeds[symbol] = {
                "calendar": calendar,
                "filing": _request(reader, "filing", symbol, "--count", str(LIMIT)),
                "news": _request(reader, "news", symbol, "--count", str(LIMIT)),
            }
    return feeds


def _calendar(payload, symbol, since, cutoff, gaps):
    if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
        gaps.add("calendar:unavailable")
        return []
    tz = ZoneInfo(SESSIONS[symbol.rsplit(".", 1)[-1]][0])
    first, today = (t.astimezone(tz).date() for t in (since, cutoff))
    reminders = {}
    for group in payload["list"]:
        if not isinstance(group, dict) or not isinstance(group.get("infos"), list):
            gaps.add("calendar:invalid_row")
            continue
        for item in group["infos"]:
            if not isinstance(item, dict) or not item.get("symbol"):
                gaps.add("calendar:invalid_row")
                continue
            if item["symbol"] != symbol:
                continue
            try:
                day = date.fromisoformat(item["ext"]["local_date"])
                if not first <= day <= today + timedelta(days=14):
                    continue
                if not item.get("id") or not _nonempty(item.get("content")):
                    raise ValueError
                # Scheduled releases also contain actual_* fields with empty values.
                reported = item.get("type") == "financial" and any(
                    row.get("type") in ("actual_eps", "actual_revenue")
                    and not isinstance(row.get("value_raw"), bool)
                    and number(row.get("value_raw")) is not None
                    for row in item.get("data_kv") or []
                    if isinstance(row, dict)
                )
                if (reported and day > today) or (
                    not reported and item.get("type") != "report"
                ):
                    raise ValueError
                identity = f"calendar:{item['id']}"
                reminders[identity] = {
                    "id": identity,
                    "date": str(day),
                    "timing": item.get("financial_market_time"),
                    "title": item["content"],
                    "source": "longbridge finance-calendar report",
                    "status": "reported_unverified" if reported else "scheduled",
                }
            except (ValueError, TypeError, KeyError):
                gaps.add("calendar:invalid_row")
    return sorted(reminders.values(), key=lambda item: (item["date"], item["id"]))


def _topic(title):
    for kind, pattern in TOPICS.items():
        if re.search(pattern, title, re.IGNORECASE):
            return kind
    return "industry"


def _candidates(feed, rows, since, cutoff, gaps):
    if not isinstance(rows, list):
        gaps.add(f"{feed}:unavailable")
        return []
    leads = {}
    oldest = cutoff
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise TypeError
            published = _time(row["publish_at" if feed == "filing" else "published_at"])
            oldest = min(oldest, published)
            if not since < published <= cutoff:
                continue
            name = row.get("file_name") if feed == "filing" else None
            title = name or row.get("title")
            if not _nonempty(title) or not row.get("id"):
                raise ValueError
            urls = row.get("file_urls")
            url = urls[0] if isinstance(urls, list) and urls else row.get("url")
            # A headline alone cannot create a verified event or pause trading.
            periodic = bool(name and PERIODIC.match(name.strip()))
            identity = f"{feed}:{row['id']}"
            leads[identity] = {
                "id": identity,
                "kind": "earnings" if periodic else _topic(title),
                "title": title,
                "published_at": published.isoformat(),
                "source": url if _url(url) else f"longbridge {feed}",
                "periodic_filing": periodic,
            }
        except (ValueError, TypeError, KeyError):
            gaps.add(f"{feed}:invalid_row")
    if len(rows) >= LIMIT and oldest > since:
        gaps.add(f"{feed}:window_truncated")
    return list(leads.values())


def _report(symbol, feeds, themes, events, since, cutoff):
    pending, reviewed_ids = [], set()
    for event in events:
        if symbol not in event["symbols"] or _time(event["verified_at"]) > cutoff:
            continue
        if "reviewed_at" in event and _time(event["reviewed_at"]) <= cutoff:
            reviewed_ids.add(event["id"])
            reviewed_ids.update(event.get("lead_ids", []))
        else:
            # Review obligations persist across scans, including before 'since'.
            pending.append({k: v for k, v in event.items() if k != "reviewed_at"})
    gaps = set()
    topics = [theme["id"] for theme in themes if symbol in theme["symbols"]]
    if not topics:
        gaps.add("theme:unmapped")
    reminders = _calendar(feeds.get("calendar"), symbol, since, cutoff, gaps)
    reminders = [r for r in reminders if r["id"] not in reviewed_ids]
    leads = [
        item
        for feed in ("filing", "news")
        for item in _candidates(feed, feeds.get(feed), since, cutoff, gaps)
        if item["id"] not in reviewed_ids
    ]
    leads.sort(key=lambda item: (item["published_at"], item["id"]), reverse=True)
    unavailable = all(
        f"{feed}:unavailable" in gaps for feed in ("filing", "news", "calendar")
    )
    return {
        "themes": topics,
        "status": "unavailable" if unavailable else "partial" if gaps else "ok",
        "verified": pending,
        "review_required": bool(pending),
        "reviewed_ids": sorted(reviewed_ids),
        "leads": leads,
        "earnings_calendar": reminders,
        "gaps": sorted(gaps),
        "pause_execution": bool(pending)
        or any(item["periodic_filing"] for item in leads)
        or any(r["status"] == "reported_unverified" for r in reminders),
    }


def monitor(symbols, *, since=None, as_of=None, config=None, reader=read_command):
    """Look for evidence in (since, as_of]. A fixed cutoff requires a frozen
    reader captured at that time. Live calendars carry no reliable historical
    publication time, so supplying as_of alone disables all live feeds.
    """
    if config is None:
        config = json.loads(CONFIG.read_text(encoding="utf-8"))
    _validate(config)
    symbols = list(dict.fromkeys(symbols))
    if not all(_symbol(s) for s in symbols):
        raise ValueError("Expected market-qualified company symbols")
    end = _time(as_of) if as_of is not None else datetime.now(timezone.utc)
    start = _time(since) if since is not None else end - timedelta(days=7)
    if start >= end:
        raise ValueError("since must precede as_of")
    live_disabled = as_of is not None and reader is read_command
    feeds = {} if live_disabled else _scan(symbols, start, end, reader)
    if as_of is None:
        end = datetime.now(timezone.utc)
    themes = [
        row for row in config["themes"] if set(row["symbols"]).intersection(symbols)
    ]
    return {
        "since": start.isoformat(),
        "as_of": end.isoformat(),
        "themes": themes,
        "symbols": {
            symbol: _report(
                symbol, feeds.get(symbol, {}), themes, config["events"], start, end
            )
            for symbol in symbols
        },
    }
