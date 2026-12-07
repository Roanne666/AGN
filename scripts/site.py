#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 out/ 整理成可发布的静态站点：左侧往期列表 + 每期要点。

报告本身是单文件自包含的（内联 CSS/JS、无外链），所以发布不需要构建流程，
缺的是三样东西：

  out/index.html     最新一期报告，根链接打开就是本期
  out/archive.html   往期索引，每期带「本期要点」，扫一眼就知道值不值得点开
  每期页面左侧的往期列表  点日期直接跳到任意一期

**外观全部复用报告模板**：往期列表用模板已有的 `.rail` / `.nav` 类，颜色走
模板的 CSS 变量（`--ink` / `--muted` / `--accent`…），所以深浅色、字体、hover
状态和报告本身完全一致，不另起一套悬浮胶囊。往期页直接拿
`templates/report.html` 填占位符生成，连主题切换按钮和快捷键都是同一套。

导航是**就地注入**到每期 HTML 的（带起止注释，重复跑只替换不叠加），
这样发布目录仍然是 out/ 本身——换目录会变成另一个应用、另一个链接。

托管平台的分享链接靠 ?sharecode=... 鉴权，不带就报「链接不完整」。相对链接
会把这个查询串丢掉，所以页面打开时统一补回站内链接上。

零第三方依赖，和 radar.py 共用同一套产物目录解析。
"""

import os
import re
import sys

DAY_HTML = re.compile(r"^\d{4}-\d{2}-\d{2}\.html$")
PICKED = re.compile(r"入选\s*(\d+)\s*条")
RAIL = re.compile(r'<div class="rail">.*?</div>', re.S)

# 要点段在早期报告里叫「本周判断」，口径统一后才改成「本期要点」。
# 往期页要能显示所有期，所以两个名字都认。
OVERVIEW_HEADS = ("本期要点", "本周判断", "本周要点", "本期判断")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE = os.path.join(ROOT, "templates", "report.html")

MARK_STYLE = ("<!-- site-style:begin -->", "<!-- site-style:end -->")
MARK_MOB = ("<!-- site-mob:begin -->", "<!-- site-mob:end -->")
MARK_ISSUES = ("<!-- site-issues:begin -->", "<!-- site-issues:end -->")
MARK_JS = ("<!-- site-js:begin -->", "<!-- site-js:end -->")
# 上一版把导航做成右上角悬浮胶囊，已废弃，注入前先清掉
MARK_LEGACY = ("<!-- site-nav:begin -->", "<!-- site-nav:end -->")
ALL_MARKS = (MARK_STYLE, MARK_MOB, MARK_ISSUES, MARK_JS, MARK_LEGACY)

# 模板里没有的三个小样式：往期列表在 rail 里的间距、窄屏顶栏入口、要点列表
SITE_CSS = """<style>
#site-issues .nav{margin:0 0 10px}
#site-issues .nav a span{font-variant-numeric:tabular-nums}
#site-mob{display:none}
@media (max-width:1040px){#site-mob{display:inline-flex}}
.ov{margin:0;padding:0 0 0 18px}
.ov li{margin:6px 0;font-size:14.5px;line-height:1.7;color:var(--ink-2)}
.ov li::marker{color:var(--faint)}
.go{display:inline-flex;align-items:center;gap:5px;margin-top:12px;font-size:12px;color:var(--accent)}
.go:hover{text-decoration:underline;text-underline-offset:3px}
</style>
"""

# 窄屏（≤1040px）侧栏会变成顶部横向胶囊并隐藏 rail，所以顶栏补一个往期入口
MOB_BTN = """    <a class="icon-btn" id="site-mob" href="archive.html" aria-label="往期" title="往期">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h7" stroke-linecap="round"/></svg>
    </a>
"""

NAV_JS = """<script>
(function () {
  var m = location.search.match(/[?&]sharecode=([^&]+)/);
  if (!m) return;
  var q = '?sharecode=' + m[1];
  var links = document.querySelectorAll('a[href]');
  for (var i = 0; i < links.length; i++) {
    var a = links[i], h = a.getAttribute('href');
    if (!h || /^(https?:|mailto:|javascript:|#)/.test(h)) continue;
    if (!/\\.html(?:[?#]|$)/.test(h)) continue;
    if (/[?&]sharecode=/.test(h)) continue;
    var hash = '';
    var hi = h.indexOf('#');
    if (hi >= 0) { hash = h.slice(hi); h = h.slice(0, hi); }
    a.setAttribute('href', h.split('?')[0] + q + hash);
  }
})();
</script>
"""

CHEV = ('<svg class="chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" '
        'stroke-width="1.6" aria-hidden="true"><path d="M4 6.5 8 10.5l4-4" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>')

ARCHIVE_NAV = """    <ul class="nav">
      <li><a href="index.html"><span>最新一期</span></a></li>
    </ul>"""


def default_home():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "ai-game-radar")


HOME = default_home()
OUT_DIR = os.path.join(HOME, "out")


def esc(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace('"', "&quot;"))


def find_issues(out_dir):
    if not os.path.isdir(out_dir):
        return []
    return sorted(
        (n[:-5] for n in os.listdir(out_dir) if DAY_HTML.match(n)), reverse=True
    )


def read_overview(day):
    """从同一天的 Markdown 里取「本期要点」和统计行。

    Markdown 里有干净的 `## 本期要点` 段，比正则 HTML 的 <li> 稳。
    """
    md = os.path.join(OUT_DIR, day + ".md")
    bullets, stats, picked = [], "", None
    if not os.path.isfile(md):
        return bullets, stats, picked
    with open(md, encoding="utf-8") as f:
        lines = f.read().splitlines()
    in_ov = False
    for ln in lines:
        s = ln.strip()
        if s.startswith(">"):
            if not stats:
                stats = s.lstrip("> ").strip()
            continue
        if s.startswith("## "):
            in_ov = s[3:].strip() in OVERVIEW_HEADS
            continue
        if in_ov and s.startswith("- "):
            bullets.append(s[2:].strip())
    m = PICKED.search(stats)
    if m:
        picked = int(m.group(1))
    return bullets, stats, picked


def strip_marks(html):
    """删掉本脚本注入过的所有块，保证重复跑只替换不叠加。"""
    for begin, end in ALL_MARKS:
        b = html.find(begin)
        e = html.find(end)
        if b != -1 and e != -1 and e > b:
            html = html[:b] + html[e + len(end):].lstrip("\n")
    return html


def insert_before(html, anchor, block):
    i = html.find(anchor)
    if i == -1:
        return html
    return html[:i] + block + html[i:]


def issues_rail(issues, meta, current):
    """侧栏往期列表。current 是当前页日期，None 表示往期索引页。"""
    items = []
    for day in issues:
        picked = meta[day]["picked"]
        badge = ("<b>%d</b>" % picked) if picked else ""
        cls = ' class="on"' if day == current else ""
        items.append('        <li><a href="%s.html"%s><span>%s</span>%s</a></li>'
                     % (day, cls, day, badge))
    return ('<!-- site-issues:begin -->\n'
            '    <div class="rail" id="site-issues">\n'
            '      <h4>往期</h4>\n'
            '      <ul class="nav">\n'
            + "\n".join(items) + "\n"
            '      </ul>\n'
            '      <a class="totop" href="archive.html">全部往期 &rarr;</a>\n'
            '    </div>\n'
            '<!-- site-issues:end -->\n')


def inject_site(html, issues, meta, current):
    """给一页报告加站点导航：样式、窄屏入口、侧栏往期列表、sharecode 补链。"""
    html = strip_marks(html)
    html = insert_before(html, "</head>",
                         "<!-- site-style:begin -->\n" + SITE_CSS
                         + "<!-- site-style:end -->\n")
    html = insert_before(html, '<button class="icon-btn" id="theme"',
                         "<!-- site-mob:begin -->\n" + MOB_BTN
                         + "<!-- site-mob:end -->\n")
    rail = issues_rail(issues, meta, current)
    if '<div class="rail">' in html:
        html = insert_before(html, '<div class="rail">', rail)
    else:
        html = insert_before(html, "</aside>", rail)
    html = insert_before(html, "</body>",
                         "<!-- site-js:begin -->\n" + NAV_JS
                         + "<!-- site-js:end -->\n")
    return html


def build_archive(issues, meta):
    """往期页：直接套报告模板，主题、顶栏、侧栏、卡片全是同一套。"""
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    # 评分口径 / 快捷键是给单期报告用的，往期索引页没有评分也没有条目可移动
    tpl = RAIL.sub("", tpl)

    hero = ['    <section class="hero" id="s-overview">',
            '      <p class="kicker">AI GAME RADAR</p>',
            '      <h1>往期</h1>',
            '      <p class="sub">共 %d 期 · 按时间倒序 · 每期下面是它自己的「本期要点」</p>'
            % len(issues),
            '    </section>']

    body = []
    for day in issues:
        bullets = meta[day]["bullets"]
        picked = meta[day]["picked"]
        badge = ('<span class="count">%d</span>' % picked) if picked else ""
        inner = ['        <div class="rule"></div>']
        if bullets:
            inner.append('        <ul class="ov">')
            inner += ['          <li>%s</li>' % esc(t) for t in bullets]
            inner.append('        </ul>')
        else:
            inner.append('        <p class="sec-note">这期没有写要点。</p>')
        inner.append('        <a class="go" href="%s.html">查看这一期 &rarr;</a>' % day)
        body += ['    <section class="sec" id="i-%s">' % day,
                 '      <details open>',
                 '        <summary><h2>%s%s</h2>%s</summary>' % (day, badge, CHEV)]
        body += inner
        body += ['      </details>', '    </section>']

    footer = "AI 游戏雷达 · 往期索引 · 共 %d 期" % len(issues)
    out = (tpl.replace("{{TITLE}}", "AI 游戏雷达 · 往期")
              .replace("{{NAV}}", ARCHIVE_NAV)
              .replace("{{HERO}}", "\n".join(hero))
              .replace("{{BODY}}", "\n".join(body))
              .replace("{{FOOTER}}", footer))
    return inject_site(out, issues, meta, None)


def build(quiet=False):
    issues = find_issues(OUT_DIR)
    if not issues:
        print("out/ 里还没有任何 YYYY-MM-DD.html，先跑 render", file=sys.stderr)
        return None

    meta = {}
    for day in issues:
        bullets, stats, picked = read_overview(day)
        meta[day] = {"bullets": bullets, "stats": stats, "picked": picked}

    # 每期页面就地注入导航（往期列表里当前期高亮）
    for day in issues:
        path = os.path.join(OUT_DIR, day + ".html")
        with open(path, encoding="utf-8") as f:
            html = f.read()
        new = inject_site(html, issues, meta, day)
        if new != html:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)

    # index.html 就是最新一期（已经带好导航）的副本
    latest = issues[0]
    with open(os.path.join(OUT_DIR, latest + ".html"), encoding="utf-8") as f:
        latest_html = f.read()
    index_path = os.path.join(OUT_DIR, "index.html")
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(latest_html)

    archive_path = os.path.join(OUT_DIR, "archive.html")
    with open(archive_path, "w", encoding="utf-8") as f:
        f.write(build_archive(issues, meta))

    if not quiet:
        print("站点目录  %s" % OUT_DIR)
        print("入口      index.html  （= %s）" % latest)
        print("往期      archive.html（%d 期，每期带要点）" % len(issues))
        for day in issues:
            n = len(meta[day]["bullets"])
            print("  %s  要点 %d 条%s"
                  % (day, n, "" if n else "（没找到要点段）"))
    return {"dir": OUT_DIR, "latest": latest, "index": index_path,
            "archive": archive_path, "count": len(issues), "meta": meta}


def main():
    return 0 if build() else 1


if __name__ == "__main__":
    sys.exit(main())
