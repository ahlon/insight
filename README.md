# insight —— 个人收藏 AI 总结与兴趣洞察 CLI

`insight` 是一个独立运行的命令行工具，基于**同一时间周期内的多源个人记录**生成 **日度 / 周度 / 月度 / 年度** AI 洞察报告（Markdown + HTML 双格式），并可自动同步到语雀知识库对应的年份 / 月份目录下。

支持的数据来源（默认全部开启，可单独开关或指定路径）：

1. **外部收藏**：今日头条、知乎、小红书、B站（本地 JSON 数据文件）；
2. **个人笔记**：`notea`（语雀小记）本地 SQLite 数据库（只读）；
3. **滴答清单任务**：通过 `dida-cli`（命令行 `--json` 输出）或滴答官方远程 MCP（`https://mcp.dida365.com`）实时读取云端任务（直连云端无需等客户端同步），区分已完成与待办任务；同时保留本地 CoreData SQLite 只读兜底；
4. **AI 对话记录（豆包）**：本地按日快照目录 `<workdir>/data/doubao/YYYY-MM-DD.json`，通过 `insight import-chats` 导入或刷新；
5. **AI 对话记录（WorkBuddy）**：本地 `~/.workbuddy/projects/*/*.jsonl` 原始会话日志（只读，自动增量索引缓存）。

所有开启的数据源在同一周期内合并统计、合并送 AI 分析（上一周期基线也同步合并），形成「外部收藏输入 → AI 对话探讨 → 小记笔记沉淀 → 滴答任务行动」的完整观察视角。报告包含：

- **核心兴趣主题聚类**：主题概括、兴趣信号、来源分布，附真实收藏标题与链接；
- **兴趣迁移与环比变化**：与昨日 / 上周 / 上月 / 去年基线对比（新出现 / 升温 / 持续 / 降温）；
- **跨来源交叉信号**：同一兴趣在多个来源同时出现、或外部收藏 / AI 对话 / 小记笔记 / 滴答行动相互呼应或断层的信号；
- **值得重读的精选收藏、可执行行动清单、兴趣画像标签**；
- **本地精确统计底稿**：渠道、类型、时段、活跃天数、作者 Top 榜——所有统计数字均由本地 Python 精确计算，不依赖模型估算。

---

## 目录

