# AI 游戏雷达

个人用的 AI × 游戏开发情报工具：抓一批源、去重、由 agent 打分，产出中文日报。

只收**帮你做游戏**的内容——AI 玩游戏、装进现成游戏给玩家用的 mod 一律不收。

## 它怎么工作

分两半：

- **脚本**（`scripts/radar.py`）只管抓取和渲染，纯标准库、零第三方依赖、不调 LLM API
- **打分和写摘要**由 agent 在会话里完成——脚本产出候选列表，agent 读、判分、写 `scored.json`，脚本再渲染成报告

所以这个仓库是一个 **Skill**：`SKILL.md` 是给 agent 的执行流程，`references/` 是按需读的细则。

## 快速开始

```bash
cd <skill_dir>
python scripts/radar.py paths            # 看代码和产物目录在哪
python scripts/radar.py fetch --days 7   # 抓取，产出候选列表
# agent 读候选、打分、写 data/scored.json
python scripts/radar.py render           # 渲染日报
```

需要 Python 3.9+。Windows 上用 `python`，不可用时改 `py -3`。

**第一次用先看 [references/首次自检.md](references/首次自检.md)**——浏览器渠道要登录态，缺了得先处理。

## 命令

| 命令 | 作用 |
|---|---|
| `paths` | 打印代码目录和产物目录 |
| `fetch --days N` | 抓取近 N 天，产出 `candidates.jsonl` 和 `run.json` |
| `fetch --ignore-seen` | 忽略库里已评审的记录，全量重抓（口径变了要回溯重评时用） |
| `render` | 读 `scored.json` 出 `out/YYYY-MM-DD.md` + `.html` |
| `render --must N --mid N` | 改必看 / 分类门槛（默认 7 / 5，满分 11） |
| `render --no-html` | 只出 Markdown |
| `search "关键词"` | 查资料库，可加 `--source` `--topic` `--tier` `--since` `--limit` `--all` |
| `trend --last N` | 看最近 N 期的评分趋势 |

## 目录

```
SKILL.md                    给 agent 的执行流程（7 步 + 硬规则）
config/sources.json         19 个抓取源 + GitHub 凭证约定
scripts/radar.py            抓取、去重、渲染、资料库查询
templates/report.html       日报 HTML 模板（内联 CSS + JS，可离线打开）
tests/smoke.py              冒烟测试，不联网
references/
  首次自检.md               首次使用要查的环境和账号权限
  选题边界.md               一条内容该不该收
  评分与产出.md             三个分怎么打、scored.json 怎么写、怎么交付
  信源.md                   加源、改配置、排查抓取失败
  浏览器渠道.md             9 个渠道的清单和取法，每期必跑
  资料库.md                 search / trend 用法，库里存了什么
```

## 产物在哪

代码在这个仓库，产物在用户目录（Windows 是 `%LOCALAPPDATA%\ai-game-radar`，可用 `AGN_HOME` 覆盖）：

```
data/radar.db          去重账本兼资料库（sqlite）
data/candidates.jsonl  本次抓取的候选
data/run.json          本次抓取统计
data/scored.json       agent 的打分结果
out/YYYY-MM-DD.md      日报
out/YYYY-MM-DD.html    日报（单文件自包含）
```

`data/` 和 `out/` 都在 `.gitignore` 里，不进版本控制。

## 去重靠库，不靠报告

`data/radar.db` 是唯一的账本。**只有评审过（`reviewed_at` 非空）的条目才算看过**：

- 抓取时就落库去重会让「抓了但会话中断没出报」的条目永久消失，所以以 `render` 时写的 `reviewed_at` 为准
- 判过但没进报告的条目（`r = 0` 丢掉的、重复通稿）同样算评审过，不会天天回来重打一遍分
- 删掉 `out/` 下的旧报告不影响去重——报告只是渲染产物

要全量重抓加 `--ignore-seen`。

## 数据源

19 个脚本源：`rss` ×13、`github` ×2、`youtube`、`gcores`、`hn`、`bili_popular` 各 1。

`weight` 决定能不能进必看：2 = 一手（GitHub、itch.io），1 = 行业媒体与 HN，0 = 聚合站（只用来交叉验证和发现）。

另有 9 个渠道要过浏览器（Reddit ×2、B站 ×4、小红书、抖音、YouTube），`fetch` 抓不到——YouTube 除外，它已在脚本源里。清单和取法见 [references/浏览器渠道.md](references/浏览器渠道.md)。

## 改代码

```bash
python tests/smoke.py
```

不联网，直接对函数做断言（评分、分档、去重、老库迁移、资料库查询、HTML 转义、目录分离）。改完先跑它。
