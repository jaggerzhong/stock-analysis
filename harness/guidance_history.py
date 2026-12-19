"""Check issuer guidance or append a new AAPL/AMD/MRVL/NVDA earnings release.

python3 harness/guidance_history.py
python3 harness/guidance_history.py --add NVDA.US https://nvidianews.nvidia.com/news/...

The four regular quarterly formats are parsed from company HTML. Annual and
intra-quarter updates require manual transcription and review of the original.
This command never fills missing forecasts from subsequent reported results.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from datetime import date, datetime
from html import unescape
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

DATA = Path(__file__).resolve().parents[1] / "references" / "guidance-observations.json"
HOSTS = {
    "AAPL.US": {"www.apple.com"},
    "AMD.US": {"ir.amd.com"},
    "MRVL.US": {"investor.marvell.com"},
    "NVDA.US": {"nvidianews.nvidia.com"},
    "SMCI.US": {"www.supermicro.com", "ir.supermicro.com"},
    "BE.US": {"investor.bloomenergy.com"},
}
QUARTERS = ["first", "second", "third", "fourth"]


def check_url(symbol, url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in HOSTS[symbol]:
        raise ValueError(f"Unexpected issuer URL {url}")


def quarterly(symbol, url, html):
    check_url(symbol, url)
    plain = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1>", "", html, flags=re.IGNORECASE | re.DOTALL
    )
    text = " ".join(unescape(re.sub("<[^>]+>", " ", plain)).split())
    stamp = re.search(r"[A-Z][a-z]+ \d{1,2}, 20\d\d", text)
    if symbol == "AAPL.US":
        # The US newsroom publishes the target fiscal year and quarter in
        # its guidance paragraph. Do not treat later unquantified outlooks
        # or historical comparisons in the lead as a new forecast.
        guide = re.search(
            r"guidance for its fiscal (20\d\d) (first|second|third|fourth) quarter: "
            r"revenue between \$([\d.]+) billion and \$([\d.]+) billion",
            text,
            re.IGNORECASE,
        )
        actual = re.search(
            r"quarterly revenue of \$([\d.]+) billion", text, re.IGNORECASE
        )
        if not stamp or not guide or not actual:
            raise ValueError(f"Missing dated Apple forecast or actual {url}")
        return {
            "symbol": symbol,
            "day": datetime.strptime(stamp[0], "%B %d, %Y").date().isoformat(),
            "target": f"FY{guide[1]}Q{QUARTERS.index(guide[2].lower()) + 1}",
            "period": "quarter",
            "kind": "outlook",
            "mid": round((float(guide[3]) + float(guide[4])) * 500, 3),
            "last_actual": round(float(actual[1]) * 1000, 3),
            "url": url,
            "unit": "USDm",
            "previous_same": None,
            "previous_day": None,
            "previous_url": None,
        }
    title = re.search(
        r"(first|second|third|fourth) quarter.{0,35}?(20\d\d)",
        text[:170],
        re.IGNORECASE,
    )
    if not stamp or not title or "preliminary" in text[:120].lower():
        raise ValueError(f"Expected a regular quarterly press release {url}")
    day = datetime.strptime(stamp[0], "%B %d, %Y").date()
    quarter = QUARTERS.index(title[1].lower()) + 1
    year = int(title[2]) + int(quarter == 4)
    next_q = quarter % 4 + 1
    if symbol == "AMD.US":
        outlook = text.partition("Current Outlook")[2][:800]
        actual_re = r"Net revenue \$ ?([\d,.]+) "
        guide_re = r"expects revenue to be approximately"
    elif symbol in ("MRVL.US", "NVDA.US"):
        outlook = text
        actual_re = r"Revenue \$ ?([\d,.]+) "
        guide_re = r"revenue is expected to be"
    else:
        raise ValueError(f"Manual extraction required for {symbol}")
    guide = re.search(
        guide_re
        + r" \$([\d.]+)(?: (billion|million))?(?: to \$([\d.]+) (billion|million))?",
        outlook,
        re.IGNORECASE,
    )
    actual = re.search(actual_re, text, re.IGNORECASE)
    if not guide or not actual or not (guide[2] or guide[4]):
        raise ValueError(f"Missing quarterly guidance or results {url}")
    context = outlook[max(guide.start() - 245, 0) : guide.start()].lower()
    if not (
        str(year) in context
        and (QUARTERS[next_q - 1] in context or f"q{next_q}" in context)
    ):
        raise ValueError(f"Unconfirmed target period {url}")
    low = float(guide[1]) * (1000 if (guide[2] or guide[4]) == "billion" else 1)
    high = float(guide[3]) * (1000 if guide[4] == "billion" else 1) if guide[3] else low
    result = float(actual[1].replace(",", ""))
    prefix = text[max(0, actual.start() - 350) : actual.start()].lower()
    if "in thousands" in prefix or (
        symbol == "MRVL.US"
        and "combined gaap" in prefix
        and "in thousands" in text.lower()
    ):
        result /= 1000
    if "in billions" in prefix:
        # Prefer the unrounded figure in the income statement.
        result = float(
            re.search(r"Revenue \$ ([\d,]+) ", text[actual.end() :])[1].replace(",", "")
        )
    if not 0.25 < low / result < 4:
        raise ValueError(f"Please check currency units {url}")
    # Acquisition timing makes sequential growth misleading for these releases.
    # Keep the original amount for review, exclude from organic comparisons.
    scope = {
        "NVDA.US": {"2020-05-21": "Mellanox"},
        "MRVL.US": {"2018-09-06": "Cavium", "2021-06-07": "Inphi"},
        "AMD.US": {"2022-05-03": "Xilinx"},
    }
    acquisition = scope.get(symbol, {}).get(day.isoformat())
    record = {
        "symbol": symbol,
        "day": day.isoformat(),
        "target": f"FY{year}Q{next_q}",
        "period": "quarter",
        "kind": "outlook",
        "mid": round((low + high) / 2, 3),
        "last_actual": round(result, 3),
        "url": url,
        "unit": "USDm",
        "previous_same": None,
        "previous_day": None,
        "previous_url": None,
    }
    if acquisition:
        record.update(comparable=False, scope_change=acquisition)
    return record


def validate(rows):
    seen = {}
    for row in sorted(rows, key=lambda r: r["day"]):
        key = row["symbol"], row["target"]
        day = date.fromisoformat(row["day"])
        check_url(row["symbol"], row["url"])
        annual = row["period"] == "year"
        withdrawn = row["kind"] == "withdrawn"
        if withdrawn and (
            row["mid"] is not None
            or row.get("comparable") is not False
            or key not in seen
        ):
            raise ValueError(f"Invalid guidance withdrawal {key} {day}")
        if (
            row["period"] not in ("quarter", "year")
            or not re.fullmatch(
                r"FY20\d\d" + ("" if annual else r"Q[1-4]"), row["target"]
            )
            or row["kind"] not in ("outlook", "preliminary", "withdrawn")
            or row["unit"] != "USDm"
            or (not withdrawn and not (math.isfinite(row["mid"]) and row["mid"] > 0))
        ):
            raise ValueError(f"Invalid period or guidance {key} {day}")
        actual = row["last_actual"]
        if actual is not None and (
            annual
            or row["kind"] != "outlook"
            or not math.isfinite(actual)
            or actual <= 0
        ):
            raise ValueError(f"Unexpected comparison {key} {day}")
        previous = seen.get(key, {})
        if row["day"] == previous.get("day") or (
            row["previous_same"],
            row["previous_day"],
            row["previous_url"],
        ) != (previous.get("mid"), previous.get("day"), previous.get("url")):
            raise ValueError(f"Invalid revision chain {key} {day}")
        seen[key] = row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--add", nargs=2, metavar=("SYMBOL", "URL"))
    parser.add_argument("--file", type=Path, default=DATA)
    args = parser.parse_args()
    payload = json.loads(args.file.read_text(encoding="utf-8"))
    rows = payload["rows"]
    if args.add:
        symbol, url = args.add
        check_url(symbol, url)
        with urlopen(url, timeout=20) as response:
            check_url(symbol, response.geturl())
            record = quarterly(symbol, url, response.read().decode("utf-8"))
        if record not in rows:
            rows.append(record)
    validate(rows)
    if args.add:
        rows.sort(key=lambda r: (r["day"], r["symbol"], r["target"]))
        args.file.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    print(
        f"Validated {len(rows)} observations from {len({r['symbol'] for r in rows})} issuers."
    )


if __name__ == "__main__":
    main()
