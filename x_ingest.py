#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 X 精选账号的最新帖子送进 消息面雷达（手机版）。

定时任务的做法（由 Grok Bot 例行任务执行）：
  1) 用 x 工具 search_posts_all 拉最新帖子（查询语句用:  python3 x_ingest.py --query  打印）
     参数: start_time = 现在-40分钟(UTC, ISO), max_results=25, sort_order=recency,
           expansions=["author_id"], post.fields=["created_at","public_metrics","author_id","lang"],
           user.fields=["username","name","verified_type"]；有 meta.next_token 时最多再翻 1 页。
  2) 把每页原样返回的 JSON 存成文件（如 /tmp/x1.json /tmp/x2.json）
  3) python3 /workspace/news-radar/x_ingest.py /tmp/x1.json [/tmp/x2.json]
     → 规范化、去重、合并进仓库 data 分支的 x.json（经 gh 认证写入），并立刻触发一次抓取部署。
不打印任何密钥；写入凭 gh 登录态（只有仓库主人能写）。
"""
import base64, json, os, re, subprocess, sys, time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from news import X_ACCOUNTS, translate_text, load_trans_cache, save_trans_cache  # 账号清单与分级只维护一处

REPO = "TABERuKOTO030/news-radar"
BRANCH = "data"
LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "v2", "x_latest.json")
KEEP_H = 48

def query():
    return "(" + " OR ".join("from:" + h for h in X_ACCOUNTS) + ") -is:retweet -is:reply"

def load_pages(paths):
    posts = []
    for p in paths:
        raw = open(p, encoding="utf-8").read()
        raw = raw[raw.index("{"): raw.rindex("}") + 1]          # 容忍工具输出外层的说明文字
        d = json.loads(raw)
        users = {u["id"]: u for u in (d.get("includes") or {}).get("users", [])}
        for t in d.get("data") or []:
            u = users.get(t.get("author_id"), {})
            handle = u.get("username") or (re.findall(r"x\.com/([^/]+)/status", t.get("url", "")) or [""])[0]
            pm = t.get("public_metrics") or {}
            posts.append(dict(id=t["id"], handle=handle, name=u.get("name", ""), text=t.get("text", ""),
                              url=t.get("url") or f"https://x.com/{handle}/status/{t['id']}", created_at=t.get("created_at"),
                              metrics=dict(like=pm.get("like_count", 0), repost=pm.get("retweet_count", 0), reply=pm.get("reply_count", 0),
                                           quote=pm.get("quote_count", 0), view=pm.get("impression_count", 0))))
    return posts

def gh(args, inp=None):
    r = subprocess.run(["gh"] + args, input=inp, capture_output=True, text=True)
    if r.returncode: raise RuntimeError(r.stderr.strip()[:300])
    return r.stdout

def main():
    if "--query" in sys.argv: print(query()); return
    paths = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not paths: print(__doc__); sys.exit(1)
    new = load_pages(paths)
    allowed = {h.lower() for h in X_ACCOUNTS}
    new = [p for p in new if p["handle"].lower() in allowed]
    sha, cur = None, []
    try:
        meta = json.loads(gh(["api", f"repos/{REPO}/contents/x.json?ref={BRANCH}"]))
        sha = meta["sha"]; cur = json.loads(base64.b64decode(meta["content"]).decode()).get("posts", [])
    except Exception as e:
        if "Not Found" not in str(e) and "404" not in str(e): raise
    by = {p["id"]: p for p in cur}
    added = sum(1 for p in new if p["id"] not in by)
    for p in new: by[p["id"]] = p
    cut = time.time() - KEEP_H * 3600
    def ts(p):
        try: return datetime.fromisoformat(p["created_at"].replace("Z", "+00:00")).timestamp()
        except Exception: return 0
    posts = sorted((p for p in by.values() if ts(p) > cut), key=ts, reverse=True)[:500]
    try:
        tpath = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trans.json")
        cache = load_trans_cache(tpath)
        for p in posts:
            if p.get("text_zh"): continue
            zh = translate_text(p.get("text") or "", cache)
            if zh and zh != (p.get("text") or ""):
                p["text_zh"] = zh
        save_trans_cache(tpath, cache)
    except Exception as e:
        print("（翻译跳过）", str(e)[:120])
    body = json.dumps({"updated": datetime.now(timezone.utc).isoformat(), "posts": posts}, ensure_ascii=False)
    os.makedirs(os.path.dirname(LOCAL), exist_ok=True)
    open(LOCAL, "w", encoding="utf-8").write(body)
    payload = {"message": f"x ingest +{added}", "branch": BRANCH, "content": base64.b64encode(body.encode()).decode(),
               "committer": {"name": "ledger", "email": "ledger@users.noreply.github.com"}}
    if sha: payload["sha"] = sha
    gh(["api", "-X", "PUT", f"repos/{REPO}/contents/x.json", "--input", "-"], json.dumps(payload))
    try: gh(["workflow", "run", "fetch.yml", "-R", REPO, "--ref", "main"])
    except Exception as e: print("（触发部署失败，下一轮定时抓取会带上）", str(e)[:120])
    print(f"X ingest ok: 本次 {len(new)} 条，新增 {added} 条，库内 {len(posts)} 条（48 小时）")

if __name__ == "__main__":
    main()
