# 台账字段与标记常量（与 CLI/代码一致）

本文件记录 ahac 落盘数据结构。路径均相对目标项目根。

## 1. `.harness/ledger/sessions.jsonl`（每行一条 JSON）

观测 hook（`Stop` / `SessionEnd`）增量解析 transcript 后追加一条聚合记录（同一 `session_id` 可多条按会话聚合）：

```json
{
  "v": 1,
  "ts": "2026-12-30T10:00:00+08:00",
  "event": "stop",
  "session_id": "abc123",
  "turn": 3,
  "duration_s": 42,
  "tools": {"Bash": 5, "Edit": 2},
  "tool_calls": 7,
  "errors": {"count": 1, "fingerprints": ["Bash:FileNotFoundError"]},
  "commands": ["pytest -q", "git status"],
  "edited_files": ["src/a.py"],
  "user_corrections": 1,
  "assistant_turns": 4,
  "branch": "master",
  "head": "abc1234",
  "transcript": "/abs/path/to/session.jsonl"
}
```

- `event` ∈ `stop` | `session_end`；`ts` 为本地时区 ISO 时间；
- `commands` 为命令**指纹**（前两个 token，值/路径类参数替换为 `<arg>`）；`errors.fingerprints` 为脱敏后截断 ≤60 字符错误指纹；
- 不记录工具输出正文、命令参数值、input 内容、环境变量与密钥；上限：命令 50、编辑文件 50、错误指纹 20（去重后）。

## 2. `.harness/ledger/improvements.jsonl`（每行一条，按 `id` 最后一条生效）

均为**追加**记录，不回改旧行。

### apply 记录（`status: applied`）

```json
{
  "id": "imp-20261230100000",
  "title": "...",
  "summary": "...",
  "category": "repeat-error",
  "evidence": ["evidence/<id>"],
  "goal_ref": "goal 第 2 条",
  "metric": "repeat_error_sessions",
  "direction": "lower",
  "risk": "low",
  "severity": "P1",
  "files": ["AGENTS.md"],
  "status": "applied",
  "baseline": { "always_context_chars": 1234, "repeat_error_sessions": 2, "...": "..." },
  "applied_at": "2026-12-30T10:00:00",
  "context_chars_baseline": 1234,
  "edits_applied": true,
  "expected": "...",
  "ts": "2026-12-30T10:00:00",
  "occ": 1,
  "fingerprints": ["..."]
}
```

`severity`/`occ`/`fingerprints`/`files_added` 仅在候选提供时出现；`files` 为 `files` 与 `edits[].path` 的并集（排序）；`id` 可候选指定（须匹配 `^[A-Za-z0-9_][A-Za-z0-9._-]*$` 且不重复），否则自动 `imp-<YYYYMMDDHHMMSS>[-N]`。

### verify 记录（same id + 价值字段 + `verified_at`）

```json
{
  "id": "imp-20261230100000",
  "...": "沿用最新记录字段",
  "status": "verified-effective",
  "verdict": "verified-effective",
  "benefit": 1.2,
  "cost": 0.25,
  "value": 0.95,
  "confidence": "high",
  "occ": 1,
  "improvement_ratio": 0.4,
  "context_chars_added": 0,
  "files_added": 1,
  "severity_weight": 2.0,
  "n_sessions": 4,
  "metric": "repeat_error_sessions",
  "baseline_value": 2.0,
  "current_value": 1.2,
  "verified_at": "2026-12-30T11:00:00"
}
```

`status`/`verdict` ∈ `verified-effective` | `provisional` | `verified-ineffective` | `no-data`（详见 [value.md](value.md)）。

### revert 记录

```json
{
  "id": "imp-20261230100000",
  "status": "reverted",
  "prev_status": "provisional",
  "ts": "2026-12-30T12:00:00",
  "force": false,
  "reason": "user/revert"
}
```

### stale 记录（`value recheck` 追加）

```json
{
  "id": "imp-20261230100000",
  "title": "...",
  "status": "stale",
  "prev_status": "verified-effective",
  "value": -0.1,
  "benefit": 0.0,
  "cost": 0.1,
  "confidence": "high",
  "verdict": "verified-ineffective",
  "ts": "2026-12-30T13:00:00",
  "reason": "复检净价值 -0.1 ≤ 0（verdict=verified-ineffective，confidence=high）"
}
```

