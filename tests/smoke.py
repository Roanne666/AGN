# -*- coding: utf-8 -*-
"""冒烟测试：直接对 radar.py 的函数做断言，不联网。

跑法（仓库根目录）：
    python tests/smoke.py

真实数据不会被读写：所有路径都临时重定向到 tempfile 目录。
"""
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import redirect_stdout

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_ROOT = ROOT
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import radar  # noqa: E402

# 覆盖之前先留住默认值，用来断言默认路径的推导
DEF_HOME, DEF_DATA, DEF_OUT = radar.HOME, radar.DATA_DIR, radar.OUT_DIR

FAIL = []


def check(name, cond, extra=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + (("  " + str(extra)) if extra else ""))
    if not cond:
        FAIL.append(name)


def args(**kw):
    return type("A", (), kw)()


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_jsonl(path):
    return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]


tmp = tempfile.mkdtemp(prefix="agn-smoke-")
radar.ROOT = tmp
radar.HOME = tmp
radar.DATA_DIR = os.path.join(tmp, "data")
os.makedirs(radar.DATA_DIR, exist_ok=True)
radar.OUT_DIR = tmp
radar.DB = os.path.join(radar.DATA_DIR, "radar.db")
radar.CANDIDATES = os.path.join(radar.DATA_DIR, "candidates.jsonl")
radar.RUN = os.path.join(radar.DATA_DIR, "run.json")
radar.SCORED = os.path.join(radar.DATA_DIR, "scored.json")
# 独立游戏板块的常量同样是导入时按真实路径算的，必须一起重定向，
# 否则 render 会读到用户真实的 games_scored.json，把前面的断言全打乱。
radar.GAME_CONFIG = os.path.join(tmp, "game_sources.json")
radar.GAME_CANDIDATES = os.path.join(radar.DATA_DIR, "game_candidates.jsonl")
radar.GAME_RUN = os.path.join(radar.DATA_DIR, "games_run.json")
radar.GAME_SCORED = os.path.join(radar.DATA_DIR, "games_scored.json")
radar.CONFIG = os.path.join(tmp, "sources.json")
json.dump({"sources": [
    {"name": "GitHub", "type": "rss", "url": "", "lang": "en", "weight": 2},
    {"name": "GameVibe", "type": "rss", "url": "", "lang": "en", "weight": 0},
    {"name": "B站", "type": "rss", "url": "", "lang": "zh", "weight": 0},
]}, open(radar.CONFIG, "w", encoding="utf-8"))

