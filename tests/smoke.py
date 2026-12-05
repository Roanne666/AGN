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
import sys
import tempfile
import time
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


tmp = tempfile.mkdtemp(prefix="agn-smoke-")
radar.ROOT = tmp
radar.HOME = tmp
radar.DATA_DIR = os.path.join(tmp, "data")
os.makedirs(radar.DATA_DIR, exist_ok=True)
radar.DB = os.path.join(tmp, "radar.db")
radar.OUT_DIR = tmp
radar.CANDIDATES = os.path.join(tmp, "candidates.jsonl")
radar.INBOX = os.path.join(tmp, "inbox.jsonl")
radar.LAST_FETCH = os.path.join(tmp, "last_fetch.json")
radar.HEALTH = os.path.join(tmp, "health.json")
radar.SCORED = os.path.join(tmp, "scored.json")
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

    print("[4] 去重以 reviewed_at 为准")
    conn = radar.db_connect()
    conn.execute("INSERT INTO items(id,title_key,title,url,source,lang,weight,published,first_seen)"
                 " VALUES('k1','t1','T1','u1','GitHub','en',2,'2026-12-01','2026-12-01T10:00:00')")
    conn.commit()
    check("抓到未评审 -> 不算看过", radar.is_seen(conn, "k1", "t1") is False)
    conn.execute("UPDATE items SET reviewed_at='2026-12-01T11:00:00' WHERE id='k1'")
    conn.commit()
    check("已评审 -> 算看过", radar.is_seen(conn, "k1", "t1") is True)
    check("同标题已评审 -> 算看过", radar.is_seen(conn, "k9", "t1") is True)

    print("[5] render 分档、容错与留档")
    for iid, src, w, title in (("A", "GitHub", 2, "A 一手必看"),
                               ("B", "GitHub", 2, "B 只蹭词"),
                               ("C", "GameVibe", 0, "C 聚合站高分"),
                               ("D", "B站", 0, "D 手动渠道")):
        conn.execute("INSERT OR REPLACE INTO items(id,title_key,title,url,source,lang,weight,"
                     "published,first_seen) VALUES(?,?,?,?,?,?,?,?,?)",
                     (iid, iid.lower(), title, "https://e.com/" + iid, src, "en", w,
                      "2026-12-04", "2026-12-04T10:00:00"))
    conn.commit()

    scored = {
        "overview": ["主线一句话。"],
        "items": [
            {"id": "A", "topic": "tech", "r": 3, "a": 3, "n": 1, "summary": "sA", "why": "wA",
             "title_zh": "A 的中文标题"},
            {"id": "B", "topic": "tech", "r": 0, "a": None, "n": 3, "summary": "sB"},
            {"id": "C", "topic": "tech", "r": 3, "a": 3, "n": 3, "summary": "sC"},
            {"id": "D", "topic": "practice", "r": 3, "a": 3, "n": 3, "summary": "sD"},
            {"title": "E 手写入", "url": "https://e.com/E", "source": "B站", "weight": 0,
             "topic": "practice", "r": 3, "a": 3, "n": 3, "summary": "sE", "kind": "backlog",
             "title_zh": "E 的中文标题"},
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
    check("补课独立成段", "## 补课（手动入库，不限时间窗）" in md and "E 的中文标题" in md)
    check("本周判断写入", "## 本周判断" in md)
    check("库里的标题仍是原文（去重靠它）",
          conn.execute("SELECT title FROM items WHERE id='A'").fetchone()[0] == "A 一手必看")
    check("留档标题用中文",
          conn.execute("SELECT title FROM scores WHERE id='A'").fetchone()[0] == "A 的中文标题")

    rows = conn.execute("SELECT id,tier,total FROM scores WHERE day='2026-12-04'").fetchall()
    check("scores 落档 4 条", len(rows) == 4, rows)
    check("B 未落档", all(r[0] != "B" for r in rows))
    check("渲染后 reviewed_at 已写",
          conn.execute("SELECT COUNT(*) FROM items WHERE id IN ('A','C','D') "
                       "AND reviewed_at IS NULL").fetchone()[0] == 0)
    check("被丢弃的 B 也标记为已评审", radar.is_seen(conn, "B", "b") is True)
    check("手写条目已标记",
          conn.execute("SELECT reviewed_at FROM items WHERE id=?",
                       (radar.item_id("https://e.com/E", "E 手写入"),)).fetchone()[0] is not None)

    html5 = open(os.path.splitext(md_path)[0] + ".html", encoding="utf-8").read()
    check("md 首行格式未变", md.splitlines()[0].startswith("# AI 游戏雷达 · 2026-12-04（近"),
          md.splitlines()[0])
    check("html 条目数与评分表一致", html5.count("data-tier=") == len(rows), len(rows))
    check("html 含必看与分类区块", "必看" in html5 and "技术与工具链" in html5)
    check("必看用 feature 卡", html5.count('class="feat"') == 1)
    check("分类与补课用 row", html5.count('class="row"') == 3)
    check("每条都带 data-tier / data-id",
          html5.count("data-tier=") == html5.count("data-id=") == len(rows))
    check("分类行默认折叠", html5.count('<div class="row-body" hidden>') == 3)
    check("无搜索与筛选控件",
          not any(k in html5 for k in ('id="q"', 'id="min"', 'data-filter=', 'fbar')))

    print("[6] 重跑幂等")
    radar.cmd_render(rargs)
    n = conn.execute("SELECT COUNT(*) FROM scores WHERE day='2026-12-04'").fetchone()[0]
    check("同日重跑不产生重复行", n == 4, n)
    # 从 scored.json 删掉条目后重跑，scores 里不能残留旧行
    json.dump({"items": scored["items"][:3]},
              open(sp, "w", encoding="utf-8"), ensure_ascii=False)
    radar.cmd_render(rargs)
    left = conn.execute("SELECT COUNT(*) FROM scores WHERE day='2026-12-04'").fetchone()[0]
    check("同日重跑清掉已删条目", left == 2, left)

    print("[7] trend")
    buf = io.StringIO()
    with redirect_stdout(buf):
        radar.cmd_trend(args(last=12))
    out = buf.getvalue()
    check("trend 有表头", "date" in out and "must" in out)
    check("trend 有今日数据", "2026-12-04" in out)
    radar.DB = os.path.join(tmp, "empty.db")
    buf = io.StringIO()
    with redirect_stdout(buf):
        radar.cmd_trend(args(last=5))
    check("空库给提示不崩", "先跑一次 render" in buf.getvalue())

    print("[8] 链接归一")
    links = radar.extract_links(
        "- [a](https://example.com/x/)\n- [b](http://example.com/x)\n"
        "- [c](https://img.shields.io/badge.svg)\n- [d](https://example.com/y?utm_source=z)\n")
    check("http/https 与尾斜杠视为同一条", len(links) == 2, sorted(links))
    check("徽章链接被过滤", all("shields.io" not in x for x in links))
    check("查询参数被归一", all("utm_source" not in x for x in links))

    print("[9] Google 聚合源解析")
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

    print("[10] 抓取入库归一日期")
    radar.DB = os.path.join(tmp, "fetch.db")
    json.dump({"sources": [
        {"name": "TestFeed", "type": "rss", "url": "http://feed.test", "lang": "en",
         "weight": 1, "filter": False, "need_game": False},
    ]}, open(radar.CONFIG, "w", encoding="utf-8"))
    feed = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Test item</title><link>https://e.com/1</link>
<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate><description>d</description></item>
</channel></rss>""".encode("utf-8")
    radar.http_get = lambda *a, **k: feed
    radar.PARTIAL_ERRORS.clear()
    buf = io.StringIO()
    with redirect_stdout(buf):
        radar.cmd_fetch(args(days=7, ignore_seen=True, watch=False))
    conn2 = radar.db_connect()
    pub = conn2.execute("SELECT published FROM items WHERE url='https://e.com/1'").fetchone()
    check("入库日期已归一", bool(pub) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", pub[0]) is not None, pub)
    cand = [json.loads(line) for line in open(radar.CANDIDATES, encoding="utf-8")]
    check("候选文件同为归一日期",
          bool(cand) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cand[0]["published"]) is not None,
          cand[:1])

    print("[11] 日报头部锁定评分批次")
    radar.DB = os.path.join(tmp, "batch.db")
    json.dump({"sources": [
        {"name": "F", "type": "rss", "url": "http://f", "lang": "en",
         "weight": 1, "filter": False, "need_game": False},
    ]}, open(radar.CONFIG, "w", encoding="utf-8"))

    def feed(n, tag):
        body = "".join(
            "<item><title>%s %d</title><link>https://e.com/%s/%d</link>"
            "<pubDate>Thu, 03 Dec 2026 18:56:20 GMT</pubDate>"
            "<description>d</description></item>" % (tag, i, tag, i) for i in range(n))
        return ('<?xml version="1.0"?><rss version="2.0"><channel>%s</channel></rss>'
                % body).encode("utf-8")

    radar.http_get = lambda *a, **k: feed(2, "one")
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=True, watch=False))

    sc2 = {"items": [
        {"id": radar.item_id("https://e.com/one/%d" % i, "one %d" % i),
         "topic": "tech", "r": 3, "a": 3, "n": 1, "summary": "s"} for i in range(2)]}
    sp2 = os.path.join(tmp, "scored2.json")
    json.dump(sc2, open(sp2, "w", encoding="utf-8"), ensure_ascii=False)
    md2 = os.path.join(tmp, "out2.md")
    r2 = args(scored=sp2, out=md2, date="2026-12-04", must=7, mid=5, no_html=False)
    with redirect_stdout(io.StringIO()):
        radar.cmd_render(r2)
    h1 = open(md2, encoding="utf-8").read().splitlines()[2]
    check("头部用本批统计（2 条）", "抓到 2 条" in h1, h1)

    time.sleep(1.1)  # 让两次抓取落在不同的秒，批次 id 才不同
    radar.http_get = lambda *a, **k: feed(3, "two")
    with redirect_stdout(io.StringIO()):
        radar.cmd_fetch(args(days=7, ignore_seen=True, watch=False))
    latest = json.load(open(radar.LAST_FETCH, encoding="utf-8"))
    check("第二次抓取确实换了批次", latest["raw"] == 3, latest["raw"])

    with redirect_stdout(io.StringIO()):
        radar.cmd_render(r2)
    h2 = open(md2, encoding="utf-8").read().splitlines()[2]
    check("再抓一批后头部仍锁原批次", "抓到 2 条" in h2 and "抓到 3 条" not in h2, h2)
    cb = radar.db_connect()
    check("batches 表留了两批", cb.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 2)

    print("[12] HTML 渲染与转义")
    radar.DB = os.path.join(tmp, "html.db")
    json.dump({"sources": [
        {"name": "GitHub", "type": "rss", "url": "", "lang": "en", "weight": 2},
    ]}, open(radar.CONFIG, "w", encoding="utf-8"))
    radar.db_connect()
    scored3 = {"overview": ["主线里的 <b>标签</b> 也要转义。"],
               "items": [
                   {"title": "正常条目", "url": "https://e.com/ok", "source": "GitHub",
                    "weight": 2, "published": "2026-12-04", "topic": "tech",
                    "r": 3, "a": 3, "n": 3, "summary": "s1", "why": "w1"},
                   {"title": "<script>alert(1)</script>", "url": "https://e.com/x",
                    "source": "GitHub", "weight": 2, "published": "2026-12-04",
                    "topic": "tech", "r": 3, "a": 2, "n": 2, "summary": "s2"},
                   {"title": "坏链接", "url": "javascript:alert(1)", "source": "GitHub",
                    "weight": 2, "published": "2026-12-04", "topic": "tech",
                    "r": 3, "a": 2, "n": 2, "summary": "s3"},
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

    print("[13] 代码与状态目录分离")
    orig_home = os.environ.get("AGN_HOME")
    os.environ["AGN_HOME"] = os.path.join(tmp, "custom-home")
    check("AGN_HOME 可覆盖状态目录",
          radar.default_home() == os.path.join(tmp, "custom-home"),
          radar.default_home())
    del os.environ["AGN_HOME"]
    home = radar.default_home()
    check("默认落在用户目录而非 skill 目录",
          os.path.abspath(home) != os.path.abspath(radar.ROOT)
          and home.endswith("ai-game-radar"), home)
    check("数据和产物在状态目录下",
          DEF_DATA == os.path.join(DEF_HOME, "data")
          and DEF_OUT == os.path.join(DEF_HOME, "out"),
          (DEF_HOME, DEF_DATA, DEF_OUT))
    check("skill 目录里没有运行时文件",
          not os.path.exists(os.path.join(REAL_ROOT, "data"))
          and not os.path.exists(os.path.join(REAL_ROOT, "out")))
    if orig_home is not None:
        os.environ["AGN_HOME"] = orig_home
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if FAIL:
    print("FAILED: %s" % ", ".join(FAIL))
    sys.exit(1)
print("ALL PASS")
