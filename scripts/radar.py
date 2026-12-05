#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 游戏雷达：采集 AI x 游戏开发资讯，产出候选列表与日报。零第三方依赖。

代码在 skill 目录，状态与产物在用户目录（默认 %LOCALAPPDATA%\\ai-game-radar，
可用 AGN_HOME 覆盖）。

用法:
    python scripts/radar.py fetch --days 7
    python scripts/radar.py render
    python scripts/radar.py trend --last 12
    python scripts/radar.py paths          # 看状态目录在哪
"""

import argparse
import gzip
import hashlib
import html
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape

def default_home():
    """状态与产物的落点：跟其他桌面软件一样放用户目录，不塞进代码仓库。

    AGN_HOME 可覆盖；Windows 用 %LOCALAPPDATA%，其余平台用 ~/.local/share。
    """
    env = os.environ.get("AGN_HOME")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "ai-game-radar")


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOME = default_home()
CONFIG = os.path.join(ROOT, "config", "sources.json")
TEMPLATE = os.path.join(ROOT, "templates", "report.html")

DATA_DIR = os.path.join(HOME, "data")
OUT_DIR = os.path.join(HOME, "out")
DB = os.path.join(DATA_DIR, "radar.db")
CANDIDATES = os.path.join(DATA_DIR, "candidates.jsonl")
INBOX = os.path.join(DATA_DIR, "inbox.jsonl")
WATCH_DIR = os.path.join(DATA_DIR, "watch")
LAST_FETCH = os.path.join(DATA_DIR, "last_fetch.json")
HEALTH = os.path.join(DATA_DIR, "health.json")
SCORED = os.path.join(DATA_DIR, "scored.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

ZH_KW = ["人工智能", "大模型", "生成式", "智能体", "文生", "扩散模型",
         "机器学习", "神经网络", "AIGC", "AI", "LLM", "Agent"]
EN_KW = ["artificial intelligence", "generative", "llm", "agent", "diffusion",
         "prompt-to-game", "prompt to game", "vibe coding", "mcp", "text-to-game"]

ZH_RE = re.compile("|".join(re.escape(k) for k in ZH_KW), re.I)
EN_RE = re.compile(r"(?<![A-Za-z])ai(?![A-Za-z])|" +
                   "|".join(re.escape(k) for k in EN_KW), re.I)
GAME_RE = re.compile(
    r"游戏|手游|端游|独立游戏|游戏引擎|关卡|玩法|策划|玩家|游戏人|"
    r"npc|game|gamedev|game dev|game engine|playable|indie|steam", re.I)


# ---------------------------------------------------------------- 基础工具

# 查询级失败：某个源整体抓到了，但其中一条查询挂了（限流、超时）
PARTIAL_ERRORS = []


def num(value, default=0):
    """scored.json 是人写的，null / "3" / 空串都可能出现，别让整篇日报崩掉。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


_TOKEN = None


def github_token():
    """优先环境变量，其次复用本机 gh 的登录态；都没有就不带 token。"""
    global _TOKEN
    if _TOKEN is None:
        _TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
        if not _TOKEN:
            try:
                out = subprocess.run(["gh", "auth", "token"], capture_output=True,
                                     text=True, timeout=8)
                _TOKEN = (out.stdout or "").strip() if out.returncode == 0 else ""
            except Exception:
                _TOKEN = ""
    return _TOKEN

def note_error(source, query, exc):
    """查询级失败只影响部分覆盖，不能整源判死，但必须留痕。"""
    PARTIAL_ERRORS.append({"source": source, "query": query, "error": str(exc)})
    print("    %s 查询失败 %r: %s" % (source, query, exc))


def http_get(url, timeout=25, headers=None):
    hdrs = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
    }
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    # 有些站无视 Accept-Encoding: identity，直接回 gzip
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return raw


def strip_html(text, limit):
    if not text:
        return ""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def parse_date(value):
    if not value:
        return None
    value = str(value).strip()
    try:
        return parsedate_to_datetime(value).astimezone()
    except Exception:
        pass
    try:
        v = value.replace("Z", "+00:00")
        return datetime.fromisoformat(v).astimezone()
    except Exception:
        return None


def canon_url(url):
    url = (url or "").strip()
    if not url:
        return ""
    p = urllib.parse.urlsplit(url)
    if not p.netloc:
        return url
    netloc = p.netloc.lower()
    path = re.sub(r"/+$", "", p.path) or "/"
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(("utm_", "spm", "share", "ref", "_ga"))]
    return urllib.parse.urlunsplit((p.scheme or "http", netloc, path,
                                    urllib.parse.urlencode(query), ""))


def title_key(title):
    return re.sub(r"[\W_]+", "", (title or "")).lower()


def item_id(url, title):
    return hashlib.sha1((canon_url(url) or title).encode("utf-8")).hexdigest()[:12]


def hit_keywords(text, lang):
    if not text:
        return False
    return bool((ZH_RE if lang == "zh" else EN_RE).search(text))


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def child_text(node, names):
    for child in node:
        if local_name(child.tag) in names:
            return child.text or ""
    return ""


def child_attr(node, names, attr="href"):
    for child in node:
        if local_name(child.tag) in names:
            return child.get(attr, "")
    return ""


# ---------------------------------------------------------------- 抓取器

def parse_feed(data):
    """解析 RSS 2.0 / Atom，返回 [{title,url,published,excerpt,outlet}]"""
    root = ET.fromstring(data)
    nodes = [n for n in root.iter() if local_name(n.tag) in ("item", "entry")]
    items = []
    for node in nodes:
        title = strip_html(child_text(node, ("title",)), 200)
        url = child_text(node, ("link",)).strip() or child_attr(node, ("link",))
        published = (child_text(node, ("pubDate", "published", "updated", "date")))
        excerpt = strip_html(child_text(node, ("description", "summary",
                                               "content", "encoded")), 400)
        # Google 新闻这类聚合源会带 <source> 媒体名，比从标题里猜可靠
        outlet = strip_html(child_text(node, ("source",)), 60)
        if not title or not url:
            continue
        items.append({"title": title, "url": url, "published": published,
                      "excerpt": excerpt, "outlet": outlet})
    return items


