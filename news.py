#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
消息面雷达 · News Radar
美股 + 币圈 消息面实时监控。只用 Python 标准库，无需安装任何东西、无需 API Key。

运行:  python3 news.py        (会自动打开浏览器 http://127.0.0.1:8765 ，关掉终端窗口即退出)

数据全部来自公开接口 / RSS，所有条目都带原文链接；抓不到的源会在页面里如实标红，不会编造。
"""
import gzip, hashlib, html, json, os, re, socket, ssl, sys, threading, time, webbrowser
import urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765
# SEC 要求访问 EDGAR 时在 User-Agent 里写明联系方式。想更规范可改成你自己的邮箱。
SEC_CONTACT = "NewsRadar personal-use news-radar-user@example.com"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
KEEP_HOURS = 24 * 7          # 服务器最多保留 7 天
DEFAULT_WATCH = ["BTC", "ETH", "ZEC", "NVDA", "MU"]

# ───────────────────────── 网络 ─────────────────────────
def make_ctx():
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):   # 某些 macOS python 缺证书
        try: ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")
        except Exception: pass
    return ctx
CTX = make_ctx()

def http_get(url, ua=BROWSER_UA, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": ua, "Accept": "*/*", "Accept-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        data = r.read()
        if r.headers.get("Content-Encoding") == "gzip" or data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
    return data

def get_json(url, ua=BROWSER_UA):
    return json.loads(http_get(url, ua).decode("utf-8-sig"))

# ───────────────────────── 解析工具 ─────────────────────────
TAG_RE = re.compile(r"<[^>]+>")
def clean(s, n=None):
    s = html.unescape(TAG_RE.sub(" ", s or ""))
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n] if n else s

def parse_time(s):
    if not s: return None
    s = s.strip()
    if s.startswith("<![CDATA["): s = s[9:-3].strip()
    try:
        d = parsedate_to_datetime(s)
        if d.tzinfo is None: d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except Exception: pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None: d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except Exception: pass
    try:   # investing.com: 无时区，实测为 UTC
        return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except Exception: return None

def lname(t): return t.rsplit("}", 1)[-1]

def parse_feed(data):
    txt = data.decode("utf-8", "replace")
    txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", txt)
    root = ET.fromstring(txt.encode("utf-8"))
    out = []
    for el in root.iter():
        n = lname(el.tag)
        if n not in ("item", "entry"): continue
        f = {"title": "", "link": "", "time": None, "summary": "", "source": ""}
        for c in el:
            k = lname(c.tag)
            if k == "title": f["title"] = clean(c.text)
            elif k == "link":
                f["link"] = (c.get("href") or c.text or "").strip() if not f["link"] or c.get("rel") == "alternate" else f["link"]
            elif k in ("pubDate", "published", "updated", "date") and f["time"] is None:
                f["time"] = parse_time(c.text)
            elif k in ("description", "summary", "content") and not f["summary"]:
                f["summary"] = clean(c.text, 260)
            elif k == "source": f["source"] = clean(c.text)
        if f["title"] and f["link"]: out.append(f)
    return out

# ───────────────────────── 分类 ─────────────────────────
CRYPTO_RE = re.compile(r"\b(bitcoin|btc|ethereum|ether|eth|crypto\w*|stablecoin\w*|usdt|usdc|tether|solana|zcash|zec|xrp|ripple|dogecoin|doge|binance|coinbase|defi|altcoin\w*|memecoin\w*|blockchain|token\w*|onchain|on-chain|satoshi|miner[s]?|hyperliquid|bnb|circle|microstrategy|strategy inc|etf flows?)\b", re.I)
MACRO_RE = re.compile(r"\b(fed|fomc|federal reserve|powell|rate cuts?|rate hikes?|interest rates?|inflation|cpi|ppi|pce|nonfarm|payrolls?|jobs report|unemployment|jobless|gdp|treasury|yields?|tariffs?|recession|central bank|ecb|boj|bank of japan|debt ceiling|shutdown|trade war|sanctions?|opec|oil prices?|dollar)\b", re.I)
STOCK_RE = re.compile(r"\b(stocks?|shares|equit(?:y|ies)|nasdaq|s&p|dow|wall street|earnings|guidance|ipo|nvidia|nvda|micron|semiconductors?|chips?|ai|tesla|apple|microsoft|amazon|meta|alphabet|google|broadcom|amd|intel|market[s]?|rally|selloff|sell-off|futures|8-k|10-q|10-k|sec|buyback|dividend|analyst)\b", re.I)

def detect_cats(text):
    c = []
    if CRYPTO_RE.search(text): c.append("crypto")
    if MACRO_RE.search(text): c.append("macro")
    if STOCK_RE.search(text): c.append("stocks")
    return c

# ───────────────────────── 来源登记 ─────────────────────────
# tier: A 官方一手 / B 权威媒体 / C 聚合·社区
# need_match: 综合类源，只保留命中金融关键词的条目
RSS_SOURCES = [
 dict(id="fed_all",  name="美联储 新闻稿",   pub="Federal Reserve", tier="A", url="https://www.federalreserve.gov/feeds/press_all.xml", cats=["macro"], iv=60),
 dict(id="fed_mon",  name="美联储 货币政策", pub="Federal Reserve", tier="A", url="https://www.federalreserve.gov/feeds/press_monetary.xml", cats=["macro"], iv=60),
 dict(id="fed_spch", name="美联储 官员讲话", pub="Federal Reserve", tier="A", url="https://www.federalreserve.gov/feeds/speeches.xml", cats=["macro"], iv=120),
 dict(id="sec_pr",   name="SEC 新闻稿",      pub="SEC", tier="A", url="https://www.sec.gov/news/pressreleases.rss", cats=["stocks"], iv=120, ua="sec"),
 dict(id="bea",      name="BEA 经济数据发布", pub="BEA", tier="A", url="https://apps.bea.gov/rss/rss.xml", cats=["macro"], iv=180),
 dict(id="cftc",     name="CFTC 新闻稿",     pub="CFTC", tier="A", url="https://www.cftc.gov/RSS/RSSGP/rssgp.xml", cats=["macro"], iv=300),
 dict(id="cnbc_top", name="CNBC 头条",       pub="CNBC", tier="B", url="https://www.cnbc.com/id/100003114/device/rss/rss.html", cats=[], need_match=True, iv=60),
 dict(id="cnbc_mkt", name="CNBC 金融市场",   pub="CNBC", tier="B", url="https://www.cnbc.com/id/10000664/device/rss/rss.html", cats=["stocks"], iv=60),
 dict(id="cnbc_eco", name="CNBC 经济",       pub="CNBC", tier="B", url="https://www.cnbc.com/id/20910258/device/rss/rss.html", cats=["macro"], iv=120),
 dict(id="wsj_mkt",  name="WSJ 市场",        pub="WSJ", tier="B", url="https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", cats=["stocks"], iv=90),
 dict(id="mw_top",   name="MarketWatch 头条", pub="MarketWatch", tier="B", url="https://feeds.content.dowjones.io/public/rss/mw_topstories", cats=["stocks"], iv=90),
 dict(id="mw_bull",  name="MarketWatch 快讯", pub="MarketWatch", tier="B", url="https://feeds.content.dowjones.io/public/rss/mw_bulletins", cats=["stocks"], iv=60),
 dict(id="ft_mkt",   name="FT 市场",         pub="Financial Times", tier="B", url="https://www.ft.com/markets?format=rss", cats=["stocks"], iv=120),
 dict(id="nyt_biz",  name="纽约时报 商业",   pub="New York Times", tier="B", url="https://rss.nytimes.com/services/xml/rss/nyt/Business.xml", cats=[], need_match=True, iv=180),
 dict(id="bbc_biz",  name="BBC 商业",        pub="BBC", tier="B", url="https://feeds.bbci.co.uk/news/business/rss.xml", cats=[], need_match=True, iv=180),
 dict(id="coindesk", name="CoinDesk",        pub="CoinDesk", tier="B", url="https://www.coindesk.com/arc/outboundfeeds/rss?outputType=xml", cats=["crypto"], iv=60),
 dict(id="theblock", name="The Block",       pub="The Block", tier="B", url="https://www.theblock.co/rss.xml", cats=["crypto"], iv=60),
 dict(id="cointel",  name="Cointelegraph",   pub="Cointelegraph", tier="C", url="https://cointelegraph.com/rss", cats=["crypto"], iv=90),
 dict(id="decrypt",  name="Decrypt",         pub="Decrypt", tier="C", url="https://decrypt.co/feed", cats=["crypto"], iv=120),
 dict(id="invest",   name="Investing.com",   pub="Investing.com", tier="C", url="https://www.investing.com/rss/news.rss", cats=[], need_match=True, iv=90),
]
# Google News 搜索：用来拿 Reuters / Bloomberg / AP 等没有公开 RSS 的标题，按条目里的真实发布方定级
GN_FIXED = [
 ("gn_reuters",  "Reuters(经 Google 新闻)",   "site:reuters.com (stocks OR Fed OR bitcoin OR crypto OR tariffs OR inflation OR Nasdaq) when:1d"),
 ("gn_bbg",      "Bloomberg(经 Google 新闻)", "site:bloomberg.com (stocks OR Fed OR bitcoin OR crypto OR tariffs OR Nasdaq OR Treasury) when:1d"),
 ("gn_ap",       "AP(经 Google 新闻)",        "site:apnews.com (stocks OR Fed OR inflation OR tariffs OR bitcoin) when:1d"),
 ("gn_etf",      "Google 新闻:比特币ETF/监管", "(bitcoin ETF OR crypto SEC OR stablecoin regulation OR crypto bill) when:1d"),
]
PUB_TIER_B = {"reuters","bloomberg","cnbc","the wall street journal","wsj","wall street journal","associated press","ap news","ap","financial times","barron's","barrons","marketwatch","coindesk","the block","the new york times","bbc","bbc news","the economist","nikkei asia","bloomberg.com","reuters.com","wsj.com","cnbc.com","ft.com","barrons.com","coindesk.com","theblock.co"}
PUB_TIER_A = {"sec.gov","federal reserve","u.s. securities and exchange commission","u.s. department of the treasury","federalreserve.gov"}

CRYPTO_NAMES = {"BTC":"Bitcoin","ETH":"Ethereum","ZEC":"Zcash","SOL":"Solana","XRP":"XRP","DOGE":"Dogecoin","BNB":"BNB","HYPE":"Hyperliquid",
                "SUI":"Sui","ADA":"Cardano","AVAX":"Avalanche","LINK":"Chainlink","TON":"Toncoin","LTC":"Litecoin","XMR":"Monero","PEPE":"Pepe","TRX":"Tron","ARB":"Arbitrum"}
CRYPTO_ONLY_ALIASES = {"BTC":["bitcoin","比特币"],"ETH":["ethereum","ether","以太坊"],"ZEC":["zcash"]}

EXCH_ALLOW = re.compile(r"list|delist|futures|perpetual|launch|suspend|resum|maintenance|migrat|swap|hack|security|incident|collateral|margin|halt|redenom|dividend|stock|tradfi|bstock|etf|regulat|licen|reserve|merge|rebrand|hard ?fork|upgrade", re.I)
EXCH_DENY  = re.compile(r"campaign|giveaway|reward|to-earn|trade to|p2p|competition|promotion|how to|quest|voucher|zero maker|airdrop|earn |bonus|learn", re.I)

# ───────────────────────── 状态 ─────────────────────────
LOCK = threading.Lock()
STORE = {}      # task_id -> list[item]
HEALTH = {}     # task_id -> dict(name,tier,ok,err,last_ok,last_try,n,newest)
NEXT_DUE = {}   # task_id -> ts
INFLIGHT = set()
TASKS = {}      # task_id -> dict(fn, name, tier, iv)
PRICES = {"data": {}, "fng": None, "cal": [], "ts": 0, "errs": {}}
SEC_MAP = {"ts": 0, "by_ticker": {}}
WANTED = {"wl": list(DEFAULT_WATCH), "seen": time.time()}
POOL = ThreadPoolExecutor(max_workers=10)

def mk_item(title, link, ts, pub, tier, cats, summary="", note="", src="", nocluster=False, kind="web"):
    h = hashlib.sha1((link or title).encode("utf-8", "ignore")).hexdigest()[:12]
    return dict(id=h, title=title, link=link, ts=ts, pub=pub, tier=tier, cats=cats, summary=summary,
                note=note, src=src, nocluster=nocluster, kind=kind)

NOISE_RE = re.compile(r"\b(sells|buys|purchases|acquires|sold|bought)\s+\$?[\d.,]+\s?[kmb]?\b|black friday only|% off|investingpro|horoscope|davis cup|nfl|nba|nhl|stock price, news, quote|stock price & news", re.I)

def finish(cfg_cats, need_match, title, summary):
    kw = detect_cats(title + " " + summary)
    if need_match and not kw: return None
    cats = list(dict.fromkeys(list(cfg_cats) + kw))
    return cats or ["stocks"]

# ───────────────────────── 抓取任务 ─────────────────────────
def task_rss(cfg):
    ua = SEC_CONTACT if cfg.get("ua") == "sec" else BROWSER_UA
    items = []
    for f in parse_feed(http_get(cfg["url"], ua)):
        ts = f["time"]
        if ts is None or ts > time.time() + 3600: continue
        cats = finish(cfg["cats"], cfg.get("need_match"), f["title"], f["summary"])
        if cats is None or NOISE_RE.search(f["title"]): continue
        items.append(mk_item(f["title"], f["link"], ts, cfg["pub"], cfg["tier"], cats, f["summary"], src=cfg["name"]))
    return items

def pub_tier(pub):
    p = pub.lower().strip()
    if p in PUB_TIER_A: return "A"
    if p in PUB_TIER_B: return "B"
    return "C"

def task_gn(cfg):
    q = urllib.parse.quote(cfg["query"])
    url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    items = []
    for f in parse_feed(http_get(url)):
        ts = f["time"]
        if ts is None or ts > time.time() + 3600: continue
        title, pub = f["title"], f["source"]
        if not pub and " - " in title: title, pub = title.rsplit(" - ", 1)
        elif pub and title.endswith(" - " + pub): title = title[: -len(pub) - 3]
        pub = pub or "未知来源"
        cats = finish(cfg.get("cats", []), cfg.get("need_match", False), title, f["summary"])
        if cats is None or NOISE_RE.search(title): continue
        items.append(mk_item(title, f["link"], ts, pub, pub_tier(pub), cats, "", src=cfg["name"]))
    return items

def task_binance(cfg):
    d = get_json("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query?type=1&pageNo=1&pageSize=10")
    items = []
    for cat in d["data"]["catalogs"]:
        if cat["catalogId"] not in (48, 49, 161): continue
        for a in cat["articles"]:
            t = a["title"]
            if EXCH_DENY.search(t) or not EXCH_ALLOW.search(t): continue
            items.append(mk_item(t, "https://www.binance.com/en/support/announcement/" + a["code"], a["releaseDate"] / 1000,
                                 "Binance", "A", ["crypto"], note=cat["catalogName"], src=cfg["name"], nocluster=True))
    return items

def task_okx(cfg):
    d = get_json("https://www.okx.com/api/v5/support/announcements?page=1")
    items = []
    for a in d["data"][0]["details"]:
        t = a["title"]
        if EXCH_DENY.search(t) or EXCH_DENY.search(a["url"]) or not EXCH_ALLOW.search(t): continue
        items.append(mk_item(t, a["url"], int(a["pTime"]) / 1000, "OKX", "A", ["crypto"], note=a["annType"].replace("announcements-", ""), src=cfg["name"], nocluster=True))
    return items

def task_bybit(cfg):
    d = get_json("https://api.bybit.com/v5/announcements/index?locale=en-US&limit=20")
    items = []
    for a in d["result"]["list"]:
        t = a["title"]
        if EXCH_DENY.search(t) or a["type"]["key"] in ("latest_activities",) or not EXCH_ALLOW.search(t): continue
        items.append(mk_item(t, a["url"], a["publishTime"] / 1000, "Bybit", "A", ["crypto"], note=a["type"]["title"], src=cfg["name"], nocluster=True))
    return items

FORM_ZH = {"8-K": "重大事项公告 8-K", "10-Q": "季报 10-Q", "10-K": "年报 10-K", "6-K": "外国发行人公告 6-K", "20-F": "年报 20-F",
           "S-1": "招股/注册 S-1", "S-3": "货架注册 S-3", "SC 13D": "大股东权益披露 13D", "SC 13G": "持股披露 13G", "424B5": "增发说明书 424B5"}
ITEM_ZH = {"1.01":"签订重大协议","1.02":"终止重大协议","2.01":"完成收购/处置资产","2.02":"业绩与财务状况","2.03":"新增重大债务","2.05":"重组/裁员成本",
           "2.06":"重大减值","3.01":"退市/不合规通知","3.02":"未注册股权发行","4.01":"更换审计师","4.02":"财报不可靠(需重述)","5.01":"控制权变更",
           "5.02":"董事/高管变动","5.03":"章程修订","5.07":"股东大会投票结果","7.01":"监管公平披露(FD)","8.01":"其他重要事项","9.01":"附件/财务报表"}

def load_sec_map():
    if time.time() - SEC_MAP["ts"] < 86400 and SEC_MAP["by_ticker"]: return
    if time.time() - SEC_MAP.get("try", 0) < 60: return
    SEC_MAP["try"] = time.time()
    d = get_json("https://www.sec.gov/files/company_tickers.json", SEC_CONTACT)
    SEC_MAP["by_ticker"] = {v["ticker"].upper(): (int(v["cik_str"]), v["title"]) for v in d.values()}
    SEC_MAP["ts"] = time.time()

def task_sec_filings(cfg):
    load_sec_map()
    sym = cfg["sym"]
    cik, company = SEC_MAP["by_ticker"][sym]
    d = get_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", SEC_CONTACT)
    r = d["filings"]["recent"]
    items = []
    for i in range(min(len(r["form"]), 60)):
        form = r["form"][i]
        if form not in FORM_ZH: continue
        ts = parse_time(r.get("acceptanceDateTime", [None] * 99)[i] or "") or parse_time(r["filingDate"][i] + "T16:00:00-05:00")
        if not ts or time.time() - ts > 14 * 86400: continue
        acc = r["accessionNumber"][i]
        link = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{r['primaryDocument'][i]}"
        its = [x.strip() for x in (r.get("items", [""] * 99)[i] or "").split(",") if x.strip()]
        note = FORM_ZH[form] + ("：" + "、".join(ITEM_ZH.get(x, "Item " + x) for x in its if x != "9.01" or len(its) == 1) if its else "")
        items.append(mk_item(f"{company.title()} ({sym}) filed {form}" + (f" · Item {', '.join(its)}" if its else ""), link, ts,
                             "SEC EDGAR", "A", ["stocks"], summary=note, note=note, src=cfg["name"], nocluster=True))
    return items

# 价格 / 资金面 / 日历 ----------------------------------------------------------------------
def task_prices(cfg):
    wl = WANTED["wl"]
    d = get_json("https://www.okx.com/api/v5/market/tickers?instType=SWAP")["data"]
    by = {x["instId"]: x for x in d}
    out = PRICES["data"]
    for s in wl:
        x = by.get(f"{s}-USDT-SWAP")
        if not x: out[s] = {"sym": s, "na": True}; continue
        last, o = float(x["last"]), float(x["open24h"])
        cur = out.get(s, {})
        cur.update(sym=s, na=False, last=last, chg=(last / o - 1) * 100 if o else 0, ts=int(x["ts"]) / 1000)
        out[s] = cur
    PRICES["ts"] = time.time()
    return []

_flow_ts = {}
def task_flows(cfg):
    for s in WANTED["wl"]:
        cur = PRICES["data"].get(s)
        if not cur or cur.get("na"): continue
        try:
            fr = get_json(f"https://www.okx.com/api/v5/public/funding-rate?instId={s}-USDT-SWAP")["data"][0]
            cur["funding"] = float(fr["fundingRate"]) * 100
            oi = get_json(f"https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId={s}-USDT-SWAP")["data"][0]
            cur["oi_usd"] = float(oi["oiUsd"])
        except Exception as e:
            PRICES["errs"][s] = str(e)[:80]
    return []

def task_fng(cfg):
    d = get_json("https://api.alternative.me/fng/")["data"][0]
    PRICES["fng"] = {"value": int(d["value"]), "label": d["value_classification"]}
    return []

def task_cal(cfg):
    d = get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json")
    ev = []
    for e in d:
        if e.get("country") != "USD" or e.get("impact") not in ("High", "Medium"): continue
        ts = parse_time(e["date"])
        if ts: ev.append({"title": e["title"], "ts": ts, "impact": e["impact"], "forecast": e.get("forecast", ""), "previous": e.get("previous", "")})
    for e in ev: e["src"] = "ForexFactory(第三方)"
    try: ev += fed_calendar()
    except Exception as e: PRICES["errs"]["fedcal"] = str(e)[:80]
    PRICES["cal"] = sorted(ev, key=lambda x: x["ts"])
    return []

def fed_calendar():
    try:
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/New_York")
    except Exception: et = timezone(timedelta(hours=-5))
    d = json.loads(http_get("https://www.federalreserve.gov/json/calendar.json").decode("utf-8-sig"))["events"]
    out = []
    for e in d:
        t = e.get("title", "")
        if not (e.get("type") == "FOMC" or re.match(r"(Testimony|Speech) - Chair\b", t)): continue
        try:
            y, m = map(int, e["month"].split("-")); day = int(re.findall(r"\d+", e["days"])[0])
            mt = re.match(r"(\d+):?(\d*)\s*([ap])", (e.get("time") or "").replace(".", ""))
            hh, mm = (int(mt.group(1)) % 12 + (12 if mt.group(3) == "p" else 0), int(mt.group(2) or 0)) if mt else (12, 0)
            ts = datetime(y, m, day, hh, mm, tzinfo=et).timestamp()
        except Exception: continue
        if time.time() - 3600 < ts < time.time() + 45 * 86400:
            out.append({"title": "美联储 " + t.strip(), "ts": ts, "impact": "High", "forecast": "", "previous": "", "src": "美联储官方日历"})
    return out

UTILITY = {"prices": 15, "flows": 60, "fng": 1800, "cal": 1500}

def register_tasks():
    for c in RSS_SOURCES:
        TASKS[c["id"]] = dict(fn=task_rss, cfg=c, name=c["name"], tier=c["tier"], iv=c["iv"])
    for tid, name, q in GN_FIXED:
        TASKS[tid] = dict(fn=task_gn, cfg=dict(name=name, query=q, need_match=True), name=name, tier="B", iv=150)
    for tid, name, fn in (("binance", "Binance 公告", task_binance), ("okx", "OKX 公告", task_okx), ("bybit", "Bybit 公告", task_bybit)):
        TASKS[tid] = dict(fn=fn, cfg=dict(name=name), name=name, tier="A", iv=60)
    TASKS["u_prices"] = dict(fn=task_prices, cfg={}, name="OKX 永续价格", tier="A", iv=UTILITY["prices"], util=True)
    TASKS["u_flows"]  = dict(fn=task_flows, cfg={}, name="OKX 资金费率/持仓量", tier="A", iv=UTILITY["flows"], util=True)
    TASKS["u_fng"]    = dict(fn=task_fng, cfg={}, name="恐慌贪婪指数", tier="C", iv=UTILITY["fng"], util=True)
    TASKS["u_cal"]    = dict(fn=task_cal, cfg={}, name="宏观日历(ForexFactory)", tier="C", iv=UTILITY["cal"], util=True)

def alias_for(sym):
    if sym in CRYPTO_ONLY_ALIASES: return CRYPTO_ONLY_ALIASES[sym]
    if sym in CRYPTO_NAMES: return [CRYPTO_NAMES[sym].lower()]
    try: load_sec_map()
    except Exception: pass
    hit = SEC_MAP["by_ticker"].get(sym)
    if not hit: return []
    name = re.sub(r"\b(corp(oration)?|inc|co|ltd|plc|holdings?|the|/de/|\.com)\b\.?,?", "", hit[1].lower()).strip(" ,.")
    name = re.sub(r"\s+", " ", name)
    al = [name] if name else []
    first = name.split(" ")[0] if name else ""
    if len(first) >= 5 and first not in al: al.append(first)
    return al

def is_stock(sym):
    return sym not in CRYPTO_NAMES and sym in SEC_MAP["by_ticker"]

def ensure_watch_tasks(wl):
    try: load_sec_map()
    except Exception: pass
    for sym in wl:
        tid = "gn_w_" + sym
        if tid not in TASKS:
            if sym in CRYPTO_NAMES or not SEC_MAP["by_ticker"].get(sym):
                nm = CRYPTO_NAMES.get(sym, sym)
                q = f'"{nm}" crypto when:2d' if sym in CRYPTO_NAMES else f'"{sym}" crypto OR stock when:2d'
                cats = ["crypto"]
            else:
                nm = (alias_for(sym) or [sym])[0]
                q = f'"{nm}" stock OR shares when:2d'
                cats = ["stocks"]
            TASKS[tid] = dict(fn=task_gn, cfg=dict(name=f"Google 新闻:{sym}", query=q, cats=cats), name=f"Google 新闻:{sym}", tier="C", iv=180, watch=sym)
        if is_stock(sym):
            tid = "sec_" + sym
            if tid not in TASKS:
                TASKS[tid] = dict(fn=task_sec_filings, cfg=dict(name=f"SEC 备案:{sym}", sym=sym), name=f"SEC 备案:{sym}", tier="A", iv=120, watch=sym)

def run_task(tid):
    t = TASKS[tid]
    h = HEALTH.setdefault(tid, dict(name=t["name"], tier=t["tier"], ok=None, err="", last_ok=0, last_try=0, n=0, newest=0, util=t.get("util", False)))
    h["last_try"] = time.time()
    try:
        items = t["fn"](t["cfg"])
        with LOCK:
            if not t.get("util"): STORE[tid] = items
        h.update(ok=True, err="", last_ok=time.time(), n=len(items), newest=max([i["ts"] for i in items], default=0))
    except Exception as e:
        h.update(ok=False, err=f"{type(e).__name__}: {str(e)[:100]}")
    finally:
        NEXT_DUE[tid] = time.time() + (t["iv"] if HEALTH[tid]["ok"] else max(t["iv"], 120))
        INFLIGHT.discard(tid)

def scheduler():
    while True:
        now = time.time()
        wl = WANTED["wl"]
        ensure_watch_tasks(wl)
        idle = now - WANTED["seen"] > 600       # 页面关了就别再打扰各网站了
        for tid, t in list(TASKS.items()):
            if tid in INFLIGHT or NEXT_DUE.get(tid, 0) > now: continue
            if idle: continue
            if t.get("watch") and t["watch"] not in wl: continue
            if tid == "u_flows" and not PRICES["data"]: continue
            INFLIGHT.add(tid)
            POOL.submit(run_task, tid)
        time.sleep(1.5)

# ───────────────────────── 去重 / 交叉确认 ─────────────────────────
STOP = set("the a an of to in on for and or at by with from as is are be will after over amid says say new its it that this his her us u.s. than into up down more".split())
def toks(t):
    return set(w for w in re.findall(r"[a-z0-9$%.&]+", t.lower()) if w not in STOP and len(w) > 2)

PUB_ALIAS = {"apnews": "ap", "associatedpress": "ap", "thewallstreetjournal": "wsj", "wallstreetjournal": "wsj", "bbcnews": "bbc",
             "thenewyorktimes": "nyt", "newyorktimes": "nyt", "financialtimes": "ft", "reuterscom": "reuters", "bloombergcom": "bloomberg", "wsjcom": "wsj", "cnbccom": "cnbc", "coindeskcom": "coindesk", "theblockco": "the block", "ftcom": "ft"}
def norm_pub(p):
    k = re.sub(r"[^a-z0-9]+", "", p.lower())
    return PUB_ALIAS.get(k, k)

def build_feed(wl):
    cutoff = time.time() - KEEP_HOURS * 3600
    with LOCK:
        allitems = [i for lst in STORE.values() for i in lst if i["ts"] >= cutoff]
    # 去掉完全重复（同链接）
    seen, uniq = set(), []
    for i in sorted(allitems, key=lambda x: x["ts"]):
        k = i["link"] or i["id"]
        if k in seen: continue
        seen.add(k); uniq.append(i)
    uniq.sort(key=lambda x: x["ts"], reverse=True)
    uniq = uniq[:1200]
    tk = [toks(i["title"]) for i in uniq]
    cluster_of = [-1] * len(uniq)
    clusters = []
    for a in range(len(uniq)):
        best = None
        for ci, cl in enumerate(clusters):
            for b in cl:
                ia, ib = uniq[a], uniq[b]
                if abs(ia["ts"] - ib["ts"]) > 36 * 3600: continue
                if norm_pub(ia["pub"]) == norm_pub(ib["pub"]): continue
                if ia["nocluster"] and ib["nocluster"]: continue
                inter = len(tk[a] & tk[b])
                if inter < 4: continue
                jac = inter / len(tk[a] | tk[b])
                if jac >= 0.55 or inter / min(len(tk[a]), len(tk[b])) >= 0.8:
                    best = ci; break
            if best is not None: break
        if best is None: clusters.append([a])
        else: clusters[best].append(a)
    out = []
    for cl in clusters:
        its = [uniq[i] for i in cl]
        its.sort(key=lambda x: ("ABC".index(x["tier"]), x.get("kind") == "x", x["ts"]))
        p = its[0]
        pubs = {}
        for x in sorted(its, key=lambda x: x["ts"]):
            pubs.setdefault(norm_pub(x["pub"]), dict(pub=x["pub"], tier=x["tier"], link=x["link"], ts=x["ts"], kind=x.get("kind", "web"), note=x.get("note", ""), title=x["title"]))
        earliest = min(its, key=lambda x: x["ts"])
        cats = list(dict.fromkeys(c for x in its for c in x["cats"]))
        out.append(dict(id=earliest["id"], title=p["title"], link=p["link"], ts=earliest["ts"], tier=p["tier"], cats=cats,
                        pub=p["pub"], summary=p["summary"], note=p["note"], confirms=list(pubs.values()), kind=p.get("kind", "web"),
                        x=p.get("x"), src=p.get("src", "")))
    out.sort(key=lambda x: x["ts"], reverse=True)
    keep, n = [], 0
    for o in out:
        if o['tier'] == 'A': keep.append(o)
        elif n < 600: keep.append(o); n += 1
    return keep

def api_news(wl):
    wl = [s for s in wl if re.fullmatch(r"[A-Z0-9.\-]{1,12}", s)][:15] or list(DEFAULT_WATCH)
    WANTED["wl"] = wl
    WANTED["seen"] = time.time()
    ensure_watch_tasks(wl)
    now = time.time()
    with LOCK:
        hs = {k: dict(v) for k, v in HEALTH.items()}
    sources = [dict(id=k, name=v["name"], tier=v["tier"], ok=v["ok"], err=v["err"], last_ok=v["last_ok"], n=v["n"], newest=v["newest"])
               for k, v in hs.items() if not v["util"] and (k in TASKS and (not TASKS[k].get("watch") or TASKS[k]["watch"] in wl))]
    utils = [dict(id=k, name=v["name"], ok=v["ok"], err=v["err"], last_ok=v["last_ok"]) for k, v in hs.items() if v["util"]]
    pending = len([t for t, d in TASKS.items() if not d.get("util") and t not in HEALTH and (not d.get("watch") or d["watch"] in wl)])
    return dict(now=now, items=build_feed(wl), sources=sources, utils=utils, pending=pending,
                aliases={s: alias_for(s) for s in wl}, kinds={s: ("stock" if is_stock(s) else "crypto") for s in wl})

def api_prices(wl):
    WANTED["seen"] = time.time()
    return dict(now=time.time(), prices=[PRICES["data"].get(s, {"sym": s, "na": True, "pending": True}) for s in wl[:15]],
                fng=PRICES["fng"], cal=[e for e in PRICES["cal"] if e["ts"] > time.time() - 3600][:8])

# ───────────────────────── Web 服务 ─────────────────────────
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = urllib.parse.parse_qs(u.query)
        wl = [s.strip().upper() for s in (q.get("wl", [""])[0]).split(",") if s.strip()] or list(DEFAULT_WATCH)
        try:
            if u.path in ("/", "/index.html"):
                self.send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif u.path == "/api/news":
                self.send(200, json.dumps(api_news(wl), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            elif u.path == "/api/prices":
                self.send(200, json.dumps(api_prices(wl), ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")
            elif u.path == "/favicon.ico": self.send(204, b"", "image/x-icon")
            else: self.send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError): pass
        except Exception as e:
            self.send(500, json.dumps({"error": str(e)}).encode(), "application/json")

PAGE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>消息面雷达</title>
<style>
:root{
  --bg:#F4F1EA; --card:#FFFFFF; --ink:#22252A; --sub:#6E6C66; --mute:#9C9A93; --soft:#ECE8DF;
  --a-bg:#D8EEE2; --a-fg:#12593F; --b-bg:#DAE5F7; --b-fg:#274A8A; --c-bg:#E9E6DD; --c-fg:#66645E;
  --up:#1E8A5A; --down:#C65A42; --hit-bg:#FFE7A8; --hit-fg:#6E4B00; --new:#FFF6D9;
}
*{box-sizing:border-box;margin:0;padding:0}
html{background:var(--bg)}
body{font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Noto Sans SC","Microsoft YaHei",sans-serif;color:var(--ink);padding:28px 24px 60px}
.wrap{max-width:1260px;margin:0 auto}
a{color:inherit;text-decoration:none}
button,select,input{font:inherit;color:inherit;border:0;outline:0}
button{cursor:pointer}
header{display:flex;align-items:flex-end;justify-content:space-between;gap:20px;margin-bottom:20px;flex-wrap:wrap}
h1{font-size:30px;letter-spacing:.5px;font-weight:800}
h1 small{display:block;font-size:13px;font-weight:500;color:var(--sub);letter-spacing:0;margin-top:2px}
.hdr-r{display:flex;align-items:center;gap:10px;color:var(--sub);font-size:13px;flex-wrap:wrap}
.pill{background:var(--soft);border-radius:999px;padding:6px 14px;color:var(--ink)}
.btn{background:var(--ink);color:#fff;border-radius:999px;padding:7px 16px;font-weight:600}
.btn.ghost{background:var(--soft);color:var(--ink)}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--up);margin-right:6px;vertical-align:1px}
.dot.off{background:var(--down)} .dot.wait{background:#D9A93B}

/* 行情条 */
.strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:12px}
.tick{background:var(--card);border-radius:18px;padding:14px 16px}
.tick .sym{font-weight:800;font-size:13px;letter-spacing:.5px;display:flex;justify-content:space-between;color:var(--sub)}
.tick .sym i{font-style:normal;font-weight:500;font-size:11px;background:var(--soft);padding:1px 8px;border-radius:999px}
.tick .px{font-size:23px;font-weight:800;margin:4px 0 2px;font-variant-numeric:tabular-nums}
.tick .ch{font-weight:700;font-size:13px}
.up{color:var(--up)} .down{color:var(--down)}
.tick .fl{font-size:12px;color:var(--sub);margin-top:6px;line-height:1.6}
.tick.na .px{font-size:15px;color:var(--mute)}
.info-row{display:grid;grid-template-columns:minmax(220px,300px) 1fr;gap:12px;margin-bottom:22px}
@media(max-width:820px){.info-row{grid-template-columns:1fr}}
.block{background:var(--card);border-radius:18px;padding:14px 18px}
.block h3{font-size:12px;color:var(--sub);font-weight:700;letter-spacing:.6px;margin-bottom:8px}
.fng .v{font-size:30px;font-weight:800;line-height:1.1}
.fng .l{color:var(--sub);font-size:13px}
.fng .bar{height:8px;border-radius:99px;margin-top:10px;background:linear-gradient(90deg,#C65A42,#E3B04B,#1E8A5A);position:relative}
.fng .bar b{position:absolute;top:-3px;width:4px;height:14px;background:var(--ink);border-radius:2px;transform:translateX(-2px)}
.cal{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:6px 22px}
.cal .ev{display:flex;gap:10px;align-items:baseline;font-size:13px}
.cal .ev time{color:var(--sub);font-variant-numeric:tabular-nums;white-space:nowrap;min-width:84px}
.cal .ev .hi{width:7px;height:7px;border-radius:50%;background:var(--down);flex:none;align-self:center}
.cal .ev .md{background:#D9A93B}
.cal .ev small{color:var(--mute)}
.note{font-size:11.5px;color:var(--mute);margin-top:8px}

/* 主体 */
.main{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:22px;align-items:start}
@media(max-width:1000px){.main{grid-template-columns:1fr}}
.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:14px}
.seg{display:flex;background:var(--soft);border-radius:999px;padding:3px}
.seg button{background:transparent;padding:5px 14px;border-radius:999px;color:var(--sub);font-weight:600;font-size:13px}
.seg button.on{background:var(--card);color:var(--ink)}
.search{background:var(--card);border-radius:999px;padding:7px 16px;min-width:180px;flex:1;max-width:280px}
.chk{display:flex;gap:6px;align-items:center;color:var(--sub);font-size:13px;cursor:pointer;user-select:none}
.chk input{accent-color:#2B4C8C}
.count{margin-left:auto;color:var(--sub);font-size:13px}
.feed{display:flex;flex-direction:column;gap:10px}
.it{display:flex;gap:14px;background:var(--card);border-radius:16px;padding:14px 18px 14px 14px}
.it.new{background:var(--new)}
.badge{flex:none;width:54px;border-radius:12px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-weight:800;padding:6px 0;line-height:1.2}
.badge b{font-size:20px}
.badge span{font-size:10px;font-weight:600;opacity:.85;margin-top:1px}
.badge.A{background:var(--a-bg);color:var(--a-fg)} .badge.B{background:var(--b-bg);color:var(--b-fg)} .badge.C{background:var(--c-bg);color:var(--c-fg)}
.body{min-width:0;flex:1}
.ttl{font-size:15.5px;font-weight:700;line-height:1.4;display:inline}
.ttl:hover{text-decoration:underline;text-decoration-color:var(--mute);text-underline-offset:3px}
.newtag{display:inline-block;background:#E0A92C;color:#fff;font-size:10px;font-weight:800;border-radius:6px;padding:0 6px;margin-right:6px;vertical-align:2px}
.meta{display:flex;flex-wrap:wrap;gap:6px 8px;align-items:center;margin-top:6px;color:var(--sub);font-size:12.5px}
.meta .src{font-weight:700;color:var(--ink)}
.chip{font-size:11.5px;padding:1px 9px;border-radius:999px;font-weight:600}
.chip.crypto{background:#FBE8D3;color:#7F4510} .chip.stocks{background:#E1E9F8;color:#2B4C8C} .chip.macro{background:#E8E2F4;color:#4F3A86}
.chip.hit{background:var(--hit-bg);color:var(--hit-fg)}
.sum{margin-top:6px;color:var(--sub);font-size:13px}
.cred{display:inline-block;font-size:11.5px;font-weight:700;padding:1px 9px;border-radius:999px;cursor:default}
.cred.official{background:var(--a-bg);color:var(--a-fg)}
.cred.multi{background:#CFE9EA;color:#0F5960;cursor:pointer}
.cred.two{background:#E1EEF2;color:#2F6671;cursor:pointer}
.cred.single{background:#F3E3D6;color:#85501F}
.cred.single.b{background:var(--soft);color:var(--sub)}
.confs{display:none;margin-top:8px;background:var(--bg);border-radius:12px;padding:8px 12px;font-size:12.5px}
.confs.open{display:block}
.confs div{display:flex;gap:8px;padding:2px 0;align-items:center}
.confs em{font-style:normal;font-size:10.5px;font-weight:800;border-radius:5px;padding:0 6px}
.confs em.A{background:var(--a-bg);color:var(--a-fg)} .confs em.B{background:var(--b-bg);color:var(--b-fg)} .confs em.C{background:var(--c-bg);color:var(--c-fg)}
.confs a:hover{text-decoration:underline}
.empty{background:var(--card);border-radius:16px;padding:40px;text-align:center;color:var(--sub)}

/* 侧栏 */
aside{display:flex;flex-direction:column;gap:12px;position:sticky;top:16px}
@media(max-width:1000px){aside{position:static}}
.panel{background:var(--card);border-radius:18px;padding:16px 18px}
.panel h3{font-size:12px;color:var(--sub);font-weight:700;letter-spacing:.6px;margin-bottom:10px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.tag{background:var(--soft);border-radius:999px;padding:3px 6px 3px 12px;font-weight:600;font-size:13px;display:inline-flex;gap:4px;align-items:center}
.tag button{background:transparent;color:var(--mute);width:18px;height:18px;border-radius:50%;line-height:18px;font-size:14px}
.tag button:hover{background:#d8d3c7;color:var(--ink)}
.add{background:var(--soft);border-radius:999px;padding:6px 14px;width:100%;font-size:13px}
.row{display:flex;justify-content:space-between;align-items:center;gap:10px;margin:8px 0;font-size:13px}
.row select{background:var(--soft);border-radius:10px;padding:5px 8px}
.src-list{max-height:300px;overflow:auto;font-size:12.5px}
.src-list div{display:flex;gap:6px;align-items:center;padding:2px 0}
.src-list .n{margin-left:auto;color:var(--mute);white-space:nowrap}
.legend p{font-size:12.5px;color:var(--sub);margin:6px 0;line-height:1.55}
.legend b.t{display:inline-block;border-radius:6px;padding:0 7px;margin-right:6px;font-size:11px}
.t.A{background:var(--a-bg);color:var(--a-fg)} .t.B{background:var(--b-bg);color:var(--b-fg)} .t.C{background:var(--c-bg);color:var(--c-fg)}
.loading{color:var(--sub);padding:30px;text-align:center}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>消息面雷达<small>美股 + 币圈 · 只看有出处的消息 · 标题保留英文原文，时间为东京时间</small></h1>
  <div class="hdr-r">
    <span class="pill" id="clock">--</span>
    <span class="pill"><span class="dot wait" id="live"></span><span id="nextin">加载中…</span></span>
    <button class="btn ghost" id="readall">全部标为已读</button>
    <button class="btn" id="refresh">立即刷新</button>
  </div>
</header>

<div class="strip" id="strip"></div>
<div class="info-row">
  <div class="block fng" id="fng"><h3>市场情绪 · 恐慌贪婪指数</h3><div class="l">加载中…</div></div>
  <div class="block"><h3>接下来的宏观事件（东京时间）</h3><div class="cal" id="cal"><span class="note">加载中…</span></div>
    <div class="note">美联储事件来自美联储官方日历；其余美国数据来自 ForexFactory 第三方日历，仅作提醒，以官方发布为准。</div></div>
</div>

<div class="main">
  <section>
    <div class="filters">
      <div class="seg" id="f-cat">
        <button data-v="all" class="on">全部</button><button data-v="stocks">美股</button><button data-v="crypto">币圈</button><button data-v="macro">宏观</button>
      </div>
      <div class="seg" id="f-tier">
        <button data-v="R" class="on">推荐</button><button data-v="C">含全部 C 级</button><button data-v="A">仅 A 官方</button>
      </div>
      <input class="search" id="q" placeholder="搜索关键词…">
      <label class="chk"><input type="checkbox" id="onlyhit"> 只看命中自选/关键词</label>
      <div class="seg" id="f-sort"><button data-v="time" class="on">按时间</button><button data-v="cred">按可信度</button></div>
      <span class="count" id="count"></span>
    </div>
    <div class="feed" id="feed"><div class="loading">正在抓取各来源，第一次需要几秒…</div></div>
  </section>

  <aside>
    <div class="panel">
      <h3>我的自选（美股代码 / 币种）</h3>
      <div class="chips" id="wl"></div>
      <input class="add" id="wl-add" placeholder="输入代码回车添加，如 TSLA、SOL">
    </div>
    <div class="panel">
      <h3>关注关键词（用 | 写同义词）</h3>
      <div class="chips" id="kw"></div>
      <input class="add" id="kw-add" placeholder="如 降息|rate cut，回车添加">
    </div>
    <div class="panel">
      <h3>设置</h3>
      <div class="row"><span>页面刷新间隔</span><select id="iv"><option value="30">30 秒</option><option value="60">60 秒</option><option value="120">2 分钟</option><option value="300">5 分钟</option></select></div>
      <div class="row"><span>显示最近</span><select id="win"><option value="6">6 小时</option><option value="24">24 小时</option><option value="48">48 小时</option><option value="168">7 天</option></select></div>
      <div class="row"><span>新消息提醒</span><select id="nmode"><option value="off">关闭</option><option value="smart">A 级 + 命中自选/关键词</option><option value="hit">仅命中自选/关键词</option><option value="all">所有新消息</option></select></div>
      <div class="row"><span>提示音</span><label class="chk"><input type="checkbox" id="snd"> 开</label></div>
      <div class="row"><button class="btn ghost" id="perm">开启浏览器通知</button><span id="permst" style="color:var(--mute);font-size:12px"></span></div>
    </div>
    <div class="panel legend">
      <h3>可信度怎么看</h3>
      <p><b class="t A">A</b>官方一手：美联储、SEC、BEA、CFTC、交易所公告、公司 SEC 备案。直接是原始文件。</p>
      <p><b class="t B">B</b>权威媒体：Reuters、Bloomberg、CNBC、WSJ、FT、AP、CoinDesk、The Block 等的标题。</p>
      <p><b class="t C">C</b>聚合/社区/小媒体：线索用，别直接当结论，看有没有 A/B 级交叉确认。</p>
      <p>“推荐”= A 级 + B 级 + 命中自选代码的 C 级线索；想看全部点“含全部 C 级”。</p>
      <p>“N家来源交叉确认”= 不同媒体在 36 小时内报道了同一件事（标题相似度算法判断，点击可展开原文）。</p>
    </div>
    <div class="panel">
      <h3>来源状态</h3>
      <div class="src-list" id="srcs"></div>
    </div>
  </aside>
</div>
</div>

<script>
const $=s=>document.querySelector(s);
const esc=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const LS={get(k,d){try{const v=localStorage.getItem('nr_'+k);return v==null?d:JSON.parse(v)}catch(e){return d}},set(k,v){try{localStorage.setItem('nr_'+k,JSON.stringify(v))}catch(e){}}};
const S={
  wl:LS.get('wl',['BTC','ETH','ZEC','NVDA','MU']),
  kw:LS.get('kw',['FOMC','CPI','NFP|nonfarm|payrolls','降息|rate cut','ETF','SEC','tariff|关税','Powell']),
  iv:LS.get('iv',60), win:LS.get('win',48), nmode:LS.get('nmode','smart'), snd:LS.get('snd',true),
  cat:'all', tier:'R', sort:'time', q:'', onlyhit:false
};
let DATA={items:[],sources:[],aliases:{},kinds:{}}, SEEN=new Set(), NEWIDS=new Set(), first=true, nextAt=0, timer=null;

/* ── 时间（东京） ── */
const fmtT=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Tokyo',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
const fmtC=new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Tokyo',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
function tk(ts){return fmtT.format(new Date(ts*1000)).replace(/\//g,'/').replace(' ',' ')}
function ago(ts){const d=Date.now()/1000-ts;if(d<60)return '刚刚';if(d<3600)return Math.floor(d/60)+' 分钟前';if(d<86400)return Math.floor(d/3600)+' 小时前';return Math.floor(d/86400)+' 天前'}
setInterval(()=>{$('#clock').textContent='东京时间 '+fmtC.format(new Date());
  if(nextAt){const s=Math.max(0,Math.round((nextAt-Date.now())/1000));$('#nextin').textContent=s+' 秒后刷新'}},1000);

/* ── 匹配 ── */
const reEsc=s=>s.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
function buildMatchers(){
  S._wm=S.wl.map(sym=>{
    const al=(DATA.aliases&&DATA.aliases[sym])||[];
    const parts=al.filter(a=>a&&a.length>=3).map(a=>/^[\x00-\x7f]+$/.test(a)?'\\b'+reEsc(a)+'\\b':reEsc(a));
    return {sym, sr:new RegExp('(^|[^A-Za-z0-9])\\$?'+reEsc(sym)+'(?![A-Za-z0-9])'), ar:parts.length?new RegExp(parts.join('|'),'i'):null};
  });
  S._km=S.kw.map(k=>{
    const alts=k.split('|').map(x=>x.trim()).filter(Boolean);
    const rx=alts.map(a=>/^[\x00-\x7f]+$/.test(a)?'\\b'+reEsc(a)+'\\b':reEsc(a)).join('|');
    return {label:alts[0]||k, re:new RegExp(rx,'i')};
  }).filter(m=>m.label);
}
function hitsOf(it){
  if(it._h) return it._h;
  const t=it.title+' '+(it.summary||'');
  const h=[];
  S._wm.forEach(m=>{if(m.sr.test(t)||(m.ar&&m.ar.test(t)))h.push(m.sym)});
  S._km.forEach(m=>{if(m.re.test(t))h.push(m.label)});
  return it._h=[...new Set(h)];
}

/* ── 渲染 ── */
const TIERN={A:'官方一手',B:'权威媒体',C:'聚合/社区'};
const CATN={stocks:'美股',crypto:'币圈',macro:'宏观'};
function credOf(it){
  const n=it.confirms.length;
  if(it.tier==='A') return ['official','官方原文'];
  if(n>=3) return ['multi',n+'家来源交叉确认'];
  if(n===2) return ['two','2家来源交叉确认'];
  return it.tier==='B'?['single b','单一权威来源']:['single','单一来源 · 谨慎'];
}
function visible(){
  const cutoff=Date.now()/1000-S.win*3600, q=S.q.trim().toLowerCase();
  const rank={A:0,B:1,C:2}, lim=S.tier==='R'?1:rank[S.tier];
  let arr=DATA.items.filter(it=>it.ts>=cutoff && (rank[it.tier]<=lim||(S.tier==='R'&&hitsOf(it).some(h=>S.wl.includes(h))))
    && (S.cat==='all'||it.cats.includes(S.cat))
    && (!q||(it.title+' '+(it.summary||'')+' '+it.pub).toLowerCase().includes(q))
    && (!S.onlyhit||hitsOf(it).length));
  if(S.sort==='cred') arr.sort((a,b)=>rank[a.tier]-rank[b.tier]||b.confirms.length-a.confirms.length||b.ts-a.ts);
  return arr;
}
function render(){
  buildMatchers();
  const arr=visible();
  $('#count').textContent='共 '+arr.length+' 条';
  if(!arr.length){$('#feed').innerHTML='<div class="empty">'+(DATA.items.length?'当前筛选下没有消息，放宽一下条件试试。':'暂时没有抓到消息。')+'</div>';return}
  $('#feed').innerHTML=arr.slice(0,250).map(it=>{
    const [cc,ct]=credOf(it), hits=hitsOf(it), isNew=NEWIDS.has(it.id);
    const confs=it.confirms.length>1?'<div class="confs" id="c-'+it.id+'">'+it.confirms.map(c=>'<div><em class="'+c.tier+'">'+c.tier+'</em><a href="'+esc(c.link)+'" target="_blank" rel="noopener noreferrer">'+esc(c.pub)+'</a><span style="color:var(--mute)">'+tk(c.ts)+'</span></div>').join('')+'</div>':'';
    const sum=(it.note&&it.tier==='A'&&it.summary!==it.note?'':'')+(it.summary&&it.summary!==it.title?esc(it.summary.slice(0,170)):'');
    return '<article class="it'+(isNew?' new':'')+'" data-id="'+it.id+'">'
      +'<div class="badge '+it.tier+'"><b>'+it.tier+'</b><span>'+TIERN[it.tier]+'</span></div>'
      +'<div class="body"><div>'+(isNew?'<span class="newtag">NEW</span>':'')+'<a class="ttl" href="'+esc(it.link)+'" target="_blank" rel="noopener noreferrer">'+esc(it.title)+'</a></div>'
      +'<div class="meta"><span class="src">'+esc(it.pub)+'</span><span>'+tk(it.ts)+' · '+ago(it.ts)+'</span>'
      +it.cats.map(c=>'<span class="chip '+c+'">'+CATN[c]+'</span>').join('')
      +hits.map(h=>'<span class="chip hit">★ '+esc(h)+'</span>').join('')
      +'<span class="cred '+cc+'" data-conf="'+(it.confirms.length>1?it.id:'')+'">'+ct+(it.confirms.length>1?' ▾':'')+'</span></div>'
      +(it.note&&it.tier==='A'?'<div class="sum">'+esc(it.note)+'</div>':(sum?'<div class="sum">'+sum+'</div>':''))
      +confs+'</div></article>';
  }).join('');
}
function renderSide(){
  $('#wl').innerHTML=S.wl.map((s,i)=>'<span class="tag">'+esc(s)+'<button data-i="'+i+'" data-k="wl">×</button></span>').join('');
  $('#kw').innerHTML=S.kw.map((s,i)=>'<span class="tag">'+esc(s)+'<button data-i="'+i+'" data-k="kw">×</button></span>').join('');
  const now=Date.now()/1000;
  $('#srcs').innerHTML=(DATA.sources||[]).slice().sort((a,b)=>a.tier.localeCompare(b.tier)).map(s=>{
    const stale=s.ok&&s.newest&&now-s.newest>72*3600;
    const cls=s.ok===false?'off':(stale||!s.n?'wait':'');
    const tip=s.ok===false?s.err:(s.newest?'最新一条 '+ago(s.newest):'暂无符合条件的条目');
    return '<div title="'+esc(tip)+'"><span class="dot '+cls+'"></span><b class="t '+s.tier+'" style="border-radius:5px;padding:0 6px;font-size:10.5px">'+s.tier+'</b>'+esc(s.name)+'<span class="n">'+(s.ok===false?'失败':(s.n+' 条'+(stale?' · 久未更新':'')))+'</span></div>';
  }).join('');
}
function fmtPx(p){return p>=1000?p.toLocaleString('en-US',{maximumFractionDigits:1}):p>=100?p.toFixed(2):p>=1?p.toFixed(3):p.toFixed(5)}
function fmtUsd(v){return v>=1e9?'$'+(v/1e9).toFixed(2)+'B':v>=1e6?'$'+(v/1e6).toFixed(1)+'M':'$'+Math.round(v).toLocaleString()}
function renderPrices(d){
  $('#strip').innerHTML=d.prices.map(p=>{
    const kind=(DATA.kinds||{})[p.sym]==='stock'?'美股永续':'永续';
    if(p.na) return '<div class="tick na"><div class="sym">'+esc(p.sym)+'</div><div class="px">'+(p.pending?'加载中…':'OKX 无该永续')+'</div></div>';
    const up=p.chg>=0;
    return '<div class="tick"><div class="sym">'+esc(p.sym)+'<i>OKX '+kind+'</i></div><div class="px">'+fmtPx(p.last)+'</div>'
     +'<div class="ch '+(up?'up':'down')+'">'+(up?'+':'')+p.chg.toFixed(2)+'% <span style="color:var(--mute);font-weight:500">24h</span></div>'
     +'<div class="fl">'+(p.funding!=null?'资金费率 '+(p.funding>=0?'+':'')+p.funding.toFixed(4)+'%<br>':'')+(p.oi_usd!=null?'持仓量 '+fmtUsd(p.oi_usd):'')+'</div></div>';
  }).join('');
  if(d.fng){const v=d.fng.value;const zh=v<=24?'极度恐慌':v<=44?'恐慌':v<=55?'中性':v<=75?'贪婪':'极度贪婪';
    $('#fng').innerHTML='<h3>市场情绪 · 恐慌贪婪指数（币圈）</h3><div class="v">'+v+' <span class="l">'+zh+'</span></div><div class="bar"><b style="left:'+v+'%"></b></div><div class="note">来源 alternative.me · 第三方指标，仅作情绪参考</div>';}
  $('#cal').innerHTML=d.cal.length?d.cal.slice(0,6).map(e=>'<div class="ev"><span class="hi '+(e.impact==='High'?'':'md')+'"></span><time>'+tk(e.ts)+'</time><span>'+esc(e.title)+(e.forecast?' <small>预期 '+esc(e.forecast)+' / 前值 '+esc(e.previous)+'</small>':'')+'</span></div>').join(''):'<span class="note">这周剩余时间没有高/中影响的美国数据；下周日历通常周日前后更新。</span>';
}

/* ── 提醒 ── */
let actx=null;
function beep(){try{actx=actx||new (window.AudioContext||window.webkitAudioContext)();[880,1175].forEach((f,i)=>{const o=actx.createOscillator(),g=actx.createGain();o.frequency.value=f;o.connect(g);g.connect(actx.destination);const t=actx.currentTime+i*.16;g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(.18,t+.02);g.gain.exponentialRampToValueAtTime(.0001,t+.14);o.start(t);o.stop(t+.15)})}catch(e){}}
function notify(list){
  if(!list.length||S.nmode==='off') return;
  if(S.snd) beep();
  if('Notification' in window&&Notification.permission==='granted'){
    const top=list[0];
    new Notification((list.length>1?list.length+' 条新消息 · ':'')+'['+top.tier+'] '+top.pub,{body:top.title,tag:'nr'});
  }
}
function wantNotify(it){
  const h=hitsOf(it).length>0;
  if(S.nmode==='all') return true;
  if(S.nmode==='hit') return h;
  return h||it.tier==='A';
}

/* ── 拉取 ── */
async function pullNews(manual){
  clearTimeout(timer);
  $('#live').className='dot wait';
  try{
    const r=await fetch('/api/news?wl='+encodeURIComponent(S.wl.join(',')),{cache:'no-store'});
    DATA=await r.json();
    buildMatchers();
    const fresh=[];
    DATA.items.forEach(it=>{if(!SEEN.has(it.id)){SEEN.add(it.id);if(!first){NEWIDS.add(it.id);fresh.push(it)}}});
    if(first&&DATA.items.length) first=false;
    notify(fresh.filter(wantNotify));
    document.title=(NEWIDS.size?'('+NEWIDS.size+') ':'')+'消息面雷达';
    render();renderSide();
    $('#live').className='dot';
    const wait=DATA.pending>0?3:S.iv;
    nextAt=Date.now()+wait*1000; timer=setTimeout(pullNews,wait*1000);
  }catch(e){
    $('#live').className='dot off';$('#nextin').textContent='连接本地服务失败，5 秒后重试';
    nextAt=0; timer=setTimeout(pullNews,5000);
  }
}
async function pullPrices(){
  try{const r=await fetch('/api/prices?wl='+encodeURIComponent(S.wl.join(',')),{cache:'no-store'});renderPrices(await r.json())}catch(e){}
}

/* ── 交互 ── */
function seg(id,key){document.querySelectorAll(id+' button').forEach(b=>b.onclick=()=>{S[key]=b.dataset.v;document.querySelectorAll(id+' button').forEach(x=>x.classList.toggle('on',x===b));render()})}
seg('#f-cat','cat');seg('#f-tier','tier');seg('#f-sort','sort');
$('#q').oninput=e=>{S.q=e.target.value;render()};
$('#onlyhit').onchange=e=>{S.onlyhit=e.target.checked;render()};
$('#refresh').onclick=()=>pullNews(true);
$('#readall').onclick=()=>{NEWIDS.clear();document.title='消息面雷达';render()};
$('#feed').onclick=e=>{
  const c=e.target.closest('[data-conf]');
  if(c&&c.dataset.conf){const box=$('#c-'+c.dataset.conf);box&&box.classList.toggle('open');return}
  const a=e.target.closest('.it');if(a&&NEWIDS.delete(a.dataset.id)){a.classList.remove('new');const t=a.querySelector('.newtag');t&&t.remove();document.title=(NEWIDS.size?'('+NEWIDS.size+') ':'')+'消息面雷达'}
};
document.addEventListener('click',e=>{
  const b=e.target.closest('.tag button');if(!b)return;
  S[b.dataset.k].splice(+b.dataset.i,1);LS.set(b.dataset.k,S[b.dataset.k]);renderSide();
  if(b.dataset.k==='wl'){pullNews();pullPrices()}else render();
});
function adder(id,key){$(id).addEventListener('keydown',e=>{
  if(e.key!=='Enter')return;let v=e.target.value.trim();if(!v)return;
  if(key==='wl'){v=v.toUpperCase().replace(/[^A-Z0-9.\-]/g,'');if(!v||S.wl.includes(v)||S.wl.length>=12)return}
  else if(S.kw.includes(v))return;
  S[key].push(v);LS.set(key,S[key]);e.target.value='';renderSide();
  if(key==='wl'){pullNews();pullPrices()}else{S._km=null;render()}
})}
adder('#wl-add','wl');adder('#kw-add','kw');
function bindSel(id,key){const el=$(id);el.value=S[key];el.onchange=()=>{S[key]=isNaN(+el.value)?el.value:+el.value;LS.set(key,S[key]);key==='win'?render():(key==='iv'&&pullNews())}}
bindSel('#iv','iv');bindSel('#win','win');bindSel('#nmode','nmode');
$('#snd').checked=S.snd;$('#snd').onchange=e=>{S.snd=e.target.checked;LS.set('snd',S.snd);if(S.snd)beep()};
function permUI(){const p='Notification' in window?Notification.permission:'unsupported';$('#permst').textContent=p==='granted'?'已开启':p==='denied'?'被浏览器禁用':p==='unsupported'?'浏览器不支持':'';}
$('#perm').onclick=()=>{if('Notification' in window)Notification.requestPermission().then(permUI);beep()};
permUI();
pullNews();pullPrices();setInterval(pullPrices,15000);
setInterval(()=>{if(DATA.items.length)render()},60000);
</script>
</body>
</html>
'''

# ───────────────────────── X（由 x_ingest.py 写入 x.json）─────────────────────────
# tier: A=官方机构/公司/交易所账号  B=权威媒体官方账号  C=记者/快讯聚合/评论（仅作佐证）
X_ACCOUNTS = {
 "federalreserve": ("A", "美联储官方"), "SECGov": ("A", "SEC官方"), "USTreasury": ("A", "美国财政部"), "CFTC": ("A", "CFTC官方"),
 "BLS_gov": ("A", "劳工统计局"), "WhiteHouse": ("A", "白宫"), "binance": ("A", "Binance官方"), "okx": ("A", "OKX官方"),
 "coinbase": ("A", "Coinbase官方"), "Bybit_Official": ("A", "Bybit官方"), "krakenfx": ("A", "Kraken官方"), "nvidia": ("A", "NVIDIA官方"),
 "MicronTech": ("A", "美光官方"), "Reuters": ("B", "路透社"), "business": ("B", "彭博社"), "CNBC": ("B", "CNBC"), "CoinDesk": ("B", "CoinDesk"),
 "NickTimiraos": ("C", "WSJ 美联储记者"), "EleanorTerrett": ("C", "加密政策记者"), "DeItaone": ("C", "快讯聚合·Walter Bloomberg"),
 "FirstSquawk": ("C", "快讯聚合"), "tier10k": ("C", "快讯聚合·DB News"), "WuBlockchain": ("C", "吴说·亚洲加密快讯"),
 "unusual_whales": ("C", "期权异动/聚合"), "zerohedge": ("C", "立场鲜明的评论"), "WatcherGuru": ("C", "快讯聚合"), "KobeissiLetter": ("C", "市场评论"),
}
X_LOWER = {k.lower(): (k, v) for k, v in X_ACCOUNTS.items()}
X_FILE = None

def task_x(cfg):
    if not X_FILE or not os.path.exists(X_FILE): return []
    posts = json.load(open(X_FILE, encoding="utf-8")).get("posts", [])
    items = []
    for p in posts:
        h = X_LOWER.get((p.get("handle") or "").lower().lstrip("@"))
        if not h: continue
        handle, (tier, label) = h
        text = re.sub(r"https?://t\.co/\S+", "", p.get("text") or "").strip()
        if len(text) < 12: continue
        ts = parse_time(p.get("created_at", ""))
        if not ts: continue
        gov = handle in ("federalreserve", "SECGov", "USTreasury", "CFTC", "BLS_gov")
        cats = finish([], not gov, text, "")   # 除政府机构外都必须命中金融关键词
        if cats is None or NOISE_RE.search(text): continue
        if handle in ("binance", "okx", "coinbase", "Bybit_Official", "krakenfx") and (EXCH_DENY.search(text) or not re.search(r"\b(list(s|ing)?|delist\w*|futures|perpetual|suspend\w*|maintenance|hack\w*|exploit\w*|incident|halt\w*|withdrawals?)\b", text, re.I)): continue
        title = text if len(text) <= 220 else text[:217] + "…"
        it = mk_item(title, p.get("url") or f"https://x.com/{handle}", ts, f"@{handle}", tier, cats, summary="", note=label, src="X", kind="x")
        tz = re.sub(r"https?://t\.co/\S+", "", p.get("text_zh") or "").strip()
        if tz: it["title_zh"] = tz if len(tz) <= 220 else tz[:217] + "…"
        it["x"] = {"handle": handle, "label": label, "metrics": p.get("metrics") or {}}
        items.append(it)
    return items

# ───────────────────────── 重大消息规则（透明、保守）─────────────────────────
KEY_8K = {"1.01", "1.05", "2.01", "2.02", "2.05", "2.06", "3.01", "4.02", "5.01", "5.02"}
MAJOR_RULES = [
 ("美联储利率决议/纪要", lambda m: m["pub"] in ("Federal Reserve", "@federalreserve") and re.search(r"FOMC statement|federal funds|discount rate|Minutes of the Federal Open Market Committee|policy rate|interest rate", m["title"], re.I)),
 ("关键经济数据发布", lambda m: (m["pub"] == "BEA" and re.search(r"Gross Domestic Product|\bGDP\b|Personal Income and Outlays|\bPCE\b", m["title"], re.I))
                       or (m["pub"] == "@BLS_gov" and re.search(r"\bCPI\b|Consumer Price Index|Employment Situation|payroll|unemployment rate|\bPPI\b", m["title"], re.I))),
 ("SEC 加密/ETF 行动", lambda m: m["pub"] in ("SEC", "@SECGov") and re.search(r"crypto|bitcoin|ether|digital asset|exchange-traded|\bETF|stablecoin|token", m["title"], re.I)),
 ("交易所安全事件", lambda m: m["pub"] in ("Binance", "OKX", "Bybit", "@binance", "@okx", "@coinbase", "@Bybit_Official", "@krakenfx")
                       and re.search(r"\bhack|exploit|security incident|suspend\w* (all )?(deposits|withdrawals)|withdrawals? (are )?(paused|suspended|halted)|trading halt", m["title"], re.I)),
 ("白宫/财政部 重大表态", lambda m: m["pub"] in ("@WhiteHouse", "@USTreasury") and re.search(r"tariff|bitcoin|crypto|stablecoin|digital asset|sanction", m["title"], re.I)),
]

def major_check(c, wl_re, now):
    """返回重大原因（字符串）或 None。只看最近 3 小时内首次出现的消息。"""
    if now - c["ts"] > 3 * 3600: return None
    for m in c["confirms"]:
        if m["tier"] != "A": continue
        mm = m
        for name, fn in MAJOR_RULES:
            try:
                if fn(mm): return name
            except Exception: pass
    # 自选股 8-K 关键条目
    if c["pub"] == "SEC EDGAR":
        its = set(re.findall(r"\d\.\d\d", c["title"]))
        if its & KEY_8K: return "自选股 8-K 关键事项"
    # 交易所下架自选币
    if c["pub"] in ("Binance", "OKX", "Bybit") and re.search(r"delist", c["title"], re.I) and wl_re and wl_re.search(c["title"]):
        return "交易所下架自选币"
    # ≥3 家 A/B 网页来源在 30 分钟内交叉确认（X 只算佐证，不计入）
    ab = sorted(m["ts"] for m in c["confirms"] if m["tier"] in "AB" and m.get("kind") != "x")
    if len(ab) >= 3 and ab[2] - ab[0] <= 1800 and now - ab[-1] < 3 * 3600:
        return "3家以上权威来源 30 分钟内交叉确认"
    return None

def price_moves(wl, state, now):
    """OKX 1 分钟K线：15 分钟涨跌 BTC/ETH ≥3%，其他自选 ≥5%。"""
    out = []
    for s in wl:
        try:
            d = get_json(f"https://www.okx.com/api/v5/market/candles?instId={s}-USDT-SWAP&bar=1m&limit=16")["data"]
        except Exception: continue
        if len(d) < 16: continue
        last, ref = float(d[0][4]), float(d[15][4])
        chg = (last / ref - 1) * 100
        PRICES["data"].setdefault(s, {})["chg15"] = chg
        th = 3.0 if s in ("BTC", "ETH") else 5.0
        if abs(chg) >= th:
            out.append(dict(sym=s, chg=chg, last=last))
    return out


# ───────────────────────── 中文翻译（无 Key，失败则回退原文）─────────────────────────
# 主用 Google 匿名 gtx 接口，备用 MyMemory。结果按原文哈希缓存，同一条只译一次。
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
HOLD_RE = re.compile(r"§T(\d+)§")
# 保护代码 / 数字 / 常见文件类型，避免被拆开或误译
MASK_RE = re.compile(
    r"\$[A-Z]{1,6}[0-9]*\b|"
    r"\b(?:8-K|10-[QK]|20-F|6-K|S-1|S-3|SC\s*13[DG]|424B5|FOMC|CPI|PPI|PCE|NFP|GDP|ETF|SEC|BTC|ETH|ZEC|NVDA|USDT|USDC)\b|"
    r"\b(?:BTC|ETH|ZEC|SOL|XRP|DOGE|BNB|NVDA|MU|TSLA|AAPL|MSFT|AMZN|META|GOOG|GOOGL|COIN|MSTR)-USDT(?:-SWAP)?\b|"
    r"\bItem\s+\d+\.\d+\b|"
    r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?"
    r"|https?://\S+",
    re.I,
)

def looks_cjk(text):
    if not text: return True
    cjk = len(CJK_RE.findall(text))
    letters = len(re.findall(r"[A-Za-z\u4e00-\u9fff]", text))
    return cjk >= 2 and (letters == 0 or cjk / letters >= 0.3)

def _mask(text):
    held = []
    def repl(m):
        held.append(m.group(0))
        return f"§T{len(held)-1}§"
    return MASK_RE.sub(repl, text), held

def _unmask(text, held):
    def repl(m):
        i = int(m.group(1))
        return held[i] if 0 <= i < len(held) else m.group(0)
    return HOLD_RE.sub(repl, text)

def _gtx(text):
    url = "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q=" + urllib.parse.quote(text)
    data = json.loads(http_get(url, timeout=12).decode("utf-8", "replace"))
    parts = [row[0] for row in (data[0] or []) if row and row[0]]
    return "".join(parts).strip()

def _mymemory(text):
    url = "https://api.mymemory.translated.net/get?langpair=en|zh-CN&q=" + urllib.parse.quote(text[:500])
    data = json.loads(http_get(url, timeout=12).decode("utf-8", "replace"))
    t = (data.get("responseData") or {}).get("translatedText") or ""
    t = html.unescape(t).strip()
    if not t or t.lower() == text.lower() or "myMemory" in t or "INVALID" in t.upper():
        return ""
    return t

def translate_text(text, cache=None, timeout_budget=None):
    """把非中文译成简体中文。失败或本就是中文时返回原文。timeout_budget 为 time.time() 截止点。"""
    text = (text or "").strip()
    if not text or looks_cjk(text):
        return text
    key = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    if cache is not None and key in cache:
        return cache[key] or text
    if timeout_budget is not None and time.time() >= timeout_budget:
        return text
    masked, held = _mask(text)
    out = ""
    for fn in (_gtx, _mymemory):
        try:
            cand = fn(masked)
            if cand:
                cand = _unmask(cand, held)
                if looks_cjk(cand):
                    out = cand
                    break
        except Exception:
            continue
    if not out:
        out = text
    if cache is not None:
        cache[key] = out
    return out

def load_trans_cache(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return {}

def save_trans_cache(path, cache):
    if not path:
        return
    # 只保留最近约 8000 条，避免缓存无限增长
    if len(cache) > 8000:
        cache = dict(list(cache.items())[-8000:])
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)

def translate_items(items, cache, budget_sec=90):
    """就地写入 title_zh / summary_zh / note_zh。超时或失败不影响原字段。"""
    deadline = time.time() + budget_sec
    n = 0
    for it in items:
        for src, dst in (("title", "title_zh"), ("summary", "summary_zh"), ("note", "note_zh")):
            raw = (it.get(src) or "").strip()
            if not raw or it.get(dst):
                continue
            zh = translate_text(raw, cache, deadline)
            if zh and zh != raw:
                it[dst] = zh
                n += 1
            elif looks_cjk(raw):
                it[dst] = raw
    return n

def export(path, wl, x_file=None, state_file=None, trans_file=None):
    """一次性抓取全部来源并输出 feed JSON（给 GitHub Actions / 手机版用）。"""
    global X_FILE
    X_FILE = x_file
    register_tasks()
    TASKS["x"] = dict(fn=task_x, cfg={}, name="X 精选账号", tier="C", iv=60)
    WANTED["wl"] = wl
    ensure_watch_tasks(wl)
    tids = [t for t, d in TASKS.items() if not d.get("watch") or d["watch"] in wl]
    state = {}
    if state_file and os.path.exists(state_file):
        try: state = json.load(open(state_file, encoding="utf-8"))
        except Exception: state = {}
    cut0 = time.time() - KEEP_HOURS * 3600
    for tid, lst in (state.get("store") or {}).items():   # 抓取失败的源沿用上一轮数据
        if tid in tids and tid != "x": STORE[tid] = [i for i in lst if i["ts"] > cut0]
    first = [t for t in tids if t != "u_flows"]
    list(POOL.map(run_task, first))
    run_task("u_flows")
    with LOCK: state["store"] = {k: v for k, v in STORE.items() if k != "x"}
    now = time.time()
    feed = build_feed(wl)
    al = [a for s in wl for a in ([s] + alias_for(s)) if a]
    wl_re = re.compile(r"\b(" + "|".join(re.escape(a) for a in al) + r")\b", re.I) if al else None
    seen = state.get("seen", {})          # cluster id -> 首次见到时间
    sent = state.get("major", {})         # cluster id / move key -> 时间
    first_run = not seen
    majors = []
    for c in feed:
        seen.setdefault(c["id"], now)
        r = major_check(c, wl_re, now)
        if r:
            c["major"] = r
            if c["id"] not in sent and not first_run:
                majors.append(dict(id=c["id"], kind="news", reason=r, title=c["title"], pub=c["pub"], tier=c["tier"], link=c["link"], ts=c["ts"]))
            sent.setdefault(c["id"], now)
    for mv in price_moves(wl, state, now):
        key = f"move:{mv['sym']}:{'up' if mv['chg'] > 0 else 'down'}"
        if now - sent.get(key, 0) < 3600: continue
        cause = next((c for c in feed if c["tier"] in "AB" and now - c["ts"] < 3600 and wl_re and re.search(r"\b(" + "|".join(re.escape(a) for a in [mv["sym"]] + alias_for(mv["sym"])) + r")\b", c["title"], re.I)), None)
        majors.append(dict(id=key + ":" + str(int(now // 900)), kind="move", reason=f"{mv['sym']} 15 分钟{'大涨' if mv['chg'] > 0 else '大跌'} {mv['chg']:+.2f}%",
                           title=(f"可能相关：{cause['title']}" if cause else "暂未找到对应的权威消息，注意风险"), pub="OKX 行情", tier="A",
                           link=(cause["link"] if cause else f"https://www.okx.com/trade-swap/{mv['sym'].lower()}-usdt-swap"), ts=now))
        sent[key] = now
    cutoff = now - 8 * 86400
    state["seen"] = {k: v for k, v in seen.items() if v > cutoff}
    state["major"] = {k: v for k, v in sent.items() if v > cutoff}
    hist = [m for m in state.get("major_log", []) if m["ts"] > now - 3 * 86400] + majors
    state["major_log"] = hist[-40:]
    for c in feed: c["first_seen"] = seen.get(c["id"], now)
    with LOCK:
        hs = {k: dict(v) for k, v in HEALTH.items()}
    sources = [dict(id=k, name=v["name"], tier=v["tier"], ok=v["ok"], err=v["err"], last_ok=v["last_ok"], n=v["n"], newest=v["newest"]) for k, v in hs.items() if not v["util"]]
    slim = []
    for c in feed:
        if c["tier"] != "A" and now - c["ts"] > 72 * 3600: continue
        c.pop("src", None)
        if c["tier"] != "A": c["summary"] = (c.get("summary") or "")[:140]
        for m in c["confirms"]: m.pop("title", None) if len(c["confirms"]) == 1 else None
        slim.append(c)
    feed = slim
    tcache = load_trans_cache(trans_file)
    try:
        nzh = translate_items(feed, tcache, 90)
        translate_items(state.get("major_log") or [], tcache, 20)
        save_trans_cache(trans_file, tcache)
    except Exception:
        nzh = 0
    out = dict(generated=now, wl=wl, items=feed, sources=sources, majors=state["major_log"][::-1], new_majors=majors,
               prices=[PRICES["data"].get(s, {"sym": s, "na": True}) for s in wl], fng=PRICES["fng"],
               cal=[e for e in PRICES["cal"] if e["ts"] > now - 3600][:8],
               aliases={s: alias_for(s) for s in wl}, kinds={s: ("stock" if is_stock(s) else "crypto") for s in wl},
               rules=[r[0] for r in MAJOR_RULES] + ["自选股 8-K 关键事项", "交易所下架自选币", "3家以上权威来源 30 分钟内交叉确认", "价格异动：BTC/ETH 15 分钟 ±3%，其他自选 ±5%"])
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f: json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    if state_file:
        with open(state_file, "w", encoding="utf-8") as f: json.dump(state, f, ensure_ascii=False, separators=(",", ":"))
    return out

def main():
    if "--export" in sys.argv:
        a = sys.argv
        get = lambda k, d=None: a[a.index(k) + 1] if k in a else d
        wl = [s.strip().upper() for s in get("--wl", ",".join(DEFAULT_WATCH)).split(",") if s.strip()]
        o = export(get("--export"), wl, get("--x"), get("--state"), get("--trans"))
        nzh = sum(1 for i in o["items"] if i.get("title_zh") and i["title_zh"] != i["title"])
        print(f"exported {len(o['items'])} items, {sum(1 for s in o['sources'] if s['ok'])}/{len(o['sources'])} sources ok, new majors: {len(o['new_majors'])}, translated: {nzh}")
        return
    register_tasks()
    threading.Thread(target=scheduler, daemon=True).start()
    srv = None
    for p in range(PORT, PORT + 20):
        try: srv = ThreadingHTTPServer(("127.0.0.1", p), H); break
        except OSError: continue
    if not srv: print("端口都被占用了"); sys.exit(1)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print("消息面雷达已启动：", url, "\n（关闭这个窗口即退出；数据只在你电脑本地处理）")
    if "--no-open" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try: srv.serve_forever()
    except KeyboardInterrupt: pass

if __name__ == "__main__":
    main()
