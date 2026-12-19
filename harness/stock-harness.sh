#!/bin/bash
# Named entrypoint for the research workflow.
set -eu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$HERE/harness-run.sh" "$@"