try:
    print("[1] 数值容错")
    check("num(None) = 0", radar.num(None) == 0)
    check('num("3") = 3', radar.num("3") == 3)
    check('num("x") 回落默认值', radar.num("x", 5) == 5)
    check("total_score 遇到 null 不崩", radar.total_score({"a": None, "n": 1}, 0) == 1)
    check("a3 n3 w2 = 11", radar.total_score({"a": 3, "n": 3, "r": 3}, 2) == 11)
    check("r 不计分", radar.total_score({"a": 2, "n": 1, "r": 3}, 1)
          == radar.total_score({"a": 2, "n": 1, "r": 1}, 1))

    print("[2] GitHub 凭证")
    orig_run, orig_env = radar.subprocess.run, os.environ.get("GITHUB_TOKEN")
    os.environ["GITHUB_TOKEN"] = "env-token"
    radar._TOKEN = None
    check("优先读环境变量", radar.github_token() == "env-token")
    check("结果有缓存", radar.github_token() == "env-token")
    del os.environ["GITHUB_TOKEN"]
    radar._TOKEN = None
    radar.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 0,
                                                          "stdout": "gh-token\n"})()
    check("回落到 gh auth token", radar.github_token() == "gh-token")
    radar._TOKEN = None
    radar.subprocess.run = lambda *a, **k: type("R", (), {"returncode": 1, "stdout": ""})()
    check("都没有时为空且不抛错", radar.github_token() == "")
    radar.subprocess.run = orig_run
    if orig_env is not None:
        os.environ["GITHUB_TOKEN"] = orig_env

    print("[3] 抓取请求带凭证 + 查询级失败留痕")
    seen = {}
    radar._TOKEN = "tkn"
    orig_sleep = radar.time.sleep
    radar.time.sleep = lambda s: None

    def fake_get(url, timeout=25, headers=None):
        seen["headers"] = headers
        return b'{"items": []}'

    radar.http_get = fake_get
    radar.PARTIAL_ERRORS.clear()
    radar.fetch_github({"name": "GitHub", "queries": ["topic:ai-game"], "min_stars": 1}, 7)
    check("带 Authorization 头", (seen.get("headers") or {}).get("Authorization") == "Bearer tkn",
          seen.get("headers"))

    def boom(url, timeout=25, headers=None):
        raise RuntimeError("HTTP Error 403: rate limit exceeded")

    radar.http_get = boom
    radar.PARTIAL_ERRORS.clear()
    radar.fetch_github({"name": "GitHub", "queries": ["topic:a", "topic:b"], "min_stars": 1}, 7)
    check("查询失败被记录", len(radar.PARTIAL_ERRORS) == 2, radar.PARTIAL_ERRORS)
    check("记录带源名", radar.PARTIAL_ERRORS[0]["source"] == "GitHub")
    check("记录带查询", radar.PARTIAL_ERRORS[0]["query"] == "topic:a")
    radar.time.sleep = orig_sleep

    print("[4] render 分档与容错")
    write_jsonl(radar.CANDIDATES, [
        {"id": "A", "title": "A 一手必看", "url": "https://e.com/A", "source": "GitHub",
         "lang": "en", "weight": 2, "published": "2026-12-04", "excerpt": ""},
        {"id": "B", "title": "B 只蹭词", "url": "https://e.com/B", "source": "GitHub",
         "lang": "en", "weight": 2, "published": "2026-12-04", "excerpt": ""},
        {"id": "C", "title": "C 聚合站高分", "url": "https://e.com/C", "source": "GameVibe",
         "lang": "en", "weight": 0, "published": "2026-12-04", "excerpt": ""},
        {"id": "D", "title": "D 手动渠道", "url": "https://e.com/D", "source": "B站",
         "lang": "zh", "weight": 0, "published": "2026-12-04", "excerpt": ""},
    ])
    json.dump({"at": "2026-12-05 10:00", "days": 7, "raw": 10, "kept": 4,
               "sources": [{"source": "GitHub", "fetched": 10, "new": 4}], "errors": []},
              open(radar.RUN, "w", encoding="utf-8"), ensure_ascii=False)

    scored = {
        "overview": ["主线一句话。"],
        "items": [
            {"id": "A", "topic": "tech", "r": 3, "a": 3, "n": 1, "summary": "sA", "why": "wA",
             "title_zh": "A 的中文标题", "event_key": "event-a"},
            {"id": "B", "topic": "tech", "r": 0, "a": None, "n": 3, "summary": "sB",
             "event_key": "event-b"},
            {"id": "C", "topic": "tech", "r": 3, "a": 3, "n": 3, "summary": "sC",
             "event_key": "event-c"},
            {"id": "D", "topic": "practice", "r": 3, "a": 3, "n": 3, "summary": "sD",
             "event_key": "event-d"},
            {"title": "E 手写入", "url": "https://e.com/E", "source": "B站", "weight": 0,
             "topic": "practice", "r": 3, "a": 3, "n": 3, "summary": "sE", "kind": "backlog",
             "title_zh": "E 的中文标题", "event_key": "event-e"},
        ],
    }
    sp = os.path.join(tmp, "scored.json")
    json.dump(scored, open(sp, "w", encoding="utf-8"), ensure_ascii=False)
    md_path = os.path.join(tmp, "out.md")
    rargs = args(scored=sp, out=md_path, date="2026-12-04", must=7, mid=5, no_html=False)
    radar.cmd_render(rargs)
    md = open(md_path, encoding="utf-8").read()

    check("null 的 a 不导致崩溃", "A 的中文标题" in md)
    check("title_zh 顶替原标题", "A 一手必看" not in md)
    check("r=0 被丢弃", "B 只蹭词" not in md)
    check("一手高分进必看", md.index("A 的中文标题") < md.index("## 技术与工具链"))
    check("聚合站高分不进必看", "C 聚合站高分" not in md.split("## 必看")[1].split("## ")[0])
    check("weight0 不进必看", "D 手动渠道" not in md.split("## 必看")[1].split("## ")[0])
    check("补课独立成段", "## 补课（手动补充，不限时间窗）" in md and "E 的中文标题" in md)
    check("本期要点写入", "## 本期要点" in md)
    check("头部数字来自本次 run.json", "本次抓到 10 条" in md and "候选 4 条" in md)

    conn = sqlite3.connect(radar.DB)
    eid = radar.item_id("https://e.com/E", "E 手写入")
    check("render 建库", os.path.exists(radar.DB))
    check("评审过的条目都落库（含 r=0 的 B）",
          {r[0] for r in conn.execute("SELECT id FROM items WHERE reviewed_at IS NOT NULL")}
          == {"A", "B", "C", "D", eid},
          [r[0] for r in conn.execute("SELECT id FROM items")])
    check("进报告的条目写了 pushed_at",
          {r[0] for r in conn.execute("SELECT id FROM items WHERE pushed_at IS NOT NULL")}
          == {"A", "C", "D", eid})
    check("评语与分档进了资料库",
          conn.execute("SELECT summary,why,title_zh,topic,tier,total FROM items"
                       " WHERE id='A'").fetchone()
          == ("sA", "wA", "A 的中文标题", "tech", "must", 9),
          conn.execute("SELECT summary,why,title_zh,topic,tier,total FROM items"
                       " WHERE id='A'").fetchone())
    check("scores 留档当天 4 条",
          conn.execute("SELECT COUNT(*) FROM scores WHERE day='2026-12-04'").fetchone()[0] == 4)
    conn.close()

    html5 = open(os.path.splitext(md_path)[0] + ".html", encoding="utf-8").read()
    check("md 首行只写日期", md.splitlines()[0] == "# AI 游戏雷达 · 2026-12-04",
          md.splitlines()[0])
    check("头部不强调增量", "已评审跳过" not in md)
    check("html 条目数与入选一致", html5.count("data-tier=") == 4, html5.count("data-tier="))
    check("html 含必看与分类区块", "必看" in html5 and "技术与工具链" in html5)
    check("必看用 feature 卡", html5.count('class="feat"') == 1)
    check("分类与补课用 row", html5.count('class="row"') == 3)
    check("每条都带 data-tier / data-id",
          html5.count("data-tier=") == html5.count("data-id=") == 4)
    check("分类行默认折叠", html5.count('<div class="row-body" hidden>') == 3)
    check("无搜索与筛选控件",
          not any(k in html5 for k in ('id="q"', 'id="min"', 'data-filter=', 'fbar')))

    print("[5] 重跑幂等")
    first = open(md_path, encoding="utf-8").read()
    radar.cmd_render(rargs)
    check("同日重跑输出一致", open(md_path, encoding="utf-8").read() == first)
    conn = sqlite3.connect(radar.DB)
    check("同日重跑 scores 不重复",
          conn.execute("SELECT COUNT(*) FROM scores WHERE day='2026-12-04'").fetchone()[0] == 4)
    conn.close()

    print("[6] HTML 渲染与转义")
    scored3 = {"overview": ["主线里的 <b>标签</b> 也要转义。"],
               "items": [
                   {"title": "正常条目", "url": "https://e.com/ok", "source": "GitHub",
                    "weight": 2, "published": "2026-12-04", "topic": "tech",
                    "r": 3, "a": 3, "n": 3, "summary": "s1", "why": "w1",
                    "event_key": "esc-ok"},
                   {"title": "<script>alert(1)</script>", "url": "https://e.com/x",
                    "source": "GitHub", "weight": 2, "published": "2026-12-04", "topic": "tech",
                    "r": 3, "a": 2, "n": 2, "summary": "s2", "event_key": "esc-xss"},
                   {"title": "坏链接", "url": "javascript:alert(1)", "source": "GitHub",
                    "weight": 2, "published": "2026-12-04", "topic": "tech",
                    "r": 3, "a": 2, "n": 2, "summary": "s3", "event_key": "esc-badurl"},
               ]}
    sp3 = os.path.join(tmp, "scored3.json")
    json.dump(scored3, open(sp3, "w", encoding="utf-8"), ensure_ascii=False)
    md3 = os.path.join(tmp, "out3.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md3, date="2026-12-04", must=7, mid=5,
                              no_html=False))
    html3_path = os.path.splitext(md3)[0] + ".html"
    check("html 与 md 同目录同名", os.path.exists(html3_path))
    h3 = open(html3_path, encoding="utf-8").read()
    check("标题里的 <script> 被转义", "<script>alert(1)</script>" not in h3
          and "&lt;script&gt;" in h3)
    check("overview 里的标签被转义", "&lt;b&gt;" in h3)
    check("javascript: 链接降级为 #", "javascript:" not in h3 and 'href="#"' in h3)
    check("无外链 css/js", 'rel="stylesheet"' not in h3 and 'src="http' not in h3)
    check("内联 JS 不含外链", "http://" not in h3.split("<script>")[1]
          and "https://" not in h3.split("<script>")[1])
    check("占位符全部替换", "{{" not in h3)
    check("三条都进必看", h3.count('class="feat"') == 3)
    check("无速览区块时不渲染", 'id="s-brief"' not in h3)
    check("模板带交互骨架",
          all(k in h3 for k in ('id="theme"', 'class="nav"', 'class="funnel"',
                                'data-tier=', 'data-open="0"' if 'class="row"' in h3
                                else 'class="feat"')))
    check("nav 指向存在的分区",
          all(('id="%s"' % sid) in h3 for sid in re.findall(r'<a href="#(s-[a-z]+)"', h3)))

    md4 = os.path.join(tmp, "out4.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md4, date="2026-12-04", must=7, mid=5,
                              no_html=True))
    check("--no-html 不产出 html", not os.path.exists(os.path.splitext(md4)[0] + ".html"))

    print("[7] fetch 写候选与 run.json")
    json.dump({"sources": [
        {"name": "TestFeed", "type": "rss", "url": "http://feed.test", "lang": "en",
         "weight": 1, "filter": False, "need_game": False},
    ]}, open(radar.CONFIG, "w", encoding="utf-8"))
    feed = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Test item</title><link>https://e.com/1</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate><description>d</description></item>
