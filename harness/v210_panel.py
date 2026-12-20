"""Reporting-only supplements for gaps at the final close. Never a signal source."""

from datetime import date
from math import fsum

from harness.valuation_experiment import adjacent

# Consolidated USD millions. The public release defines availability. In
# particular, do not read NVDA's December filing into the November cut.
ADDITIONS = {
    "DUK.US": [
        (
            "2026-09-30",
            "2026-11-05",
            9104,
            2747,
            "https://www.sec.gov/Archives/edgar/data/1326160/000132616026000051/duk-20260930.htm",
        ),
        (
            "2026-06-30",
            "2026-08-04",
            7592,
            2049,
            "https://www.sec.gov/Archives/edgar/data/1326160/000132616026000040/duk-20260630.htm",
        ),
    ],
    "CEG.US": [
        (
            "2026-09-30",
            "2026-11-09",
            9550,
            2492,
            "https://www.sec.gov/Archives/edgar/data/1868275/000186827526000119/ceg-20260930.htm",
        )
    ],
    "NVDA.US": [
        (
            "2026-10-25",
            "2026-11-17",
            115844,
            77520,
            "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027",
        )
    ],
    "MRVL.US": [],
}


def reference(history, line):
    """Show last verifiable TTM as a reference only, preserving the original hold."""
    s, day = line["symbol"], line["asof"]
    if s not in ADDITIONS or line["four"] or day != "2026-11-30":
        return line
    cut = "2026-06-30" if s == "DUK.US" else day
    prior = history.disclosures(s, cut)
    releases = [
        {
            "end": end,
            "filed": filed,
            "revenue": revenue,
            "operating": income,
            "source": url,
        }
        for end, filed, revenue, income, url in ADDITIONS[s]
        if filed < day
    ]
    seq = (
        releases
        + [
            {**q, "source": src.get("source") or src["accession"]}
            for q, src in zip(prior["qs"], prior["context"]["quarter_sources"])
        ]
    )[:4]
    if (
        len(seq) != 4
        or any(not x["end"] < x["filed"] < day for x in seq)
        or any(
            not 80
            <= (date.fromisoformat(a["end"]) - date.fromisoformat(b["end"])).days
            <= 102
            for a, b in adjacent(seq)
        )
    ):
        raise ValueError("Unverified display-only quarterly sequence")
    rev = fsum(x["revenue"] for x in seq)
    op = fsum(x["operating"] for x in seq)
    return {
        **line,
        "basis": "TTM_reference",
        "report_only": True,
        "end": seq[0]["end"],
        "filed": seq[0]["filed"],
        "revenue": rev,
        "operating": op,
        "margin": op / rev,
        "latest_q_revenue": seq[0]["revenue"],
        "latest_q_operating": seq[0]["operating"],
        "report_sources": seq,
    }
