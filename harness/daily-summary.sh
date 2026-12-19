#!/bin/bash
# Existing schedules share the same defaults and validation as stock-harness.sh.
set -eu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$HERE/harness-run.sh" "$@"
