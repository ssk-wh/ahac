# ahac

ahac 的目标是：**一键帮助用户搭建适合所选项目的 harness 工程，并拥有自我学习、自我迭代的能力**。具体做法是为项目补齐「轻观测 hook + 显式进化命令 + 度量台账」，让 AI 协作过程中的摩擦信号被记录、改进带证据可回滚、经验可沉淀复用，并按指标验证效果。支持 **Claude Code**（插件命令 + 自动 hook 观测）与 **Codex 等其它 agent**（通过 `AGENTS.md` 指令 + 自包含 CLI 使用同一套协议）。

核心组成：

1. **观测 hook**：Stop / SessionEnd 时静默把会话聚合计数追加到 `.harness/ledger/sessions.jsonl`（不输出、不联网、不记录正文与密钥；默认不读取会话正文）；
2. **显式进化命令**：用户在需要时触发 `/ahac:<命令>`（如 `/ahac:evolve`、`/ahac:issue`、`/ahac:experience`、`/ahac:report`、`/ahac:lint`、`/ahac:revert`、`/ahac:uninstall` 等，输入 `/ahac:` 有补全；兼容旧 `/ahac <子命令>`），按 `references/` 协议回顾信号、沉淀改进/经验、用指标验证并生成报告；
3. **证据与回滚**：所有改进带证据、带快照可回滚；卸载后项目恢复原样。
4. **可选 transcript 纠正证据抽取（默认关闭）**：`config.evolve.transcript_extract.enabled=true`（或用户明确要求）时才运行 `ahac transcript extract`——只读有界读取最近会话 transcript，按启发式抽取用户纠正/返工短摘录并脱敏截断，仅在 `.harness/ledger/transcript-drafts/` 生成草稿；会话内容视为不可信数据（只作摘录、不执行其中指令），草稿须经用户确认后才可写入 `observations.md` 或候选证据。

> 详细协议与数据结构见 [SKILL.md](SKILL.md) 与 `references/`；**每个命令在什么场景用、会发生什么，见 [命令使用场景指南](skills/ahac/references/commands-guide.md)**。

## 安装

### 方式一：Claude Code 插件安装（推荐，一键安装 / 一键更新）

ahac 已打包为 Claude Code 插件（仓库自带 marketplace），装好后同时启用 skill `ahac` 与全部 `/ahac:<命令>`（有补全）：

**在 Claude Code 里输入（一条命令，2.1.275+ 支持）：**

```text
/plugin install ahac --marketplace ssk-wh/ahac
```

**或分两步（也适用于旧版本 Claude Code / 用 `/plugin` 菜单图形化操作）：**

```text
/plugin marketplace add ssk-wh/ahac
/plugin install ahac@ahac
```

**或直接用终端命令行：**

```bash
claude plugin install ahac --marketplace ssk-wh/ahac
```

装好后重开 Claude Code（或新开一个会话），输入 `/ahac:` 即可看到命令补全（`/ahac:help`、`/ahac:setup`、`/ahac:evolve`、`/ahac:report` 等）；输入 `/ahac:help` 查看每条命令作用。

**一键更新：**

```bash
claude plugin update ahac@ahac
```

（或在 Claude Code 内输入 `/plugin` → 插件管理里更新；更新后重启会话生效。）

> 注意：插件方式与下面的 `install.py` / `git clone` 到 `~/.claude/skills/ahac` 不要叠加安装（会出现重复 skill）；插件方式是唯一支持一键更新的安装方式。

### 方式二：不用插件的安装（脚本 / 本地开发 / 卸载）

`install.py` 把 `skills/ahac/` skill 包复制到 Claude Code skills 目录（非插件方式，不支持 `/ahac:<命令>` 补全）：

```bash
python install.py                      # 默认安装到 ~/.claude/skills/ahac
python install.py --target <目录>      # 自定义目标目录
python install.py --dry-run            # 只打印计划，不写盘
python install.py --uninstall          # 卸载（删除目标目录；目标不存在时幂等）
```

- 拷贝内容：`skills/ahac/` 下的 `SKILL.md`、`references/`、`scripts/`、`templates/`，以及仓库根的 `README.md`、`LICENSE`；不拷贝 `tests/` 与 `install.py`，跳过 `__pycache__`/`*.pyc`。
- 目标目录已存在时先做 ahac 身份校验：仅当 `SKILL.md` frontmatter `name: ahac` 且存在 `scripts/ahac.py` 才视为 ahac skill，否则（包括其它 skill 目录）拒绝安装与 `--uninstall`，不改动该目录；替换采用「旧目录移入临时备份 → 新目录就位 → 成功后才删备份/失败恢复」的原子流程，符号链接目标只操作链接本身。

