"""Issuer evidence, historical timestamps and same-target chain checks."""

import json

import pytest

from harness.guidance_history import DATA, quarterly, validate

URL = "https://nvidianews.nvidia.com/news/test"
BODY = (
    "Results for First Quarter Fiscal 2024 May 24, 2023 "
    "in millions Revenue $7,192 $6,051 "
    "Outlook for second quarter of fiscal 2024: Revenue is expected to be $11.00 billion"
)


def test_new_quarter_does_not_imply_revision():
    row = quarterly("NVDA.US", URL, BODY)
    assert row["day"] == "2023-05-24"
    assert row["target"] == "FY2024Q2"
    assert (row["mid"], row["last_actual"]) == (11000, 7192)
    assert row["previous_same"] is None
    with pytest.raises(ValueError):
        quarterly("NVDA.US", URL, BODY.replace("second quarter", "third quarter"))
    with pytest.raises(ValueError):
        quarterly("NVDA.US", URL, BODY.replace("Results", "Preliminary Results"))


def test_year_rollover_and_unit_conversion():
    row = quarterly(
        "MRVL.US",
        "https://investor.marvell.com/news/test",
        "Fourth Quarter 2017 March 02, 2017 "
        "First Quarter of Fiscal 2018 Financial Outlook Revenue is expected to be "
        "$585 to $615 million. In thousands Net revenue $ 571,400 $ 626,092",
    )
    assert row["target"] == "FY2018Q1"
    assert (row["mid"], row["last_actual"]) == (600, 571.4)


def test_frozen_evidence_validates_and_rejects_false_anchors():
    rows = json.loads(DATA.read_text(encoding="utf-8"))["rows"]
    validate(rows)
    smci = [r for r in rows if r["symbol"] == "SMCI.US" and r["target"] == "FY2024"]
    raised = next(r for r in smci if r["day"] == "2024-01-29")
    assert (raised["previous_same"], raised["mid"]) == (10500, 14500)
    for field, wrong in (
        ("previous_same", 10000),
        ("previous_day", "2024-01-30"),
        ("previous_url", URL),
    ):
        with pytest.raises(ValueError):
            validate([{**r, field: wrong} if r is raised else r for r in smci])
    with pytest.raises(ValueError):
        validate([*smci, raised])


def test_apple_seasonality_control_and_early_termination():
    rows = [
        row
        for row in json.loads(DATA.read_text(encoding="utf-8"))["rows"]
        if row["symbol"] == "AAPL.US" and row["day"] <= "2020-02-17"
    ]
    regular = [r for r in rows if r["kind"] == "outlook"]
    assert [r["target"] for r in regular] == [
        f"FY{2016 + index // 4}Q{1 + index % 4}" for index in range(18)
    ]
    assert (rows[-1]["kind"], rows[-1]["mid"], rows[-1]["previous_same"]) == (
        "withdrawn",
        None,
        65000,
    )
    with pytest.raises(ValueError):
        validate(
            [{**row, "mid": 0} if row["kind"] == "withdrawn" else row for row in rows]
        )
    lowered = next(r for r in rows if r["day"] == "2019-01-02")
    assert (lowered["kind"], lowered["mid"], lowered["previous_same"]) == (
        "preliminary",
        84000,
        91000,
    )
    url = "https://www.apple.com/newsroom/test"
    lead = "January 26, 2016 quarterly revenue of $75.9 billion"
    guidance = "guidance for its fiscal 2016 second quarter: revenue between $50 billion and $53 billion"
    assert quarterly("AAPL.US", url, lead + " " + guidance)["mid"] == 51500
    with pytest.raises(ValueError):
        quarterly("AAPL.US", url, lead)
