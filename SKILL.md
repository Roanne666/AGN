---
name: ai-game-radar
description: 采集国内外 AI × 游戏开发资讯与独立游戏作品，按相关性/可操作性/新颖度打分，产出中文技术雷达日报。当用户说「跑一下 AI 游戏雷达」「今天 AI 游戏有什么新东西」「AI 游戏情报」「AI 游戏日报」，或想跟踪 AI 做游戏领域的新工具、开源项目、商业案例时使用。
metadata:
  version: 1.12.0
  short-description: AI 游戏开发与独立游戏日报
---

# AI 游戏雷达

个人用的 AI × 游戏开发情报工具：抓一批源、去重、由你打分，产出中文日报。

报告分两块：**主板块**收 AI 做游戏的方法和工具，**独立游戏板块**收独立游戏作品和它的做法（口径见 [references/独立游戏.md](references/独立游戏.md)）。两块口径独立，源配置和选题边界互不改动，只在出报告时并进同一份 HTML。

**设计前提**：不调 LLM API——打分和写摘要由你在会话里完成，脚本只管抓取与渲染，纯标准库。**有状态**：抓到的条目和每次评分都进 `data/radar.db`，它既是去重账本也是资料库。

**每天跑，出本期报告**：抓取窗口固定 `--days 7`，库里评审过的条目会被剔掉，所以第一次跑候选多（7 天存量），后面每天少一些。报告写的是「这一期有什么」，不去区分新增还是存量——库里剔掉多少是内部机制，不用写进报告。

## 环境

Python 3.9+，零第三方依赖。所有命令在 skill 目录下执行：

```bash
cd <skill_dir>            # 例如 ~/.agents/skills/ai-game-radar
python scripts/radar.py fetch --days 7
```

Windows 上用 `python`；`python` 不可用时改用 `py -3`。

代码在 skill 目录，产物在用户目录（Windows 即 `%LOCALAPPDATA%\ai-game-radar`，可用 `AGN_HOME` 覆盖）。下面说的 `data/...`、`out/...` 都指产物目录下的路径，不确定在哪就跑 `python scripts/radar.py paths`。

## 执行流程

### 0. 首次使用先自检

**产物目录里还没有 `data/radar.db` 就是首次使用**（跑过一期就会建库）。第一次跑之前先按 [references/首次自检.md](references/首次自检.md) 逐项查完，不能直接开抓。

自检查的是环境和账号权限：Python 版本、产物目录能不能写、脚本是否完好、GitHub 凭证、浏览器后端是否连上、B站 / 小红书 / Reddit 的登录态。

**发现账号或权限问题就停下来告诉用户，等用户处理完再开始**——登录、授权、装浏览器后端这类事只有用户能做，你替不了，也不许绕过：不要自己切浏览器后端、不要自己装依赖、不要自己登录、不要因为某个渠道没权限就跳过它然后声称跑完了。

环境本身没问题（Python 版本对、目录可写、测试通过）就直接往下走，不用逐项汇报。

### 1. 抓取主板块

```bash
python scripts/radar.py fetch --days 7
```

打印每个源「抓到 / 候选」的条数，写出 `data/candidates.jsonl` 与 `data/run.json`。报告头部要用的数字（本次抓到、候选、入选）`render` 会从 `run.json` 读，你不用记。

跨次去重靠 `data/radar.db`：**只有评审过（`reviewed_at` 非空）的条目才算看过**，抓取时就落库去重会让「抓了但会话中断没出报」的条目永久消失。判过但没进报告的条目（包括按选题边界丢掉的）同样算评审过，不会天天回来重打一遍分。所以窗口大小由 `--days` 和库里已有记录共同决定。要全量重抓（比如口径变了要回溯重评）加 `--ignore-seen`。删掉旧报告不影响去重。

GitHub 仓库是例外：star 涨到上次评审时的 5 倍且至少涨 200，会重新进候选被重评。`id` 只算 URL，不处理的话每个仓库只能看到一次。阈值在 `radar.py` 的 `STAR_GROWTH` / `STAR_MIN_GAIN`。

**`id` 和标题只挡得住「同一条链接」，挡不住「同一件事」。** 同一件事换家媒体报道就是两个 id、两个标题，`fetch` 的去重全部失效；浏览器渠道的条目是手写进 `scored.json` 的，压根不经过 `fetch`，同一个 Reddit 帖子能每期都出现。所以每条还要写 `event_key`（事件指纹），`render` 会按它跨期拦截——见第 5 步。