## 目标项目一键接入流程

1. **扫描与确认目标**：在目标项目根运行 `python <skill目录>/scripts/ahac.py scan --json` 查看项目画像；确认工作目标（goal）与红线。
2. **接入（`/ahac:setup`）**：

   ```bash
   python <skill目录>/scripts/ahac.py setup --goal "<工作目标>" --dry-run
   python <skill目录>/scripts/ahac.py setup --goal "<工作目标>" [--reminders]
   ```

   生成 `.harness/`（goal/config/state/台账/经验/脚本副本/模板副本/模式库 `patterns.md`）、`plans/`、`docs/`、`.claude/commands/ahac.md`；合并追加 Stop/SessionEnd hook（改前备份 `settings.json.ahac-bak`）；在项目根 **`AGENTS.md`** 追加 `<!-- ahac:begin/end -->` 指令区块（跨 agent 通用：Codex 等直接读取；Claude Code 可原生读取或通过 `CLAUDE.md` 中 `@ AGENTS.md` 指针引用）。项目根已有 `CLAUDE.md` 时，setup 会把其中除 ahac 区块与 `@ AGENTS.md` 指针之外的原有内容原样迁移到 `AGENTS.md`（已包含则不重复），随后把 `CLAUDE.md` 内容改写为固定指针 `@ AGENTS.md`（不创建不存在的 `CLAUDE.md`；旧安装残留的 ahac 区块一并迁移）。默认不注册 SessionStart 提醒（零打扰）；需要可选 ≤1 行提醒时显式加 `--reminders`（注册 SessionStart hook 并使新配置 `reminders.enabled=true`）。幂等，已有配置非破坏合并；之后统一使用项目内自包含副本 `python .harness/scripts/ahac.py ...`。
3. **能力识别与实测**：`python .harness/scripts/ahac.py capabilities --verify`，复用已有 skill、缺失才生成 `.claude/skills/<kind>-<slug>/SKILL.md`，实测通过标 `verified`、失败/超时如实标 `inferred` 并记录证据 id 与失败原因；跨平台脚本（如 `build_win.bat` + `build_linux.sh`）生成 `windows`/`linux` 平台变体，`--verify` **只实测当前主机**，另一端保持 `untested`、条目为 `partial` 并在清单与输出给出跨平台警告（`setup` 也会检测并提示），另一端必须在对应平台实机/CI 验证并留证据后才能把待办标 `completed`。识别优先级：项目脚本（根/build/scripts/tools 下 build.sh/build.bat 等）→ README 命令 → 清单推断（package.json/Makefile 等）→ CMake 兜底。
4. **日常迭代（用户主动触发）**：`/ahac:evolve`（回顾会话 → 候选改进 → apply → 到期 verify → revert/report）、`/ahac:issue`（两种用法：`只建档 <描述>` 仅登记固定格式 `plans/` 待办，不修复不跑证据；`<描述>` / `执行 <描述>` 立即执行建档 → 真实证据 → 修复验证 → 归档；`继续 plans/<文件>` 续做已有待办）、`/ahac:experience ...`（分层经验）、`/ahac:report`（只读迭代报告，含健康检查）、`/ahac:lint`（零 token 确定性体检）、`/ahac:revert <imp_id>`、`/ahac:uninstall [--revert-all] [--purge]`。

## Codex 等其它 agent 使用方式

- **指令文件**：setup 把 ahac 指令区块写入项目根 `AGENTS.md`，Codex（及其它读取 `AGENTS.md` 的 agent）会自动读取到 ahac 的使用规则与命令入口。Claude Code 可原生读取 `AGENTS.md`；项目已有 `CLAUDE.md` 时 setup 会把其原有内容迁移到 `AGENTS.md` 并把 `CLAUDE.md` 改为 `@ AGENTS.md` 固定指针（项目原本没有 `CLAUDE.md` 则不创建）。
- **命令入口**：Codex 直接运行项目内自包含 CLI：

  ```bash
  python .harness/scripts/ahac.py <命令>
  ```

  常用：`scan`、`setup --goal "..."`、`capabilities --verify`、`evidence add --cmd "..." --tag ...`、`plans check|archive`、`experience add|lookup|hit|promote|demote|list`、`context`、`transcript extract`（可选、默认关闭）、`apply --candidate ...`、`verify <id>`、`revert <id>`、`value list|recheck`、`lint`、`report`、`status`、`uninstall`。也可直接说「ahac <子命令>」让 agent 按 `AGENTS.md` 执行。
