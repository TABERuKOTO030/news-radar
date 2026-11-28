# NEWS BREAK · 消息雷达

美股 + 币圈 + 宏观 消息面雷达（手机/电脑都能打开的 PWA）。

- 网页：GitHub Pages（本仓库 `site/`）
- 数据：GitHub Actions 每 5 分钟运行 `news.py --export`，抓取官方/权威来源，去重 + 交叉确认，生成 `site/data/feed.json` 并部署
- X 精选账号：由 `x_ingest.py` 写入 `data` 分支的 `x.json`
- 重大消息推送：`push_majors.py` → Supabase Edge Function `news-push`（Web Push）
- 本地版：`python3 news.py`（127.0.0.1）
