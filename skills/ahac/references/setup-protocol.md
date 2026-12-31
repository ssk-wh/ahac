# Setup 协议（`/ahac setup`）

仅在用户主动输入 `/ahac setup` 或明确要求「搭建 / 接入自我迭代 harness」时执行。目标：把项目扫描成画像，用最少访谈确认工作目标，幂等写入 `.harness/` 底座与最小注入，并识别/复用/生成能力 skill。

## 1. 扫描（scan）

运行：

```bash
python .harness/scripts/ahac.py scan --json
# 首次尚未 setup 时，用 skill 源码：python <skill 目录>/scripts/ahac.py scan --json
```

`scan` 只读输出项目画像 JSON，包含：VCS/分支状态、技术栈与清单文件（`package.json`/`Makefile`/`pyproject.toml`/`CMakeLists.txt`/`Cargo.toml`/`go.mod`/`*.csproj`/`Dockerfile` 等）、构建/运行/调试/测试命令线索、已有指令文件（`AGENTS.md` 为 ahac 写入目标，`CLAUDE.md` 为 Claude Code 常见既有文件）与 `.claude/` 下 rules/skills/hooks/commands、`plans/` 待办与停滞项、memory 索引、常驻上下文字符数、`.harness/` 是否已存在。

把已有 hooks/指令文件/配置在摘要里展示给用户，避免冲突；若项目已有 `.harness/`，进入「已接入」分支，只补差异不重复生成。

## 2. 访谈（合并一条消息，最多 3 问）

若项目已有 `CLAUDE.md`/`AGENTS.md`/`plans/` 等能推断目标与任务类型，**先给出草案请用户确认**，不要空问。否则合并一条消息最多问 3 个问题：

1. 工作目标 / 当前重点是什么？
2. 反复出现的任务类型有哪些（如定位缺陷 / 代码评审 / 构建验证 / 文档整理）？
3. 明确不做的事与红线（非目标、禁止改动的范围、提交/推送约束）？

对话中不一次抛大量问题；用户已回答的信息不再追问。

## 3. goal.md 草案确认

把用户回答整理成 `goal.md` 草案（工作目标 / 当前重点 / 反复出现的任务类型 / 非目标·红线 / 完成标准）请用户确认。`ahac setup --goal` 接受目标文本或包含目标的文件路径；未提供 `--goal` 时写入待补充占位（`config.setup.goal_set=false`），此时应提醒用户补充 `.harness/goal.md`。

## 4. 执行 setup

```bash
python .harness/scripts/ahac.py setup --goal "<目标文本或文件>" [--dry-run] [--force] [--reminders] [--json]
```

- `--dry-run`（别名 `--print`）：只展示将写入/确保的路径与 hooks 变更，不落盘。
- `--force`：已有同名 `.harness` 文件先备份为 `<name>.ahac-bak` 再覆盖；默认已有文件保留不覆盖（在结果 `skipped` 中列出）。
- `--reminders`：启用可选 `SessionStart` 提醒（默认关闭、零打扰）：额外注册带 `"ahac": true` 标识的 `SessionStart` hook（命令同为 `python "<项目根>/.harness/scripts/observe_hook.py"`），并在**新生成**的 `.harness/config.json` 中置 `reminders.enabled=true`；不带该标志时不注册 SessionStart hook 且新配置 `reminders.enabled=false`（若已有配置默认不覆盖，重跑不加 `--reminders` 只移除残留的 ahac SessionStart hook）。提醒仅在距上次 evolve 的会话数达到 `thresholds.evolve_every_sessions`（按 `sessions.jsonl` 聚合会话、以 `state.last_evolve` 截断计算）或有到期待验证的改进（`applied_sessions` 旧计数或 `applied_at` 之后会话数达到 `verify_after_sessions`）时输出 ≤1 行，否则静默。
- `--json`：机读结果（`written`/`skipped`/`hooks_added`/`reminders`/`backup`/`hook_command`/`settings_ok`/`error`）。

生成物（幂等，重复 setup 不重复追加）：

