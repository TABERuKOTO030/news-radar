#!/usr/bin/env python3
"""Write site/data/feed.json to the data branch via the Contents API. Never prints tokens or file contents."""
import base64, json, os, sys, time, urllib.error, urllib.request

path, repo = sys.argv[1], os.environ["GITHUB_REPOSITORY"]
token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
if not token:
    sys.exit("GITHUB_TOKEN missing")
branch, dest = "data", "feed.json"
raw = open(path, "rb").read()
if not raw:
    sys.exit("feed.json empty")
content = base64.b64encode(raw).decode()

def api(method, url, payload=None):
    req = urllib.request.Request(
        url,
        data=None if payload is None else json.dumps(payload).encode(),
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "news-radar-feed-loop",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode()
            return r.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        return e.code, {"message": e.read().decode()[:200]}

get_url = f"https://api.github.com/repos/{repo}/contents/{dest}?ref={branch}"
put_url = f"https://api.github.com/repos/{repo}/contents/{dest}"
for attempt in range(4):
    st, meta = api("GET", get_url)
    payload = {
        "message": "feed " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "content": content,
        "branch": branch,
    }
    if st == 200 and meta.get("sha"):
        payload["sha"] = meta["sha"]
    st2, res = api("PUT", put_url, payload)
    if st2 in (200, 201):
        print("published data/" + dest, "http", st2, "bytes", len(raw))
        sys.exit(0)
    print("publish attempt", attempt + 1, "http", st2, "msg", str(res.get("message", ""))[:160])
    time.sleep(2)
sys.exit(1)