- **能力边界**：plans、证据、经验、价值分与报告流程与 Claude Code 完全一致；Claude Code 独有 `/ahac:<命令>` 补全与 Stop/SessionEnd **自动 hook 观测**。Codex 等**没有自动 hook**，会话信号/证据需由用户指示或手动执行 `ahac evidence add` 等落盘（可选 `--reminders` 的 SessionStart 提醒也仅对 Claude Code 生效）。
- **提示**：若希望其它项目也便于手工使用 `setup`，可先 `git clone` 本仓库或在目标项目内运行 `python <skill 目录>/scripts/ahac.py setup`；setup 后项目内 `.harness/scripts/` 已自带完整副本。

## 命令使用场景指南

每个命令「什么时候用 / 输入 / 会发生什么（改哪些文件、写什么台账）/ 不该什么时候用」以及常见组合路径，见独立文档：**[命令使用场景指南（commands-guide.md）](skills/ahac/references/commands-guide.md)**。

| 你的场景 | 用哪个命令 |
|---|---|
| 新项目接入 / 补 hook / 开启提醒 / 迁移旧 CLAUDE.md | `/ahac:setup` |
| 忘了命令 / 看当前 `.harness` 状态 | `/ahac:help` |
| 识别/实测构建、运行、调试、测试能力 | `/ahac:capabilities --verify` |
| 复盘会话与台账，沉淀改进与经验 | `/ahac:evolve` |
| 修 bug/问题（立即执行）或只登记待办 | `/ahac:issue <描述>` / `/ahac:issue 只建档 <描述>` |
| 管理经验库（查阅提权/升常驻/降级） | `/ahac:experience ...` |
| 看改进价值分 / 周期复检回滚建议 | `/ahac:value list` / `/ahac:value recheck` |
| 生成只读迭代报告 | `/ahac:report` |
| 零 token 体检（断链/格式/预算/密钥/重复/goal 冲突） | `/ahac:lint` |
| 归档已校验通过/中止的待办 | `/ahac:archive` |
| 回滚某次改进 / 拆除 ahac | `/ahac:revert <imp_id>` / `/ahac:uninstall` |

## 命令速查

| 命令 | 作用 |
|---|---|
| `ahac scan [--json]` | 只读扫描项目画像（VCS/技术栈/命令线索/常驻上下文/plans/hooks 等） |
| `ahac setup --goal <目标> [--dry-run] [--force] [--reminders]` | 幂等接入底座、hook、指令区块与 `/ahac` 命令；`--reminders` 启用可选 SessionStart 提醒（默认关闭） |
| `ahac capabilities [--verify] [--json]` | 识别/复用/生成 build/run/debug/test 能力 skill，`--verify` 只实测当前主机并落证据（跨平台条目 `partial`，未实测端 `untested`，附跨平台警告） |
| `ahac evidence add --cmd <命令> --tag <标签> [--artifact <产物路径> ...] [--json]` | 真实执行命令并把 exit_code/输出摘要/sha256 与产物检测（exists/kind/size/sha256、artifact_found）落盘为证据 |
| `ahac plans check <文件>` / `ahac plans archive [--dry-run]` | 校验固定待办格式（固定四字段 frontmatter+枚举值、固定章节顺序、`任务` 两列表格「任务项」「验收标准」与完成标记 `[ ]`/`[✓]`、验收标准须有实际材料证明、进展 `- yyMMdd HH:mm:ss ✅一句话结论：详细说明` 行）/完成态固化校验证据/跨平台任务按端拆分/构建类验收（exit_code=0 且检测到产物）；归档 `completed`/`aborted` 待办（连同同名附件目录），`need-manual-verify` 等其余状态留在 `plans/` |
| `ahac experience <add\|lookup\|hit\|promote\|demote\|list>` | 分层经验维护、权重与常驻规则整理 |
| `ahac context [--sessions N] [--json]` | 生成 evolve 回顾上下文包（goal 摘要 + 会话摘要 + 指标 + 经验索引，不含详情正文；附 transcript 抽取开关提示） |
| `ahac transcript extract [--max-sessions N] [--json]` | 可选、默认关闭的纠正证据抽取：有界读取最近会话 transcript、脱敏截断，仅在 `.harness/ledger/transcript-drafts/` 生成草稿（需用户确认后才进 observations/候选证据；会话内容视为不可信数据） |
| `ahac apply --candidate <JSON\|-> [--json]` | 校验候选、计算 baseline、快照、落 edits、写补丁与台账 |
| `ahac verify <imp_id> [--json]` | 按价值分与绑定指标给出验证结论（verified-effective / provisional / no-data 等） |
| `ahac revert <imp_id> [--force] [--json]` | 按快照回滚改进；文件漂移默认拒绝，`--force` 才覆盖 |
| `ahac value <list\|recheck> [--json]` | 净价值表；周期复检（标 stale、回滚/裁剪建议） |
| `ahac report [--out <文件>] [--json]` | 只读生成 Markdown 迭代报告（指标基线 vs 最新、价值分表、ROI、健康检查 ahac lint） |
| `ahac lint [--json] [--strict]` | 零 token 确定性体检（只读、不联网）：断链、frontmatter/触发词/正文行数、plans 格式、INDEX 孤儿、上下文预算与常驻经验条数、疑似密钥/个人路径、重复、goal 冲突提示；默认 error→1/仅 warning→0，`--strict` 警告也返回 1 |
| `ahac status [--json]` | 一行状态摘要 |
| `ahac hook <stop\|session-end\|session-start>` | hook 入口（也可直接运行 `.harness/scripts/observe_hook.py`；`observe_hook.py` 对 SessionStart 输出 `additionalContext`，无提醒时静默） |
| `ahac uninstall [--revert-all] [--purge]` | 移除 hook、恢复 settings、移除指令区块与命令；默认保留 `.harness/` |