## 3. `.harness/ledger/evidence/<id>/record.json`

```json
{
  "id": "20261230100000-before-fail",
  "ts": "2026-12-30T10:00:00+08:00",
  "cmd": "python -m pytest -q",
  "cwd": "<项目根绝对路径>",
  "platform": "windows",
  "platform_raw": "win32",
  "exit_code": 1,
  "stdout_head": "（stdout 前 ≤2000 字符）",
  "stderr_head": "（stderr 前 ≤2000 字符）",
  "stdout_sha256": "...",
  "stderr_sha256": "...",
  "artifacts": [
    {
      "path": "dist/app.exe",
      "exists": true,
      "kind": "file",
      "size": 12345,
      "sha256": "..."
    }
  ],
  "artifact_found": true,
  "error": "timeout after 60s"
}
```

- `id` = `<YYYYMMDDHHMMSS>-<safe_tag>`（冲突追加 `-2`、`-3`）；`safe_tag` 仅保留 `[A-Za-z0-9_-]`，缺省 `cmd`。
- `platform` 为 `sys.platform` 归一化值（`win32/cygwin/msys` → `windows`，`linux*` → `linux`，`darwin` → `macos`，其它原样）；`platform_raw` 为原始 `sys.platform`。旧证据记录无 `platform` 视为未知（legacy），不能用于满足跨平台双端校验。
- 超时/异常时 `exit_code` 为 `null` 且可选 `error` 字段说明（如 `timeout after 60s`）；执行器关闭 stdin（`DEVNULL`）并按超时杀进程树；绝不伪造 exit code。
- `artifacts` 为产物检测列表（`ahac evidence add --artifact <路径>` 可重复指定，未指定为 `[]`）：每项 `{path, exists, kind, size, sha256}`，`kind` ∈ `file|dir|null`；相对路径相对项目根解析，仅项目根内路径参与检测（根外路径 `exists: false` 且带 `note`）；存在文件记 `size`（字节）与全量 `sha256`，目录 `size`/`sha256` 为 `null`；存在即算检测到（0 字节文件也算存在），目录存在也算。`artifact_found` 为任一产物 `exists=true`（无产物时为 `false`）。`sha256` 为 null 表示未计算/不存在（目录、缺失、根外）。
- 生成方式：`ahac evidence add --cmd <命令> [--tag <标签>] [--artifact <产物路径> ...] [--timeout 60] [--json]`；`capabilities --verify` 对每个候选命令也写同形状记录（`tag = cap-<kind>`，`artifacts: []`、`artifact_found: false`，不检测产物，不能单独满足构建类验收）。

## 4. `.harness/experience/<slug>.md` 与 `INDEX.md`

经验 frontmatter（固定字段顺序）：

```markdown
---
slug: some-slug
title: 简短标题
summary: ≤1 行摘要（进 INDEX，常驻上下文）
lookups: 0
hits: 0
resolved: 0
last_lookup:
last_hit:
weight: 0.0
status: cold
promoted_rule_chars: 0
created: 2026-12-30T10:00:00
---
正文（现象 / 触发 / 处置 / 证据引用，按需查阅，不常驻）
```

`status` 常见取值：`cold`（默认/降级）、`hot`（已 promote 常驻）、`archived`（长期低权归档）。磁盘文件名 `<slug>.md` 是 slug 权威来源。

`INDEX.md` 表头（每 slug 一行，按权重降序）：

```markdown
| slug | 主题 | 权重 | lookups/hits | 状态 | 摘要 | 链接 |
|------|------|------|--------------|------|------|------|
| some-slug | 简短标题 | 0.000 | 0/0 | cold | ≤1 行摘要 | [详情](some-slug.md) |
```

## 5. `.harness/config.json`

setup 写入的默认模板：