- [环境与安装](#环境与安装)
- [数据来源与目录约定](#数据来源与目录约定)
- [快速开始与命令参数](#快速开始与命令参数)
- [交互式菜单](#交互式菜单)
- [AI 模型通道与切换](#ai-模型通道与切换)
- [任务完成后的系统通知](#任务完成后的系统通知)
- [知识库同步规则（语雀）](#知识库同步规则语雀)
- [配置文件说明](#配置文件说明)
- [常见问题与定时任务](#常见问题与定时任务)

---

## 环境与安装

### 运行环境
- **Python >= 3.10**，**仅使用 Python 标准库，无需安装任何第三方依赖**（不需要 `.venv`）。
- 选择本地模型 CLI 通道时需本机已安装并登录对应命令行工具（见 [AI 模型通道与切换](#ai-模型通道与切换)）。

### 运行方式

```bash
# 方式 1：直接用 Python 运行项目内的 insight.py
python3 /path/to/insight-tool/insight.py --help

# 方式 2：软链到 PATH 中的目录（例如 ~/.local/bin），之后直接敲 insight
mkdir -p ~/.local/bin
ln -sf /path/to/insight-tool/insight.py ~/.local/bin/insight
chmod +x /path/to/insight-tool/insight.py

# 若软链后找不到命令，请确认 ~/.local/bin 已在 PATH 中：
export PATH="$HOME/.local/bin:$PATH"
insight --help
```

---

## 数据来源与目录约定

`insight` 只负责**读取本地收藏数据并生成洞察**，数据目录通过 `config.json` 的 `data_dir`（或命令行 `--data-dir`）指定。

### 支持的目录布局
工具会在 `data_dir` 下按以下顺序查找每个平台的 JSON 文件（命中任一即可）：

1. `<data_dir>/<平台>/favorites.json`
2. `<data_dir>/data/<平台>/favorites.json`
3. `<data_dir>/<平台>.json`
4. 仅头条额外兼容：`<data_dir>/favorites.json` 或 `<data_dir>/data/favorites.json`

平台目录名为：`toutiao`（头条）、`zhihu`（知乎）、`xiaohongshu`（小红书）、`bilibili`（B站）。

### 记录字段格式
JSON 文件可以是记录数组，也可以是 `{"items": [...]}` 结构。每条记录支持的字段（紧凑字段名）：

| 字段 | 含义 | 说明 |
| --- | --- | --- |
| `id` | 条目 ID | 字符串或数字 |
| `at` | 收藏时间戳 | Unix 秒（按本地时区换算为日期/周/月/年；无 `at` 的记录不参与分析） |
| `t` | 标题 | 字符串 |
| `au` | 作者 | 字符串 |
| `ab` | 摘要 / 正文摘录 | 字符串，模型精读时会参考 |
| `kind` | 类型 | `"文章"` / `"视频"` / `"图文"`（缺省时按 `ct` 推断） |
| `ct` | 原始类型码 | 可选，`60` 视为文章，`0/49` 视为视频 |
| `u` | 原文链接 | 头条记录缺省 `u` 时按 `id` 与类型自动拼出头条链接 |

### 语雀小记 / 笔记数据源（可选，默认开启）

除了外部平台的收藏内容，`insight` 还支持把**同一时间周期内你本人写下的语雀小记笔记**一起纳入洞察，用来对照「外部输入（收藏）」与「主动思考（笔记）」：

- **数据文件**：读取 `notea`（语雀小记工具）维护的本地 SQLite 数据库 `notea.db` 中的 `notes` 表（字段 `id`、`created_at`、`updated_at`、`content` 等），**始终以只读模式（`mode=ro`）打开，绝不修改数据库**。
- **路径解析顺序**：命令行 `--notes-db` > 配置文件 `notes_db` > 环境变量 `NOTEA_HOME`（或兼容的 `YUQUE_NOTES_HOME`，取其下 `data/notea.db`）> 默认 `~/.notea/data/notea.db`。
- **时间口径**：默认按 `created_at`（创建时间）归入日 / 周 / 月 / 年周期，与收藏的 `at` 时间戳口径完全一致（UTC ISO 时间自动转本地时区秒级时间戳）；也可配置 `notes_time_field: "updated_at"` 按最后更新时间归属。
- **内容清洗**：直接解析语雀 Lake HTML，展开书签 / 链接卡片（提取标题与 URL）、代码块卡片（提取代码文本）与图片占位标记，去标签与 HTML 转义；首行前 48 字作为条目标题，全文纯文本作为摘要（`ab`），作者统一记为「我」，链接指向语雀小记页。纯空白小记自动忽略。
- **统计与报告呈现**：合并后在「渠道构成」中作为独立渠道 **`小记`** 统计，在「内容类型」中作为 **`笔记`** 统计；AI 提示词明确区分「外部平台收藏」与「本人小记笔记」，并重点分析两者的内外呼应关系。`PROMPT_VERSION` 为 `insight-v3`，纳入笔记后缓存指纹自动更新，不会误用旧的纯收藏缓存。
- **优雅降级与开关**：若未找到 `notea.db`（例如在未安装小记工具的机器上运行），仅打印一行提示并继续分析其他来源，不报错中断；可用 `--no-notes` 单次关闭笔记来源，或用 `insight config --include-notes false` 持久关闭。

```bash
insight --daily --date today                         # 今天多源记录一起分析（默认）
insight --weekly --prev --no-notes                   # 本次不纳入笔记
insight --monthly --notes-db /path/to/notea.db       # 单次指定笔记 SQLite 文件路径
insight config --include-notes true                  # 持久开启/关闭默认纳入笔记
insight config --notes-time-field updated_at         # 改为按「最后更新时间」归入周期（created_at / updated_at）
insight config --notes-db /path/to/notea.db          # 持久设置数据库路径（传 "" 恢复自动定位）
```

### 滴答清单任务数据源（可选，默认开启）

把你在**同一时间周期内完成或创建的滴答清单任务**与收藏、笔记一起纳入洞察，用来观察「看过的信息有没有真正转化为行动」。默认**直连滴答云端接口**（不依赖 Mac 客户端本地同步，手机/电脑完成的最新任务都能立即读到）：

- **三种读取通道（`dida_source`）**：

| `dida_source` 取值 | 读取方式与顺序 |
| --- | --- |
| `cli`（默认） | 优先调用 **`dida-cli`** 子命令（`task completed --json`、`project list --json`、`task filter --status 0 --json`）→ 失败自动改用**官方远程 MCP** → 再失败回退**本地 CoreData SQLite** |
| `mcp` | 优先直连**官方远程 MCP**（纯 Python 标准库 HTTP 调用 `https://mcp.dida365.com`，无需启动 Node 子进程）→ 失败回退 `dida-cli` → 再回退本地 SQLite |
| `auto` | 按 MCP → `dida-cli` → 本地 SQLite 的顺序自动尝试最快可用通道 |
| `local` | 完全离线模式：只读读取本地 CoreData SQLite（`mode=ro`，绝不修改数据库），不发起任何网络请求 |

- **凭证来源（两通道共用）**：自动读取 `dida-cli` 登录后写入的 `~/.config/dida-cli/config.json` 中的 `access_token`；也可通过环境变量 `DIDA_TOKEN`（或 `DIDA_ACCESS_TOKEN`）传入，或在 `config.json` 配置 `dida_token`（建议仅放私有本地配置，勿提交公开仓库）。token 仅在内存中作为请求头发送，绝不打印日志。若尚未登录，可运行 `dida auth` 走 OAuth 登录，或在滴答网页版「头像 → 设置 → 账户与安全 → API 口令」获取口令写入配置。`dida-cli` 可通过 `npm install -g @suibiji/dida-cli` 安装。
- **`dida-cli` 自动定位**：依次检查 `--dida-cli` / `dida_cli_bin` 指定路径、`PATH` 中的 `dida-cli` / `dida`、nvm 安装目录 `~/.nvm/versions/node/*/bin/dida-cli` 以及 `/usr/local/bin`、`/opt/homebrew/bin` 等常见位置。调用子进程时自动把该 `bin` 目录（含同版本的 `node`）前置到子进程 `PATH`，即使你的 shell 默认 PATH 没配 nvm 也能正常运行。
- **MCP 调用细节**：走标准 Streamable HTTP JSON-RPC（自动携带 `Accept: application/json, text/event-stream` 与 `Authorization: Bearer`），解析 `structuredContent.result`（缺失时兼容逐个 text block 解析），支持会话保持与超时控制。
- **按目标周期 + 基线区间拉取与防截断**：每次分析只拉「目标周期区间 + 上一周期基线区间」（另含近期兜底窗口），月报只拉当月+上月、周报只拉本周+上周，查历史日期 `--date 2025-xx-xx` 也能准确取数。滴答完成列表接口单次上限为 **200 条**，工具会先整段查询，一旦达到 200 条自动**二分日期区间递归细分**直到每段少于 200 条，全年分析也不会漏数；`list_undone_tasks_by_date` 按其最大 14 天跨度自动切片。API 返回的 UTC 时间戳（如 `...+0000`）会先换算成 Unix 秒再按本地时区归日，凌晨 0–8 点完成的任务不会错算到前一天。
- **时间口径 `dida_time_mode`**（每个任务最多归入一个周期，避免重复统计）：

| 取值 | 归属规则与说明 |
| --- | --- |
| `completed_or_created`（默认） | 已完成任务按完成时间归入周期（精确按完成时间查询），未完成任务在待办池内按创建时间归入周期 |
| `completed` | 只统计已完成任务，按完成时间归期（**接口区间查询最完整、不受待办池条数上限影响，推荐重度任务用户使用**） |
| `created` | 只统计新建任务，按创建时间归期（取自当前未完成任务池） |
| `due` | 未完成事项按到期/开始时间归期（调用到期区间接口查询，按 14 天切片） |

  > 接口限制说明：未完成待办列表接口单次最多返回 **200 条**，因此 `completed_or_created` / `created` 中「按创建时间筛待办」受待办池 200 条上限约束（运行时会有提示）；「已完成」部分使用专门的完成时间区间接口，无此截断问题。
- **本地 SQLite 兜底（`dida_source=local` 或远程全失败时）**：路径解析顺序为 `--dida-db` > `dida_db` > 默认路径 `~/Library/Group Containers/75TY9UT8AY.com.TickTick.task.mac/OSXCoreDataObjC.storedata`，以只读方式打开；若数据库不存在或所有通道均不可用，仅打印提示并跳过滴答来源，不影响其他来源生成。
- **统计与报告呈现**：在「渠道构成」中作为独立渠道 **`滴答`** 统计，在「内容类型」中作为 **`任务`** 统计；记录包含清单名称、完成/待办状态、标签、子任务完成进度（如 `子任务：2/2 完成`）和备注摘要。AI 提示词会区分已完成与待办任务，关注「收藏/对话/笔记中的想法是否在滴答里落地」。

```bash
insight --weekly --prev --dida-time-mode completed    # 上周洞察只看已完成的滴答任务（接口精确按完成时间查）
insight --date 2026-12-13 --dida-source mcp           # 指定历史某日，直接走官方 MCP 拉取当天任务
insight --date 2026-12-13 --dida-source cli           # 单次指定走 dida-cli（失败自动回退 MCP）
insight --monthly --dida-time-mode due                # 本月按任务到期时间归期
insight --monthly --no-dida                           # 本次关闭滴答来源
insight config --dida-source cli                      # 持久设置读取方式（cli / mcp / auto / local）
insight config --dida-cli /path/to/dida-cli           # 持久指定 dida-cli 路径（传 "" 恢复自动查找）
insight config --include-dida false                   # 持久关闭滴答来源（true 重新开启）
insight config --dida-time-mode completed_or_created  # 持久设置时间口径
insight config --dida-db /path/to/storedata           # 持久指定本地兜底库路径（传 "" 恢复默认）
```
### AI 对话记录数据源：豆包与 WorkBuddy（可选，默认开启）

把你与 AI 的对话也纳入同一周期洞察：提示词会明确区分 **「我的提问」**（反映你真实关心的问题与意图）与 **「AI 回答要点」**（反映 AI 给你的思路与结论），避免把 AI 生成内容误判成你本人的观点。两类对话都按 **「会话 × 本地自然日」** 聚合成 1 条片段记录（`at` 取当日最后一条消息时间），在「渠道构成」中分别作为 **`豆包`**、**`WorkBuddy`** 统计，在「内容类型」中均作为 **`对话`** 统计。

**1. WorkBuddy 对话（直读本地原始日志，自动增量索引）**
- **读取位置**：`workbuddy_dir`（默认 `~/.workbuddy`）下的 `projects/*/*.jsonl` 会话日志，并用 `workbuddy.db`（只读）补充会话标题；自动剔除工具调用记录与系统注入标签，只保留 `user` / `assistant` 自然语言文本。
- **聚合与提速**：每个 `.jsonl` 文件按 `(mtime, size)` 缓存纯文本摘要到 `<workdir>/data/workbuddy_index.json`（位于 `workdir/data/` 下，已默认 gitignore，不会进仓库），首次全量扫描约十几秒，之后增量复用缓存只需几秒。
- **开关与覆盖**：`--no-workbuddy` / `--with-chats` 或 `insight config --include-workbuddy false`、`--workbuddy-dir /path/to/.workbuddy`。

**2. 豆包对话（本地快照目录 + `import-chats` 导入）**
豆包桌面客户端本地消息数据库经过加密，不适合直接读取。因此 `insight` 采用**透明的本地按日快照**机制：
- **快照目录**：默认 `<workdir>/data/doubao/`，按本地自然日存放 `YYYY-MM-DD.json`（文件名即日期，与消息发生时间一致；目录已默认 gitignore）。
- **导入命令**：`insight import-chats <文件或目录...> [--doubao-dir 目录]`，支持传入一个或多个 JSON 文件或整个目录：
  - 平台会话消息接口返回的 `{"conversation": {...}, "turns": [...]}` 原始 JSON（可单个或数组多个），或包含 `messages` 列表的导出文件；
  - 已按日整理好的 `{"date": "YYYY-MM-DD", "sessions": [...]}` 快照文件（支持幂等重复导入，相同消息自动去重）；
  - 每日导出的 `{"date": "YYYY-MM-DD", "transcript": ...}` 文本格式。
  导入时会自动跳过 `type != "message"` 的工具调用项，只保留 `user` 和 `assistant` 文本。导入后 `insight` 下次生成任意周期洞察时自动读取该目录。
- **日常刷新方式**：直接把新导出的 JSON 交给 `insight import-chats`，或者在你的 AI 助手里说「把最近几天的豆包对话导入 insight」，由助手通过只读会话接口拉取后调用 `insight import-chats` 写入快照目录。

```bash
insight import-chats /path/to/doubao_export.json              # 导入豆包导出 JSON 到默认快照目录
insight import-chats /path/to/json_dir --doubao-dir /tmp/snap  # 指定文件/目录并写入自定义快照目录
insight --daily --date today --no-doubao                       # 本次不纳入豆包对话（仍纳入 WorkBuddy）
insight --daily --date today --no-chats                        # 本次关闭全部 AI 对话来源（含 WorkBuddy）
insight config --include-chats false                           # 持久关闭 AI 对话总开关（false/true）
insight config --include-doubao false                          # 单独持久关闭豆包（--include-workbuddy 同理）
insight config --doubao-dir /path/to/doubao_snapshots          # 持久指定豆包快照目录（传 "" 恢复默认）
```

`insight status` 会同时显示收藏、笔记、滴答、豆包快照与 WorkBuddy 的路径与覆盖范围；其中滴答展示 `dida_source`、`dida-cli` 路径、token 是否就绪、MCP 地址、本地兜底库路径，并在接口模式下实测近 30 天已完成任务条数。

---

## 快速开始与命令参数

### 子命令一览

| 命令 | 作用 |
| --- | --- |
| `insight`（无参数） | 在终端中进入交互式菜单 |
| `insight --daily ...` / `insight run --daily ...` | 生成洞察。`run` 可省略，直接以 `-` 开头的参数会自动按 `run` 处理 |
| `insight config` | 查看或修改配置（模型通道、自动上传开关、各数据源开关与目录、完成通知开关与提示音），`--check` 测试知识库连通性，`--test-notify` 发送一条测试系统通知 |
| `insight import-chats <路径...>` | 导入豆包对话 JSON（原始会话消息或按日快照）到本地豆包快照目录，`--doubao-dir` 指定目标目录 |
| `insight doctor` | 自检所有 AI 模型通道（Codex CLI 登录态、CodeBuddy CLI 版本、环境变量 Key、Ollama 在线状态）与当前 provider 解析结果 |
| `insight status`（别名 `sources` / `info`） | 查看收藏、笔记、滴答、豆包、WorkBuddy 各数据源条数与日期覆盖范围，以及本地报告和知识库引用登记数 |
| `insight repl` | 显式进入交互式菜单 |

### 生成洞察参数（`run` 子命令）

```bash
insight --monthly                            # 按月：默认取本地最新有数据的月份
insight --daily --date 2026-12-28            # 按日：指定日期
insight --daily --date today                 # 按日：今天（支持 today / yesterday）
insight --weekly --prev                      # 按周：上一完整自然周（周一至周日）
insight -w 2026-W52                          # 按周：指定 ISO 周（自动按周洞察）
insight --yearly --year 2026                 # 按年：指定年份（自动按年洞察）
insight -m 2026-11                           # 按月：指定月份
insight --last-month                         # 上月复盘（等价于 --monthly --prev）
insight --from 2026-10 --to 2026-12          # 按月批量生成区间内所有有数据的月份
insight --daily --from 2026-12-01 --to 2026-12-07  # 按日批量生成
```

**周期与输出参数：**

| 参数 | 说明 |
| --- | --- |
| `--period day\|week\|month\|year` / `--daily` / `--weekly` / `--monthly` / `--yearly` | 指定粒度（互斥），默认 `month` |
| `--date` | 指定锚点日期 `YYYY-MM-DD` / `today` / `yesterday`（按粒度取所在周期） |
| `-w, --week` | 指定 ISO 周 `YYYY-Www`（如 `2026-W52`） |
| `-m, --month` | 指定月份 `YYYY-MM`（仅按月） |
| `--year` | 指定年份 `YYYY`（自动按年） |
| `--prev` / `--last` | 上一完整周期；若同时给了 `--date` / `--week` / `--month` / `--year` 则相对锚点前移一期 |
| `--from` / `--to` | 批量起止周期（含边界，区间内无数据的周期自动跳过） |
| `--provider` | 单次指定模型通道：`codex-cli` / `codebuddy-cli` / `auto` / `openai` / `ollama` / `claude-cli` / `local` |
| `--local` | 离线本地规则版（不调用大模型，关键词聚类秒出） |
| `--model` | 单次覆盖模型名 / 模型 ID |
| `--base-url` | 单次覆盖 OpenAI 兼容接口地址 |
| `--max-items` | 单周期最多送模型精读的条数（默认 `1500`，超出优先保留长摘要与近期条目，统计仍按全量） |
| `--batch-size` | 单批送模型条数（默认 `250`，超出自动分批并行归纳再汇总） |
| `--workers` | 分批并发数（默认 `3`，范围 `1-5`） |
| `--force` | 忽略本地 AI 缓存强制重新调用模型 |
| `--format` | `both`（默认，MD+HTML）/ `md` / `html` |
| `--out` | 输出目录（默认 `<workdir>/out/insights`；自定义目录默认不自动上传） |
| `--data-dir` | 单次指定收藏数据源目录（不改 `config.json`） |
| `--with-notes` / `--no-notes` | 单次强制纳入 / 不纳入语雀小记笔记（覆盖 `include_notes` 配置） |
| `--notes-db` | 单次指定 `notea` 的 SQLite 数据库文件路径（默认自动定位 `~/.notea/data/notea.db`） |
| `--with-dida` / `--no-dida` | 单次强制纳入 / 不纳入滴答清单任务（覆盖 `include_dida` 配置） |
| `--dida-source` | 单次指定滴答读取方式：`cli`（默认 dida-cli 优先回退 MCP）/ `mcp` / `auto` / `local` |
| `--dida-cli` | 单次指定 `dida-cli` 可执行文件路径 |
| `--dida-db` | 单次指定本地兜底滴答 SQLite 数据库文件路径（`--dida-source local` 或兜底时使用） |
| `--dida-time-mode` | 单次指定滴答时间口径：`completed_or_created` / `completed` / `created` / `due` |
| `--with-chats` / `--no-chats` | 单次强制纳入 / 不纳入全部 AI 对话来源（豆包 + WorkBuddy） |
| `--no-doubao` / `--no-workbuddy` | 单独关闭豆包对话快照 / WorkBuddy 对话日志（无对应 `--with-*`，可用配置或 `--with-chats`） |
| `--doubao-dir` / `--workbuddy-dir` | 单次指定豆包快照目录 / WorkBuddy 数据目录 |
| `--notify` / `--no-notify` | 单次强制发送 / 不发送任务完成后的桌面系统通知（覆盖 `notify_on_complete` 配置；`--dry-run` 始终不发通知） |
| `--open` | 任务完成后自动用默认浏览器打开第一篇生成的 HTML 报告（默认只发通知、不自动开浏览器） |
| `--config` / `--workdir` | 指定配置文件路径 / 输出与状态文件工作目录 |

**标题与文件名规范：**

| 粒度 | 文件前缀 | 示例文件名 | 文档 H1 标题 |
| --- | --- | --- | --- |
| 日 | `每日洞察-` | `每日洞察-2026年12月28日.md` / `.html` | `每日洞察 · 2026年12月28日` |
| 周（ISO） | `每周洞察-` | `每周洞察-2026年第52周.md` / `.html` | `每周洞察 · 2026年第52周` |
| 月 | `每月洞察-` | `每月洞察-2026年12月.md` / `.html` | `每月洞察 · 2026年12月` |
| 年 | `每年洞察-` | `每年洞察-2026年.md` / `.html` | `每年洞察 · 2026年` |

### 缓存机制

AI 分析结果按粒度与内容指纹缓存在 `<输出目录>/cache/` 下。缓存键包含 **模型通道与模型标识**（如 `codebuddy-cli|<model>`、`codex-cli|<model>`）与提示词版本（当前 `PROMPT_VERSION = "insight-v4"`，已支持多源综合洞察）。同一周期内合并后的多源记录条数、时间戳或模型未变时直接复用缓存秒出；加 `--force` 强制重算。运行横幅会按来源组合显示「收藏洞察 / 收藏与笔记洞察 / 多源综合洞察」，正文导语同步显示「收藏 / 收藏与笔记 / 多源记录」。

---

## 交互式菜单

在终端直接运行 `insight`（或 `insight repl`）即可进入交互菜单。交互与工程规范统一遵循本仓库《[CLI-项目统一规范](CLI-项目统一规范.md)》。前 6 项按**日 → 周 → 月**排序（今日/昨日 → 本周/上周 → 本月/上月），其余为工具入口；菜单名在左列、说明与同步注释在右列（按显示宽度左对齐），左侧统一 `1.` / `0.` 点号格式：

```
1. 今日洞察      生成后自动同步知识库
2. 昨日洞察      生成后自动同步知识库
3. 本周洞察      本周一至今天所在周 · 生成后自动同步知识库
4. 上周洞察      上一个完整周（周一至周日） · 生成后自动同步知识库
5. 本月洞察      本月截至今天 · 生成后自动同步知识库
6. 上月洞察      上一个完整自然月 · 生成后自动同步知识库
7. 指定周期      按指定日 / 周 / 月 / 年生成洞察
8. 离线版        本月数据，免费秒出，仅本地不上传
9. 只上传        只上传本地已生成的洞察到知识库（--upload-only）
a. 状态 status   查看数据源条数、覆盖日期与同步概况
b. 配置 config   模型通道、自动上传、数据源与系统通知配置
0. 退出          退出交互模式（也可按 0 / q / Esc）
```

### 交互规则

- **单键直选（无需回车）**：TTY 终端下按 `1`–`9`、`a`、`b`（大小写均可）立即选中对应项，也可用 `↑`/`↓`（或 `j`/`k`）移动后按 `Enter` 确认。非 TTY 环境自动降级为输入编号/字母后回车。
- **0 返回主菜单**：按 `0` 在子菜单直接返回主菜单（无需回车），在主菜单退出程序；`q` / `Esc` 同样可返回/退出。
- **清屏与无 Banner 叠加**：每进入一层菜单先清屏，只保留当前这一层菜单与顶部当前配置摘要（模型通道、`auto_upload`、笔记/滴答/对话开关、数据源目录）；开启自动上传时第 1–6 项注释标注「生成后自动同步知识库」。
- **状态与执行结果停留**：`a. 状态`、配置自检（`doctor`、`config --check`）以及生成/上传任务执行完毕后，结果页保持展示并提示「按任意键返回菜单…」，按任意键后才清屏返回上一级菜单，不会一闪而过。
- `b` 配置子菜单包含：切换 provider、开关 auto_upload、doctor、语雀连通性检查、修改 data_dir、笔记数据源设置、滴答与 AI 对话数据源设置（含导入豆包 JSON）、系统通知设置，最后一项统一为 `0. 返回主菜单`。
- 豆包对话导入请用 `insight import-chats` 或 `b` 配置菜单中的导入选项；预检可直接运行 `insight --dry-run`。命令行支持 `insight --version` 查看当前版本。

---

## AI 模型通道与切换

### 支持的通道

| `ai.provider` | 说明 | 凭证 / 环境要求 |
| --- | --- | --- |
| `codex-cli`（模板默认） | 调用本机 `codex exec` | 本机已安装 Codex CLI 且已执行 `codex login`（复用 ChatGPT 订阅登录态，无需 API Key） |
| `codebuddy-cli`（备选） | 调用本机 `codebuddy -p --output-format text`，禁用工具与 MCP，纯文本推理（直接输出纯 JSON 文本，规避事件数组 128KB 截断风险；子进程按字节流完整接收后再做 UTF-8 解码） | 本机已安装并登录 CodeBuddy Code CLI；自动在 PATH 与 `~/.nvm/versions/node/*/bin/` 下查找可执行文件并补全 node PATH；不填 `ai.model` 时使用 CodeBuddy 默认模型 |
| `auto` | 自动按顺序选择：已配置的 OpenAI 兼容 API Key → Codex CLI → CodeBuddy CLI → Ollama | 任一通道可用即可 |
| `openai` | 任意 OpenAI 兼容 `/chat/completions` 接口（豆包火山方舟、DeepSeek、OpenAI、通义千问等） | 需设置 API Key（环境变量或 `.env`）与 `ai.model`（或使用 `ai.preset` 预设） |
| `ollama` | 本机 Ollama 的 OpenAI 兼容接口（默认 `http://127.0.0.1:11434/v1`） | 本机已启动 Ollama 服务 |
| `claude-cli` | 本机 Claude Code CLI | 已安装并登录 `claude` 命令 |
| `local` | 离线本地规则版 | 无外部依赖，不调用大模型 |

OpenAI 兼容接口预设（`ai.preset` 可选值）：`doubao`（火山方舟，Key 环境变量 `ARK_API_KEY`）、`deepseek`（`DEEPSEEK_API_KEY`，默认 `deepseek-chat`）、`openai`（`OPENAI_API_KEY`，默认 `gpt-4o-mini`）、`qwen`（`DASHSCOPE_API_KEY`，默认 `qwen-plus`）、`ollama`。

### 切换方式

```bash
# 1. 单次运行指定（不修改 config.json）
insight --daily --provider codex-cli
insight --daily --provider codebuddy-cli

# 2. 写入 config.json 持久切换（支持简写 codex / codebuddy / cbc）
insight config --ai-provider codex-cli
insight config --ai-provider codebuddy

# 3. 交互菜单：insight → b（模型通道与同步配置）→ 1
```

API Key 可写入项目目录 `.env`（参见 `.env.example`）或导出为环境变量；也可以在 `config.json` 的 `ai.api_key_env` 指定自定义环境变量名。`_read_dotenv` 只读取 `<workdir>/.env`，不会污染全局环境变量。

---

## 任务完成后的系统通知

生成洞察（尤其是调用模型一次要跑几分钟的长任务）时，不需要守在终端前。每次生成或上传任务结束后，工具会自动发送一条**桌面系统通知**：

- **成功提醒**：标题 `✅ insight 洞察已生成`，正文写明生成的文档标题（多篇时显示 `xxx 等 N 篇`）、分析条数、总耗时，以及是「已同步知识库」还是「已保存到本地」；若用 `--upload-only` 补传，也会发「上传完成」通知。
- **失败 / 部分失败提醒**：标题带 `⚠️`（如模型生成失败、无数据或上传失败，或运行中抛出异常中断），提示音自动换成醒目的 `Basso`，正文给出原因与退出码。主动按 `Ctrl+C` 取消不会发打扰通知。
- **点击直达报告**：在 macOS 上若检测到已安装 `terminal-notifier`，通知横幅可**点击直接打开生成的 HTML 报告**；未安装时自动回退到系统自带的 `osascript` 发送标准通知（零第三方依赖）。Linux 下若有 `notify-send` 也可发系统通知。
- **`--dry-run` 预检不弹通知**。想顺手自动打开浏览器看报告，加 `--open` 参数即可。

```bash
insight config --test-notify                    # 立即发一条测试通知，验证权限与提示音
insight config --notify false                   # 持久关闭完成通知（true 重新开启）
insight config --notify-sound Glass             # 更换提示音（macOS 内置：Glass / Ping / Submarine / Hero 等）
insight config --notify-sound ""                # 设为静音（只弹横幅、不出声）
insight --daily --date today --no-notify        # 单次不发送通知（--notify 为单次强制发送）
insight --daily --date today --open             # 完成后除了发通知，再自动打开浏览器
```

也可以在裸敲 `insight` 的交互菜单里进入 **「b. 模型通道与同步配置」→「8. 设置任务完成后的系统通知」** 进行开关、修改提示音与测试通知。后台定时任务（cron / launchd）跑完时也会尝试发通知；通知发送失败不会影响报告本身的生成与保存。

> **macOS 通知权限提示**：第一次收到通知后，系统可能会在「系统设置 → 通知」里为 `terminal-notifier`（或 `Script Editor`）创建一项设置。如果终端提示已发送但你没看到横幅，请检查：
> 1. 「系统设置 → 通知」中对应应用的通知样式设为「横幅」或「提醒」，并勾选「播放声音」；
> 2. 当前是否开启了「专注模式 / 勿扰模式」（专注模式下通知默认静默收进通知中心，不会弹出横幅）。

---

## 知识库同步规则（语雀）

### 生成后自动上传（默认开启）

模板与默认配置中 `ai.auto_upload` 为 `true`：正式 AI 洞察生成完成后，会**自动把本次生成成功的篇目上传到语雀对应目录**（无需再手动执行上传命令）。终端会依次打印：

- 目标知识库地址、目录布局与本次同步篇数；
- 每篇的「预期落点」目录路径；
- 上传完成后每篇文档的完整在线链接（语雀 slug 链接）。

### 目录归属规则

默认布局 `insights_layout: "year_month"`：

- **日 / 周 / 月洞察**：放在 `YYYY / YYYY-MM` 两层目录下，例如 `2026 / 2026-12`；**跨年周按该周周一所在年月归属**。
- **年度洞察**：直接放在 `YYYY` 年份目录下。
- **外层包裹目录（可选）**：默认 `insights_dir_title` 为空字符串，直接放在知识库根目录的年份文件夹下；若填入非空字符串（例如 `"收藏洞察"`），会先创建该顶层目录，再把年份/月份目录挂在它下面。
- 文件夹不存在时自动创建；已有同名文件夹复用；若线上文档历史上挂错目录，同步时会自动归位到预期目录。

### 上传优先级与安全边界

优先级从高到低：**显式 `--upload` > 显式 `--no-upload` > `config.json` 的 `ai.auto_upload`**。

即使开启了 `ai.auto_upload`，以下两种情况默认**也只写本地、不自动上传**，防止离线规则版或测试样例覆盖线上正式 AI 报告：

1. 使用 `--local` 离线规则版生成；
2. 使用 `--out` 显式指定了非默认输出目录（默认目录为 `<workdir>/out/insights`）。

若你确实要把这两类报告传上去，显式加上 `--upload` 即可强制上传。

其他上传相关参数：

| 参数 | 说明 |
| --- | --- |
| `--no-upload` | 本次生成只落本地，不上传知识库（与 `--upload` 互斥） |
| `--upload-only` | 不调用模型、不生成新报告，只上传本地已存在的洞察 Markdown。不带日期参数且指定粒度时传该粒度全部本地篇目；完全不带粒度时传全部粒度本地篇目；指定 `--month` / `--date` / `--week` / `--year` 时只传对应篇 |
| `--force-upload` | 上传时忽略 sha1 指纹强制覆盖更新目标文档 |
| `--target` / `--token` | 指定知识库目标（默认 `yuque`）/ 单次指定语雀 Token |
| `--interval` / `--retries` / `--backoff` | 上传请求间隔秒数（默认 `3` 秒）/ 限流重试次数（默认 `4`）/ 退避基数秒（默认 `20`） |
| `--open-web` | 上传失败时自动在浏览器打开对应网页 |
| `--dry-run` | **严格只读预演**：只打印周期、条数、批次数、模型通道与上传差异计划，绝不向知识库发出任何写请求（包括目录移动） |

### 幂等更新与状态文件

上传状态记录在 `<workdir>/state.json` 的 `targets.yuque.scopes.<scope>` 下，包含目录 uuid 缓存、文档 slug 引用和正文 sha1 摘要。scope 命名规则：

- 若配置了独立的洞察库 `insights_namespace` / `insights_repo`（与 `namespace` / `repo` 不同），scope 为 `insights@<namespace>/<repo>`，与主收藏库的月度同步状态完全隔离；
- 若直接使用主配置的 `namespace` / `repo` 作为洞察库，scope 为 `insights`。

再次上传同一周期洞察时：优先原地更新已有 slug 对应文档（在线链接不变）；本地正文 sha1 未变化且已有文档引用时跳过正文写入，仅核对一次目录归属。若某次生成成功但上传失败，本地 `.md` / `.html` 已保留，排查原因后执行 `insight --upload-only` 加对应粒度/日期参数即可补传，不必重新调用模型。

### 语雀 Token 与知识库配置

Token 按以下优先级解析（任一命中即可）：
1. 命令行 `--token`；
2. 环境变量 `YUQUE_TOKEN` 或 `YUQUE_API_TOKEN`；
3. `<workdir>/.env` 或项目根目录 `.env` 中的 `YUQUE_TOKEN`；
4. `config.json` 的 `targets.yuque.token`；
5. 本机语雀 skill 的 `.env`（若存在）作为兜底。

目标知识库推荐在 `config.json` 中配置：

```json
"targets": {
  "yuque": {
    "namespace": "your_login",
    "repo": "your_insight_repo",
    "insights_namespace": "",
    "insights_repo": "",
    "insights_dir_title": "",
    "insights_layout": "year_month",
    "interval": 3.0
  }
}
```

- 只想让 `insight` 写某一个知识库时：直接填 `namespace` 和 `repo`（洞察 scope 为 `insights`）。
- 若希望主 `namespace` / `repo` 留给月度收藏、洞察写另一个库：填 `insights_namespace` 和 `insights_repo`，同步时自动改用洞察库路由，scope 为 `insights@ns/repo`。

连通性测试（只读拉取目录树）：

```bash
insight config --check
```

---

## 配置文件说明

复制模板开始使用：

```bash
cp config.example.json config.json
cp .env.example .env   # 填入 YUQUE_TOKEN 或可选的 API Key
```

`config.example.json` 默认内容结构：

```json
{
  "workdir": "",
  "data_dir": "",
  "include_notes": true,
  "notes_db": "",
  "notes_time_field": "created_at",
  "include_dida": true,
  "dida_source": "cli",
  "dida_cli_bin": "",
  "dida_mcp_url": "https://mcp.dida365.com",
  "dida_db": "",
  "dida_time_mode": "completed_or_created",
  "include_chats": true,
  "include_doubao": true,
  "include_workbuddy": true,
  "doubao_dir": "",
  "workbuddy_dir": "",
  "notify_on_complete": true,
  "notify_sound": "Glass",
  "ai": {
    "provider": "codex-cli",
    "auto_upload": true,
    "preset": "",
    "base_url": "",
    "model": "",
    "api_key_env": "",
    "timeout": 240,
    "batch_size": 250,
    "max_items": 1500,
    "workers": 3,
    "temperature": 0.3
  },
  "sync": { "target": "yuque" },
  "targets": {
    "yuque": {
      "namespace": "",
      "repo": "",
      "token": "",
      "interval": 3.0,
      "insights_namespace": "",
      "insights_repo": "",
      "insights_dir_title": "",
      "insights_layout": "year_month"
    }
  }
}
```

字段说明：

| 字段 | 默认值 | 说明 |
| --- | --- | --- |
| `workdir` | `""` | 输出 `out/insights` 与 `state.json` 的目录，空字符串表示程序所在目录；相对路径相对配置文件所在目录解析 |
| `data_dir` | `""` | 收藏数据源目录，空字符串时默认取 `workdir`；命令行 `--data-dir` 单次覆盖 |
| `include_notes` | `true` | 是否默认把同一周期的语雀小记笔记与收藏一起分析（命令行 `--with-notes` / `--no-notes` 单次覆盖） |
| `notes_db` | `""` | `notea` 的 SQLite 数据库文件路径，空字符串时自动按 `NOTEA_HOME` → `~/.notea/data/notea.db` 查找 |
| `notes_time_field` | `"created_at"` | 笔记归入周期的时间字段：`created_at`（创建时间）或 `updated_at`（最后更新时间） |
| `include_dida` | `true` | 是否默认纳入滴答清单任务（`--with-dida` / `--no-dida` 单次覆盖） |
| `dida_source` | `"cli"` | 滴答读取方式：`cli`（dida-cli 优先，回退 MCP）/ `mcp`（官方 MCP 优先）/ `auto` / `local`（纯本地 SQLite） |
| `dida_cli_bin` | `""` | `dida-cli` 可执行路径，空字符串自动查找 PATH 与 `~/.nvm/versions/node/*/bin/` 等位置 |
| `dida_mcp_url` | `"https://mcp.dida365.com"` | 滴答官方 MCP 地址（MCP 与 CLI 共用 `~/.config/dida-cli/config.json` 或 `DIDA_TOKEN` 的 token） |
| `dida_token` | `""` | 可选的滴答 API token 覆盖值（建议留空走默认配置或环境变量 `DIDA_TOKEN`） |
| `dida_db` | `""` | 本地兜底滴答 SQLite 路径，空字符串默认取 `~/Library/Group Containers/75TY9UT8AY.com.TickTick.task.mac/OSXCoreDataObjC.storedata` |
| `dida_time_mode` | `"completed_or_created"` | 滴答归期口径：`completed_or_created` / `completed` / `created` / `due` |
| `include_chats` | `true` | AI 对话来源总开关（`--with-chats` / `--no-chats` 单次覆盖） |
| `include_doubao` / `include_workbuddy` | `true` / `true` | 在总开关开启时，分别控制是否纳入豆包快照与 WorkBuddy 对话（可用 `--no-doubao` / `--no-workbuddy` 单次关闭） |
| `doubao_dir` | `""` | 豆包按日快照目录，空字符串默认 `<workdir>/data/doubao` |
| `workbuddy_dir` | `""` | WorkBuddy 数据根目录，空字符串默认 `~/.workbuddy`（索引缓存在 `<workdir>/data/workbuddy_index.json`） |
| `notify_on_complete` | `true` | 任务完成后是否发送桌面系统通知（`--notify` / `--no-notify` 单次覆盖，`--dry-run` 不发） |
| `notify_sound` | `"Glass"` | 系统通知提示音名称（macOS 内置音效如 Glass / Ping / Submarine），设为空字符串 `""` 表示静音 |
| `ai.provider` | `"codex-cli"` | 默认模型通道 |
| `ai.auto_upload` | `true` | 正式 AI 洞察生成后是否自动上传（遵守 `--local` 与自定义 `--out` 安全边界） |
| `ai.preset` / `ai.base_url` / `ai.model` | `""` | OpenAI 兼容接口预设、自定义接口地址、模型 ID（`model` 对 Codex/CodeBuddy 通道同样可用于指定模型） |
| `ai.timeout` | `240` | 单次模型调用超时秒数 |
| `ai.batch_size` / `ai.max_items` / `ai.workers` | `250` / `1500` / `3` | 分批条数、单周期最大精读条数、并行批次数 |
| `ai.temperature` | `0.3` | 模型采样温度（OpenAI 兼容接口） |
| `ai.insights_dir_title` | `""` | 知识库侧洞察外层目录名（也可在 `targets.yuque.insights_dir_title` 配置） |

命令行修改配置（自动原子写入 `config.json`，不影响其他键）：

```bash
insight config                                    # 只查看当前配置
insight config --ai-provider codebuddy-cli        # 改模型通道
insight config --auto-upload false                # 全局关闭自动上传
insight config --auto-upload true                 # 重新开启自动上传
insight config --data-dir /path/to/collections    # 修改默认数据源目录
insight config --include-notes true               # 默认纳入语雀小记笔记（false 关闭）
insight config --notes-time-field created_at      # 按笔记创建时间归入周期（或 updated_at）
insight config --notes-db /path/to/notea.db       # 指定笔记数据库路径
insight config --include-dida true                # 默认纳入滴答清单任务
insight config --dida-source cli                  # 滴答读取方式：cli（默认）/ mcp / auto / local
insight config --dida-time-mode completed         # 滴答只按完成时间归期（completed_or_created / completed / created / due）
insight config --include-chats true               # 默认纳入 AI 对话来源
insight config --include-doubao true              # 纳入豆包对话快照
insight config --include-workbuddy true           # 纳入 WorkBuddy 对话日志
insight config --doubao-dir /path/to/snapshots    # 指定豆包快照目录
insight config --notify true                     # 默认在任务完成后发送系统通知
insight config --test-notify                     # 发送一条测试系统通知
```

---

## 常见问题与定时任务

**1. 运行提示「未在数据源目录找到收藏或笔记数据」或某新来源当天为 0 条**
运行 `insight status` 查看当前 `data_dir` 以及各来源路径与条数是否命中。收藏 JSON 可以用 `insight config --data-dir /你的数据目录` 持久指定。滴答与对话都严格按**同一周期**归期：默认走 `dida-cli` / MCP 云端接口实时读取，若某周期完成的任务确实为 0（例如当天尚未勾选完成任何任务），当天滴答渠道就是 0 条，可改用周/月粒度或 `--dida-time-mode completed_or_created` 观察新建待办；若接口拉取失败，运行时会打印原因并自动依次回退另一接口通道与本地 SQLite。豆包对话需先通过 `insight import-chats` 导入快照才会被读取；WorkBuddy 对话直接从 `~/.workbuddy` 读取。所有来源缺失或目录不存在都只会降级跳过，不会报错中断。

**2. 只想生成本地文件，不碰线上知识库**
单次加 `--no-upload`；或用 `--local`（离线版本来就不自动传）；或全局执行 `insight config --auto-upload false`。

**3. 提示模型通道未就绪**
运行 `insight doctor` 查看 Codex CLI 是否登录、CodeBuddy CLI 是否找到、API Key 是否配置、Ollama 是否启动。也可以直接 `insight --local` 用免费离线规则版先看效果。

**4. 定时任务（cron）示例**
定时任务是非交互环境，建议显式写出命令参数和需要的参数（`--no-upload` 或 `--upload` 明确意图）：

```cron
# 每天早上 8:30 生成昨日日度洞察（自动上传）
30 8 * * * /usr/bin/env python3 /path/to/insight-tool/insight.py --daily --prev

# 每周一早上 8:00 复盘上一完整周（仅本地保存）
0 8 * * 1 /usr/bin/env python3 /path/to/insight-tool/insight.py --weekly --prev --no-upload

# 每月 1 号复盘上一个自然月（强制同步知识库）
0 9 1 * * /usr/bin/env python3 /path/to/insight-tool/insight.py --monthly --last-month --upload
```
