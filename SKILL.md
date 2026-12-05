---
name: ai-game-radar
description: 采集国内外 AI × 游戏开发资讯，按相关性/可操作性/新颖度打分，产出中文技术雷达日报。当用户说「跑一下 AI 游戏雷达」「这周 AI 游戏有什么新东西」「AI 游戏情报」「游戏 AI 周报」，或想跟踪 AI 做游戏领域的新工具、开源项目、商业案例时使用。
metadata:
  version: 1.5.0
  short-description: AI × 游戏开发日报
---

# AI 游戏雷达

个人用的 AI × 游戏开发情报工具。抓 19 个源（7 中文 12 英文），去重后用当前会话给每条打分，产出中文日报。

**设计前提**：不调 LLM API，打分和写摘要由你（agent）在会话里完成；脚本只管抓取、去重、渲染，纯标准库。

## 环境

需要 Python 3.9+，零第三方依赖。所有命令在 skill 目录下执行：

```bash
cd <skill_dir>            # 例如 ~/.agents/skills/ai-game-radar
python scripts/radar.py fetch --days 7
```

Windows 上用 `python`；如果 `python` 不可用改用 `py -3`。

## 目录：代码和产物分开

skill 目录里只有代码，**不写任何运行时数据**。数据库、候选、评分、日报都在用户目录，跟其他桌面软件一样：

| | 位置 |
|---|---|
| 代码 | skill 目录（`scripts/`、`templates/`、`tests/`、`config/`、`SKILL.md`） |
| 状态与产物 | `%LOCALAPPDATA%\ai-game-radar`（Windows 即 `C:\Users\<用户名>\AppData\Local\ai-game-radar`） |

状态目录里：

```
data\   radar.db  candidates.jsonl  scored.json  last_fetch.json  health.json  inbox.jsonl  watch\
out\    YYYY-MM-DD.md / .html
```

下一句里的 **`data/...`、`out/...` 都指状态目录下的路径**，不是 skill 目录。用 `AGN_HOME` 环境变量可以把整个状态目录挪走。不确定在哪就跑：

```bash
python scripts/radar.py paths
```

它会打印代码目录、状态目录、数据目录、产物目录的绝对路径。读文件和写评分时用这里的绝对路径。

## 数据从哪来

搜索是快照，不是流——同一组关键词今天搜和下周搜，前排基本一样。所以分四条通道：

**1. 订阅（主力，全自动）**
`config/sources.json` 里那 19 个源，每次 `fetch` 都拉最新。这是周报的骨架。
Google 新闻（中/英）是例外：它只给标题和媒体名，没有正文，链接还是自己的跳转链。所以它是**发现器不是内容源**——用来看到那 60 多家没直连订阅的媒体在写什么，`weight` 固定 0，进不了必看。查询里必须带 `when:7d`，否则返回的是按热度排的固定快照。

**2. 榜单（平台替你筛，每天变）**
- B站游戏区排行 `https://www.bilibili.com/v/popular/rank/game`（走浏览器，见第 5 步）
- B站综合热门：`type: bili_popular`，免登录，已配在源里
- GitHub：两组查询，一组盯成熟项目（stars>60），一组盯新项目（6 个 topic × stars>15），后者专门捞小众开源
- Reddit `r/aigamedev` 周榜（走浏览器，见第 6 步）——「经验」类内容的主要来源
- HN：Algolia 按时间窗 + 点数筛

**3. 事件（一次捞一批）**
赛事和活动有明确时间窗，值得单独跑一轮：B站 AI 创造公开赛、Epic MegaJam、各类 Game Jam、Unity/Unreal 发布会。搜关键词 + 翻活动页，一周能捞到几十条同主题内容。

**4. 人工（信噪比最高）**
你刷到的任何东西，一条命令入库：

```bash
python scripts/radar.py add "https://www.bilibili.com/video/BVxxxx" --source B站 --note "一句话备注"
```

写进 `data/inbox.jsonl`，下次 `fetch` 自动并进候选。**这是解决「搜不回昨天看到的那条」的正解——看到就存，别指望再搜到。**标题抓不到时加 `--title "..."`。