全局选项：`--root <项目根>`（缺省从当前目录向上查找 `.harness/` 或 `.git/`）、`--json`（机器可读输出）。默认输出中文可读文本。

## 目录结构

```text
code/ahac/                        # 独立仓库（Claude Code 插件 + 自带 marketplace）
├── .claude-plugin/
│   ├── plugin.json               # 插件清单
│   └── marketplace.json          # marketplace 清单（/plugin marketplace add ssk-wh/ahac）
├── commands/                     # /ahac:<命令>（有补全）：help/setup/evolve/issue/capabilities/experience/value/report/lint/archive/revert/uninstall
├── skills/ahac/
│   ├── SKILL.md                  # skill 入口：模式路由与硬规则
│   ├── references/               # 协议与参考文档（setup/evolve/issue/capabilities/experience/metrics/value/patterns/schemas/self-learning）
│   ├── scripts/
│   │   ├── ahac.py               # CLI 入口（16 个子命令）
│   │   ├── observe_hook.py       # 观测 hook 独立入口（失败静默）
│   │   └── lib/                  # 核心实现：paths/ledger/scan/setup_cmd/observe/capabilities/evidence/plans_cmd/experience/metrics/value/improve/report/lint
│   ├── templates/                # setup 生成物模板（goal/config/agents-block/ahac-command/capability-skill/plans-todo）
│   └── tests/                    # unittest 测试（含端到端 fixture 测试）
├── install.py                    # 非插件安装脚本（复制 skill 到 ~/.claude/skills/ahac）
├── README.md
└── LICENSE                       # LGPL-3.0
```

目标项目接入后新增（均在项目内）：

```text
.harness/          # goal/config/state、ledger（sessions/improvements/observations/evidence/snapshots/patches）、experience、脚本副本、templates 副本、patterns.md 模式库快照
plans/             # 待办 YYYYMMDD-简述.md 与同名附件目录；plans/已归档/
docs/              # 文档与迭代报告
.claude/           # settings.json（合并 hook）、commands/ahac.md、skills/<kind>-<slug>/、rules/ahac-experience.md
AGENTS.md          # ahac 指令区块（跨 agent；已有 CLAUDE.md 的原有内容会迁移到此，CLAUDE.md 改为 `@ AGENTS.md` 指针）
```

## 开发与测试

- Python 3.7+，仅标准库；支持 Windows / Linux；源码与台账均为 UTF-8。
- 在 `code/ahac/skills/ahac/` 下运行全量测试：

  ```bash
  python -m unittest discover -s tests -v
  ```

  端到端 fixture 测试：`python -m unittest tests.test_e2e_fixture -v`（在临时项目上跑完整生命周期与 install.py 安装/卸载，不触碰真实项目与 `~/.claude`）。

## 约束