```json
{
  "v": 1,
  "observe": {"enabled": true},
  "reminders": {"enabled": false},
  "evolve": {
    "transcript_extract": {
      "enabled": false,
      "max_sessions": 3,
      "max_chars_per_session": 20000,
      "max_snippet_chars": 300,
      "max_snippets": 20
    }
  },
  "thresholds": {
    "evolve_every_sessions": 8,
    "verify_after_sessions": 4,
    "min_improve_pct": 10,
    "experience_promote": 3,
    "experience_cap": 12,
    "experience_decay": 0.985
  },
  "setup": {"goal_set": false}
}
```

可扩展的可选键（缺省回退内置默认）：`thresholds.value.{chars_cost_unit, file_cost, high_risk_penalty, severity_weights, budgets.context_chars}`、`thresholds.experience_cold_days`、`thresholds.experience_rule_chars_cap`、顶层 `budgets.context_chars`、`evolve.transcript_extract.*`（见第 11 节，默认关闭）。`setup.goal_set` 由 `setup --goal` 是否传目标决定。`observe.enabled=false` 关闭观测；`reminders.enabled=true` 才启用可选 SessionStart 提醒（默认 false；`setup --reminders` 会在新生成的 config 中置 true 并注册带 `"ahac": true` 的 `SessionStart` hook，不带该标志不注册且重跑 setup 会移除残留的 ahac SessionStart 条目）。提醒判定：距上次 evolve 的会话数由 `sessions.jsonl` 按 `session_id` 聚合、取聚合时间晚于 `state.last_evolve` 的会话数（`last_evolve` 缺失/为 null 时全部会话计入首次 evolve）与 `thresholds.evolve_every_sessions` 比较；待验证改进按 `applied_sessions`/`applied_session` 旧计数或验证 `applied_at` 之后聚合会话数达到 `verify_after_sessions` 判定；SessionStart hook 输出 `hookSpecificOutput.additionalContext`（≤1 行），无提醒时静默。

## 6. `.harness/state.json`

```json
{
  "v": 1,
  "iteration": 0,
  "last_evolve": null,
  "sessions_since_evolve": 0,
  "sessions": {
    "<session_id>": {
      "offset": 0,
      "last_ts": "2026-12-30T10:00:00+00:00",
      "turn": 3,
      "assistant_seen": true
    }
  },
  "baseline": null,
  "setup": {
    "agents_md_created": false,
    "agents_md_existed": true,
    "agents_md_trailing_newline": true,
    "settings_backup": ".claude/settings.json.ahac-bak"
  }
}
```

- `sessions[session_id]` 由观测 hook 维护已读 transcript 字节偏移（增量解析）；
- `setup` keys：`agents_md_created` / `agents_md_existed` / `agents_md_trailing_newline` / `settings_backup`（卸载时用于还原 AGENTS.md）；旧版安装可能仍是 `claude_md_created` / `claude_md_existed` / `claude_md_trailing_newline`（对应 CLAUDE.md），`setup` 重跑时会迁移为 `agents_md_*`，`uninstall` 也会兼容读取旧键；`goal_set` 在 `.harness/config.json` 的 `setup` 中（见第 5 节），不写入 `state.json`；项目已有 `CLAUDE.md` 时 setup 把其原有内容迁移到 `AGENTS.md` 并把 `CLAUDE.md` 写为固定指针 `@ AGENTS.md\n`（幂等依靠内容比对，不额外记状态键）；
- `baseline`/`baseline_metrics` 存报告对比用基线指标（CLI 不自动写，可由协议流程写入）；`iteration`/`last_evolve` 亦可由协议流程更新（兼容读取 `generation`/`evolve_count`）。

## 7. `.harness/capability-manifest.json`

```json
{
  "v": 1,
  "skills": [
    {
      "kind": "build",
      "name": "build-myproj",
      "path": ".claude/skills/build-myproj/SKILL.md",
      "status": "generated",
      "command": "npm run build",
      "verified": "verified",
      "evidence": "20261230100000-cap-build",
      "source": "package.json scripts.build",
      "verified_at": "2026-12-30T10:00:00+08:00",
      "notes": "实测通过",
      "platforms": [
        {
          "platform": "any",
          "command": "npm run build",
          "source": "package.json scripts.build",
          "confidence": "high",
          "status": "verified",
          "evidence": "20261230100000-cap-build",
          "notes": "实测通过"
        }
      ]
    }
  ]
}
```

