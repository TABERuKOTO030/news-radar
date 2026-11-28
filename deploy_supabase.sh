#!/bin/bash
# 一键开通推送后端（需要有效的 SUPABASE_ACCESS_TOKEN）。不打印任何密钥。
set -e
cd "$(dirname "$0")"
REF=wtkvkklhbjoiitfvkkne
python3 - <<'PY'
import json,os,urllib.request
sql=open('supabase/schema.sql').read()
req=urllib.request.Request(f"https://api.supabase.com/v1/projects/wtkvkklhbjoiitfvkkne/database/query",data=json.dumps({"query":sql}).encode(),method="POST",
  headers={"Authorization":"Bearer "+os.environ["SUPABASE_ACCESS_TOKEN"],"Content-Type":"application/json"})
print("schema:", urllib.request.urlopen(req,timeout=60).status)
PY
printf 'NEWS_CRON_SECRET=%s\n' "$(cat /workspace/chat-secrets/news_cron_secret)" > /tmp/.news_env && chmod 600 /tmp/.news_env
npx -y supabase secrets set --env-file /tmp/.news_env --project-ref $REF >/dev/null && rm -f /tmp/.news_env && echo "secret set"
npx -y supabase functions deploy news-push --project-ref $REF --no-verify-jwt --use-api --workdir . 2>&1 | grep -v notice | tail -3
gh secret set NEWS_CRON_SECRET -R TABERuKOTO030/news-radar < /workspace/chat-secrets/news_cron_secret && echo "gh secret set"
curl -s -X POST https://$REF.supabase.co/functions/v1/news-push -H 'content-type: application/json' -d '{"action":"ping"}'; echo