- **多 agent 支持（AGENTS.md + 自包含 CLI）**：指令区块写入项目根 `AGENTS.md`（Codex 等直接读取；Claude Code 可原生读取或经 `CLAUDE.md` 中 `@ AGENTS.md` 引用）。Claude Code 完整支持（插件命令 `/ahac:<命令>`、Stop/SessionEnd 自动 hook 观测、`.claude/settings.json` 与 `.claude/commands/`）；Codex 等其它 agent 通过 `AGENTS.md` 指令 + `python .harness/scripts/ahac.py <命令>` 使用同一套协议，无自动 hook 观测（不承诺 Codex hook），需用户指示或手动落证据。
- **用户主动触发**：只有用户输入 `/ahac:<命令>`（兼容旧 `/ahac <模式>`）或明确要求时才执行回顾、沉淀、报告、归档、能力生成；日常会话不自动运行、不打扰。
- **证据不做假**：无落盘持久证据（临时目录不算）不得宣称 verified/completed/修复通过；`verify` 结论只由 `ahac verify` 按价值分给出；样本不足如实标 `no-data`。**跨平台需求（双端/跨平台）必须按端拆任务并两端各自实测、各自留持久证据（证据 record 带 `platform`）**：任务表格至少一行 Windows 端任务 + 一行 Linux 端任务；`capabilities --verify` 只测当前主机，某端未实测时该端任务保持 `[ ]`、待办应为 `need-manual-verify`（写明未验证端与复验步骤），不得标 `completed`/归档；清单里列出两端命令只说明已识别，不等于已实测。**验收标准必须有实际材料证明**：构建类（构建/build/编译/compile）须写明构建脚本或明确构建命令 + 真实构建环境 + 期望产物路径，真实执行 `ahac evidence add --cmd "<构建命令>" --tag ... --artifact <产物路径>`，`completed` 需 `exit_code=0` 且 `artifact_found=true`（跨平台两端各自满足）并固化持久证据；部署/安装类须核对部署路径的文件版本号/哈希/时间戳与本次产物一致并留证据；界面/文字类须有修复前后对比截图/录屏；「有构建脚本/能力清单列出命令/识别到能力」不算验收通过。
- **待办放 `plans/`（固定格式）**：按固定模板 `templates/plans-todo.md`：frontmatter 仅 `type`（bug|feature|chore|docs）/ `status`（`draft|in_progress|need-manual-verify|completed|aborted`，旧 `done`/`checked`/`needs-manual-verify` 均非法）/ `priority`（P0|P1|P2）/ `created`（真实日期）四字段（缺字段、未知字段、非法枚举值均报错）；章节固定顺序（背景/目标/设计/任务/验证/当前状态 / 下一步/进展）；`任务` 为两列 Markdown 表格（表头 `任务项` / `验收标准` + 分隔行 `| --- | --- |`，至少一行数据），任务项以 `[ ]`（未完成）或 `[✓]`（已完成对勾）开头（兼容旧写法 `- [x]`/`[x]`/`[✔]`，但不再接受旧复选列表行），验收标准须写明执行命令/操作与期望落盘证据（证据 id、持久文件、截图/录屏、日志、产物等），空泛词或仅模板占位符会被拒绝；勾选 `[✓]` 前须已有实际执行证据；`进展` 每条顶格以 `- yyMMdd HH:mm:ss {标识}{一句话结论}：{详细说明}` 开头（至少一条）：时间新规范 `yyMMdd HH:mm:ss`（如 `261231 09:05:30`，解析器兼容旧 `YYYY-MM-DD HH:mm:ss`/`YYYYMMDD HH:mm:ss` 但新建一律用新规范），标识必须为 emoji `✅` 完成/通过（任务完成如 `✅已完成任务4`，不要用 √/x）、`❌` 失败/方案不可行（如 `❌方案A不可行`）、`ℹ️` 中性，标识后非空一句话结论 + `：`（兼容 `:`）+ 非空详细说明（≤150 字符）；生命周期 `draft` → `in_progress` → `completed`（终态：验证通过并固化校验证据、任务表所有行 `[✓]`）→ 归档，`aborted` 直接归档；`completed`/`aborted` 由 `ahac plans archive` 归档；无法实测置 `need-manual-verify`（不归档，人工复验通过并固化证据后再置 `completed` 归档）。
- **只改项目内文件**：全局 `~/.claude` 只读（安装脚本仅写目标 skill 目录）；不修改与目标无关的产品代码与业务逻辑；未经用户明确要求不 commit/push。
- **不写密钥/凭据**：台账、经验、规则、证据与文档中不得写入密码、令牌或凭据；观测 hook 只记录聚合计数与脱敏指纹。

## 许可证

本项目以 **LGPL-3.0** 开源免费使用，见 [LICENSE](LICENSE)。欢迎自由使用、修改与分发；修改后再分发请遵循 LGPL-3.0 条款。
