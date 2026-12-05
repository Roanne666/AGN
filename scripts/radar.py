#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 游戏雷达：采集 AI x 游戏开发资讯，产出候选列表与日报。零第三方依赖。

代码在 skill 目录，产物在用户目录（默认 %LOCALAPPDATA%\\ai-game-radar，
可用 AGN_HOME 覆盖）。

`data/radar.db` 是唯一的账本兼资料库：fetch 落库，render 标记已评审并留档评分。
去重以 reviewed_at 为准——抓了但会话中断没出报的条目不会永久消失。

用法:
    python scripts/radar.py fetch --days 7
    python scripts/radar.py render
    python scripts/radar.py search "MCP"
    python scripts/radar.py trend --last 12
    python scripts/radar.py paths          # 看产物目录在哪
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
    """产物的落点：跟其他桌面软件一样放用户目录，不塞进代码仓库。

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
RUN = os.path.join(DATA_DIR, "run.json")
SCORED = os.path.join(DATA_DIR, "scored.json")

UA = ("Mozilla/5.0 (Windows 10.0; Win64; x64) AppleWebKit/537.36 "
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
                "stars": stars,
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


# ---------------------------------------------------------------- 去重库 / 资料库

def db_connect():
    """建表 + 增量补列。老库原地升级，不删表不重建。"""
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.execute("""CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY,
        title_key TEXT,
        title TEXT, url TEXT, source TEXT, lang TEXT, weight INTEGER,
        published TEXT, first_seen TEXT, pushed_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tkey ON items(title_key)")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(items)")]
    # 资料库列：评语与分档在 render 时写，excerpt / stars 在 fetch 时写
    for name, decl in (("kind", "TEXT DEFAULT ''"),
                       ("reviewed_at", "TEXT"),
                       ("batch", "TEXT"),
                       ("excerpt", "TEXT DEFAULT ''"),
                       ("stars", "INTEGER DEFAULT 0"),
                       ("summary", "TEXT DEFAULT ''"),
                       ("why", "TEXT DEFAULT ''"),
                       ("title_zh", "TEXT DEFAULT ''"),
                       ("topic", "TEXT DEFAULT ''"),
                       ("tier", "TEXT DEFAULT ''"),
                       ("total", "INTEGER DEFAULT 0")):
        if name not in cols:
            conn.execute("ALTER TABLE items ADD COLUMN %s %s" % (name, decl))
            if name == "reviewed_at":
                # 存量迁移：已经进过日报的，视为已评审
                conn.execute("UPDATE items SET reviewed_at=pushed_at"
                             " WHERE pushed_at IS NOT NULL")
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


STAR_GROWTH = 5      # star 涨到上次评审时的几倍才重新进候选
STAR_MIN_GAIN = 200  # 且至少涨这么多，避免 5→25 这种小数字翻倍


def is_seen(conn, key, tkey, days=45, stars=0):
    """只有「评分过」的条目才算看过。

    抓取时就落库去重会让「抓了但会话中断没出报」的条目永久消失，所以以
    reviewed_at（render 时对 scored.json 里每条都写）为准，而不是抓取时间。
    被判 r=0 丢弃的条目同样算评审过，不会天天回来重打一遍分。

    例外：GitHub 仓库 star 暴涨时重新进候选。id 只算 URL，一个仓库从 100 star
    涨到 5000 star 也是同一个 id，不处理就永远只看得到它一次——而那正是它从
    「玩具」变成「生产可用」的信号。
    """
    row = conn.execute(
        "SELECT stars FROM items WHERE id=? AND reviewed_at IS NOT NULL LIMIT 1",
        (key,)).fetchone()
    if row:
        if not _star_grown(row[0], stars):
            return True
        # 涨够了：清掉 reviewed_at，让它重新进候选被重评
        conn.execute("UPDATE items SET reviewed_at=NULL WHERE id=?", (key,))
        conn.commit()
        return False
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()
    return conn.execute(
        "SELECT 1 FROM items WHERE title_key=? AND reviewed_at IS NOT NULL"
        " AND first_seen>? LIMIT 1", (tkey, cutoff)).fetchone() is not None


def _star_grown(old, new):
    """star 涨幅是否够重新评审。old 为 0（老库没记 star）时不算。"""
    old, new = num(old), num(new)
    if old <= 0 or new <= 0:
        return False
    return new >= old * STAR_GROWTH and new - old >= STAR_MIN_GAIN


# ---------------------------------------------------------------- fetch

