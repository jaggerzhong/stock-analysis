#!/bin/bash
# Historical single-day diagnostics. No default workflow or automatic changes.
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")"
echo 'Warning (legacy): daily direction metrics cannot validate valuation ranges. Keep these results separate from research runs.' >&2
if [[ $# -ne 1 ]]; then
    echo 'Usage: legacy-harness.sh --report|--backtest|--adjust' >&2
    exit 2
fi
case "$1" in
    --backtest)
        echo 'This updates the historical backtest and cumulative metrics files.' >&2
        exec python3 ./backtest.py ;;
    --adjust)
        echo 'Suggestions only. No configuration will be changed.' >&2
        exec python3 ./adjust-metrics.py ;;
    --report)
        # List old artifacts without printing private account data from pre-migration reports.
        shopt -s nullglob
        files=(data/daily/report-*.md data/daily/run-manifest-*.json data/backtests/backtest-*.json)
        if [[ -f data/metrics/cumulative_metrics.json ]]; then
            files+=(data/metrics/cumulative_metrics.json)
        fi
        if [[ ${#files[@]} -eq 0 ]]; then
            echo 'No legacy reports found.'
        else
            printf '%s\n' "${files[@]}"
        fi ;;
    *) echo 'Usage: legacy-harness.sh --report|--backtest|--adjust' >&2; exit 2 ;;
esac