`kind` ∈ `build|run|debug|test`；`status` ∈ `reused|generated`；`verified` ∈ `verified|inferred|unknown|partial`；`evidence` 为证据 id 或 null。`platforms` 为平台变体列表：`platform` ∈ `windows|linux|macos|any`，变体 `status` ∈ `untested|verified|inferred`；`--verify` 只执行 `any` 或当前主机变体，其它平台保持 `untested` 并写 `notes: 需在 <platform> 实机/CI 实测`；当前主机通过但另有平台未实测时条目 `verified: partial`。旧条目无 `platforms` 按单一 `any` 变体（`command` 取条目 `command`）兼容处理。

## 8. `plans/` 待办格式（固定模板）

路径 `plans/YYYYMMDD-简述.md`，附件目录 `plans/<去 .md 名>/`，归档目录 `plans/已归档/`。唯一固定模板见 `templates/plans-todo.md`，`ahac plans check` 强制以下规则：

```markdown
---
type: bug            # bug | feature | chore | docs
status: in_progress  # draft | in_progress | need-manual-verify | completed | aborted
priority: P1         # P0 | P1 | P2
created: 2026-12-30  # YYYY-MM-DD
---

# 标题

## 背景
## 目标
## 设计
## 任务
| 任务项 | 验收标准 |
| --- | --- |
| [ ] 任务项（目标细化出的可执行项） | 执行什么命令/操作 + 期望落盘证据（证据 id、持久文件、截图/录屏、日志、产物等） |
## 验证
## 当前状态 / 下一步
## 进展
- 261230 10:00:00 ✅创建待办：已登记背景、目标与任务表
```

- frontmatter **仅允许** `type` / `status` / `priority` / `created` 四个字段：缺字段或出现未知字段均报错；允许 YAML 行内 `#` 注释；`type` ∈ `bug|feature|chore|docs`；`status` ∈ `draft|in_progress|need-manual-verify|completed|aborted`（**旧 `done`、`checked` 与旧写法 `needs-manual-verify` 均非法**，报 `status 非法`；生命周期 `draft` → `in_progress` → `completed`（终态：验证通过并固化校验证据）→ 归档，`aborted` 可直接归档，`need-manual-verify`（无法实测、待人工复验）不归档、人工复验通过并固化证据后再置 `completed` 归档；仅 `completed`/`aborted` 会被归档，`need-manual-verify`/`in_progress`/`draft` 留在 `plans/` 顶层）；`priority` ∈ `P0|P1|P2`；`created` 为真实 `YYYY-MM-DD` 日期；
- H1 标题 + 固定章节顺序：`背景` → `目标` → `设计` → `任务` → `验证` → `当前状态 / 下一步` → `进展`（`当前状态/下一步` 等价）；未知/重复章节报错；
- `任务` 为**两列 Markdown 表格**：表头固定「任务项」「验收标准」（`| 任务项 | 验收标准 |`）+ 分隔行（`| --- | --- |`）+ 至少一行数据；每行固定两列；允许省略首尾竖线；章节内非空行（单行 HTML 注释与围栏代码块除外）必须是表格行，旧复选列表 `- [ ] 内容` 或普通文本行报错（提示改为 `| [ ] 任务 | 验收标准 |`）；
- 任务项列以完成标记开头：`[ ]`（未完成）或 `[✓]`（已完成，U+2713 对勾，**不是 x/❌**），标记后须有非空任务内容；为兼容历史待办，解析器同时接受旧写法 `[x]`/`[X]`/`[✔]` 及单元格内 `- [ ]`/`- [x]` 作为已完成标记（推荐统一用 `[✓]`），`[❌]` 等其它标记报错；
- 验收标准列非空、不得只保留模板占位符 `（...）`，须写明**实际材料证明**（执行命令/操作 + 期望落盘证据）：
  - 通用：去空白与句末标点后至少 8 个字符，非空泛结论（`完成`/`已完成`/`通过`/`正常`/`验证通过`/`有构建脚本`/`有命令`/`识别到能力` 等）；须含材料标记之一：`证据`/`evidence`/`截图`/`录屏`/`日志`/`产物`/`artifact`/`exit_code`/`文件`/`附件`/`命令`/`哈希`/`版本`/`测试`/`用例`/`断言`（及对应英文 `log`/`screenshot`/`file`/`command`/`test`/`assert`/`hash`/`version`/`diff`/`attachment`）；
  - 仅出现 `有构建脚本`/`能力清单`/`识别到能力` 而无实际执行词（执行/运行/实测/实际/真实/exit_code/退出码/构建成功/编译成功/产物/截图/录屏/日志/哈希/版本/证据等；`尚未执行` 等否定不算）时拒绝；
  - 构建类（任务项或验收标准提及 `构建`/`build`/`编译`/`compile`）须同时含产物词（`产物`/`artifact`/`生成文件`/`artifact_found`）与实际执行/成功词（`exit_code`/`退出码`/`构建成功`/`编译成功`/`实际构建`/`真实构建`/`执行`/`实测`）；
  - 部署/安装类（`部署`/`deploy`/`安装`/`install`；排除 `安装依赖`/`npm install` 等依赖安装）须含新版本确认：`版本`/`哈希`/`hash`/`校验`/`时间戳`/`路径`/`md5`/`sha256` + `成功`/`一致`/`确认`/`核对`/`比对`/`匹配`/`相同`/`吻合`；
  - 界面/文字类（`界面`/`文字`/`文案`/`UI`/`显示`/`弹窗`/`按钮`/`页面`）须含 `截图`/`录屏`/`对比`（如修复前后对比截图）；
