#!/bin/bash
# Dispatch feed-loop.yml unless a run is already in_progress or queued.
# Used by the watchdog and the one-shot fetch job. Never prints tokens.
set -euo pipefail
WF="${WF:-feed-loop.yml}"
REPO="${GITHUB_REPOSITORY:?}"
REF="${GITHUB_REF_NAME:-main}"
json=$(gh run list -R "$REPO" --workflow "$WF" --limit 30 --json status)
n=$(printf '%s' "$json" | jq '[.[] | select(.status=="in_progress" or .status=="queued" or .status=="pending" or .status=="waiting" or .status=="requested")] | length')
if [ "${n:-0}" -gt 0 ]; then
  echo "feed-loop already running or queued ($n)"
  exit 0
fi
gh workflow run "$WF" -R "$REPO" --ref "$REF"
echo "started feed-loop on $REF"
