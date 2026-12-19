#!/bin/bash
# Compatibility entrypoint for existing local schedules.
set -eu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/.."

usage() {
    cat <<'HELP'
Usage: harness/stock-harness.sh [--daily] [--research] [--latest] [--market US|HK]
       harness/stock-harness.sh --mode events|weekly [--market US|HK]
       harness/stock-harness.sh --legacy --report|--backtest|--adjust

Default, --daily and --research check for a newly completed session (US by default).
--latest runs a manual check of the latest completed session.
--mode events and --mode weekly run manually.
For other research options run python3 -m harness.research_run --help.
HELP
}

fail() {
    printf '%s\n' "$1" >&2
    usage >&2
    exit 2
}

case "${1:-}" in
    --legacy) shift; exec "$HERE/legacy-harness.sh" "$@" ;;
    --backtest|--adjust|--report) exec "$HERE/legacy-harness.sh" "$@" ;;
    --help|-h) usage; exit 0 ;;
esac

market=''
mode=''
latest=false
daily=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --daily|--research) daily=true ;;
        --latest) latest=true ;;
        --market)
            [[ -z "$market" && ( "${2:-}" == US || "${2:-}" == HK ) ]] || fail 'Specify one market, US or HK.'
            market="$2"
            shift ;;
        --mode)
            [[ -z "$mode" && ( "${2:-}" == events || "${2:-}" == weekly ) ]] || fail 'Specify one manual mode, events or weekly.'
            mode="$2"
            shift ;;
        *) fail "Unknown or conflicting argument $1" ;;
    esac
    shift
done

cmd=(python3 -m harness.research_run --market "${market:-US}")
if [[ -n "$mode" ]]; then
    [[ "$daily" == false && "$latest" == false ]] || fail 'Use manual modes separately from daily checks.'
    cmd+=(--mode "$mode")
elif [[ "$latest" == false ]]; then
    cmd+=(--scheduled)
fi
exec "${cmd[@]}"
