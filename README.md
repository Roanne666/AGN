# AI 游戏雷达

自用的 AI 游戏开发资讯聚合工具。从一批数据源抓内容、去重，交给 agent 筛选打分，最后生成中文日报。

主板块只收和**做游戏**直接相关的内容，AI 玩游戏、给玩家装进现成游戏的 mod 都不收。

另有一个独立游戏板块，收独立游戏作品和它的做法，用来拓宽视野。判据和主板块完全不同，见 [references/独立游戏.md](references/独立游戏.md)。

## 运行方式

流程拆成脚本和 agent 两部分，以 Skill 形式组织（`SKILL.md` 是执行步骤，`references/` 放细则）：

- `scripts/radar.py` 负责抓取、去重和渲染，只用 Python 标准库，不调大模型 API。
- 筛选、打分和写摘要在 agent 会话里完成：脚本导出候选列表，agent 读完打分并写入 `scored.json`，再由脚本渲染成报告。

## 快速开始

需要 Python 3.9+（Windows 下如果 `python` 不可用，改用 `py -3`）。

第一次使用先看 [references/首次自检.md](references/首次自检.md)，部分浏览器渠道需要提前准备好登录态。

```bash
cd <skill_dir>
python scripts/radar.py paths            # 查看代码目录和产物目录
python scripts/radar.py fetch --days 7   # 抓取近 7 天内容，生成候选列表
# 这一步由 agent 读候选列表、打分并写入 data/scored.json
python scripts/radar.py render           # 渲染日报
python scripts/site.py                   # 生成站点入口 index.html + archive.html，供发布
```

交付时把 `out/` 发布成静态站点，发的是站点链接而不是本地路径。

## 命令说明

| 命令 | 说明 |
|---|---|
| `paths` | 打印代码目录和产物目录 |
| `fetch --days N` | 抓取近 N 天内容，输出 `candidates.jsonl` 和 `run.json` |
| `fetch --ignore-seen` | 忽略已评审记录，全量重抓（改了口径需要回溯重评时用） |
| `games fetch --days N` | 抓独立游戏候选，输出 `game_candidates.jsonl` 和 `games_run.json` |
| `games fetch --ignore-seen` | 独立游戏板块全量重抓 |
| `render` | 读取 `scored.json`，生成 `out/YYYY-MM-DD.md` 和 `.html` |
| `render --must N --mid N` | 调整必看 / 分类门槛（默认 7 / 5，满分 11） |
| `render --no-html` | 只输出 Markdown |
| `render --games-top N` | 独立游戏每期最多几条（默认 5） |
| `render --allow-event-dup` | 跨期重复也照发（默认拦截并以非零码退出） |
| `events` | 列出已发过的事件指纹（`event_key`），打分前必跑；`--missing` 只看没写的，`--apply` 给存量回填 |
| `scripts/site.py` | 把 `out/` 整理成可发布站点：`index.html`（最新一期）+ `archive.html`（往期索引，每期带要点）+ 每期页面左侧栏的往期列表；外观复用报告模板 |
| `search "关键词"` | 查历史资料库，支持 `--source`、`--topic`、`--tier`、`--since`、`--limit`、`--all` |
| `trend --last N` | 看最近 N 期的评分趋势 |

## 目录结构

```
SKILL.md                    agent 执行流程（8 步 + 硬规则）
config/sources.json         主板块 19 个抓取源配置
config/game_sources.json    独立游戏板块 3 个抓取源
scripts/radar.py            抓取、去重、渲染、资料库查询
templates/report.html       日报 HTML 模板（内联 CSS/JS，可离线打开）
tests/smoke.py              离线冒烟测试
references/
  首次自检.md               首次使用前的环境和账号检查项
  选题边界.md               收录与排除标准
  评分与产出.md             打分规则、scored.json 格式和交付方式
  信源.md                   加源、改配置和排查抓取失败
  浏览器渠道.md             10 个过浏览器的渠道清单和取法（每期必跑）
  独立游戏.md               独立游戏板块的收录标准、w/o/n 评分和去重
  资料库.md                 search / trend 用法和库里存的内容
```

## 产物与去重

代码留在仓库里，运行产物默认写到用户目录（Windows 下为 `%LOCALAPPDATA%\ai-game-radar`，可用环境变量 `AGN_HOME` 覆盖），`data/` 和 `out/` 都在 `.gitignore` 里：

```
data/radar.db          SQLite 数据库（存去重状态和历史资料）
data/candidates.jsonl  本次抓取的候选条目
data/run.json          本次抓取统计
data/scored.json       agent 输出的打分结果
data/game_candidates.jsonl  独立游戏板块的候选
data/games_run.json         独立游戏板块的抓取统计
data/games_scored.json      独立游戏板块的打分结果
out/YYYY-MM-DD.md      Markdown 日报
out/YYYY-MM-DD.html    单文件 HTML 日报
```

去重只认 `data/radar.db`，和 `out/` 里的报告文件无关：

- 只有写入了 `reviewed_at` 的条目才算已评审。抓取时不直接落库标记已读，防止会话中途中断导致内容漏掉。
- 评审过但被过滤掉的条目（如 `r = 0` 或重复通稿）也会记下来，不会反复出现。
- 删掉旧日报不影响去重；确实要重新抓历史条目时，加 `--ignore-seen`。

## 数据源

脚本直接抓取的有 19 个源：`rss` ×13、`github` ×2，`youtube`、`gcores`、`hn`、`bili_popular` 各 1 个。`weight` 决定能不能进必看：

- `2`：一手信源（GitHub、itch.io）
- `1`：行业媒体与 HN
- `0`：聚合站，只用来交叉验证和发现线索

独立游戏板块另有 3 个源（itch.io ×2、indienova），配在 `config/game_sources.json`，走 `games fetch`。

另外有 10 个渠道要走浏览器采集：主板块 8 个（Reddit ×2、B站 ×4、小红书、抖音），独立游戏板块 2 个（`r/indiegaming`、抖音 / B站「独立游戏」）。清单和取法见 [references/浏览器渠道.md](references/浏览器渠道.md)。YouTube 已在脚本源里，`fetch` 会自动跑。

## 测试

```bash
python tests/smoke.py
```

纯离线测试，覆盖评分、分档、去重、老库迁移、资料库查询、HTML 转义和目录分离，另外会校验仓库里的两份源配置能不能解析、`type` 是不是已知抓取器，改完代码先跑一遍。