<item><title>Test item</title><link>https://e.com/1</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate><description>d</description></item>
<item><title>Other item</title><link>https://e.com/2</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate><description>d</description></item>
</channel></rss>""".encode("utf-8")
    radar.http_get = lambda *a, **k: feed
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=True))
    cand = read_jsonl(radar.CANDIDATES)
    check("同链接同标题本次内去重", len(cand) == 2, [c["title"] for c in cand])
    check("候选日期已归一",
          all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", c["published"]) for c in cand),
          [c["published"] for c in cand])
    run = json.load(open(radar.RUN, encoding="utf-8"))
    check("run.json 记原始与候选数", run["raw"] == 3 and run["kept"] == 2, run)
    check("run.json 带抓取时间与天数", bool(run["at"]) and run["days"] == 7)
    conn = sqlite3.connect(radar.DB)
    check("fetch 落库两条",
          {r[0] for r in conn.execute("SELECT url FROM items WHERE source='TestFeed'")}
          == {"https://e.com/1", "https://e.com/2"})
    check("落库条目带 first_seen 与 batch",
          all(r[0] and r[1] for r in conn.execute(
              "SELECT first_seen,batch FROM items WHERE source='TestFeed'")))
    check("抓了但没评审的条目 reviewed_at 为空",
          conn.execute("SELECT COUNT(*) FROM items WHERE source='TestFeed'"
                       " AND reviewed_at IS NOT NULL").fetchone()[0] == 0)
    check("批次写进 batches",
          conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] >= 1)
    conn.close()

    print("[8] 库去重与老库迁移")
    conn = radar.db_connect()
    check("未评审的条目不算看过",
          not radar.is_seen(conn, radar.item_id("https://e.com/1", "Test item"),
                            radar.title_key("Test item")))
    conn.execute("UPDATE items SET reviewed_at='2026-12-05T10:00:00'"
                 " WHERE url='https://e.com/1'")
    conn.commit()
    check("评审过的 id 命中",
          radar.is_seen(conn, radar.item_id("https://e.com/1", "Test item"),
                        radar.title_key("Test item")))
    check("同标题的其它链接也命中",
          radar.is_seen(conn, "other-id", radar.title_key("Test item")))

    print("[8.1] GitHub star 暴涨重评")
    gid = radar.item_id("https://github.com/o/r", "o/r ★100")
    conn.execute("INSERT OR REPLACE INTO items(id,title_key,title,url,source,lang,"
                 "weight,published,first_seen,reviewed_at,stars)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (gid, "or", "o/r ★100", "https://github.com/o/r", "GitHub", "en",
                  2, "2026-11-20", "2026-11-20T00:00:00",
                  "2026-11-20T00:00:00", 100))
    conn.commit()
    check("star 小涨不重评",
          radar.is_seen(conn, gid, "or", stars=300))
    check("star 翻倍但绝对值不够不重评",
          radar.is_seen(conn, gid, "or", stars=250))
    check("star 涨够 5 倍且够 200 才重评",
          not radar.is_seen(conn, gid, "or", stars=600))
    check("重评后 reviewed_at 被清掉",
          conn.execute("SELECT reviewed_at FROM items WHERE id=?",
                       (gid,)).fetchone()[0] is None)
    # 老库升级前入库的条目 stars 是 0，没法判断涨幅，一律不重评
    conn.execute("UPDATE items SET reviewed_at='2026-11-20T00:00:00',stars=0"
                 " WHERE id=?", (gid,))
    conn.commit()
    check("老库没记 star（0）时不重评",
          radar.is_seen(conn, gid, "or", stars=99999))
    check("_star_grown 遇到 0 返回 False",
          not radar._star_grown(0, 99999))
    check("_star_grown 涨幅不够返回 False",
          not radar._star_grown(1000, 3000))
    conn.close()
    radar.http_get = lambda *a, **k: feed
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=False))
    run = json.load(open(radar.RUN, encoding="utf-8"))
    check("评审过的条目不再进候选",
          [c["url"] for c in read_jsonl(radar.CANDIDATES)] == ["https://e.com/2"],
          [c["url"] for c in read_jsonl(radar.CANDIDATES)])
    check("run.json 记跳过数（重复的两条都算）", run["skipped_seen"] == 2, run["skipped_seen"])
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=True))
    check("--ignore-seen 全量重抓", len(read_jsonl(radar.CANDIDATES)) == 2)

    # 老库缺新列时 db_connect 要能原地补齐
    old_db = os.path.join(tmp, "old.db")
    oconn = sqlite3.connect(old_db)
    oconn.execute("""CREATE TABLE items(
        id TEXT PRIMARY KEY, title_key TEXT, title TEXT, url TEXT, source TEXT,
        lang TEXT, weight INTEGER, published TEXT, first_seen TEXT, pushed_at TEXT)""")
    oconn.execute("INSERT INTO items(id,title_key,title,url,source,lang,weight,"
                  "published,first_seen,pushed_at) VALUES('x','x','老条目',"
                  "'https://e.com/old','Old','zh',1,'2026-12-01','2026-12-01T00:00:00',"
                  "'2026-12-02T00:00:00')")
    oconn.commit()
    oconn.close()
    keep_db = radar.DB
    radar.DB = old_db
    mconn = radar.db_connect()
    cols = {r[1] for r in mconn.execute("PRAGMA table_info(items)")}
    check("老库补齐资料库列",
          {"excerpt", "summary", "why", "title_zh", "topic", "tier", "total",
           "reviewed_at", "batch", "kind"} <= cols, sorted(cols))
    check("老库数据没丢",
          mconn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1)
    check("老库里进过日报的条目视为已评审",
          mconn.execute("SELECT reviewed_at FROM items WHERE id='x'").fetchone()[0]
          == "2026-12-02T00:00:00")
    mconn.close()
    radar.DB = keep_db

    print("[9] 资料库查询")
    with redirect_stdout(io.StringIO()):
        radar.cmd_search(args(query="Test item", source="", topic="", tier="",
                              since="", limit=30, all=False))
    with redirect_stdout(io.StringIO()) as buf:
        radar.cmd_search(args(query="不存在的关键词", source="", topic="", tier="",
                              since="", limit=30, all=False))
    check("查不到时提示为空", "没有匹配的条目" in buf.getvalue())
    with redirect_stdout(io.StringIO()) as buf2:
        radar.cmd_search(args(query="", source="TestFeed", topic="", tier="",
                              since="", limit=30, all=True))
    check("--all 带上未评审条目", "https://e.com/2" in buf2.getvalue(), buf2.getvalue())
    with redirect_stdout(io.StringIO()) as buf3:
        radar.cmd_search(args(query="", source="TestFeed", topic="", tier="",
                              since="", limit=30, all=False))
    check("默认只查已评审", "https://e.com/2" not in buf3.getvalue(), buf3.getvalue())
    with redirect_stdout(io.StringIO()) as buf4:
        radar.cmd_search(args(query="", source="Nope", topic="", tier="",
                              since="", limit=30, all=True))
    check("--source 过滤生效", "没有匹配的条目" in buf4.getvalue())

    print("[10] 源失败写进 run.json 并出现在报告里")
    json.dump({"sources": [
        {"name": "Broken", "type": "rss", "url": "http://broken.test", "lang": "en",
         "weight": 1, "filter": False, "need_game": False},
    ]}, open(radar.CONFIG, "w", encoding="utf-8"))
    radar.http_get = boom
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=True))
    run = json.load(open(radar.RUN, encoding="utf-8"))
    check("失败源记进 errors", run["errors"] and run["errors"][0]["source"] == "Broken", run)
    md5 = os.path.join(tmp, "out5.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md5, date="2026-12-04", must=7, mid=5,
                              no_html=True))
    check("报告里出现源健康", "## 源健康" in open(md5, encoding="utf-8").read())

    print("[11] Google 聚合源解析")
    fixture = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Pillowfort is here - Game Developer</title>
<link>https://news.google.com/rss/articles/abc</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate>
<description><![CDATA[<a href="https://x">Pillowfort is here</a>]]></description>
<source url="https://gamedeveloper.com">Game Developer</source></item>
<item><title>AI 游戏的新方向 - 36氪</title>
<link>https://news.google.com/rss/articles/def</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate>
<description>x</description>
<source url="https://36kr.com">36氪</source></item>
</channel></rss>""".encode("utf-8")
    radar.http_get = lambda *a, **k: fixture
    gout = radar.fetch_rss({"name": "Google新闻中文", "type": "rss", "url": "http://x",
                            "lang": "zh", "weight": 0, "filter": True, "need_game": True,
                            "split_title": True, "use_outlet": True}, 7)
    check("署名取 <source>", gout[0]["source"] == "Game Developer", gout[0]["source"])
    check("标题尾部媒体名剪掉", gout[0]["title"] == "Pillowfort is here", gout[0]["title"])
    check("中文标题同样处理", gout[1]["title"] == "AI 游戏的新方向")
    check("聚合源摘要清空", gout[0]["excerpt"] == "")
    check("直连源被判重复", radar.is_subscribed("Game Developer", ["Game Developer", "触乐"]))
    check("后缀差异也判重复", radar.is_subscribed("机核GCORES", ["机核"]))
    check("长尾媒体不误伤", not radar.is_subscribed("36氪", ["Game Developer", "触乐", "机核"]))
    check("空署名不误判", not radar.is_subscribed("", ["Game Developer"]))

    print("[12] 代码与产物目录分离")
    orig_home = os.environ.get("AGN_HOME")
    os.environ["AGN_HOME"] = os.path.join(tmp, "custom-home")
    check("AGN_HOME 可覆盖产物目录",
          radar.default_home() == os.path.join(tmp, "custom-home"),
          radar.default_home())
    del os.environ["AGN_HOME"]
    home = radar.default_home()
    check("默认落在用户目录而非 skill 目录",
          os.path.abspath(home) != os.path.abspath(radar.ROOT)
          and home.endswith("ai-game-radar"), home)
    check("数据和日报在产物目录下",
          DEF_DATA == os.path.join(DEF_HOME, "data")
          and DEF_OUT == os.path.join(DEF_HOME, "out"),
          (DEF_HOME, DEF_DATA, DEF_OUT))
    check("skill 目录里没有运行时文件",
          not os.path.exists(os.path.join(REAL_ROOT, "data"))
          and not os.path.exists(os.path.join(REAL_ROOT, "out")))
    if orig_home is not None:
        os.environ["AGN_HOME"] = orig_home
    print("[13] 独立游戏板块")
    json.dump({"sources": [
        {"name": "itch.io 新游", "type": "itch", "url": "http://itch.test",
         "lang": "en", "weight": 2},
    ]}, open(radar.GAME_CONFIG, "w", encoding="utf-8"))

    check("游戏名归一去标点", radar.norm_name("Hello, World!") == "helloworld")
    check("中文游戏名不被删", radar.norm_name("中文 游戏") == "中文游戏")
    check("同款游戏换 URL 仍是同一个 id",
          radar.game_id("Widget", "alpha", "https://alpha.itch.io/widget")
          == radar.game_id("Widget", "alpha", "https://other.com/widget"))
    check("同名不同开发者不误伤",
          radar.game_id("Widget", "alpha", "u") != radar.game_id("Widget", "beta", "u"))
    check("总分 = 2w + n", radar.game_total({"w": 3, "n": 3}) == 9)
    check("o 不计分", radar.game_total({"w": 2, "n": 1, "o": 3})
          == radar.game_total({"w": 2, "n": 1, "o": 0}))

    # title 排在 plainTitle 前、pubDate 排在 updateDate 前：取值顺序错了就会
    # 拿到带方括号标签的标题和几年前的创建时间，这两条断言就是钉这个的。
    itch = """<?xml version="1.0" encoding="UTF-8" ?><rss version="2.0"><channel>
<item><guid>https://alpha.itch.io/widget</guid>
<title>Widget [Free] [Action] [Windows]</title>
<plainTitle>Widget</plainTitle>
<imageurl>https://img.itch.zone/x.png</imageurl>
<price>$0.00</price>
<link>https://alpha.itch.io/widget</link>
<description><![CDATA[A tiny widget game]]></description>
<pubDate>Tue, 12 Nov 2024 20:35:49 GMT</pubDate>
<createDate>Tue, 12 Nov 2024 20:35:49 GMT</createDate>
<updateDate>Thu, 03 Dec 2026 19:22:02 GMT</updateDate>
<platforms><windows>yes</windows><osx>no</osx><linux>yes</linux></platforms></item>
<item><guid>https://beta.itch.io/stale</guid>
<title>Stale [Windows]</title><plainTitle>Stale</plainTitle>
<link>https://beta.itch.io/stale</link>
<description>old</description>
<pubDate>Tue, 12 Nov 2024 20:35:49 GMT</pubDate>
<updateDate>Tue, 12 Nov 2024 20:35:49 GMT</updateDate>
<platforms><windows>yes</windows></platforms></item>
</channel></rss>""".encode("utf-8")
    radar.http_get = lambda *a, **k: itch
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_games_fetch(args(days=7, ignore_seen=True))
    gcand = read_jsonl(radar.GAME_CANDIDATES)
    check("候选只留窗口内的（按 updateDate 判定）",
          [c["title"] for c in gcand] == ["Widget"], [c["title"] for c in gcand])
    check("游戏名取 plainTitle，不带方括号标签", gcand[0]["title"] == "Widget")
    check("开发者从 URL 子域名取到", gcand[0]["developer"] == "alpha",
          gcand[0]["developer"])
    check("平台只记支持的", gcand[0]["platforms"] == "linux,windows",
          gcand[0]["platforms"])
    check("日期取 updateDate 而不是创建时间",
          bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", gcand[0]["published"]))
          and not gcand[0]["published"].startswith("2024"),
          gcand[0]["published"])
    grun = json.load(open(radar.GAME_RUN, encoding="utf-8"))
    check("games_run.json 记原始与候选数", grun["raw"] == 2 and grun["kept"] == 1, grun)

    gid = gcand[0]["id"]
    gscored = {"items": [
        {"id": gid, "w": 3, "o": 3, "n": 2, "summary": "sW", "why": "wW",
         "title_zh": "小部件", "event_key": "game-widget"},
        {"title": "套模板作品", "url": "https://e.com/tpl", "source": "r/indiegaming",
         "developer": "dev", "published": "2026-12-04", "weight": 1,
         "w": 0, "o": 3, "n": 3, "summary": "sT", "event_key": "game-template"},
        {"title": "换皮作品", "url": "https://e.com/reskin", "source": "抖音",
         "developer": "dev2", "published": "2026-12-04", "weight": 1,
         "w": 3, "o": 0, "n": 3, "summary": "sR", "event_key": "game-reskin"},
    ]}
    json.dump(gscored, open(radar.GAME_SCORED, "w", encoding="utf-8"),
              ensure_ascii=False)
    md6 = os.path.join(tmp, "out6.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md6, date="2026-12-04", must=7, mid=5,
                              no_html=False, games_top=5))
    md6t = open(md6, encoding="utf-8").read()
    check("报告出现独立游戏段", "## 独立游戏 · 拓宽视野" in md6t)
    check("w>0 且 o>0 的进报告", "小部件" in md6t)
    check("w=0 被丢", "套模板作品" not in md6t)
    check("o=0 被丢", "换皮作品" not in md6t)
    h6 = open(os.path.splitext(md6)[0] + ".html", encoding="utf-8").read()
    check("html 里有独立游戏分区", 'id="s-games"' in h6)
    check("nav 指向独立游戏分区", 'href="#s-games"' in h6)
    conn = sqlite3.connect(radar.DB)
    check("评审过的游戏都落库（含被丢的两条）",
          conn.execute("SELECT COUNT(*) FROM games WHERE reviewed_at IS NOT NULL"
                       ).fetchone()[0] == 3,
          conn.execute("SELECT title FROM games").fetchall())
    check("进报告的游戏标了 tier",
          conn.execute("SELECT tier FROM games WHERE id=?", (gid,)).fetchone()[0]
          == "game")
    conn.close()

    radar.http_get = lambda *a, **k: itch
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_games_fetch(args(days=7, ignore_seen=False))
    check("评审过的游戏不再进候选", read_jsonl(radar.GAME_CANDIDATES) == [],
          read_jsonl(radar.GAME_CANDIDATES))

    many = {"items": [
        {"title": "作品%d" % i, "url": "https://e.com/g%d" % i,
         "source": "itch.io 新游", "developer": "dev%d" % i,
         "published": "2026-12-04", "weight": 2,
         "w": 3, "o": 3, "n": 2, "summary": "s%d" % i,
         "event_key": "game-many-%d" % i} for i in range(8)]}
    json.dump(many, open(radar.GAME_SCORED, "w", encoding="utf-8"), ensure_ascii=False)
    md7 = os.path.join(tmp, "out7.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md7, date="2026-12-04", must=7, mid=5,
                              no_html=True, games_top=5))
    # 数链接而不是数标题：板块说明里本身带「作品」二字，按标题数会多算一次
    md7t = open(md7, encoding="utf-8").read()
    check("超过 games-top 被截断", md7t.count("https://e.com/g") == 5,
          md7t.count("https://e.com/g"))
    # 游戏板块的源失败也要出现在报告的源健康里
    json.dump({"sources": [
        {"name": "itch.io 新游", "type": "itch", "url": "http://itch.test",
         "lang": "en", "weight": 2},
        {"name": "itch.io 挂了", "type": "itch", "url": "http://broken.test",
         "lang": "en", "weight": 2},
    ]}, open(radar.GAME_CONFIG, "w", encoding="utf-8"))

    def itch_with_broken(url, timeout=25, headers=None):
        if "broken" in url:
            raise RuntimeError("HTTP Error 403: blocked")
        return itch

    radar.http_get = itch_with_broken
    radar.PARTIAL_ERRORS.clear()
    with redirect_stdout(io.StringIO()):
        radar.cmd_games_fetch(args(days=7, ignore_seen=True))
    grun2 = json.load(open(radar.GAME_RUN, encoding="utf-8"))
    check("游戏源失败记进 games_run.json",
          any(e.get("source") == "itch.io 挂了" for e in grun2["errors"]),
          grun2["errors"])
    md8 = os.path.join(tmp, "out8.md")
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(args(scored=sp3, out=md8, date="2026-12-04", must=7, mid=5,
                              no_html=True, games_top=5))
    md8t = open(md8, encoding="utf-8").read()
    check("游戏源失败出现在报告的源健康里", "独立游戏 · itch.io 挂了" in md8t,
          md8t[-300:])

    print("[14] 真实配置文件")
    # 前面的用例都把 CONFIG / GAME_CONFIG 重定向到临时目录自己写一份，所以真实
    # 配置写坏了测试照样过，要到真跑 fetch 才炸。这里直接读仓库里的那份。
    for fname, fetchers in (("sources.json", radar.FETCHERS),
                            ("game_sources.json", radar.GAME_FETCHERS)):
        cpath = os.path.join(REAL_ROOT, "config", fname)
        if not os.path.exists(cpath):
            check("%s 存在" % fname, False, cpath)
            continue
        try:
            csources = json.load(open(cpath, encoding="utf-8"))["sources"]
        except Exception as exc:
            check("%s 能解析" % fname, False, exc)
            continue
        check("%s 能解析且有 sources" % fname,
              isinstance(csources, list) and bool(csources))
        # type 不在抓取器表里会被 fetch 静默跳过，等于这个源白配
        bad_type = [s.get("name") for s in csources if s.get("type") not in fetchers]
        check("%s 的 type 都是已知抓取器" % fname, not bad_type, bad_type)
        bad_field = [s.get("name") for s in csources
                     if not all(k in s for k in ("name", "type", "lang", "weight"))]
        check("%s 每条都有 name/type/lang/weight" % fname, not bad_field, bad_field)
        bad_weight = [s.get("name") for s in csources
                      if s.get("weight") not in (0, 1, 2)]
        check("%s 的 weight 都是 0-2" % fname, not bad_weight, bad_weight)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("[15] 站点构建脚本（交付依赖）")
