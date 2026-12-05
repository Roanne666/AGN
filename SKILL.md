---
name: ai-game-radar
description: 采集国内外 AI × 游戏开发资讯，按相关性/可操作性/新颖度打分，产出中文技术雷达日报。当用户说「跑一下 AI 游戏雷达」「今天 AI 游戏有什么新东西」「AI 游戏情报」「AI 游戏日报」，或想跟踪 AI 做游戏领域的新工具、开源项目、商业案例时使用。
metadata:
  version: 1.11.0
  short-description: AI × 游戏开发日报
---

# AI 游戏雷达

个人用的 AI × 游戏开发情报工具：抓一批源、去重、由你打分，产出中文日报。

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

### 1. 抓取

```bash
python scripts/radar.py fetch --days 7
```

打印每个源「抓到 / 候选」的条数，写出 `data/candidates.jsonl` 与 `data/run.json`。报告头部要用的数字（本次抓到、候选、入选）`render` 会从 `run.json` 读，你不用记。

跨次去重靠 `data/radar.db`：**只有评审过（`reviewed_at` 非空）的条目才算看过**，抓取时就落库去重会让「抓了但会话中断没出报」的条目永久消失。判过但没进报告的条目（包括按选题边界丢掉的）同样算评审过，不会天天回来重打一遍分。所以窗口大小由 `--days` 和库里已有记录共同决定。要全量重抓（比如口径变了要回溯重评）加 `--ignore-seen`。删掉旧报告不影响去重。

GitHub 仓库是例外：star 涨到上次评审时的 5 倍且至少涨 200，会重新进候选被重评。`id` 只算 URL，不处理的话每个仓库只能看到一次。阈值在 `radar.py` 的 `STAR_GROWTH` / `STAR_MIN_GAIN`。

`--days` 保持 7，不要因为「每天跑」就改小——窗口够大才能兜住源延迟和跨天发布，Reddit 周榜、B站常青教程、带数据的复盘都不是「昨天」发的。

### 2. 浏览器渠道（必跑，不能跳）

按 [references/浏览器渠道.md](references/浏览器渠道.md) 的「每期必跑清单」逐个跑完，一个都不能跳。抓到的条目按该文件的手写条目规则并进 `data/scored.json`。

跑不到的（登录态失效、页面改版、被拦、账号没关注相关博主）当场记下来，交付时逐条说明是哪个渠道、什么原因——**不允许静默跳过，也不允许用「这期没什么内容」当理由不跑**。抓到 0 条是合法结果，但必须是真的跑过了。

### 3. 读候选

用 Read 读 `data/candidates.jsonl`，每行一个 JSON：`{"id","title","url","source","lang","weight","published","excerpt"}`。

### 4. 过滤、打分，写 `data/scored.json`

先按 [references/选题边界.md](references/选题边界.md) 判收不收，再按 [references/评分与产出.md](references/评分与产出.md) 打分、写 `summary` / `why` / `title_zh`，最后写 `overview` 三句。

### 5. 渲染并交付

```bash
python scripts/radar.py render
```

生成 `out/YYYY-MM-DD.md` 和同名 `.html`。**把 HTML 报告的可点击链接发给用户**，写成 `[AI 游戏雷达 YYYY-MM-DD](file:///<绝对路径>/out/YYYY-MM-DD.html)`——不要只说「已生成」或只贴裸路径。

每天都是独立一期，跨天跑直接出新报告。同一天内已经发过又跑了一次，才在原 `scored.json` 上追加新条目再 `render`，交付时只报这次多出来的条目，不重发全文。

交付时必须在链接后面附一段**渠道覆盖**：脚本源几个、浏览器渠道各自跑了什么 / 进了几条、哪些没跑到及原因。这段是自检清单，缺了就等于没跑完。

### 6. 收尾：关掉本次开的标签页

第 2 步 `open` 出去的标签页跑完必须关掉，让浏览器回到跑之前的样子。先 `tabs` 列出全部标签页，**只关 `owner` 为 `cindy` 的**——`owner` 是 `user` 的页签一律不动，那是你自己的窗口。全部关完再 `tabs` 确认一次。

跑之前就已经开着、本次复用过的 `owner: cindy` 页签（`open` 时 `sameSiteTabs` 提示的那种）同样要关。点击条目链接产生的衍生页（Reddit 帖子、B站专栏正文）也一并关掉。

## 硬规则

- **首次使用先自检**：自检没过完不要开抓；账号和权限问题必须和用户处理完才能开始，不许自己绕过（不切后端、不装依赖、不代登录）。
- **每期所有渠道都要跑**：脚本源 + 浏览器渠道清单里的每一条。跑不到要说明原因，不许静默跳过。
- **收尾必须关标签页**：只关 `owner: cindy` 的，不碰 `owner: user` 的。交付消息发出前做完，别让浏览器留一堆 Reddit / B站 页签。
- 只收「帮你做游戏」的内容。AI 玩游戏、装进现成游戏给玩家用的 mod 一律不收。
- 每条都要能点开原文；Google 新闻的长跳转链照发，不要为了好看省掉。
- 口径变了（选题边界、评分标准）要回溯重审 `scored.json` 里已评的条目，不能只并增量。
- 源抓取失败会出现在报告末尾的「源健康」，看到就告诉用户哪条源挂了，不要自己改解析逻辑。

## 什么时候读哪个 reference

- 首次使用、环境或账号权限有问题 → [references/首次自检.md](references/首次自检.md)
- 判断一条内容该不该收 → [references/选题边界.md](references/选题边界.md)
- 打分、写 `scored.json`、交付报告 → [references/评分与产出.md](references/评分与产出.md)
- 加源、改 `config/sources.json`、排查抓取失败 → [references/信源.md](references/信源.md)
- 第 2 步跑浏览器渠道（Reddit ×2 / B站 ×4 / 小红书 / 抖音）→ [references/浏览器渠道.md](references/浏览器渠道.md)，每期必读
- 查以前收过的内容、找某个主题的旧条目 → [references/资料库.md](references/资料库.md)

改完代码先跑 `python tests/smoke.py`。