def is_subscribed(outlet, names):
    """媒体名是否已经直连订阅，用于丢掉聚合源里的重复。

    允许包含关系：Google 里的「机核GCORES」和订阅的「机核」是同一家。
    中文名两个字就有意义，所以中文按 2 字、英文按 3 字起判。
    """
    o = (outlet or "").strip().lower()
    if not o:
        return False
    for n in names:
        n = (n or "").strip().lower()
        if not n:
            continue
        min_len = 2 if re.search(r"[\u4e00-\u9fa5]", n) else 3
        if o == n or (len(n) >= min_len and n in o) or (len(o) >= min_len and o in n):
            return True
    return False


def fetch_rss(src, days):
    data = http_get(src["url"])
    items = parse_feed(data)
    out = []
    for it in items:
        outlet = it.pop("outlet", "") or ""
        if src.get("split_title"):
            tail = " - " + outlet if outlet else ""
            if tail and it["title"].endswith(tail):
                it["title"] = it["title"][:-len(tail)].strip()
            else:
                title, sep, origin = it["title"].rpartition(" - ")
                if sep and 0 < len(origin) <= 20:
                    it["title"] = title.strip()
                    outlet = outlet or origin.strip()
        if src.get("use_outlet"):
            # 只有标题的索引源：描述就是标题本身，别拿它冒充摘要
            it["excerpt"] = ""
        out.append({**it, "source": outlet or src["name"], "outlet": outlet,
                    "lang": src["lang"], "weight": src["weight"]})
    return out


def fetch_gcores(src, days):
    data = json.loads(http_get(src["url"]).decode("utf-8", "replace"))
    out = []
    for row in data.get("data", []):
        attr = row.get("attributes", {})
        title = strip_html(attr.get("title", ""), 200)
        url = "https://www.gcores.com/articles/" + str(row.get("id", ""))
        excerpt = strip_html(attr.get("summary") or attr.get("desc") or "", 400)
        out.append({"title": title, "url": url,
                    "published": attr.get("published-at") or attr.get("created-at") or "",
                    "excerpt": excerpt, "source": src["name"],
                    "lang": src["lang"], "weight": src["weight"]})
    return out


def fetch_hn(src, days):
    out = []
    since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    for query in src.get("queries", []):
        url = ("https://hn.algolia.com/api/v1/search_by_date?query=%s&tags=story"
               "&hitsPerPage=30&numericFilters=created_at_i>%d,points>%d"
               % (urllib.parse.quote(query), since, src.get("min_points", 10)))
        try:
            data = json.loads(http_get(url).decode("utf-8", "replace"))
        except Exception as exc:
            note_error(src["name"], query, exc)
            continue
        for hit in data.get("hits", []):
            title = strip_html(hit.get("title") or "", 200)
            link = hit.get("url") or ("https://news.ycombinator.com/item?id=" + str(hit.get("objectID")))
            out.append({"title": title, "url": link,
                        "published": hit.get("created_at") or "",
                        "excerpt": strip_html(hit.get("story_text") or "", 300),
                        "source": src["name"], "lang": src["lang"],
                        "weight": src["weight"]})
        time.sleep(1)
    return out


def fetch_github(src, days):
    out = []
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    tok = github_token()
    headers = {"Authorization": "Bearer " + tok} if tok else None
    for query in src.get("queries", []):
        q = "%s pushed:>%s stars:>%d" % (query, since, src.get("min_stars", 60))
        url = ("https://api.github.com/search/repositories?q=%s&sort=updated&per_page=%d"
               % (urllib.parse.quote(q), src.get("per_page", 20)))
        try:
            data = json.loads(http_get(url, headers=headers).decode("utf-8", "replace"))
        except Exception as exc:
            note_error(src["name"], query, exc)
            continue
        for repo in data.get("items", []):
            stars = repo.get("stargazers_count", 0)
            desc = repo.get("description") or ""
            out.append({
                "title": "%s ★%s" % (repo.get("full_name", ""), stars),
                "url": repo.get("html_url", ""),
                "published": repo.get("pushed_at") or "",
                "excerpt": strip_html(desc, 300),
                "source": src["name"], "lang": src["lang"],
                "weight": src["weight"],
            })
        time.sleep(2)
    return out


def fetch_bili_popular(src, days):
    """B站综合热门。免登录，每天换一批——比关键词搜索更像一条流。"""
    data = json.loads(http_get(
        "https://api.bilibili.com/x/web-interface/popular?ps=50&pn=1",
        headers={"Referer": "https://www.bilibili.com/"}).decode("utf-8", "replace"))
    out = []
    for v in data.get("data", {}).get("list", []):
        bvid = v.get("bvid") or ""
        if not bvid:
            continue
        stat = v.get("stat") or {}
        pub = datetime.fromtimestamp(v.get("pubdate", 0), timezone.utc)
        out.append({
            "title": strip_html(v.get("title", ""), 200),
            "url": "https://www.bilibili.com/video/%s/" % bvid,
            "published": pub.isoformat(),
            "excerpt": "%s（播放 %s）" % (strip_html(v.get("desc", ""), 180),
                                       stat.get("view", 0)),
            "source": src["name"], "lang": src["lang"], "weight": src["weight"],
        })
    return out


def fetch_youtube(src, days):
    """只给 handle（@xxx）就行，自动解析 channelId 再读频道 RSS。"""
    cid = src.get("channel_id") or ""
    if not cid:
        handle = src.get("handle", "").lstrip("@")
        html = http_get("https://www.youtube.com/@" + handle).decode("utf-8", "replace")
        m = re.search(r'"channelId":"(UC[\w-]{20,})"', html)
        cid = m.group(1) if m else ""
    if not cid:
        raise RuntimeError("解析不到 channelId: %s" % src.get("handle"))
    return fetch_rss({**src, "url": "https://www.youtube.com/feeds/videos.xml?channel_id=" + cid}, days)


FETCHERS = {"rss": fetch_rss, "gcores": fetch_gcores,
            "hn": fetch_hn, "github": fetch_github,
            "bili_popular": fetch_bili_popular, "youtube": fetch_youtube}


# ---------------------------------------------------------------- 去重库