搜索只干两件事：补课（找方法论、教程）、查证（确认某条消息真假）。不要用它做日常发现。

## 执行流程

### 第 1 步：抓取

```bash
python scripts/radar.py fetch --days 7
```

会打印每个源「抓到 / 新增」的条数，并写出 `data/candidates.jsonl`。把「原始 N 条 → 候选 M 条」这句话记下来，后面日报头部要用。

如果某个源连续几天**抓到** 0 条，翻一下 `data/last_fetch.json` 里的 `errors`，多半是改版或反爬，告诉用户哪条源挂了，不要自己瞎改选择器。注意区分「抓到 0」和「新增 0」：同一天第二次跑，新增必然是 0，源是好的。

### 第 2 步：读候选

用 Read 读 `data/candidates.jsonl`。每行一个 JSON：

```json
{"id":"a1b2c3","title":"...","url":"...","source":"GameLook","lang":"zh",
 "weight":2,"published":"2026-12-01","excerpt":"..."}
```

### 第 3 步：打分并写 data/scored.json

对每一条判断，跳过完全不相关的（招聘、纯融资、纯口水战、跟游戏无关的 AI 新闻）。

先明确 `topic`：
- `tech` —— 工具、模型能力、引擎/平台更新、开源项目、工作流
- `biz` —— 有真实数据的案例（销量、用户量、收入）、平台政策、商业模式

再打三个分：

| 维度 | 0 | 1–2 | 3 |
|---|---|---|---|
| `r` 相关性 | 只蹭 AI 词 | 行业态度、大厂表态、观点 | 新工具/新模型能力/引擎更新/可复用开源项目/带数据的案例 |
| `a` 可操作性 | 纯观点 | 有细节但要申请或付费 | 开源可跑、工具可试用、有具体数字 |
| `n` 新颖度 | 旧闻重炒 | 跟进报道 | 首发或新版本 |

来源权重 `weight` 脚本已给：GitHub / itch.io 2，行业媒体与 HN 1，聚合站（GameVibe、Google 新闻、B站、Medium）0。聚合站只用来交叉验证和发现，不能靠它抬分。

总分 `total = 2a + n + weight`，满分 11，脚本自动算。必看门槛 7，分类列表门槛 5。

**`r` 不计分，只当门槛**：实际打分时凡通过筛选的条目 `r` 几乎恒为 2–3，把它算进总分等于给所有条目加同一个常数，排序会失真。所以 `r` 只用来卡两条线：

**硬规则**：
- `r = 0`（只蹭 AI 词）直接丢，脚本会拦
- 必看要求 `weight >= 1`：聚合站和手动渠道（weight 0）最高只到分类列表，脚本会拦
- `GameVibe`、`Hacker News`、`B站`、`Medium` 这类二次/聚合信源，`r < 2` 直接不写进结果

### 相关性边界：AI 做游戏 vs AI 玩游戏

这个雷达只收**帮你做游戏**的东西。判断前先问一句：AI 在这件事里是生产者，还是玩家 / 被装进游戏里的东西？

**不收（`r = 0`）**：

- **AI 玩游戏**——agent 打通游戏、agent 基准、bot、自动化通关、AI 代打。AI 是玩家，游戏只是它的环境。例：`Bogzx/bg3-agent-harness`（agent 靠画面玩《博德之门 3》），跟做游戏无关。
- **玩家向 Mod / 插件**——装进现成游戏给自己玩的东西。例：`FatelessAI/SkyrimNet-GamePlugin`（《上古卷轴 5》的 AI NPC 插件），你只能装到老滚里体验，不能用它的方法做自己的游戏。
- **AI NPC 当单个游戏的卖点**——展示某款游戏里的效果，不是可复用的框架。

**收**：

- 生成资产 / 代码 / 关卡 / 动画 / 音效
- 引擎与编辑器集成：MCP、插件、SDK、编辑器脚本。例：`VRCForge`（MCP 驱动 Unity 批量改模）
- 发布与运营自动化：提审、构建、测试。例：Xbox CLI
- **可复用的** AI NPC 框架（能接进你自己的游戏）
- 平台政策、行业数据、真实案例（`biz`）

