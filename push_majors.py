#!/usr/bin/env python3
"""GitHub Actions 里调用：把本轮新触发的重大消息交给 Supabase news-push 去推送（各设备的免打扰/频控在服务端做）。"""
import json, os, sys, urllib.request
sec = os.environ.get("NEWS_CRON_SECRET", "")
feed = json.load(open(sys.argv[1], encoding="utf-8"))
majors = feed.get("new_majors") or []
if not majors: print("no new majors"); sys.exit(0)
if not sec: print(f"{len(majors)} new majors, push secret not configured -> skip"); sys.exit(0)
req = urllib.request.Request("https://wtkvkklhbjoiitfvkkne.supabase.co/functions/v1/news-push", method="POST",
      data=json.dumps({"action": "broadcast", "majors": majors}).encode(),
      headers={"content-type": "application/json", "x-cron-secret": sec})
try: print(urllib.request.urlopen(req, timeout=60).read().decode()[:500])
except Exception as e: print("push failed:", str(e)[:200])