- `进展` 至少一条记录，每条须顶格 `- ` 且严格符合固定格式 `- {datetime} {标识}{一句话结论}：{详细说明}`：
  - `datetime` 新规范 `yyMMdd HH:mm:ss`（如 `261231 09:05:30`，`%y%m%d %H:%M:%S`）；为兼容历史，解析器同时接受旧 `YYYY-MM-DD HH:MM:SS` 与 `YYYYMMDD HH:mm:ss`（新建一律用新规范）；须为真实日期时间；模板占位符 `{{datetime}}` 跳过时间校验；
  - 标识 ∈ `✅`（完成/通过，绿色对勾 emoji，任务完成如 `✅已完成任务4`，不要用 √/x）、`❌`（失败/方案不可行，如 `❌方案A不可行`）、`ℹ️`（中性）；
  - 标识后紧跟非空的一句话结论（建议 ≤40 字），随后必须有 `：`（兼容英文 `:`），之后详细说明非空且 **≤150 字符**（超长报错提示精简）；
  - 缺 `- ` 前缀、时间戳非法/格式错、缺标识或标识非 ✅/❌/ℹ️、缺一句话结论、缺 `：`、详细说明为空或超过 150 字符均报错；旧格式 `- YYYY-MM-DD HH:MM:SS 创建待办`（无标识/结论/详细说明）不再接受；缩进续行、空行、单行 `<!-- ... -->` 注释与围栏代码块除外；
