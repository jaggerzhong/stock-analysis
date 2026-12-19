"""Offline sensitivity for two Alphabet Q4 revenue-tag changes, never a live feed."""

from copy import deepcopy
from datetime import date

from analysis.growth_regime import growth_signal


def _source(filed, accession, document):
    root = "https://www.sec.gov/Archives/edgar/data/1652044"
    return {
        "filed": filed,
        "accession": accession,
        "url": f"{root}/{accession.replace('-', '')}/{document}",
    }


# Transcribed from the indicated vintages, in USD millions. Each statement has
# current and prior consolidated revenue and operating income, then current CFO
# and purchases of PP&E. Q3 YoY uses single-quarter revenue, not the YTD total.
_VINTAGES = {
    2020: {
        "sources": {
            "nine": _source("2020-10-30", "0001652044-20-000050", "goog-20200930.htm"),
            "release": _source(
                "2021-02-02", "0001652044-21-000006", "googexhibit991q420.htm"
            ),
            "annual": _source(
                "2021-02-03", "0001652044-21-000010", "goog-20201231.htm"
            ),
            "q1": _source("2021-04-28", "0001652044-21-000020", "goog-20210331.htm"),
        },
        "annual": (182527, 41224, 161857, 34231, 65124, 22281),
        "nine": (125629, 25573, 115782, 24965, 42447, 16802),
        "q3_revenues": (46173, 40499),
        "release": (56898, 15651, 46075, 9266),
        "q1": (55314, 16437, 41159, 7977, 19289, 5942),
        "q2_filed": "2021-07-28",
    },
    2021: {
        "sources": {
            "nine": _source("2021-10-27", "0001652044-21-000057", "goog-20210930.htm"),
            "release": _source(
                "2022-02-01", "0001652044-22-000015", "googexhibit991q42021.htm"
            ),
            "annual": _source(
                "2022-02-02", "0001652044-22-000019", "goog-20211231.htm"
            ),
            "q1": _source("2022-04-27", "0001652044-22-000029", "goog-20220331.htm"),
        },
        "annual": (257637, 78714, 182527, 41224, 91652, 24640),
        "nine": (182312, 56829, 125629, 25573, 66718, 18257),
        "q3_revenues": (65118, 46173),
        "release": (75325, 21885, 56898, 15651),
        "q1": (68011, 20094, 55314, 16437, 25106, 9786),
        "q2_filed": "2022-07-27",
    },
}


def _periods(year, vintage):
    sources = vintage["sources"]
    annual = sources["annual"]
    q1 = sources["q1"]
    if not (
        sources["nine"]["filed"]
        < sources["release"]["filed"]
        <= annual["filed"]
        < q1["filed"]
        < vintage["q2_filed"]
    ):
        raise ValueError(f"FY{year} inconsistent filing sequence")
    q4 = tuple(a - b for a, b in zip(vintage["annual"], vintage["nine"]))
    if q4[:4] != vintage["release"]:
        raise ValueError(f"FY{year} Q4 residual differs from contemporaneous 8-K")
    # Q1 needs Q4 growth, but none of the Q1 numbers enter the Q4 observation.
    for end, filing, until, values, previous in (
        (f"{year}-12-31", annual, q1["filed"], q4, vintage["q3_revenues"]),
        (f"{year + 1}-03-31", q1, vintage["q2_filed"], vintage["q1"], (q4[0], q4[2])),
    ):
        revenue, income, prior, old_income, cfo, capex = values
        yield {
            "end": end,
            "filed": filing["filed"],
            "through": until,
            "accession": filing["accession"],
            "annual_accession": annual["accession"],
            "annual_filed": annual["filed"],
            "revenue": revenue * 1_000_000,
            "operating_income": income * 1_000_000,
            "prior_revenue": prior * 1_000_000,
            "prior_operating_income": old_income * 1_000_000,
            "revenue_yoy": revenue / prior - 1,
            "prev_revenue_yoy": previous[0] / previous[1] - 1,
            "margin": income / revenue,
            "prior_margin": old_income / prior,
            "fcf": (cfo - capex) * 1_000_000,
        }


def bridge(records):
    """Return a separate research panel. The original ranking inputs stay intact."""
    periods = {
        p["end"]: p
        for year, vintage in _VINTAGES.items()
        for p in _periods(year, vintage)
    }
    changes = []
    output = deepcopy(list(records))
    for row in output:
        original = row["growth"]
        p = periods.get(original.get("period"))
        if (
            row["symbol"] == "GOOGL.US"
            and p
            and original["stage"] == "missing"
            and row.get("quarter_key") == p["accession"]
            and row.get("accession") == p["annual_accession"]
            and row.get("filed") == p["annual_filed"]
            and date.fromisoformat(p["filed"])
            < date.fromisoformat(row["day"])
            <= date.fromisoformat(p["through"])
        ):
            signal = growth_signal({**p, "ok": True}, row["day"])
            if signal["stage"] != "missing":
                changes.append(
                    {
                        "day": row["day"],
                        "period": p["end"],
                        "original_reasons": original.get("reasons", []),
                        "stage": signal["stage"],
                        "eligible": signal["eligible"],
                    }
                )
                row["growth"] = signal
    return output, {
        "symbol": "GOOGL.US",
        "execution": False,
        "changed": len(changes),
        "changes": changes,
        "periods": periods,
        "cutoff": "filed < decision day <= through",
        "annual_tag": "Revenues",
        "nine_month_tag": "RevenueFromContractWithCustomerExcludingAssessedTax",
        "sources": {str(year): deepcopy(v["sources"]) for year, v in _VINTAGES.items()},
    }