def db_connect():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY,
        title_key TEXT,
        title TEXT, url TEXT, source TEXT, lang TEXT, weight INTEGER,
        published TEXT, first_seen TEXT, pushed_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tkey ON items(title_key)")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    if "kind" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN kind TEXT DEFAULT ''")
    if "reviewed_at" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN reviewed_at TEXT")
        # 存量迁移：已经进过日报的，视为已评审
        conn.execute("UPDATE items SET reviewed_at=pushed_at WHERE pushed_at IS NOT NULL")
    if "batch" not in cols:
        conn.execute("ALTER TABLE items ADD COLUMN batch TEXT")
    # 每日评分留档：日报 md 会被覆盖，分数只有进表才谈得上趋势
    conn.execute("""CREATE TABLE IF NOT EXISTS scores(
        day TEXT, id TEXT, topic TEXT, source TEXT,
        r INTEGER, a INTEGER, n INTEGER, weight INTEGER, total INTEGER,
        tier TEXT, title TEXT, PRIMARY KEY(day, id))""")
    # 抓取批次：日报头部要用「这批条目来自哪次 fetch」的统计，不是最近一次
    conn.execute("""CREATE TABLE IF NOT EXISTS batches(
        id TEXT PRIMARY KEY, at TEXT, meta TEXT)""")
    conn.commit()
    return conn


def dominant_batch(conn, ids):
    """这批条目里占多数的抓取批次。混合批次时取多数，别为了几条改写整期。"""
    ids = [i for i in ids if i]
    if not ids:
        return ""
    marks = ",".join("?" * len(ids))
    row = conn.execute(
        "SELECT batch, COUNT(*) FROM items WHERE id IN (%s)"
        " AND batch IS NOT NULL AND batch != ''"
        " GROUP BY batch ORDER BY COUNT(*) DESC LIMIT 1" % marks, ids).fetchone()
    return row[0] if row else ""


def is_seen(conn, key, tkey, days=45):
    """只有「评分过」的条目才算看过。

    抓取时就落库去重会让「抓了但会话中断没出报」的条目永久消失，所以以
    reviewed_at（render 时对 scored.json 里每条都写）为准，而不是抓取时间。
    被判 r=0 丢弃的条目同样算评审过，不会天天回来重打一遍分。
    """
    row = conn.execute(
        "SELECT 1 FROM items WHERE id=? AND reviewed_at IS NOT NULL LIMIT 1",
        (key,)).fetchone()
    if row:
        return True
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    return conn.execute(
        "SELECT 1 FROM items WHERE title_key=? AND reviewed_at IS NOT NULL"
        " AND first_seen>? LIMIT 1", (tkey, cutoff)).fetchone() is not None


# ---------------------------------------------------------------- fetch