**边界用一个问题判**：能不能把它的方法用到你自己的项目里？
能 → 收；只能装到别人的游戏里玩 / 只能看个效果 → 不收。

GitHub 源尤其容易混进来，因为 AI + 游戏的仓库本来就多。读 `excerpt` 时看清它是「让 AI 玩游戏」还是「让 AI 帮你做游戏」，别只看仓库名里的 `agent`、`AI`、`game`。

每条还要写两句中文：
- `summary`：一句话说清是什么（≤60 字，不要复述标题）
- `why`：为什么值得看 / 对你的判断有什么影响（≤70 字，只在 `total >= 5` 时写）

**标题要翻译成中文**：英文源的标题写进 `title_zh`，日报显示它而不是原标题。原标题留在库里（去重靠它），不用改。

- 翻译要像中文标题，不是机翻：调整语序、去掉「Report:」「Announcing」这类前缀。
- **不翻译标识符**：GitHub 仓库名（`Bogzx/bg3-agent-harness`）、产品名（Unity Spark、Pillowfort）、引擎名、版本号原样保留。一条标题里既有产品名又有描述时，只翻描述部分。
- 中文源的条目不用写 `title_zh`。

输出格式（必须是这个结构，`render` 依赖它）：

```json
{
  "overview": [
    "主线是什么：一句话说清这批内容共同的走向。",
    "最值得动手的是哪一条，以及为什么。",
    "哪几条是重复报道或噪音，可以跳过。"
  ],
  "items": [
    {"id": "a1b2c3", "topic": "tech", "r": 3, "a": 3, "n": 2,
     "title_zh": "腾讯光子开源自研体素引擎，配套创作大赛",
     "summary": "支持 Kimi Code 直接调用，附创作大赛入口。",
     "why": "这是「给 AI 造专用引擎」路线，可能比教 AI 用 UE 更早跑通。"}
  ]
}
```

`overview` 是给日报开头的「本周判断」，固定三句：主线、最值得动手的、噪音提示。写完 items 再回头看一遍，这三句应能把这一期说清楚。

几条实用判断：
- 同一件事被多家报道（比如 Valve 取消 Steam 新品节），合成一条，取信息最全的那篇，`source` 选一手源。
- GitHub 条目看 star 和描述判断，star 低于 100 且描述含糊的直接丢。
- 中文源里「某厂表态要用 AI」这类没有动作的，`r=1`，进不了必看。
- 宁缺毋滥。一周只有 5 条够格就只写 5 条，不要凑数。

### 第 4 步：渲染

```bash
python scripts/radar.py render
```

输出 `out/YYYY-MM-DD.md` 和同名的 `.html`（单文件自包含：内联 CSS + 内联 JS、无外链资源，可离线打开或直接发给别人），并把这一期的条目记为已推送（写 `pushed_at`），同时把每条的分数存进 `scores` 表。

HTML 版是一个前端页面，不是 Markdown 换皮：顶栏主题切换、左栏分区导航与抓取漏斗、阅读进度条；必看用大卡片、分类用可展开的单行、速览用密集列表，三种密度对应三种重要度。快捷键 `j` `k` 移动焦点、`t` 切主题，点过的条目标记已读（`localStorage`）。

**不做搜索和筛选**：日报是拿来通读的，33 条全部看完，筛选机制没有意义。页面只保留影响阅读体验的交互。

想改观感改 `templates/report.html`（CSS + JS + 五个占位符 `{{TITLE}}`/`{{NAV}}`/`{{HERO}}`/`{{BODY}}`/`{{FOOTER}}`），不用动 Python。只想要 Markdown 时加 `--no-html`。

render 还会给 `scored.json` 里**每一条**打 `reviewed_at`，包括被判 `r=0` 丢掉的——「评过」和「上过」是两回事。去重看 `reviewed_at`，不看抓取时间：fetch 跑了但没 render 的条目下次还会回来（不会因为会话中断丢一期），而评审过但没入选的不会天天回来重打分。