def cmd_fetch(args):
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
    skipped_seen = 0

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
            stars = num(it.get("stars"))
            if not args.ignore_seen and is_seen(conn, key, tkey, stars=stars):
                skipped_seen += 1
                continue
            url = canon_url(it["url"])
            published = pub.strftime("%Y-%m-%d") if pub else ""
            kept.append({
                "id": key,
                "title": title,
                "url": url,
                "source": it["source"],
                "lang": it["lang"],
                "weight": it["weight"],
                "published": published,
                "excerpt": it["excerpt"],
            })
            got += 1
            conn.execute(
                "INSERT OR IGNORE INTO items(id,title_key,title,url,source,lang,"
                "weight,published,first_seen,excerpt,stars,kind)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,'')",
                (key, tkey, title, url, it["source"], it["lang"], it["weight"],
                 published, batch_id, it["excerpt"], stars))
            # 重新抓到的条目要更新批次，否则日报头部会指向更早那次。
            # star 也要更新——重评过一次后按新值判断，否则会反复重评。
            conn.execute("UPDATE items SET batch=?,stars=? WHERE id=?",
                         (batch_id, stars, key))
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
        print("  %-18s 抓到 %3d 条，候选 %3d 条%s" % (src["name"], len(items), got, tail))

    # 本次运行内去重：同一条链接、或同一标题被多个源带进来，只留一条
    dedup, seen_id, seen_t = [], set(), set()
    for it in kept:
        key = title_key(it["title"])[:40]
        if it["id"] in seen_id or (key and key in seen_t):
            continue
        seen_id.add(it["id"])
        if key:
            seen_t.add(key)
        dedup.append(it)

    dedup.sort(key=lambda x: (x["published"], x["weight"]), reverse=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CANDIDATES, "w", encoding="utf-8") as fh:
        for it in dedup:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")

    meta = {"at": now.strftime("%Y-%m-%d %H:%M"), "days": args.days,
            "batch": batch_id,
            "raw": raw_total, "kept": len(dedup), "skipped_seen": skipped_seen,
            "sources": stats, "errors": errors}
    json.dump(meta, open(RUN, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    # 批次统计留档，render 才知道这批条目当初抓了多少
    conn.execute("INSERT OR REPLACE INTO batches(id,at,meta) VALUES(?,?,?)",
                 (batch_id, meta["at"], json.dumps(meta, ensure_ascii=False)))
    conn.commit()

    print("\n原始 %d 条 -> 去重后候选 %d 条" % (raw_total, len(dedup)))
    if skipped_seen:
        print("已跳过库里评审过的 %d 条" % skipped_seen)
    print("候选文件: %s" % CANDIDATES)
    if len(dedup) > 220:
        print("提示: 候选偏多，可减小 --days 再跑")


# ---------------------------------------------------------------- render

def total_score(entry, weight):
    """总分为「可操作性 ×2 + 新颖度 + 来源权重」。

    相关性 r 只作门槛（r=0 丢弃、聚合站 r<2 丢弃），不计分：
    实际打分中凡通过筛选的条目 r 恒为 2–3，计入总分等于给所有条目加同一个常数。
    """
    return 2 * num(entry.get("a")) + num(entry.get("n")) + num(weight)


def load_candidates():
    """本次抓取的候选：render 靠它补齐标题、链接、来源、权重、日期。"""
    rows = {}
    if not os.path.exists(CANDIDATES):
        return rows
    for line in open(CANDIDATES, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        try:
            it = json.loads(line)
        except Exception:
            continue
        if it.get("id"):
            rows[it["id"]] = it
    return rows


def build_report(args):
    """把 scored.json + 库 + 批次对账成一份渲染模型，md 与 html 共用。"""
    data = json.load(open(args.scored, encoding="utf-8"))
    entries = data.get("items", data) if isinstance(data, dict) else data

    conn = db_connect()
    db_rows = {r[0]: r for r in conn.execute(
        "SELECT id,title,url,source,lang,weight,published,kind FROM items")}
    rows = load_candidates()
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
        # 元数据三级回落：库 → 本次候选 → scored.json 自带字段。
        # 库优先是因为补跑时 candidates.jsonl 可能已被新一次 fetch 覆盖。
        row = db_rows.get(e.get("id"))
        if row:
            _, title, url, source, _lang, weight, published, kind = row
            weight = cfg_weight.get(source, weight)
        else:
            cand = rows.get(e.get("id"))
            if cand:
                title, url = cand.get("title", ""), cand.get("url", "")
                source = cand.get("source", "")
                weight = cfg_weight.get(source, cand.get("weight", 1))
                published = cand.get("published", "")
                kind = cand.get("kind", "")
            else:
                # 手写进 scored.json 的条目（浏览器渠道）自带全部字段
                title, url = e.get("title", ""), e.get("url", "")
                source = e.get("source", "手动")
                weight = e.get("weight", 1)
                published = e.get("published", "")
                kind = e.get("kind", "")
        if not title:
            continue
        d = parse_date(published)
        published = d.strftime("%Y-%m-%d") if d else published
        weight = num(weight)
        sid = e.get("id") or item_id(url, title)
        reviewed[sid] = {"title": title, "url": url, "source": source,
                         "weight": weight, "published": published,
                         "summary": e.get("summary", ""), "why": e.get("why", ""),
                         "title_zh": (e.get("title_zh") or "").strip(),
                         "topic": e.get("topic", "tech")}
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
                      "total": total, "id": sid,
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
    if os.path.exists(RUN):
        try:
            meta = json.load(open(RUN, encoding="utf-8"))
        except Exception:
            meta = {}
    # 头部统计对账到这批条目所属的抓取批次：先抓下一批、再回头出上一批的报告时，
    # 直接用 run.json 会把数字写成新一批的。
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

    # 源健康只看本次：抓取失败或部分查询失败的源
    health = [(e.get("source", "未知"), {"last_error": str(e.get("error", ""))[:150]})
              for e in meta.get("errors", [])]

    return {"day": day, "meta": meta, "overview": overview, "must": must, "mid": mid,
            "brief": brief, "backlog": backlog, "items": items, "reviewed": reviewed,
            "health": health, "conn": conn}


def write_markdown(model, path):
    day, meta = model["day"], model["meta"]
    lines = ["# AI 游戏雷达 · %s" % day, ""]
    if meta:
        parts = ["采集 %d 个源" % len(meta.get("sources", []))]
        if meta.get("raw"):
            parts.append("本次抓到 %d 条" % meta["raw"])
        if meta.get("kept"):
            parts.append("候选 %d 条" % meta["kept"])
        parts.append("入选 %d 条" % len(model["items"]))
        if meta.get("at"):
            parts.append("抓取于 %s" % meta["at"])
        lines.append("> " + " · ".join(parts))
        lines.append("")

    overview = model["overview"]
    if overview:
        lines.append("## 本期要点")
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
        lines.append("## 补课（手动补充，不限时间窗）")
        lines.append("")
        for x in model["backlog"]:
            lines += entry_md(x)

    if model["health"]:
        lines.append("## 源健康")
        lines.append("")
        for k, v in model["health"]:
            lines.append("- **%s** 抓取失败：%s" % (k, v["last_error"]))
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
    title = "AI 游戏雷达 · %s" % model["day"]

    # ---- 导航 ----
    nav = [("s-overview", "本期要点", None),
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

    # ---- hero：本期要点 + 抓取漏斗 ----
    hero = ['    <section class="hero" id="s-overview">',
            '      <p class="kicker">AI GAME RADAR</p>',
            '      <h1>AI 游戏雷达 · %s</h1>' % esc(model["day"])]
    sub = ["采集 %d 个源" % len(meta.get("sources", []))]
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
        body += section_html("s-backlog", "补课（手动补充，不限时间窗）",
                             len(model["backlog"]),
                             [line for x in model["backlog"] for line in row_html(x)])

    if model["health"]:
        inner = ['        <div class="warn"><ul>']
        for k, v in model["health"]:
            inner.append('          <li><b>%s</b> 抓取失败：%s</li>'
                         % (esc(k), esc(v["last_error"])))
        inner += ['        </ul></div>']
        body += section_html("s-health", "源健康", None, inner)

    footer = ("总分 = 2×可操作 + 新颖 + 来源权重，满分 11 · 抓取于 %s"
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
        # 手写进 scored.json 的条目（浏览器渠道）在 items 里没有行，先补一行
        conn.execute(
            "INSERT OR IGNORE INTO items(id,title_key,title,url,source,lang,weight,"
            "published,first_seen,kind,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,'',?)",
            (sid, title_key(rv["title"]), rv["title"], rv["url"], rv["source"],
             "zh", rv["weight"], rv["published"], now, now))
        conn.execute(
            "UPDATE items SET reviewed_at=?,summary=?,why=?,title_zh=?,topic=?"
            " WHERE id=?",
            (now, rv["summary"], rv["why"], rv["title_zh"], rv["topic"], sid))
    for x in items + backlog:
        conn.execute("UPDATE items SET pushed_at=?,tier=?,total=? WHERE id=?",
                     (now, x["tier"], x["total"], x["id"]))
    # 每日评分留档：md 会被下次覆盖，趋势只能靠这张表。
    # 同日重跑要先清掉旧行，否则从 scored.json 里删掉的条目会一直留在趋势里。
    day = model["day"]
    conn.execute("DELETE FROM scores WHERE day=?", (day,))
    conn.executemany(
        "INSERT OR REPLACE INTO scores"
        "(day,id,topic,source,r,a,n,weight,total,tier,title)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [(day, x["id"], x["topic"], x["source"], x["r"], x["a"], x["n"],
          x["weight"], x["total"], x["tier"], x["title"])
         for x in items + backlog])
    conn.commit()

    print("日报已生成: %s" % path)
    if html_path:
        print("HTML 版: %s" % html_path)
    print("必看 %d / 分类 %d / 速览 %d"
          % (len(model["must"]), len(model["mid"]), len(model["brief"])))


# ---------------------------------------------------------------- 资料库查询

def cmd_search(args):
    """查库：标题 / 中文标题 / 摘要 / 推荐理由 / 原文摘录里找关键词。

    tier / total / topic 优先取 items 上的当前值，没有就回落到 scores 里最近一期的
    留档——老库升级前入库的条目 items 上这几列是空的。
    """
    conn = db_connect()
    where = []
    params = []
    if args.query:
        like = "%" + args.query + "%"
        where.append("(i.title LIKE ? OR i.title_zh LIKE ? OR i.summary LIKE ?"
                     " OR i.why LIKE ? OR i.excerpt LIKE ?)")
        params += [like] * 5
    if not args.all:
        where.append("i.reviewed_at IS NOT NULL")
    tier = "COALESCE(NULLIF(i.tier,''), s.tier)"
    topic = "COALESCE(NULLIF(i.topic,''), s.topic)"
    total = "COALESCE(NULLIF(i.total,0), s.total)"
    if args.source:
        where.append("i.source = ?")
        params.append(args.source)
    if args.topic:
        where.append("%s = ?" % topic)
        params.append(args.topic)
    if args.tier:
        where.append("%s = ?" % tier)
        params.append(args.tier)
    if args.since:
        where.append("i.published >= ?")
        params.append(args.since)
    sql = ("SELECT i.published, %s, i.source, i.title, i.title_zh, i.summary,"
           " i.url, %s FROM items i"
           " LEFT JOIN scores s ON s.id=i.id"
           " AND s.day=(SELECT MAX(day) FROM scores WHERE id=i.id)"
           % (tier, total)
           + (" WHERE " + " AND ".join(where) if where else "")
           + " ORDER BY i.published DESC, %s DESC LIMIT ?" % total)
    params.append(args.limit)
    rows = conn.execute(sql, params).fetchall()
    if not rows:
        print("没有匹配的条目")
        return
    for published, tier_v, source, title, title_zh, summary, url, total_v in rows:
        head = (title_zh or title or "").strip()
        print("%s · %s · %s · ★%s" % (published or "无日期", tier_v or "-",
                                     source or "-", total_v or 0))
        print("  %s" % head)
        if summary:
            print("  %s" % summary)
        print("  %s" % url)
    print("\n共 %d 条" % len(rows))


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
        print("%-11s %4d %4d %5d %5d %5d %5d %8d %4s %5s"
              % (day, must or 0, mid or 0, brief or 0, back or 0, total or 0,
                 tech or 0, practice or 0, biz or 0,
                 avg if avg is not None else "-"))


# ---------------------------------------------------------------- main

def cmd_paths(args):
    print("代码  %s" % ROOT)
    print("产物  %s" % HOME)
    print("  数据  %s" % DATA_DIR)
    print("  库    %s" % DB)
    print("  日报  %s" % OUT_DIR)


def main():
    ap = argparse.ArgumentParser(description="AI 游戏雷达")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("paths", help="打印代码与产物目录")
    p.set_defaults(func=cmd_paths)

    f = sub.add_parser("fetch", help="抓取并生成候选列表")
    f.add_argument("--days", type=int, default=7)
    f.add_argument("--ignore-seen", action="store_true",
                   help="忽略库里已评审的记录，全量重抓（口径变了要回溯重评时用）")
    f.set_defaults(func=cmd_fetch)

    r = sub.add_parser("render", help="根据评分生成日报")
    r.add_argument("--scored", default=SCORED)
    r.add_argument("--out", default=None)
    r.add_argument("--date", default=None)
    r.add_argument("--must", type=int, default=7, help="必看门槛（满分 11）")
    r.add_argument("--mid", type=int, default=5, help="进分类列表门槛")
    r.add_argument("--no-html", action="store_true", help="只出 Markdown，不合成 HTML")
    r.set_defaults(func=cmd_render)

    s = sub.add_parser("search", help="查资料库")
    s.add_argument("query", nargs="?", default="", help="关键词，留空则按条件列出")
    s.add_argument("--source", default="")
    s.add_argument("--topic", default="")
    s.add_argument("--tier", default="")
    s.add_argument("--since", default="", help="只看这个日期之后的（YYYY-MM-DD）")
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("--all", action="store_true", help="连未评审的条目一起查")
    s.set_defaults(func=cmd_search)

    t = sub.add_parser("trend", help="看历史评分趋势")
    t.add_argument("--last", type=int, default=12, help="最近几期")
    t.set_defaults(func=cmd_trend)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