site_py = os.path.join(REAL_ROOT, "scripts", "site.py")
check("scripts/site.py 存在", os.path.isfile(site_py))
site_src = ""
try:
    with open(site_py, encoding="utf-8") as _f:
        site_src = _f.read()
    compile(site_src, site_py, "exec")
    check("scripts/site.py 能编译", True)
except Exception as exc:  # 语法坏了等于每期都发不出去
    check("scripts/site.py 能编译", False, exc)
# 托管平台按 ?sharecode= 鉴权，补码逻辑丢了站内跳转全是死链
check("site.py 会补回 sharecode", "sharecode" in site_src)
check("site.py 零第三方依赖", "import requests" not in site_src)

print("[16] 跨期去重（event_key）")
check("norm_event 归一大小写与分隔符",
      radar.norm_event("  Unity_Spark Closed Beta ") == "unity-spark-closed-beta")
check("norm_event 保留中文", radar.norm_event("谷歌 Pillowfort") == "谷歌-pillowfort")
check("_earlier_day 只认严格更早（同日补跑不算重复）",
      radar._earlier_day("2026-12-05T10:00:00", "2026-12-07", 180) == "2026-12-05"
      and radar._earlier_day("2026-12-07T10:00:00", "2026-12-07", 180) == "")
check("_earlier_day 超出窗口不算重复",
      radar._earlier_day("2025-01-01T10:00:00", "2026-12-07", 180) == "")

