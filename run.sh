#!/bin/sh
# Re-run the December 2026 report: five years of merged patches on
# lustre-release master, affiliations at the start, end of 2024 and now.
# Usage: ./run.sh /path/to/lustre-release [extra args...]
set -e
repo=${1:?usage: ./run.sh /path/to/lustre-release}; shift
here=$(cd "$(dirname "$0")" && pwd)
exec python3 "$here/lustre_contrib_stats.py" --repo "$repo" --fetch \
    --since 2021-12-10 --until 2026-12-10 \
    --snapshot "End of 2024=2024-12-31" \
    --intro "$here/reports/2026-12/intro.html" \
    --out "$here/out" "$@"