日报头部的「采集 N 个源 · 抓到 / 新增 / 抓取于」取自**这批条目所属的抓取批次**，不是最近一次 fetch。先抓下一批、再回头出上一批的报告，头部不会串成新一批的数字。批次记在 `items.batch` 和 `batches` 表里；混批次时按多数算。老条目没有批次记录，会回退到 `last_fetch.json`。

然后**把生成的 Markdown 全文直接输出给用户**，不要只说「已生成」。如果用户要的是文件，再补一句路径。HTML 版默认一起生成，需要看观感时打开 `out/YYYY-MM-DD.html`。

看趋势：

```bash
python scripts/radar.py trend --last 12
```

输出每期的必看/分类/速览条数、tech/practice/biz 分布和平均分。判断某个方向是在升温还是降温，看这一张表，不要靠记忆。

日报末尾可能出现两个自动区块：
- **补课**：`inbox` 里手动入库的条目，不受时间窗限制，单独成段
- **源健康**：某源抓取失败或连续 2 次抓到 0 条时自动提示——看到它就去查那个源，不要忽略

### 第 5 步（可选）：B站 / 小红书

这两站单独跑，别塞进周报的「新闻」逻辑——B站的技术内容是常青教程，不是一周内的新闻。

**B站有两个入口，用错入口就全是展示帖：**

1. **视频：按收藏排序，不要按最新发布**
   `open` → `https://search.bilibili.com/all?keyword=AI%20游戏开发&order=stow`
   排序参数：`stow` 收藏 / `click` 播放 / `pubdate` 最新。
   用「AI做游戏 + pubdate」搜出来全是「我用 AI 做了个 XX」；换成「AI 游戏开发 + stow」才能搜到教程系列，例如 UP 主「英雄哪里出来」的《一人团队开发游戏》系列（250 万播放）。

2. **专栏：技术长文基本都在这里**
   `open` → `https://search.bilibili.com/article?keyword=AI%20游戏开发`
   返回约 15 篇，如《我的 AI 游戏开发方法论》《论 AI 在辅助游戏开发中的优点与不足》《笨蛋也能学会的独立游戏开发教程：如何用 AI 事半功倍》。
   **列表不带日期，`order` 参数也无效**，判断新旧只能点进去读。

3. **游戏区排行榜：每天换一批，最接近「流」**
   `open` → `https://www.bilibili.com/v/popular/rank/game`
   `evaluate` → `Array.from(document.querySelectorAll('.rank-item')).slice(0,30).map(e => e.innerText.replace(/\s+/g,' ').slice(0,95) + ' | ' + (e.querySelector('a[href*="/video/BV"]')?.href || ''))`
   榜单里出现「B站AI创造公开赛」投稿，说明这类内容正在上量。

取链接统一用 `evaluate`——`read` 拿不到 href，`snapshot` 的 ref 也不带：

```js
// 视频（每张卡片会命中两个 a：封面和标题，结果有重复，取标题那条）
Array.from(document.querySelectorAll('a[href*="/video/BV"]'))
  .map(a => ((a.closest('.bili-video-card') || a).innerText || '').replace(/\s+/g, ' ').slice(0, 110) + ' | ' + a.href)

// 专栏
Array.from(document.querySelectorAll('a[href*="/read/cv"]'))
  .filter(a => a.textContent.trim().length > 6)
  .map(a => a.textContent.trim().replace(/\s+/g, ' ') + ' | ' + a.href)
```

**小红书**（需要登录态）。三个入口，只有一个能当流用：

1. **关注流**（唯一真正的流）：`https://www.xiaohongshu.com/explore?channel_id=homefeed.follow`
   前提是你关注了做 AI 游戏 / 独立开发的博主。没关注的话这里就是猫、饭和壁纸——平台不会替你找。
2. **搜索**：`https://www.xiaohongshu.com/search_result?keyword=AI%20游戏开发&sort=time_descending`
   **排序参数无效**——`sort=popularity_descending` 试过，返回结果和按时间排一样，本质是固定快照。