- `.harness/goal.md`、`.harness/config.json`、`.harness/state.json`
- `.harness/ledger/sessions.jsonl`、`improvements.jsonl`、`observations.md`、`generalizations.md`
- `.harness/ledger/evidence/`、`snapshots/`、`patches/`（含 `.gitkeep`）
- `.harness/experience/INDEX.md`（初始只有表头）
- `.harness/capability-manifest.json`（初始 `{"v":1,"project":..., "skills":[]}`）
- `.harness/scripts/`（复制 `ahac.py`、`observe_hook.py`、`lib/` 等，自包含可离线运行）
- `.harness/patterns.md`（从 skill `references/patterns.md` 复制的跨项目模式库快照，供访谈草案与 evolve 参考；已有文件重跑不覆盖以保留项目内新增模式；从目标项目内 `.harness/scripts/ahac.py` 离线重跑且无 skill `references/` 时跳过复制、不报错）
- `.claude/commands/ahac.md`（`/ahac` 用户触发命令，路由到本 skill 的 `SKILL.md` 与 `references/`）
- 目录 `plans/`、`plans/已归档/`、`docs/`
- 指令区块追加到项目根 **`AGENTS.md`**（跨 agent 通用：Codex 等直接读取；Claude Code 可原生读取或通过 `CLAUDE.md` 中 `@ AGENTS.md` 指针引用）：已存在则在末尾追加/替换 `<!-- ahac:begin --> ... <!-- ahac:end -->` 区块，区块外内容保留；不存在则新建。
  - **`CLAUDE.md` → `AGENTS.md` 迁移（项目根已有 `CLAUDE.md` 时）**：
    1. 先确保 `CLAUDE.md` 中除 ahac 区块与 `@ AGENTS.md` 指针之外的原有内容原样保留在 `AGENTS.md`：`AGENTS.md` 尚未包含该内容则追加（`AGENTS.md` 不存在则连同 ahac 区块一起新建）；已包含则不重复追加；
    2. 随后把 `CLAUDE.md` 内容改写为固定指针 `@ AGENTS.md`（文件内容恰为 `@ AGENTS.md\n`）；
    3. 幂等：重跑 setup 时 `CLAUDE.md` 已是 `@ AGENTS.md` → 不重复追加；用户之后若又在 `CLAUDE.md` 写入新内容，重跑 setup 会把未出现在 `AGENTS.md` 中的新内容追加过去后再次简化为指针；
    4. 项目**没有** `CLAUDE.md` 时不创建它，只写 `AGENTS.md`。
  - **旧安装迁移**：若 `CLAUDE.md` 仍含 `<!-- ahac:begin --> ... <!-- ahac:end -->` 区块，同样按上述规则迁移：区块外原文保留/追加到 `AGENTS.md`、旧区块不迁入、`CLAUDE.md` 改为 `@ AGENTS.md` 指针（不再删除旧文件）；`.harness/state.json` 的 `setup` 键同时由 `claude_md_*` 迁移为 `agents_md_created` / `agents_md_existed` / `agents_md_trailing_newline`。
- `.claude/settings.json` 合并追加 `Stop` 与 `SessionEnd` hook 条目（带 `"ahac": true` 标识，命令为 `python "<项目根>/.harness/scripts/observe_hook.py"`）；加 `--reminders` 时再追加 `SessionStart` 条目（`observe_hook.py` 在有提醒时输出 `hookSpecificOutput.additionalContext`，无提醒时静默）。首次改动前备份为 `.claude/settings.json.ahac-bak`（已有备份不覆盖），只合并追加不删除用户已有 hooks/settings。

冲突与失败处理：

- `settings.json` 解析失败或结构非法：整体中止、不写任何文件，返回非零并报错。
- setup 不会覆盖已有 `.harness` 文件（除非 `--force`），也不会覆盖已有非 ahac 内容。
- 提示检查 `.gitignore`（是否忽略 `.harness/` 台账或保留入库由项目决定；CLI 不改 `.gitignore`）。

## 5. 能力 skill：复用优先 / 缺才生成 / 实测

```bash
python .harness/scripts/ahac.py capabilities --verify
```

按 [capabilities.md](capabilities.md) 识别 build/run/debug/test，优先复用已有匹配的项目/全局 skill，缺失才生成带 `<!-- ahac:generated -->` 的 `.claude/skills/<kind>-<slug>/SKILL.md`；写 `.harness/capability-manifest.json`。`--verify` 会真实执行候选命令（cwd=项目根、超时 60s）写证据，通过标 `verified`，失败/未实测如实标 `inferred`，严禁宣称未实测为 verified。