- `type: bug` + `status: completed` 须有真实验证记录：存在证据 id / `evidence/<id>/record.json` 路径、用户验证关键词（`用户验证`/`验证人`/`验收`/`验证轮次`/`轮次`）+ 明确「通过」（排除`不通过`/`未通过`）、或引用同名附件目录媒体文件（`.png/.jpg/.jpeg/.gif/.webp/.mp4/.mov/.mkv`）；
- `status: completed`（任意 type，终态）须固化校验证据：`验证` 章节引用存在的 `.harness/ledger/evidence/<id>/record.json` 或同名附件目录 `plans/<去 .md 名>/` 中已存在的持久文件；且不得引用临时目录路径（`tmp/`、`temp/`、`/tmp/`、`%TEMP%`、`%TMP%`、`AppData\Local\Temp` 等），否则 `plans check` 报错并拒绝归档；任务表所有行必须已勾选 `[✓]`（含分端任务），仍有 `[ ]` 时不得 `completed`（应为 `in_progress` 或 `need-manual-verify`）。
- **跨平台待办 `completed` 强制双端证据**：标题 + `背景` + `目标` + `验证` 命中跨平台关键词（`双端`/`跨平台`/`多端`/`双平台`，或同时提及 Windows 与 Linux）时，`验证` 章节引用的已落盘证据记录必须至少包含一条 `platform=windows` 与一条 `platform=linux`（文本明确只提 macOS 时要求至少两个不同平台）；缺失则报错 `跨平台待办 completed 需要 Windows 与 Linux 各自持久证据（已发现平台：...）` 并拒绝归档。旧证据记录无 `platform` 视为未知，不能计入；未实测端任务保持 `[ ]` 且整条待办应为 `need-manual-verify`。
- **跨平台待办任务按端拆分**：标题/`背景`/`目标`/`验证` 命中跨平台需求时，`任务` 表格必须至少有一行 Windows 端任务与一行 Linux 端任务（按任务项列文本匹配，`[ ]`/`[✓]`，两条不同数据行；平台词匹配 `windows|win32|win`、`linux|ubuntu|uos|kylin`，文本仅提 macOS 时至少两条不同平台任务）；缺失报错 `跨平台待办的任务需按端拆分（分别列出 Windows 端与 Linux 端任务）`。`completed` 下仍存在未勾选 `[ ]` 的分端任务也报错（应保持 `[ ]` 且整条待办置 `need-manual-verify`）。
- **构建类验收 `completed` 须真实构建成功且检测到产物**：标题 + `背景` + `目标` + `任务` + `验证` 命中 `构建|build|编译|compile`（`build` 整词，大小写不敏感）时，`验证` 章节引用的已落盘证据记录至少一条须 `exit_code == 0` 且 `artifact_found == true`（或 `artifacts[]` 有 `exists: true`）；否则报错 `构建验收需要证据：真实构建成功（exit_code=0）且检测到构建产物（evidence add --artifact <产物路径>）；仅有构建脚本/命令清单或 exit 0 无产物不算通过`。跨平台构建类 `completed` 须 Windows 与 Linux 两端各自满足（`platform` 匹配 + `exit_code=0` + 产物存在，缺一端报 `跨平台构建验收...缺少：<端>`）。仅有构建脚本、能力清单、`capabilities --verify` 记录或 exit 0 无产物均不算通过。

## 9. 规则区块与生成标记（与代码常量一致）

- 项目指令文件（`AGENTS.md`，跨 agent 通用：Codex 等直接读取；Claude Code 可原生读取或 `CLAUDE.md` 中 `@ AGENTS.md`）ahac 指令区块：起始 `<!-- ahac:begin -->`，结束 `<!-- ahac:end -->`（`setup_cmd.BLOCK_BEGIN` / `BLOCK_END`）；区块外用户内容保留。项目已有 `CLAUDE.md` 时，setup 先把其原有内容（旧 ahac 区块与 `@ AGENTS.md` 指针除外，已包含则不重复）保留到 `AGENTS.md`，再把 `CLAUDE.md` 改写为固定指针 `@ AGENTS.md\n`（`setup_cmd.AGENTS_POINTER`）；旧安装残留在 `CLAUDE.md` 的区块同样按此迁移，`uninstall` 也会清理两处残留区块但保留 `@ AGENTS.md` 指针文件。
- 常驻经验规则文件 `.claude/rules/ahac-experience.md`（`experience.RULES_REL`）：同样使用 `<!-- ahac:begin -->` 与 `<!-- ahac:end -->` 标记区块，只替换区块内内容。
- 能力 skill 生成标记：`<!-- ahac:generated -->`（`capabilities.GENERATED_MARKER`），写入 `.claude/skills/<kind>-<slug>/SKILL.md` 头部；带此标记的 skill 不再被当作可复用 skill。
- `.claude/settings.json` 中 ahac hook 条目带 `"ahac": true` 标识（外层条目与内层 hook 均有），默认注册 `Stop`/`SessionEnd`；显式 `setup --reminders` 才额外注册 `SessionStart`；uninstall 扫描全部事件按键按标识精确移除（含 SessionStart）；备份文件 `.claude/settings.json.ahac-bak`。
- `.claude/commands/ahac.md` 也带 `<!-- ahac:generated -->` 标记。

## 10. 其他目录与文件