3. **首页推荐流** `https://www.xiaohongshu.com/explore` 与工作内容完全无关，不要用。

取列表统一用：

```js
Array.from(document.querySelectorAll('section.note-item'))
  .map(s => s.innerText.replace(/\s+/g,' ') + ' | ' + (s.querySelector('a[href*="/explore/"]')?.href || ''))
```

内容以晒单和展示为主，只有「带具体数字」的帖子（收益、用户量、上架天数）有参考价值。想让这个源变有用，唯一的办法是先在账号里关注一批相关博主，然后只读关注流。

**取舍**：视频展示帖和晒单基本进不了周报（不是新闻）；专栏长文按正常标准打 `r`/`a`/`n`，分数可以给高，但 `weight` 一律填 0——保证它们最高只到分类列表，不会挤掉一手信息。

追加到 `scored.json` 时带 `"title"`、`"url"`、`"source"`（`B站` / `小红书`）、`"published"`、`"weight": 0`，然后重跑 `render`。

**游戏葡萄不用抓**：`youxiputao.com` 只是个落地页，正文都发在公众号/小红书/B站，页面上没有文章列表。

### 第 6 步（可选）：Reddit —— 「经验」内容质量最高的地方

第一手的工作流拆解、复盘、带数据的案例，基本都在 Reddit。`curl` 会被 403，但浏览器能读。

**必须用 `old.reddit.com`**：新版页面的 CSP 会拦掉 `evaluate`（报 `EVAL_BLOCKED_BY_PAGE`），旧版没有这个限制。

三个节点，两种取法：

| 节点 | 取法 |
|---|---|
| `r/aigamedev` | 全收，几乎每条都和 AI 做游戏相关 |
| `r/gamedev` | 周榜前 25 条里只有 3–5 条涉及 AI，必须按标题筛 |
| `r/godot` | AI 内容更少，多为「AI 生成素材 + Godot」的项目展示 |

地址统一是 `https://old.reddit.com/r/<sub>/top/?t=week`。

**r/aigamedev 直接取**：

```js
Array.from(document.querySelectorAll('#siteTable .thing')).slice(0,20).map(t => {
  const a = t.querySelector('a.title');
  const c = t.querySelector('a.comments');
  const flair = t.querySelector('.linkflairlabel');
  return (a ? a.textContent.trim().slice(0, 90) : '') + ' | ' + (flair ? flair.textContent : '') + ' | ' + (c ? c.href : '');
})
```

**r/gamedev、r/godot 必须加 AI 过滤**。子版搜索页 `?q=AI` 在 old.reddit 会被重定向回原页面，别指望它，直接在结果里筛：

```js
const AI = /AI|LLM|Claude|GPT|Gemini|generative|agent|diffusion/i;
Array.from(document.querySelectorAll('#siteTable .thing'))
  .map(t => ({ t: (t.querySelector('a.title') || {}).textContent?.trim() || '',
               f: (t.querySelector('.linkflairlabel') || {}).textContent || '',
               u: (t.querySelector('a.comments') || {}).href || '' }))
  .filter(x => AI.test(x.t)).slice(0, 15)
  .map(x => x.t.slice(0, 85) + ' | ' + x.f + ' | ' + x.u)
```

**怎么挑**：先看 flair——`Demo | Project | Workflow`、`Discussion`、`Postmortem`、`Research` 值得读，`Media`、`projects` 多是晒图。再看标题里有没有具体数字（周活、收入、token 花费、耗时）。纯提问帖和「我也来晒一个」直接跳过。

正文要判断质量时用 `read` 读那一帖，比列表靠谱。

### 第 7 步（可选）：YouTube 频道

`type: youtube` + `handle` 就能订阅任意频道，脚本自己把 handle 解析成 channelId：

```json
{"name": "AI and Games 视频", "type": "youtube", "handle": "@AIandGames",
 "lang": "en", "weight": 1, "filter": false}
```