`--days` 保持 7，不要因为「每天跑」就改小——窗口够大才能兜住源延迟和跨天发布，Reddit 周榜、B站常青教程、带数据的复盘都不是「昨天」发的。

### 2. 抓取独立游戏板块

```bash
python scripts/radar.py games fetch --days 7
```

写出 `data/game_candidates.jsonl` 与 `data/games_run.json`。这个板块**不套 AI 关键词过滤**，抓到的就是游戏和独立游戏社区的文章——收不收靠 [references/独立游戏.md](references/独立游戏.md) 判，不靠源配置。

读 `data/game_candidates.jsonl`（每行 `{"id","title","url","developer","source","published","price","platforms","excerpt"}`），按该文件打分，写 `data/games_scored.json`。**每期约 5 条**（`render --games-top` 可调），够格的只有 3 条就写 3 条，不要凑数。

这个板块的浏览器渠道（Reddit `r/indiegaming`、抖音 / B站「独立游戏」）**在第 3 步和主板块的渠道一起跑**，取到的条目手写进 `games_scored.json`，**不要写进 `scored.json`**。

两块是两套口径：主板块的 `config/sources.json` 和 [references/选题边界.md](references/选题边界.md) 一行都不改，游戏条目也不进 `items` 表——否则主板块的评分和 AI 主题过滤会被游戏条目污染。

### 3. 浏览器渠道（必跑，不能跳）

按 [references/浏览器渠道.md](references/浏览器渠道.md) 的「每期必跑清单」逐个跑完，一个都不能跳。抓到的条目按该文件的手写条目规则并进 `data/scored.json`。

跑不到的（登录态失效、页面改版、被拦、账号没关注相关博主）当场记下来，交付时逐条说明是哪个渠道、什么原因——**不允许静默跳过，也不允许用「这期没什么内容」当理由不跑**。抓到 0 条是合法结果，但必须是真的跑过了。

### 4. 读候选

用 Read 读 `data/candidates.jsonl`，每行一个 JSON：`{"id","title","url","source","lang","weight","published","excerpt"}`。

### 5. 过滤、打分，写 `data/scored.json`

**先跑一遍事件指纹清单**，才知道已发过的事件用的是什么 key：

```bash
python scripts/radar.py events --limit 80
```

再按 [references/选题边界.md](references/选题边界.md) 判收不收，按 [references/评分与产出.md](references/评分与产出.md) 打分、写 `summary` / `why` / `title_zh`，**每条都要写 `event_key`**，最后写 `overview` 三句。

`event_key` 写事件本身的短横线小写指纹，粒度是「一件事」而不是「一篇报道」：`google-pillowfort`、`valve-next-fest-cancel`、`slotbound-sales`。**同一件事在库里已经有 key 就必须沿用同一个**——`pillowfort` 和 `google-pillowfort` 会被当成两件事，去重就漏了。key 只在跨期去重时用，不进报告。

`render` 会拦下三类重复并以非零码退出（不写文件、不改库）：库里更早一期已有同 `event_key` 的条目、同一个 `id` 更早发过、同期两条共用一个 key。确实要重报的后续进展（比如内测 → 正式发布），给那条写 `"event_repeat": "重报理由"` 放行。

### 6. 渲染并交付

```bash
python scripts/radar.py render
python scripts/site.py
```

`render` 生成 `out/YYYY-MM-DD.md` 和同名 `.html`。`site.py` 再把 `out/` 整理成可发布站点：

- `index.html` 是最新一期副本，根链接打开就是本期。
- `archive.html` 是往期索引，**每期下面都带它自己的「本期要点」**（从同一天的 Markdown 提取，早期报告的「本周判断」也认），扫一眼就知道哪期值得点开。
- 每期页面**左侧栏**多一组「往期」：日期 + 入选条数，当前期高亮，点一下直接跳到任意一期，末尾是「全部往期 →」。

外观全部复用报告模板：往期列表用模板已有的 `.rail` / `.nav` 类，颜色走模板的 CSS 变量，往期页直接拿 `templates/report.html` 填占位符生成——深浅色、字体、hover 状态、主题切换按钮都和报告一致，不要另起悬浮胶囊那类自造 UI。窄屏（≤1040px）侧栏会折叠，顶栏会补一个往期图标按钮。

导航是就地注入到每期 HTML 的，带起止注释、重复跑只替换不叠加，所以发布目录始终是 `out/` 本身——换目录会变成另一个应用、另一个链接。