## 6. 输出摘要与收尾

向用户输出接入摘要：

- 写入/保留/跳过文件清单、settings 备份路径、hook 事件与命令、关闭方式（`config.observe.enabled=false` 或 `uninstall`）；
- 能力 skill 清单（类型 / 名称 / 状态 reused|generated / verified|inferred / 证据 id / 命令）；
- 下一步：确认 `.harness/goal.md`，正常进行一轮工作后由用户触发 `/ahac evolve` 开始回顾；Codex 等非 Claude Code agent 已读取 `AGENTS.md`，直接运行 `python .harness/scripts/ahac.py <命令>` 按同一协议执行（见下节）。
- 不自动 `git commit`；是否提交按项目规范由用户决定。

## 7. 多 agent 支持（Claude Code 与 Codex 等）

- **通用指令文件**：`AGENTS.md` 是 ahac 的权威指令文件，Codex 等读取 `AGENTS.md` 的 agent 会自动获得 ahac 的使用约束与命令入口。Claude Code 可原生读取 `AGENTS.md`；项目已有 `CLAUDE.md` 时 setup 会把其原有内容迁移到 `AGENTS.md` 并把 `CLAUDE.md` 改为 `@ AGENTS.md` 固定指针，使 Claude Code 继续通过该指针读到同一份指令；项目原本没有 `CLAUDE.md` 则不会创建它。
- **Claude Code（完整支持）**：插件命令 `/ahac:<命令>`（有补全）、`Stop`/`SessionEnd` hook 自动观测会话聚合信号写入 `.harness/ledger/sessions.jsonl`、`.claude/settings.json` hook 与 `.claude/commands/ahac.md`。
- **Codex 等其它 agent（AGENTS.md + 自包含 CLI）**：直接运行项目内自包含 CLI `python .harness/scripts/ahac.py <命令>`（`scan` / `setup` / `evidence add` / `plans check|archive` / `experience` / `context` / `apply` / `verify` / `revert` / `report` / `value` / `status` / `uninstall`），plans、证据、经验、价值分与报告流程与 Claude Code 完全一致。**无自动 hook 观测**：Codex 等不会自动调用 `observe_hook.py`，需由用户指示（如「ahac <子命令>」）或 agent 主动执行 `ahac evidence add` 落盘证据、手工在 `.harness/ledger/observations.md` 或 `sessions.jsonl` 记录观测；`--reminders` 的 SessionStart 提醒也仅对 Claude Code 生效。

## 卸载（`/ahac uninstall`）

```bash
python .harness/scripts/ahac.py uninstall [--revert-all] [--purge] [--json]
```

- 默认：移除 `settings.json` 中所有带 ahac 标识的 hook 条目（`Stop`/`SessionEnd`，以及启用提醒时注册的 `SessionStart`）；若去除后与 `.claude/settings.json.ahac-bak` 内容一致则整文件恢复并清理备份；移除 `AGENTS.md` 中 `<!-- ahac:begin --> ... <!-- ahac:end -->` 区块并还原尾部换行（仅 ahac 创建且移除后为空时删除文件）；**不改写/不删除** `CLAUDE.md` 中的 `@ AGENTS.md` 指针文件（`AGENTS.md` 里由 `CLAUDE.md` 迁移来的原有内容保留；仅当 `CLAUDE.md` 还残留旧 ahac 区块时才移除该旧区块）；删除 `.claude/commands/ahac.md`；**保留** `.harness/` 台账与已应用的改进（规则/脚本/skill 已是项目资产）。旧安装 state 中仅有 `claude_md_created` / `claude_md_existed` / `claude_md_trailing_newline` 时卸载会自动兼容读取（`agents_md_*` 优先）。
- `--revert-all`：先按快照回滚全部未回滚且带快照的活跃改进，再拆底座。
- `--purge`：同时删除 `.harness/`（会丢失审计与回滚数据，执行前应向用户确认告警）。
- 幂等：无 ahac hook/区块时安全返回。
