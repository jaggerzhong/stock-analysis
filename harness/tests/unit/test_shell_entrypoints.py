"""Exercise the real Bash wrappers from outside the repo without brokerage access."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HARNESS = Path(__file__).resolve().parents[2]
ALIASES = ("stock-harness.sh", "harness-run.sh", "daily-summary.sh")


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("cli")
    root = tmp_path / "skill checkout"
    scripts = root / "harness"
    scripts.mkdir(parents=True)
    for name in (*ALIASES, "legacy-harness.sh", "legacy-daily-summary.sh"):
        shutil.copy2(HARNESS / name, scripts / name)
    stub = tmp_path / "python3"
    stub.write_text('#!/bin/bash\npwd\nprintf "%s\\n" "$@"\nexit "${STUB_STATUS:-0}"\n')
    stub.chmod(0o755)
    for tool in ("longbridge", "pip3"):
        forbidden = tmp_path / tool
        forbidden.write_text('#!/bin/bash\necho unexpected "$0" >&2\nexit 77\n')
        forbidden.chmod(0o755)

    def invoke(*args, entry="stock-harness.sh", status=0):
        env = {**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "STUB_STATUS": str(status)}
        return subprocess.run(
            [scripts / entry, *args], cwd=tmp_path, env=env,
            text=True, capture_output=True, check=False,
        )

    return invoke, root


@pytest.mark.parametrize("entry", ALIASES)
def test_scheduled_default(run, entry):
    invoke, root = run
    result = invoke(entry=entry)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        str(root), "-m", "harness.research_run", "--market", "US", "--scheduled",
    ]
    assert not result.stderr


@pytest.mark.parametrize(("args", "expected"), [
    (["--daily"], ["--market", "US", "--scheduled"]),
    (["--research"], ["--market", "US", "--scheduled"]),
    (["--daily", "--market", "HK"], ["--market", "HK", "--scheduled"]),
    (["--latest", "--research"], ["--market", "US"]),
    (["--market", "HK", "--latest"], ["--market", "HK"]),
    (["--mode", "events", "--market", "HK"], ["--market", "HK", "--mode", "events"]),
    (["--mode", "weekly"], ["--market", "US", "--mode", "weekly"]),
])
def test_forwarding_and_exit_status(run, args, expected):
    invoke, root = run
    result = invoke(*args, entry="daily-summary.sh", status=19)
    assert result.returncode == 19, result.stderr
    assert result.stdout.splitlines() == [str(root), "-m", "harness.research_run", *expected]
    assert not result.stderr


@pytest.mark.parametrize("args", [
    ["--market"], ["--market", "XX"], ["--market", "US", "--market", "HK"],
    ["--mode"], ["--mode", "unknown"], ["--latest", "--mode", "weekly"],
    ["--daily", "--backtest"], ["--adjust", "--daily"], ["--legacy"],
    ["--legacy", "--adjust", "--apply"], ["--report", "--backtest"],
])
def test_conflicts_do_not_start_any_command(run, args):
    invoke, _ = run
    result = invoke(*args)
    assert result.returncode == 2
    assert not result.stdout
    assert "unexpected" not in result.stderr


@pytest.mark.parametrize("flag,script", [("--backtest", "./backtest.py"), ("--adjust", "./adjust-metrics.py")])
@pytest.mark.parametrize("prefix", [[], ["--legacy"]])
def test_explicit_legacy_diagnostics_only(run, flag, script, prefix):
    invoke, root = run
    result = invoke(*prefix, flag)
    assert result.returncode == 0
    assert "legacy" in result.stderr
    assert result.stdout.splitlines() == [str(root / "harness"), script]


def test_report_lists_paths_only(run):
    invoke, root = run
    archive = root / "harness" / "data" / "daily"
    empty = invoke("--legacy", "--report")
    assert empty.returncode == 0
    assert "No legacy reports" in empty.stdout
    archive.mkdir(parents=True)
    (archive / "report-2025-08-18.md").write_text("old holdings")
    result = invoke("--report")
    assert result.returncode == 0
    assert "legacy" in result.stderr
    assert result.stdout.strip() == "data/daily/report-2025-08-18.md"


def test_help_does_not_start_a_job(run):
    invoke, _ = run
    result = invoke("--help", status=19)
    assert result.returncode == 0
    assert "Usage:" in result.stdout
    assert not result.stderr


def test_legacy_daily_report_no_account_commands():
    script = (HARNESS / "legacy-daily-summary.sh").read_text()
    for command in ("longbridge positions", "option-analysis.py", "adjust-metrics.py"):
        assert command not in script