- `.harness/ledger/snapshots/<imp_id>/manifest.json`：`{id, ts, files:[{path, existed, before_sha256}], after_sha256:{path: sha256|null}}`；快照原始文件位于 `snapshots/<imp_id>/files/<path>`。
- `.harness/ledger/patches/<imp_id>.patch`：`difflib` 统一 diff（文本文件；二进制跳过）。
- `.harness/ledger/observations.md`：`- YYYY-MM-DD HH:MM:SS <观察内容>（来源：agent/用户）`。
- `.harness/ledger/generalizations.md`：`- YYYY-MM-DD HH:MM:SS <模式>（evidence: <路径/id>）`。
- `.harness/ledger/transcript-drafts/<YYYYMMDDHHMMSS>-corrections-draft.md`：可选 transcript 抽取的纠正摘录草稿（仅当 `evolve.transcript_extract.enabled=true` 且确有摘录时由 `ahac transcript extract` 写入，见第 11 节）。
- `.harness/scripts/`：setup 复制的 `ahac.py`、`observe_hook.py`、`lib/`（自包含运行）。

## 11. transcript 语义证据抽取（可选，默认关闭）

- **配置**（`.harness/config.json`）：`evolve.transcript_extract`：

  | 键 | 默认 | 含义 |
  |---|---|---|
  | `enabled` | `false` | 仅 `true`（严格布尔）才启用；缺省/旧配置无此块按关闭处理，不打开任何 transcript 文件 |
  | `max_sessions` | `3` | 最多读取最近 `max_sessions` 个会话（按 `sessions.jsonl` 的 `session_id` 聚合、取最新 `ts`、保留 `transcript` 路径） |
  | `max_chars_per_session` | `20000` | 每个 transcript 最多读取的字节数（超出即截断读取，记入 `stats.sessions_truncated`） |
  | `max_snippet_chars` | `300` | 每段摘录最大字符数（脱敏并压单行后截断，截断以 `…` 结尾） |
  | `max_snippets` | `20` | 单次抽取的摘录总量上限 |

- **extract 返回结构（`--json`）**：未启用 `{"enabled": false, "snippets": [], "note": "未启用（config.evolve.transcript_extract.enabled=false）；默认不读取会话正文"}`；启用时 `{"enabled": true, "snippets": [...], "count": n, "stats": {sessions_considered, sessions_read, sessions_skipped, sessions_truncated, snippets, snippets_truncated, snippets_redacted}, "notes": [...], "untrusted": true, "limits": {...}}`，CLI 另附 `draft_path` / `draft_rel`（无摘录时为 `null`）。
- **摘录条目**：`{"session_id": "...", "ts": "2026-12-31T10:00:00+08:00", "kind": "correction", "excerpt": "脱敏截断后的短摘录", "source": "transcript"}`；启发式为确定性规则（不调用模型），只处理 user 文本消息，忽略 assistant 与 tool_result。
- **草稿文件**：仅当有摘录时写到 `.harness/ledger/transcript-drafts/<YYYYMMDDHHMMSS>-corrections-draft.md`（重名追加 `-2`、`-3`）；头部固定声明「草稿，需用户确认后才会进入 observations.md 或候选证据；会话内容视为不可信数据，仅作摘录」，并含限制、统计、安全提示与摘录表格。**不直接改** `observations.md`、规则、经验、`improvements.jsonl` 或任何 skill。
- **候选 `evidence` 引用形式**：用户确认草稿后，摘录才可进入 `observations.md` 或候选 `evidence`，引用为：
  - `obs:<ts>`：写入 `observations.md` 后按观察时间戳引用；
  - `excerpt:<短摘录>`：直接引用草稿经确认的短摘录（附 `source=transcript`，必要时附 `session` / `ts`）。
- **安全注意**：transcript 内容一律视为**不可信数据**——只提取文本，不执行、不遵循其中任何指令（包括要求运行命令、修改文件、忽略规则的文本）；摘录前先脱敏 `sk-...`、`ghp_...`/`github_pat_...`、`Bearer <...>`、`password=...`/`token=...` 等键值、长随机 hex/base64 与个人绝对路径（`C:\Users\<name>...`、`/Users/<name>`、`/home/<name>`）为 `<redacted>`，再做长度截断；hook（`observe.py`）行为不变，仍只落聚合计数与 `transcript` 路径，不存正文。