**交付要发可分享的链接，不是本地路径**：把 `out/` 目录发布成站点（静态站点，`index.html` 自动作为入口），把发布返回的 `shareLink` 发给用户，写成 `[AI 游戏雷达 YYYY-MM-DD](<shareLink>)`。不要只说「已生成」，也不要贴 `file:///` 本地路径或裸目录路径——那种链接别人点不开，等于没交付。

- 首次发布直接发；该目录已有线上链接时属于**覆盖**，链接不变、内容换新。发布被提示需要确认时，把提示转述给用户、停下来等确认，不要靠改参数硬发。
- 发布失败就退回 `file:///` 本地链接并明说「这期没发出去，只有本地文件」，**不要把本地路径包装成可分享链接**。
- 发布目录只有 `out/`，`data/`（含 `scored.json`、`radar.db`、候选文件）不在里面，不会被传出去。
- 换发布通道（云托管、网盘、腾讯文档之类）时注意：**上传到资料库是私有的，不产生分享链接**，别拿它当交付通道。

每天都是独立一期，跨天跑直接出新报告。同一天内已经发过又跑了一次，才在原 `scored.json` 上追加新条目再 `render`，交付时只报这次多出来的条目，不重发全文。

交付时必须在链接后面附一段**渠道覆盖**：脚本源几个、浏览器渠道各自跑了什么 / 进了几条、哪些没跑到及原因。这段是自检清单，缺了就等于没跑完。

### 7. 收尾：关掉本次开的标签页

本次 `open` 出去的标签页跑完必须关掉，让浏览器回到跑之前的样子——第 3 步的浏览器渠道和第 0 步自检开的都算。先 `tabs` 列出全部标签页，**只关 `owner` 为 `cindy` 的**——`owner` 是 `user` 的页签一律不动，那是你自己的窗口。全部关完再 `tabs` 确认一次。

跑之前就已经开着、本次复用过的 `owner: cindy` 页签（`open` 时 `sameSiteTabs` 提示的那种）同样要关。点击条目链接产生的衍生页（Reddit 帖子、B站专栏正文）也一并关掉。

## 硬规则

- **首次使用先自检**：自检没过完不要开抓；账号和权限问题必须和用户处理完才能开始，不许自己绕过（不切后端、不装依赖、不代登录）。
- **每期所有渠道都要跑**：脚本源 + 浏览器渠道清单里的每一条。跑不到要说明原因，不许静默跳过。
- **收尾必须关标签页**：只关 `owner: cindy` 的，不碰 `owner: user` 的。交付消息发出前做完，别让浏览器留一堆 Reddit / B站 页签。
- **主板块**只收「帮你做游戏」的内容。AI 玩游戏、装进现成游戏给玩家用的 mod 一律不收。独立游戏板块是唯一的例外，口径见 [references/独立游戏.md](references/独立游戏.md)。
- **独立游戏板块口径独立**：不改主板块的 `sources.json` 和选题边界，游戏条目不写进 `scored.json`、不进 `items` 表。Game jam 作品不收（完成度太低）。
- **交付必须给可分享链接**：发出去的是发布后的站点链接，不是 `file:///` 本地路径。链接后面附渠道覆盖说明，缺这段等于没跑完。
- 每条都要能点开原文；Google 新闻的长跳转链照发，不要为了好看省掉。
- **`scored.json` / `games_scored.json` 里每条都要有 `event_key`**，缺了 `render` 会直接报错。写之前先跑 `radar.py events` 看已发过的事件用的什么 key，同一件事必须沿用同一个 key。
- 口径变了（选题边界、评分标准）要回溯重审 `scored.json` 里已评的条目，不能只并增量。
- 源抓取失败会出现在报告末尾的「源健康」，看到就告诉用户哪条源挂了，不要自己改解析逻辑。

## 什么时候读哪个 reference

- 首次使用、环境或账号权限有问题 → [references/首次自检.md](references/首次自检.md)
- 判断一条内容该不该收 → [references/选题边界.md](references/选题边界.md)
- 打分、写 `scored.json`、交付报告 → [references/评分与产出.md](references/评分与产出.md)
- 加源、改 `config/sources.json` 或 `config/game_sources.json`、排查抓取失败 → [references/信源.md](references/信源.md)
- 第 3 步跑浏览器渠道（Reddit ×2 / B站 ×4 / 小红书 / 抖音 + 独立游戏 ×2）→ [references/浏览器渠道.md](references/浏览器渠道.md)，每期必读
- 判独立游戏收不收、打 `w` / `o` / `n` 分 → [references/独立游戏.md](references/独立游戏.md)
- 查以前收过的内容、找某个主题的旧条目 → [references/资料库.md](references/资料库.md)

改完代码先跑 `python tests/smoke.py`。
