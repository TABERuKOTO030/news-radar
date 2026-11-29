#!/bin/bash
# At the end of a still-running loop job: dispatch the next run if none is queued.
# The current run is in_progress, so do not treat that as a reason to skip.
# Never prints tokens.
set -euo pipefail
WF="${WF:-feed-loop.yml}"
REPO="${GITHUB_REPOSITORY:?}"
REF="${GITHUB_REF_NAME:-main}"
json=$(gh run list -R "$REPO" --workflow "$WF" --limit 30 --json status)
n=$(printf '%s' "$json" | jq '[.[] | select(.status=="queued" or .status=="pending" or .status=="waiting" or .status=="requested")] | length')
if [ "${n:-0}" -gt 0 ]; then
  echo "feed-loop already queued ($n), skip requeue"
  exit 0
fi
gh workflow run "$WF" -R "$REPO" --ref "$REF"
echo "requeued feed-loop on $REF"