# 四类问题都要能拦：缺 key、换媒体同事件、同链接重发、同期内撞 key
conn = sqlite3.connect(":memory:")
for t in ("items", "games"):
    conn.execute("CREATE TABLE %s(id TEXT PRIMARY KEY, title_zh TEXT, title TEXT,"
                 " url TEXT, event_key TEXT, first_reviewed_at TEXT,"
                 " reviewed_at TEXT)" % t)
# old2 是「同链接重发」：12-05 首发，12-07 的 render 把 reviewed_at 覆盖成了 12-07
conn.execute("INSERT INTO items VALUES('old1','旧 Pillowfort','Pillowfort',"
             "'http://a','google-pillowfort','2026-12-05','2026-12-05')")
conn.execute("INSERT INTO items VALUES('old2','旧 Spellcast3D','Spellcast3D',"
             "'http://b','spellcast3d','2026-12-05','2026-12-07')")
conn.commit()


def _rv(title, url, ek, repeat=""):
    return {"title_zh": title, "title": title, "url": url,
            "event_key": radar.norm_event(ek), "event_repeat": repeat}


missing, conflicts = radar.check_cross_issue(conn, {
    "new1": _rv("新 Pillowfort", "http://c", "Google-Pillowfort"),
    "old2": _rv("新 Spellcast3D", "http://b", "spellcast3d"),
    "new3": _rv("没写 key", "http://d", ""),
}, {}, "2026-12-07")
kinds = sorted({c["kind"] for c in conflicts})
check("缺 event_key 能报出来", len(missing) == 1, missing)
check("换媒体同事件能拦（fetch 的 is_seen 抓不到）", "事件已发过" in kinds, kinds)
check("同链接重发能拦（浏览器渠道绕过 fetch）", "同链接已发过" in kinds, kinds)

