#!/bin/bash
# Export, push_majors, publish feed.json to the data branch, and kick a short
# Pages deploy, every ~5 minutes for ~5h45m. One failed cycle must not kill the loop.
# Never prints secrets.
set -u
cd "${GITHUB_WORKSPACE:-.}"
DUR=$((345 * 60))
CYCLE=300
START=$SECONDS
n=0
while [ $((SECONDS - START)) -lt $((DUR - 120)) ]; do
  n=$((n + 1))
  cstart=$SECONDS
  echo "::group::cycle $n $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  curl -sfL --max-time 20 "https://raw.githubusercontent.com/${GITHUB_REPOSITORY}/data/x.json?t=$(date +%s)" -o x.json \
    || echo '{"posts":[]}' > x.json
  if timeout -k 15 180 python3 -u news.py --export site/data/feed.json --x x.json --state state.json --trans trans.json; then
    timeout -k 10 60 python3 -u push_majors.py site/data/feed.json || echo "push_majors failed (cycle $n)"
    if timeout -k 10 60 python3 -u .github/scripts/publish_feed_data.py site/data/feed.json; then
      if gh workflow run publish-pages.yml -R "$GITHUB_REPOSITORY" --ref "${GITHUB_REF_NAME:-main}"; then
        echo "kicked publish-pages $(date -u +%Y-%m-%dT%H:%M:%SZ)"
      else
        echo "failed to kick publish-pages (cycle $n)"
      fi
    else
      echo "publish feed to data branch failed (cycle $n)"
    fi
  else
    echo "export failed (cycle $n) exit $?"
  fi
  echo "::endgroup::"
  elapsed=$((SECONDS - cstart))
  remain=$((CYCLE - elapsed))
  left=$((DUR - 120 - (SECONDS - START)))
  [ "$left" -le 0 ] && break
  if [ "$remain" -gt 0 ]; then
    [ "$remain" -gt "$left" ] && remain=$left
    echo "sleep ${remain}s until next cycle"
    sleep "$remain"
  fi
done
echo "loop finished after $n cycles"