换频道只改 `handle`，不用去翻 channelId。适合跟做 AI 游戏实验的创作者——这类人更新慢，但每期都是完整项目复盘。

### 第 8 步（可选）：仓库更新检查

awesome 列表和工具类仓库每天都在 push，但值得看的是「README 里又加了几条」。脚本按链接集合做差集，只在真的新增时才产出条目。

```bash
python scripts/radar.py watch           # 单独跑
python scripts/radar.py fetch --watch   # 抓取时顺带跑
```

监控清单在 `config/sources.json` 的 `watch` 数组，只写 `owner/repo`：

```json
"watch": [
  {"repo": "SubmitGame/awesome-ai-game-dev-tools"},
  {"repo": "Yuan-ManX/ai-game-devtools"}
]
```

- 第一次跑只建基线，不报更新
- 之后只在新增时产出「xxx 更新：新增 N 条」，摘要里带新增链接的域名
- 基线存在 `data/watch/<owner>__<repo>.json`，删掉就会重建
- 读的是 raw.githubusercontent.com 的 README，不走 API，不受 60 次/小时限制

## 维护

**加源**：编辑 `config/sources.json` 的 `sources` 数组。字段：

```json
{"name":"源名","type":"rss","url":"...","lang":"zh|en","weight":0-2,
 "filter":true,"need_game":true}
```

- `type`：`rss` / `gcores` / `hn` / `github` / `bili_popular` / `youtube`（用 `handle`，不用 url）
- `weight`：0 = 聚合站，1 = 行业媒体/HN，2 = 一手（GitHub、itch.io）
- `filter`：是否要求内容命中 AI 关键词
- `need_game`：综合类站点（GameLook、触乐、机核、HN）必须同时命中游戏词，否则会混进无关 AI 新闻
- `split_title`：标题形如「标题 - 媒体名」时，把媒体名从标题尾部剪掉
- `use_outlet`：用 feed 里的 `<source>` 当署名，而不是源名；同时清空摘要（Google 新闻的 description 就是标题本身，留着是噪音），并跳过已直连订阅的媒体

**已核实不可用的源，不要再加**：80.lv（返回拦截页）、Bluesky 公开搜索 API（403）、微博热搜（403）、36氪 feed（返回 HTML，不是 RSS）、dev.to AI 频道（几乎没游戏内容）、itch devlog（无有效 feed）、Medium 之外的大多数聚合站。

Reddit 的 curl 直连是 403，但 `old.reddit.com` 走浏览器可以读，见第 6 步——不要因为它「不可用」就跳过，这是经验类内容的主渠道。

**新增源的注意点**：
- `split_title: true` 用来处理 Google 新闻那种「标题 - 媒体名」的格式
- `use_outlet: true` 必须和 `split_title` 一起用，且只给聚合源开
- 综合类站点必须设 `need_game: true`，否则「AI 引擎」「AI 上线」这类词会把无关新闻带进来。中文查询尤其别单写「AI 引擎」——火山引擎、光引擎、搜索引擎都会进来，实测 42 条里大半是无关的

**清库重来**：删掉状态目录下的 `data/radar.db`，下次 fetch 会重新收集。`scores` 表也在这个库里，删掉等于清空趋势。

**重看已处理的内容**：`reviewed_at` 有值的才算处理过。想连评审过的也重看一遍，加 `--ignore-seen`。

**GitHub 限流**：Search API 未授权是 10 次/分钟，配了 10 个查询会刚好卡住。脚本按顺序取凭证：环境变量 `GITHUB_TOKEN` → 本机 `gh auth token`，取到就带 `Authorization`（限额 30 次/分钟），取不到就不带。查询级失败会打印、写进 `last_fetch.json` 的 `errors`，并在日报的「源健康」里显示为「部分查询失败」——不会再静默少抓。

**改完先跑测试**：

```bash
python tests/smoke.py
```

不联网，直接对函数做断言（评分、去重、分档、Google 解析、凭证、HTML 转义），覆盖的都是踩过的坑。加新逻辑时先在里面补一条断言。

**GameLook 必须用 http**，https 不通。
