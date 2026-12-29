# insight —— 个人收藏 AI 总结与兴趣洞察 CLI

`insight` 是一个独立运行的命令行工具，基于**同一时间周期内的收藏记录与个人笔记（语雀小记）**生成 **日度 / 周度 / 月度 / 年度** AI 洞察报告（Markdown + HTML 双格式），并可自动同步到语雀知识库对应的年份 / 月份目录下。

收藏来源支持今日头条、知乎、小红书、B站；个人笔记来源支持 `notea`（语雀小记）本地 SQLite 数据文件。两类数据在同一周期内合并分析（上一周期基线也同步合并），报告包含：

- **核心兴趣主题聚类**：主题概括、兴趣信号、主题内平台分布，附真实收藏标题与链接；
- **兴趣迁移与环比变化**：与昨日 / 上周 / 上月 / 去年基线对比（新出现 / 升温 / 持续 / 降温）；
- **跨来源交叉信号**：同一兴趣在多个平台同时出现、或外部收藏与本人笔记小记相互呼应的信号；
- **值得重读的精选收藏、可执行行动清单、兴趣画像标签**；
- **本地精确统计底稿**：渠道、类型、时段、活跃天数、作者 Top 榜——所有统计数字均由本地 Python 精确计算，不依赖模型估算。

---

## 目录

- [环境与安装](#环境与安装)
- [数据来源与目录约定](#数据来源与目录约定)
- [快速开始与命令参数](#快速开始与命令参数)
- [交互式菜单](#交互式菜单)
- [AI 模型通道与切换](#ai-模型通道与切换)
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
- **优雅降级与开关**：若未找到 `notea.db`（例如在未安装小记工具的机器上运行），仅打印一行提示并继续分析收藏，不报错中断；可用 `--no-notes` 单次关闭笔记来源，或用 `insight config --include-notes false` 持久关闭。

```bash
insight --daily --date today                         # 今天收藏 + 今天小记一起分析（默认）
insight --weekly --prev --no-notes                   # 只看上周收藏的洞察（本次关闭笔记）
insight --monthly --with-notes                       # 本次强制包含笔记（即使 config 里关掉了）
insight --monthly --notes-db /path/to/notea.db       # 单次指定笔记 SQLite 文件路径
insight config --include-notes true                  # 持久开启/关闭默认纳入笔记
insight config --notes-time-field updated_at         # 改为按「最后更新时间」归入周期（created_at / updated_at）
insight config --notes-db /path/to/notea.db          # 持久设置数据库路径（传 "" 恢复自动定位）
```

`insight status` 会同时显示收藏与笔记数据库的状态（路径是否存在、库内小记总数与时间范围，以及默认合并的总条数）。

---

## 快速开始与命令参数

### 子命令一览

| 命令 | 作用 |
| --- | --- |
| `insight`（无参数） | 在终端中进入交互式菜单 |
| `insight --daily ...` / `insight run --daily ...` | 生成洞察。`run` 可省略，直接以 `-` 开头的参数会自动按 `run` 处理 |
| `insight config` | 查看或修改配置（模型通道、自动上传开关、数据源目录），`--check` 测试知识库连通性 |
| `insight doctor` | 自检所有 AI 模型通道（Codex CLI 登录态、CodeBuddy CLI 版本、环境变量 Key、Ollama 在线状态）与当前 provider 解析结果 |
| `insight status`（别名 `sources` / `info`） | 查看各平台收藏条数、日期覆盖范围、本地已生成报告数、知识库引用登记数 |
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
| `--config` / `--workdir` | 指定配置文件路径 / 输出与状态文件工作目录 |

**标题与文件名规范：**

| 粒度 | 文件前缀 | 示例文件名 | 文档 H1 标题 |
| --- | --- | --- | --- |
| 日 | `每日洞察-` | `每日洞察-2026年12月28日.md` / `.html` | `每日洞察 · 2026年12月28日` |
| 周（ISO） | `每周洞察-` | `每周洞察-2026年第52周.md` / `.html` | `每周洞察 · 2026年第52周` |
| 月 | `每月洞察-` | `每月洞察-2026年12月.md` / `.html` | `每月洞察 · 2026年12月` |
| 年 | `每年洞察-` | `每年洞察-2026年.md` / `.html` | `每年洞察 · 2026年` |

### 缓存机制

AI 分析结果按粒度与内容指纹缓存在 `<输出目录>/cache/` 下。缓存键包含 **模型通道与模型标识**（如 `codebuddy-cli|<model>`、`codex-cli|<model>`），切换通道不会串用缓存。同一周期内合并后的收藏与笔记条数、时间戳或模型未变时直接复用缓存秒出；加 `--force` 强制重算。

---

## 交互式菜单

在终端直接运行 `insight`（或 `insight repl`）即可进入数字菜单：

```
1. 本月洞察（本月截至今天）
2. 上月洞察（上一个完整自然月）
3. 本周洞察（本周一至今天所在周）
4. 上周洞察（上一个完整周，周一至周日）
5. 今日日度洞察
6. 昨日日度洞察
7. 指定日期 / 周 / 月 / 年生成
8. 离线本地规则版（本月，免费秒出，仅本地不上传）
9. 只上传本地已生成的洞察（--upload-only）
10. 预检本期与上传计划（--dry-run，不调模型、不写线上）
11. 查看数据源与同步状态（status）
12. 模型通道与同步配置（子菜单：切换 provider、开关 auto_upload、doctor、语雀连通性检查、修改 data_dir、笔记数据源设置）
0. 退出
```

菜单顶部实时显示当前模型通道、`ai.auto_upload` 开关、笔记纳入开关与数据源目录；开启自动上传时，生成类菜单项会标注「（生成后自动同步知识库）」。执行每个选项前会先打印对应的 `insight ...` 命令行，方便对照学习参数。

---

## AI 模型通道与切换

### 支持的通道

| `ai.provider` | 说明 | 凭证 / 环境要求 |
| --- | --- | --- |
| `codex-cli`（模板默认） | 调用本机 `codex exec` | 本机已安装 Codex CLI 且已执行 `codex login`（复用 ChatGPT 订阅登录态，无需 API Key） |
| `codebuddy-cli`（备选） | 调用本机 `codebuddy -p --output-format json`，禁用工具与 MCP，纯文本推理 | 本机已安装并登录 CodeBuddy Code CLI；自动在 PATH 与 `~/.nvm/versions/node/*/bin/` 下查找可执行文件并补全 node PATH；不填 `ai.model` 时使用 CodeBuddy 默认模型 |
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

# 3. 交互菜单：insight → 12（模型通道与同步配置）→ 1
```

API Key 可写入项目目录 `.env`（参见 `.env.example`）或导出为环境变量；也可以在 `config.json` 的 `ai.api_key_env` 指定自定义环境变量名。`_read_dotenv` 只读取 `<workdir>/.env`，不会污染全局环境变量。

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
```

---

## 常见问题与定时任务

**1. 运行提示「未在数据源目录找到收藏或笔记数据」**
运行 `insight status` 查看当前 `data_dir` 以及各平台 JSON 是否命中。可以用 `insight config --data-dir /你的数据目录` 持久指定，或单次 `insight --data-dir /你的数据目录 --daily` 运行。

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