_, conflicts2 = radar.check_cross_issue(conn, {
    "x1": _rv("A", "http://e", "same-event"),
    "x2": _rv("B", "http://f", "same-event"),
}, {}, "2026-12-07")
check("同期内两条共用一个 key 能拦",
      any(c["kind"] == "同期内重复" for c in conflicts2), conflicts2)

_, conflicts3 = radar.check_cross_issue(conn, {
    "new1": _rv("新 Pillowfort", "http://c", "google-pillowfort", "正式发布"),
}, {}, "2026-12-07")
check("写了 event_repeat 的有意重报能放行", not conflicts3, conflicts3)
conn.close()

# 闸门必须排在写文件之前，否则拦下来也已经把报告写坏了
radar_src = ""
with open(os.path.join(REAL_ROOT, "scripts", "radar.py"), encoding="utf-8") as _f:
    radar_src = _f.read()
i_gate = radar_src.find("def cmd_render(args):")
body = radar_src[i_gate:]
i_gate_call = body.find("check_cross_issue(")
i_write = body.find("write_markdown(model, path)")
check("闸门排在写文件之前", 0 < i_gate_call < i_write, (i_gate_call, i_write))
check("闸门拦下时以非零码退出", "sys.exit(1)" in radar_src)

_tmpdb_dir = tempfile.mkdtemp(prefix="agn-smoke-db-")
_old_db = radar.DB
radar.DB = os.path.join(_tmpdb_dir, "r.db")
try:
    c2 = radar.db_connect()
    icols = {r[1] for r in c2.execute("PRAGMA table_info(items)")}
    gcols = {r[1] for r in c2.execute("PRAGMA table_info(games)")}
    check("items 有 event_key / first_reviewed_at",
          {"event_key", "first_reviewed_at"} <= icols, icols)
    check("games 有 event_key / first_reviewed_at",
          {"event_key", "first_reviewed_at"} <= gcols, gcols)
    c2.close()
finally:
    radar.DB = _old_db
    shutil.rmtree(_tmpdb_dir, ignore_errors=True)

print()
if FAIL:
    print("FAILED: %s" % ", ".join(FAIL))
    sys.exit(1)
print("ALL PASS")