def cmd_fetch(args):
    if getattr(args, "watch", False):
        cmd_watch(args)
        print()
    PARTIAL_ERRORS.clear()
    sources = json.load(open(CONFIG, encoding="utf-8"))["sources"]
    # 聚合源里如果出现已直连订阅的媒体，说明是重复，直接丢
    subscribed = [s["name"] for s in sources if not s.get("use_outlet")]
    conn = db_connect()
    now = datetime.now()
    batch_id = now.isoformat(timespec="seconds")
    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)

    raw_total = 0
    kept = []
    stats = []
    errors = []

    for src in sources:
        fetcher = FETCHERS.get(src["type"])
        if not fetcher:
            continue
        try:
            items = fetcher(src, args.days)
        except Exception as exc:
            print("  [失败] %-18s %s" % (src["name"], exc))
            errors.append({"source": src["name"], "error": str(exc)})
            stats.append({"source": src["name"], "fetched": 0, "new": 0,
                          "error": str(exc)})
            continue

        got = 0
        skipped_sub = 0
        for it in items:
            raw_total += 1
            title = it["title"]
            if not title or not it["url"]:
                continue
            if src.get("use_outlet") and is_subscribed(it.get("outlet"), subscribed):
                skipped_sub += 1
                continue
            text = title + " " + it["excerpt"]
            if src.get("filter", True) and not hit_keywords(text, it["lang"]):
                continue
            if src.get("need_game") and not GAME_RE.search(text):
                continue
            pub = parse_date(it["published"])
            if pub and pub < cutoff:
                continue
            key = item_id(it["url"], title)
            tkey = title_key(title)
            if not args.ignore_seen and is_seen(conn, key, tkey):
                continue
            kept.append({
                "id": key,
                "title": title,
                "url": canon_url(it["url"]),
                "source": it["source"],
                "lang": it["lang"],
                "weight": it["weight"],
                "published": pub.strftime("%Y-%m-%d") if pub else "",
                "excerpt": it["excerpt"],
                "kind": "",
            })
            got += 1
            conn.execute(
                "INSERT OR IGNORE INTO items(id,title_key,title,url,source,lang,weight,published,first_seen,kind)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (key, tkey, title, canon_url(it["url"]), it["source"], it["lang"],
                 it["weight"], pub.strftime("%Y-%m-%d") if pub else "",
                 now.isoformat(timespec="seconds"), ""))
            # 重新抓到的条目要更新批次，否则日报头部会指向更早那次
            conn.execute("UPDATE items SET batch=? WHERE id=?", (batch_id, key))
        conn.commit()
        parts = [p for p in PARTIAL_ERRORS if p["source"] == src["name"]]
        errors.extend(parts)
        stats.append({"source": src["name"], "fetched": len(items), "new": got,
                      "skipped": skipped_sub,
                      "query_errors": len(parts),
                      "partial": parts[0]["error"][:150] if parts else ""})
        tail = ""
        if skipped_sub:
            tail += "，跳过已订阅 %d 条" % skipped_sub
        if parts:
            tail += "，%d 条查询失败" % len(parts)
        print("  %-18s 抓到 %3d 条，新增 %3d 条%s" % (src["name"], len(items), got, tail))

    # 手动入库（inbox）：你随手存下来的链接，下次 fetch 自动带上
    if os.path.exists(INBOX):
        n_manual = 0
        for line in open(INBOX, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            try:
                it = json.loads(line)
            except Exception:
                continue
            title, url = it.get("title", ""), it.get("url", "")
            if not title or not url:
                continue
            key = item_id(url, title)
            if not args.ignore_seen and is_seen(conn, key, title_key(title)):
                continue
            pub = parse_date(it.get("published"))
            kept.append({
                "id": key, "title": title, "url": canon_url(url),
                "source": it.get("source") or "手动", "lang": "zh", "weight": 1,
                "published": pub.strftime("%Y-%m-%d") if pub else "",
                "excerpt": it.get("note", ""),
                "kind": "backlog",
            })
            n_manual += 1
            conn.execute(
                "INSERT OR IGNORE INTO items(id,title_key,title,url,source,lang,weight,published,first_seen,kind)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (key, title_key(title), title, canon_url(url),
                 it.get("source") or "手动", "zh", 1,
                 pub.strftime("%Y-%m-%d") if pub else "",
                 now.isoformat(timespec="seconds"), "backlog"))
        conn.commit()
        if n_manual:
            print("  %-18s 手动入库 %d 条" % ("inbox", n_manual))
            stats.append({"source": "inbox", "fetched": n_manual, "new": n_manual})

    # 源健康：连续 0 条或报错的源，下一期日报会提示
    health_path = HEALTH
    health = {}
    if os.path.exists(health_path):
        try:
            health = json.load(open(health_path, encoding="utf-8"))
        except Exception:
            health = {}
    # 源健康看的是「抓到几条」，不是「新增几条」：
    # 第二次跑同一天时新增必然为 0，但源是健康的，不能算故障。
    for s in stats:
        name = s["source"]
        if name == "inbox":
            continue
        h = health.get(name) or {"zero_streak": 0, "last_ok": "", "last_error": ""}
        if s.get("error"):
            h["last_error"] = str(s["error"])[:150]
        elif s.get("query_errors"):
            h["last_error"] = "部分查询失败：%s" % (s.get("partial") or "")
        elif not s.get("fetched"):
            h["zero_streak"] = int(h.get("zero_streak", 0)) + 1
        else:
            h["zero_streak"] = 0
            h["last_ok"] = now.strftime("%Y-%m-%d")
            h["last_error"] = ""
        health[name] = h
    json.dump(health, open(health_path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    # 二次去重：同一次运行内按标题归并
    dedup, seen_t = [], set()
    for it in kept:
        k = title_key(it["title"])[:40]
        if k in seen_t:
            continue
        seen_t.add(k)
        dedup.append(it)

    dedup.sort(key=lambda x: (x["published"], x["weight"]), reverse=True)
    os.makedirs(os.path.dirname(CANDIDATES), exist_ok=True)
    with open(CANDIDATES, "w", encoding="utf-8") as fh:
        for it in dedup:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")

    meta = {"at": now.strftime("%Y-%m-%d %H:%M"), "days": args.days,
            "batch": batch_id,
            "raw": raw_total, "kept": len(dedup), "sources": stats,
            "errors": errors}
    json.dump(meta, open(LAST_FETCH, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    # 批次统计留档，render 才知道这批条目当初抓了多少
    conn.execute("INSERT OR REPLACE INTO batches(id,at,meta) VALUES(?,?,?)",
                 (batch_id, meta["at"], json.dumps(meta, ensure_ascii=False)))
    conn.commit()

    print("\n原始 %d 条 -> 去重后候选 %d 条" % (raw_total, len(dedup)))
    print("候选文件: %s" % CANDIDATES)
    if len(dedup) > 220:
        print("提示: 候选偏多，可加大 --days/提高 min_points 再跑")



# ---------------------------------------------------------------- 仓库更新监控

BADGE_HOSTS = ("shields.io", "badgen.net", "travis-ci", "circleci.com", "codecov.io",
               "github.com/.*/actions", "badge.fury.io", "img.shields.io")


def fetch_readme(repo):
    for branch in ("main", "master", "HEAD"):
        for name in ("README.md", "readme.md", "README.MD", "Readme.md"):
            url = "https://raw.githubusercontent.com/%s/%s/%s" % (repo, branch, name)
            try:
                data = http_get(url, timeout=20)
                if data and len(data) > 200:
                    return data.decode("utf-8", "replace")
            except Exception:
                continue
    return ""


def extract_links(md):
    """抽出 README 里的所有外链。awesome 列表的新条目就是新链接。

    存进基线的 URL 去掉协议并做 canon_url 归一，否则仓库把 http 改成 https、
    或给链接补个尾斜杠，就会被误判成「新增」。
    """
    urls = set()
    for line in md.splitlines():
        for m in re.finditer(r"https?://[^\s\)\]\"'<>]+", line):
            u = m.group(0).rstrip(".,;:)")
            if any(re.search(b, u) for b in BADGE_HOSTS):
                continue
            urls.add(re.sub(r"^https?://", "", canon_url(u)))
    return urls


def cmd_watch(args):
    conf = json.load(open(CONFIG, encoding="utf-8"))
    targets = conf.get("watch", [])
    if not targets:
        print("config/sources.json 里没有 watch 列表")
        return
    os.makedirs(WATCH_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(INBOX), exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    added = 0

    for item in targets:
        repo = item["repo"] if isinstance(item, dict) else item
        slug = repo.replace("/", "__")
        store = os.path.join(WATCH_DIR, slug + ".json")
        md = fetch_readme(repo)
        if not md:
            print("  [失败] %-44s 拿不到 README" % repo)
            continue
        urls = extract_links(md)
        old = set(json.load(open(store, encoding="utf-8"))) if os.path.exists(store) else set()
        new = sorted(urls - old)
        gone = len(old - urls)
        json.dump(sorted(urls), open(store, "w", encoding="utf-8"), ensure_ascii=False)

        if not old:
            print("  %-44s 建立基线 %d 个链接" % (repo, len(urls)))
            continue
        if not new:
            print("  %-44s 无更新（链接 %d，减少 %d）" % (repo, len(urls), gone))
            continue

        note = "本周新增 %d 条：" % len(new) + "；".join(u.split("//")[-1][:60] for u in new[:6])
        with open(INBOX, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "title": "%s 更新：新增 %d 条" % (repo, len(new)),
                "url": "https://github.com/" + repo,
                "source": "GitHub 更新",
                "published": today,
                "note": note,
            }, ensure_ascii=False) + "\n")
        added += 1
        print("  %-44s 新增 %d 条，减少 %d 条" % (repo, len(new), gone))

    print("\n%d 个仓库有更新，已写入 inbox，下次 fetch 会带上" % added)


def guess_title(url):
    try:
        html = http_get(url, timeout=15).decode("utf-8", "replace")
    except Exception:
        return ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S)
    if not m:
        return ""
    title = strip_html(m.group(1), 160)
    title = re.sub(r"(?:[ _\-|]*(?:哔哩哔哩|bilibili|小红书|知乎))+$", "",
                   title, flags=re.I)
    return title.strip()


def cmd_add(args):
    entry = {
        "title": args.title or guess_title(args.url),
        "url": args.url,
        "source": args.source or "手动",
        "published": args.published or datetime.now().strftime("%Y-%m-%d"),
        "note": args.note or "",
    }
    if not entry["title"]:
        print("拿不到标题，加 --title \"标题\" 再试一次")
        return
    os.makedirs(os.path.dirname(INBOX), exist_ok=True)
    with open(INBOX, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    print("已入库: %s" % entry["title"])
    print("下次 fetch 会把它并进候选")


# ---------------------------------------------------------------- render

def total_score(entry, weight):
    """总分为「可操作性 ×2 + 新颖度 + 来源权重」。

    相关性 r 只作门槛（r=0 丢弃、聚合站 r<2 丢弃），不计分：
    实际打分中凡通过筛选的条目 r 恒为 2–3，计入总分等于给所有条目加同一个常数。
    """
    return 2 * num(entry.get("a")) + num(entry.get("n")) + num(weight)


def build_report(args):
    """把 scored.json + 库 + 批次对账成一份渲染模型，md 与 html 共用。"""
    data = json.load(open(args.scored, encoding="utf-8"))
    entries = data.get("items", data) if isinstance(data, dict) else data

    conn = db_connect()
    rows = {r[0]: r for r in conn.execute(
        "SELECT id,title,url,source,lang,weight,published,kind FROM items")}
    # 权重以当前配置为准，改了 config 不用重抓
    cfg_weight = {}
    try:
        for src in json.load(open(CONFIG, encoding="utf-8"))["sources"]:
            cfg_weight[src["name"]] = src["weight"]
    except Exception:
        pass

    items = []
    reviewed = {}  # 所有被打过分（含被丢弃）的条目，render 后统一标记
    for e in entries:
        row = rows.get(e.get("id"))
        if row:
            _, title, url, source, lang, weight, published, kind = row
            weight = cfg_weight.get(source, weight)
        else:
            title, url = e.get("title", ""), e.get("url", "")
            source, lang, weight, published = (e.get("source", "手动"),
                                               e.get("lang", "zh"),
                                               e.get("weight", 1),
                                               e.get("published", ""))
            kind = e.get("kind", "")
        if not title:
            continue
        d = parse_date(published)
        published = d.strftime("%Y-%m-%d") if d else published
        weight = num(weight)
        sid = e.get("id") or item_id(url, title)
        reviewed[sid] = {"title": title, "url": url, "source": source,
                         "weight": weight, "published": published}
        if num(e.get("r")) <= 0:
            continue  # 只蹭 AI 词，不进结果
        total = total_score(e, weight)
        # 聚合站（weight 0）的弱相关条目直接丢弃
        if weight <= 0 and num(e.get("r")) < 2:
            continue
        items.append({"title": (e.get("title_zh") or "").strip() or title,
                      "title_raw": title, "url": url, "source": source,
                      "published": published, "topic": e.get("topic", "tech"),
                      "summary": e.get("summary", ""), "why": e.get("why", ""),
                      "total": total, "id": e.get("id"),
                      "r": num(e.get("r")), "a": num(e.get("a")),
                      "n": num(e.get("n")), "weight": weight,
                      "kind": kind or e.get("kind", "")})

    items.sort(key=lambda x: -x["total"])
    backlog = [x for x in items if x["kind"] == "backlog"]
    items = [x for x in items if x["kind"] != "backlog"]
    # 必看只收一手/行业源：聚合站与手动渠道（weight 0）最高到分类列表
    must, rest = [], []
    for x in items:
        if x["total"] >= args.must and x["weight"] >= 1:
            must.append(x)
        else:
            rest.append(x)
    mid = [x for x in rest if x["total"] >= args.mid]
    brief = [x for x in rest if x["total"] < args.mid]

    for group, tier in ((must, "must"), (mid, "mid"),
                        (brief, "brief"), (backlog, "backlog")):
        for x in group:
            x["tier"] = tier

    meta = {}
    if os.path.exists(LAST_FETCH):
        meta = json.load(open(LAST_FETCH, encoding="utf-8"))
    # 头部统计对账到这批条目所属的抓取批次：先抓下一批、再回头出上一批的报告时，
    # 直接用 last_fetch 会把数字写成新一批的。
    bid = dominant_batch(conn, reviewed.keys())
    if bid:
        row = conn.execute("SELECT meta FROM batches WHERE id=?", (bid,)).fetchone()
        if row:
            try:
                meta = json.loads(row[0])
            except Exception:
                pass

    day = args.date or datetime.now().strftime("%Y-%m-%d")
    overview = data.get("overview") if isinstance(data, dict) else None
    if isinstance(overview, str):
        overview = [overview]

    hp = HEALTH
    health = []
    if os.path.exists(hp):
        try:
            raw_health = json.load(open(hp, encoding="utf-8"))
        except Exception:
            raw_health = {}
        health = [(k, v) for k, v in raw_health.items()
                  if v.get("last_error") or int(v.get("zero_streak", 0)) >= 2]

    return {"day": day, "meta": meta, "overview": overview, "must": must, "mid": mid,
            "brief": brief, "backlog": backlog, "items": items, "reviewed": reviewed,
            "health": health, "conn": conn}


def write_markdown(model, path):
    day, meta = model["day"], model["meta"]
    lines = ["# AI 游戏雷达 · %s（近 %s 天）" % (day, meta.get("days", "?")), ""]
    if meta:
        parts = ["采集 %d 个源" % len([s for s in meta.get("sources", [])
                                     if s.get("source") != "inbox"])]
        if meta.get("raw"):
            parts.append("本次抓到 %d 条" % meta["raw"])
        if meta.get("kept"):
            parts.append("新增候选 %d 条" % meta["kept"])
        parts.append("入选 %d 条" % len(model["items"]))
        if meta.get("at"):
            parts.append("抓取于 %s" % meta["at"])
        lines.append("> " + " · ".join(parts))
        lines.append("")

    overview = model["overview"]
    if overview:
        lines.append("## 本周判断")
        lines.append("")
        for line in overview:
            lines.append(line if line.lstrip().startswith(("-", ">", "*")) else "- " + line)
        lines.append("")

    def entry_md(x, num=None):
        head = "### %s%s" % ("%d. " % num if num else "", x["title"])
        sup = "%s · %s · [原文](%s)" % (x["source"], x["published"] or "无日期", x["url"])
        out = [head, "", sup, ""]
        if x["summary"]:
            out += ["一句话：%s" % x["summary"], ""]
        if x["why"]:
            out += ["为什么值得看：%s" % x["why"], ""]
        return out

    lines.append("## 必看")
    lines.append("")
    if model["must"]:
        for i, x in enumerate(model["must"], 1):
            lines += entry_md(x, i)
    else:
        lines += ["（本期没有达到必看门槛的内容——这本身是个信号：这周确实没什么硬货。）", ""]

    for topic, title in (("tech", "## 技术与工具链"),
                         ("practice", "## 社区实战（经验与方法）"),
                         ("biz", "## 产品与商业")):
        group = [x for x in model["mid"] if x["topic"] == topic]
        if not group:
            continue
        lines.append(title)
        lines.append("")
        for x in group:
            lines += entry_md(x)

    if model["brief"]:
        lines.append("## 速览")
        lines.append("")
        for x in model["brief"]:
            one = " — %s" % x["summary"] if x["summary"] else ""
            lines.append("- [%s](%s) · %s%s" % (x["title"], x["url"], x["source"], one))
        lines.append("")

    if model["backlog"]:
        lines.append("## 补课（手动入库，不限时间窗）")
        lines.append("")
        for x in model["backlog"]:
            lines += entry_md(x)

    if model["health"]:
        lines.append("## 源健康")
        lines.append("")
        for k, v in model["health"]:
            if v.get("last_error"):
                lines.append("- **%s** 抓取失败：%s" % (k, v["last_error"]))
            else:
                lines.append("- **%s** 连续 %d 次抓到 0 条，可能改版或停更（上次有内容：%s）"
                             % (k, int(v.get("zero_streak", 0)), v.get("last_ok") or "未知"))
        lines.append("")

    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


# ---------------------------------------------------------------- html

TOPIC_TITLES = (("tech", "技术与工具链"),
                ("practice", "社区实战（经验与方法）"),
                ("biz", "产品与商业"))


def esc(text):
    return html.escape(str("" if text is None else text), quote=True)


def safe_href(url):
    """只放行 http/https：feed 里的 javascript: / data: 一律降级成 #。"""
    try:
        scheme = urllib.parse.urlparse(str(url or "")).scheme.lower()
    except Exception:
        return "#"
    return esc(url) if scheme in ("http", "https") else "#"


TOPIC_SHORT = {"tech": "技术", "practice": "实战", "biz": "商业"}


def item_attrs(x):
    """已读状态与键盘导航靠 data-tier / data-id，样式靠 class。"""
    return ('data-tier="%s" data-id="%s"'
            % (esc(x.get("tier", "")), esc(x.get("id") or "")))


def cells_html(key, label, value, cap=3):
    v = max(0, min(cap, num(value)))
    cells = "".join('<i class="%s"></i>' % ("on" if i < v else "") for i in range(cap))
    return ('<span class="metric" data-k="%s" title="%s %d/%d">%s'
            '<span class="cells">%s</span></span>'
            % (key, esc(label), v, cap, esc(label), cells))


def mini_html(x):
    """分类行的迷你评分条：三段宽度按 2a : n : w 分配，总长对应满分 11。"""
    parts = (("a", 2 * num(x.get("a"))), ("n", num(x.get("n"))), ("w", num(x.get("weight"))))
    segs = "".join('<i style="flex:%d 0 0"></i>' % v for _, v in parts)
    return ('<span class="mini" title="可操作 %d · 新颖 %d · 来源权重 %d">%s</span>'
            % (num(x.get("a")), num(x.get("n")), num(x.get("weight")), segs))


def feature_html(x, rank):
    """必看：大卡片，整卡可点，评分明细展开显示。"""
    tag = TOPIC_SHORT.get(x.get("topic"), "")
    out = ['      <article class="feat" %s>' % item_attrs(x),
           '        <div class="feat-top">',
           '          <span class="rank">%02d</span>' % rank,
           '          <h3><a href="%s" target="_blank" rel="noopener noreferrer">%s</a></h3>'
           % (safe_href(x["url"]), esc(x["title"])),
           '          <span class="tag">%s</span>' % esc(tag),
           '        </div>',
           '        <p class="meta"><span>%s</span> · %s</p>'
           % (esc(x["source"]), esc(x["published"] or "无日期"))]
    if x["summary"]:
        out.append('        <p class="summary">%s</p>' % esc(x["summary"]))
    if x["why"]:
        out.append('        <p class="why"><b>为什么值得看</b>'
                   '<span>%s</span></p>' % esc(x["why"]))
    out += ['        <div class="metrics">',
            '          %s%s%s' % (cells_html("a", "可操作", x.get("a")),
                                 cells_html("n", "新颖", x.get("n")),
                                 cells_html("w", "权重", x.get("weight"), cap=2)),
            '          <span class="total" title="总分"><b>%d</b><span>/11</span></span>'
            % num(x.get("total")),
            '        </div>',
            '      </article>']
    return out


def row_html(x):
    """分类：单行 + 点击就地展开摘要与 why。"""
    out = ['      <article class="row" %s data-open="0">' % item_attrs(x),
           '        <div class="row-head">',
           '          <h3><a href="%s" target="_blank" rel="noopener noreferrer">%s</a></h3>'
           % (safe_href(x["url"]), esc(x["title"])),
           '          <p class="meta"><span>%s</span> · %s</p>'
           % (esc(x["source"]), esc(x["published"] or "无日期")),
           '          <span class="row-side">%s'
           '<span class="total" title="总分"><b>%d</b></span>'
           '<button class="row-toggle" type="button" aria-expanded="false" '
           'aria-label="展开详情">'
           '<svg class="chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
           'stroke-width="1.6" aria-hidden="true"><path d="M4 6.5 8 10.5l4-4" '
           'stroke-linecap="round" stroke-linejoin="round"/></svg></button></span>'
           % (mini_html(x), num(x.get("total"))),
           '        </div>',
           '        <div class="row-body" hidden>']
    if x["summary"]:
        out.append('          <p class="summary">%s</p>' % esc(x["summary"]))
    if x["why"]:
        out.append('          <p class="why"><b>为什么值得看</b>'
                   '<span>%s</span></p>' % esc(x["why"]))
    out += ['          <a class="ext" href="%s" target="_blank" rel="noopener noreferrer">'
            '打开原文 →</a>' % safe_href(x["url"]),
            '        </div>',
            '      </article>']
    return out


def brief_html(x):
    """速览：单行密集列表。"""
    return ['        <li %s><a class="t" href="%s" target="_blank" '
            'rel="noopener noreferrer">%s</a>'
            '<span class="src">%s</span>'
            '<span class="arrow" aria-hidden="true">→</span></li>'
            % (item_attrs(x), safe_href(x["url"]), esc(x["title"]), esc(x["source"]))]


def section_html(sid, title, count, inner, note=""):
    """一个可折叠分区：summary 里放标题 + 计数，计数由 JS 按筛选结果刷新。"""
    badge = ('<span class="count">%d</span>' % count) if count is not None else ""
    out = ['    <section class="sec" id="%s">' % sid,
           '      <details open>',
           '        <summary><h2>%s%s</h2>'
           '<svg class="chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
           'stroke-width="1.6" aria-hidden="true"><path d="M4 6.5 8 10.5l4-4" '
           'stroke-linecap="round" stroke-linejoin="round"/></svg></summary>'
           % (esc(title), badge),
           '        <div class="rule"></div>']
    out += inner if inner else ['        <p class="sec-note">%s</p>'
                                % esc(note or "本期没有内容。")]
    out += ['      </details>',
            '    </section>']
    return out


def render_html(model, path):
    """按 templates/report.html 合成单文件页面：内联 CSS + 内联 JS、零外链。"""
    if not os.path.exists(TEMPLATE):
        return ""
    tpl = open(TEMPLATE, encoding="utf-8").read()
    meta = model["meta"]
    title = "AI 游戏雷达 · %s（近 %s 天）" % (model["day"], meta.get("days", "?"))

    # ---- 导航 ----
    nav = [("s-overview", "本周判断", None),
           ("s-must", "必看", len(model["must"]))]
    for topic, name in TOPIC_TITLES:
        group = [x for x in model["mid"] if x["topic"] == topic]
        if group:
            nav.append(("s-%s" % topic, name.split("（")[0], len(group)))
    if model["brief"]:
        nav.append(("s-brief", "速览", len(model["brief"])))
    if model["backlog"]:
        nav.append(("s-backlog", "补课", len(model["backlog"])))
    if model["health"]:
        nav.append(("s-health", "源健康", None))
    nav_html = ['    <ul class="nav">']
    for sid, name, count in nav:
        badge = ('<b>%d</b>' % count) if count is not None else ""
        nav_html.append('      <li><a href="#%s"><span>%s</span>%s</a></li>'
                        % (sid, esc(name), badge))
    nav_html.append('    </ul>')

    # ---- hero：本周判断 + 抓取漏斗 ----
    src_n = len([s for s in meta.get("sources", []) if s.get("source") != "inbox"])
    hero = ['    <section class="hero" id="s-overview">',
            '      <p class="kicker">AI GAME RADAR · 近 %s 天</p>' % esc(meta.get("days", "?")),
            '      <h1>AI 游戏雷达 · %s</h1>' % esc(model["day"])]
    sub = ["采集 %d 个源" % src_n]
    if meta.get("at"):
        sub.append("抓取于 %s" % meta["at"])
    hero.append('      <p class="sub">%s</p>' % esc(" · ".join(sub)))
    if model["overview"]:
        hero.append('      <ul class="lede">')
        for line in model["overview"]:
            text = line.lstrip("-*> ").strip() or line
            hero.append('        <li>%s</li>' % esc(text))
        hero.append('      </ul>')

    funnel = [("抓到", num(meta.get("raw"))), ("候选", num(meta.get("kept"))),
              ("入选", len(model["items"])), ("必看", len(model["must"]))]
    top = max([v for _, v in funnel] + [1])
    hero.append('      <div class="funnel">')
    for name, value in funnel:
        pct = max(2.0, round(100.0 * value / top, 1)) if value else 0
        hero.append('        <div class="fn"><span class="l">%s</span>'
                    '<span class="t"><i style="width:%s%%"></i></span>'
                    '<span class="v">%d</span></div>' % (esc(name), pct, value))
    hero.append('      </div>')
    hero.append('    </section>')

    # ---- 正文 ----
    body = []
    body += section_html(
        "s-must", "必看", len(model["must"]),
        [line for i, x in enumerate(model["must"], 1) for line in feature_html(x, i)],
        note="本期没有达到必看门槛的内容——这本身是个信号：这周确实没什么硬货。")

    for topic, name in TOPIC_TITLES:
        group = [x for x in model["mid"] if x["topic"] == topic]
        if not group:
            continue
        body += section_html("s-%s" % topic, name, len(group),
                             [line for x in group for line in row_html(x)])

    if model["brief"]:
        body += section_html("s-brief", "速览", len(model["brief"]),
                             ['        <ul class="brief">'] +
                             [line for x in model["brief"] for line in brief_html(x)] +
                             ['        </ul>'])

    if model["backlog"]:
        body += section_html("s-backlog", "补课（手动入库，不限时间窗）",
                             len(model["backlog"]),
                             [line for x in model["backlog"] for line in row_html(x)])

    if model["health"]:
        inner = ['        <div class="warn"><ul>']
        for k, v in model["health"]:
            if v.get("last_error"):
                inner.append('          <li><b>%s</b> 抓取失败：%s</li>'
                             % (esc(k), esc(v["last_error"])))
            else:
                inner.append('          <li><b>%s</b> 连续 %d 次抓到 0 条，可能改版或停更'
                             '（上次有内容：%s）</li>'
                             % (esc(k), int(v.get("zero_streak", 0)),
                                esc(v.get("last_ok") or "未知")))
        inner += ['        </ul></div>']
        body += section_html("s-health", "源健康", None, inner)

    footer = ("总分 = 2×可操作 + 新颖 + 来源权重，满分 11 · 抓取批次 %s"
              % esc(meta.get("at") or "未知"))

    out = (tpl.replace("{{TITLE}}", esc(title))
              .replace("{{NAV}}", "\n".join(nav_html))
              .replace("{{HERO}}", "\n".join(hero))
              .replace("{{BODY}}", "\n".join(body))
              .replace("{{FOOTER}}", footer))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(out)
    return path


def cmd_render(args):
    model = build_report(args)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = args.out or os.path.join(OUT_DIR, "%s.md" % model["day"])
    write_markdown(model, path)
    html_path = ""
    if not getattr(args, "no_html", False):
        html_path = render_html(model, os.path.splitext(path)[0] + ".html")

    conn, reviewed = model["conn"], model["reviewed"]
    items, backlog = model["items"], model["backlog"]
    now = datetime.now().isoformat(timespec="seconds")
    for sid, rv in reviewed.items():
        # 直接追加进 scored.json 的条目（B站/小红书）在 items 里没有行，先补一行
        conn.execute(
            "INSERT OR IGNORE INTO items(id,title_key,title,url,source,lang,weight,"
            "published,first_seen,kind,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,'',?)",
            (sid, title_key(rv["title"]), rv["title"], rv["url"], rv["source"],
             "zh", rv["weight"], rv["published"], now, now))
        conn.execute("UPDATE items SET reviewed_at=? WHERE id=?", (now, sid))
    for x in items + backlog:
        sid = x["id"] or item_id(x["url"], x["title_raw"])
        conn.execute("UPDATE items SET pushed_at=? WHERE id=?", (now, sid))
    # 每日评分留档：md 会被下次覆盖，趋势只能靠这张表。
    # 同日重跑要先清掉旧行，否则从 scored.json 里删掉的条目会一直留在趋势里。
    day = model["day"]
    conn.execute("DELETE FROM scores WHERE day=?", (day,))
    conn.executemany(
        "INSERT OR REPLACE INTO scores"
        "(day,id,topic,source,r,a,n,weight,total,tier,title)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(day, x["id"] or item_id(x["url"], x["title_raw"]), x["topic"], x["source"],
          x["r"], x["a"], x["n"], x["weight"], x["total"], x["tier"], x["title"])
         for x in items + backlog])
    conn.commit()

    print("日报已生成: %s" % path)
    if html_path:
        print("HTML 版: %s" % html_path)
    print("必看 %d / 分类 %d / 速览 %d"
          % (len(model["must"]), len(model["mid"]), len(model["brief"])))


# ---------------------------------------------------------------- trend

def cmd_trend(args):
    conn = db_connect()
    rows = conn.execute(
        "SELECT day,"
        " SUM(tier='must'), SUM(tier='mid'), SUM(tier='brief'), SUM(tier='backlog'),"
        " COUNT(*), SUM(topic='tech'), SUM(topic='practice'), SUM(topic='biz'),"
        " ROUND(AVG(total), 1)"
        " FROM scores GROUP BY day ORDER BY day DESC LIMIT ?",
        (args.last,)).fetchall()
    if not rows:
        print("还没有评分记录，先跑一次 render")
        return
    print("%-11s %4s %4s %5s %5s %5s %5s %8s %4s %5s"
          % ("date", "must", "mid", "brief", "back", "total",
             "tech", "practice", "biz", "avg"))
    for r in reversed(rows):
        day, must, mid, brief, back, total, tech, practice, biz, avg = r
        print("%-11s %4d %4d %5d %5d %5d %5d %8d %4d %5s"
              % (day, must or 0, mid or 0, brief or 0, back or 0, total or 0,
                 tech or 0, practice or 0, biz or 0,
                 avg if avg is not None else "-"))


# ---------------------------------------------------------------- main

def cmd_paths(args):
    print("代码  %s" % ROOT)
    print("状态  %s" % HOME)
    print("  数据  %s" % DATA_DIR)
    print("  产物  %s" % OUT_DIR)


def main():
    ap = argparse.ArgumentParser(description="AI 游戏雷达")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("paths", help="打印代码与状态目录")
    p.set_defaults(func=cmd_paths)

    f = sub.add_parser("fetch", help="抓取并生成候选列表")
    f.add_argument("--days", type=int, default=7)
    f.add_argument("--ignore-seen", action="store_true", help="忽略历史去重")
    f.add_argument("--watch", action="store_true", help="先跑一遍仓库更新检查")
    f.set_defaults(func=cmd_fetch)

    w = sub.add_parser("watch", help="检查 watch 列表里的仓库有没有更新")
    w.set_defaults(func=cmd_watch)

    a = sub.add_parser("add", help="手动把一个链接存入下期候选")
    a.add_argument("url")
    a.add_argument("--title", default="")
    a.add_argument("--source", default="")
    a.add_argument("--published", default="")
    a.add_argument("--note", default="", help="一句话备注，会作为摘要")
    a.set_defaults(func=cmd_add)

    r = sub.add_parser("render", help="根据评分生成日报")
    r.add_argument("--scored", default=SCORED)
    r.add_argument("--out", default=None)
    r.add_argument("--date", default=None)
    r.add_argument("--must", type=int, default=7, help="必看门槛（满分 11）")
    r.add_argument("--mid", type=int, default=5, help="进分类列表门槛")
    r.add_argument("--no-html", action="store_true", help="只出 Markdown，不合成 HTML")
    r.set_defaults(func=cmd_render)

    t = sub.add_parser("trend", help="看历史评分趋势")
    t.add_argument("--last", type=int, default=12, help="最近几期")
    t.set_defaults(func=cmd_trend)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