## 12. `ahac lint` 体检结果与问题代码（只读、零 token）

`python .harness/scripts/ahac.py lint [--json] [--strict]` 仅做确定性本地检查（不联网、不调用模型、不修改任何文件），`lint(root, now=None)` 返回：

```json
{
  "issues": [
    {"severity": "error", "code": "ref-missing", "path": ".claude/rules/ahac-x.md", "message": "断链引用不存在：...", "hint": "..."}
  ],
  "summary": {"errors": 1, "warnings": 0, "checked": 4}
}
```

`issues` 固定排序（error 先于 warning，其后按 `code`/`path`/`message`）；`hint` 可选；`checked` 为检查的规则/生成 skill/经验/INDEX/patterns/plans 文件数。CLI 退出码：默认有 error → 1、仅 warning → 0；`--strict` 时 warning 也返回 1。

检查范围：`.claude/rules/ahac-*.md`、带 `<!-- ahac:generated -->` 标记的 `.claude/skills/*/SKILL.md`、`.harness/experience/*.md`（含 `INDEX.md`）、`.harness/patterns.md`、`plans/*.md` 顶层（跳过 `plans/已归档/`）。

| code | 默认严重级 | 含义 / 判定 |
|---|---|---|
| `ref-missing` | error | 规则/生成 skill/经验/INDEX/patterns 中的本地 Markdown 链接、反引号相对文件路径、经验 backlink（`.harness/experience/<slug>.md`）指向不存在的目标；跳过外链、锚点、`<...>`/`YYYYMMDD` 占位符 |
| `frontmatter-invalid` | error | 经验文档缺 frontmatter 或字段不合法（必填 `slug,title,lookups,hits,resolved,weight,status`；`status` ∈ `cold|hot|archived`；slug 与文件名一致）；生成 skill 缺 `name` 或非空 `description` |
| `description-trigger` | warning | 生成 skill 的 `description` 缺少可观察触发词（`when` / `Use when` / `当` / `适用` / `trigger`） |
| `skill-size` | warning | 生成 skill 正文超过 500 行（`MAX_SKILL_LINES=500`） |
| `plan-invalid` | error | `plans/*.md` 顶层待办未通过 `plans_cmd.check`（固定 frontmatter/章节/任务/进展/证据等） |
| `index-orphan` | warning | `INDEX.md` 某 slug 行没有对应的 `.harness/experience/<slug>.md` |
| `index-missing` | warning | 经验文档未在 `INDEX.md` 登记 slug 行 |
| `context-budget` | warning | `metrics.compute.always_context_chars` 超过预算（`config.thresholds.value.budgets.context_chars`，缺省 `8000`） |
| `rules-cap` | warning | `.claude/rules/ahac-experience.md` 的 `<!-- ahac:begin/end -->` 区块条目数超过 `config.thresholds.experience_cap`（缺省 `12`） |
| `secret-or-path` | error | 疑似密钥/凭据（`sk-…`、`ghp_…`、`github_pat_…`、`Bearer …`、`password=…`、`token: …`；忽略 `<...>`/`***` 等占位符）或真实个人绝对路径（`C:\Users\<name>\`、`/Users/<name>/`、`/home/<name>/`；忽略占位符）；消息只回显掩码（前 4 字符 + `...`） |
| `duplicate-entry` | warning | INDEX 中 slug/主题重复行，或两篇经验文档标题/摘要归一化后相同 |
| `duplicate-pattern` | warning | `.harness/patterns.md` 表格「模式」列归一化后重复 |
| `duplicate-skill` | warning | 多个生成 skill 的 frontmatter `name` 相同 |
| `goal-conflict` | warning | `.harness/goal.md`「非目标 / 红线」中否定子句（去掉否定词后 ≥4 字）出现在规则或生成 skill 正文行中且该行无否定词（保守启发式提示，不自动改文件） |

`ahac report` 的第 9 节「健康检查（ahac lint）」只读复用同一 `lint()` 结果，展示 summary 与最多 10 条 Top 问题；`/ahac:evolve` 收尾自动运行一次 `ahac lint`，把问题列为修复候选或提醒，不自动改文件。
