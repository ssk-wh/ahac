# Issue 协议（`/ahac issue`）：报障 → 待办 → 证据 → 修复验证 → 归档 → 经验

触发：用户报障（`/ahac issue <描述>`）、检测到失败命令、或 evolve 回顾中的摩擦信号需要跟踪。**没有独立的 issue CLI 子命令**；问题用项目 `plans/` 待办文档跟踪，证据/校验/归档用 `ahac` 的 `evidence` / `plans` / `experience` 子命令（下文 `ahac evidence add` / `ahac plans check` / `ahac plans archive` 均指 `python .harness/scripts/ahac.py <子命令>`）。

> 多 agent：Claude Code 用 `/ahac:issue`；Codex 等读取 `AGENTS.md` 的 agent 由用户指示（或按 `AGENTS.md` 约定）直接运行 `python .harness/scripts/ahac.py <子命令>`，plans/证据/经验流程完全一致，但无自动 hook 观测。

## 1. 先建待办文档（再动手）

路径 `plans/YYYYMMDD-简述.md`（如 `plans/20261230-启动崩溃.md`），固定格式与章节顺序：

```markdown
---
type: bug
status: in_progress
priority: P1
created: 2026-12-30
---

# 启动崩溃

## 背景
（现象 / 报障来源 / 复现环境）

## 目标
- （可验证的修复目标）

## 设计
（根因与修复方案、取舍）

## 任务
- [ ] 复现并留证据
- [ ] 定位根因并修复
- [ ] 修复后验证

## 验证
（验证方式与真实验证记录，见下）

## 当前状态 / 下一步
- 复现中

## 进展
- 2026-12-30 10:00:00 创建待办，开始复现
```

校验规则（`ahac plans check` 会强制）：

- frontmatter 必填 `type` / `status` / `priority` / `created`；`status` 取值 `draft` | `in_progress` | `needs-manual-verify` | `done` | `checked` | `aborted`（`type: bug` 时 `done`/`checked` 还需验证记录；`checked` 任意 type 还需固化校验证据）。
- H1 标题位于 frontmatter 之后、章节之前；章节固定且顺序固定：`背景` → `目标` → `设计` → `任务` → `验证` → `当前状态 / 下一步` → `进展`（`当前状态/下一步` 无空格等价）；不得出现未知章节或重复章节。
- `进展` 章节每条非空行（列表项去掉 `- ` 后）必须以真实时间戳 `YYYY-MM-DD HH:MM:SS` 开头（如 `- 2026-12-30 10:05:12 已复现，见证据 ...`）；注释行 `<!-- ... -->` 与围栏代码块除外。
- `status: done`/`checked` 的 `type: bug` 待办必须有真实验证记录（见第 4 节），否则校验失败；`status: checked` 的任意 type 待办还必须固化校验证据且不得引用临时目录（见第 4、5 节），否则校验失败并拒绝归档。

**分工边界**：待办文档只记录要做的事（任务清单、验证口径、状态与进展）；分析、设计、调研、报告等过程文档放项目 `docs/YYYYMMDD-简述.md`（非 md 附件随放 `docs/`），待办内用相对链接引用。不把过程文档塞进待办。

## 2. 实时更新

- 每完成一步立刻勾选 `任务`（`- [x]`）。
- 每个关键动作立刻在 `进展` 追加一行，行首取**系统真实时间** `YYYY-MM-DD HH:MM:SS`（不手写估算时间）。
- `当前状态 / 下一步` 始终反映此刻，保证任意时刻中断都能只读文档继续。
- 改完可跑 `ahac plans check <file>` 校验格式。

## 3. 复现证据（不做假）

修复类问题至少要有「修复前失败」与「修复后通过」两侧**真实输出**。用 CLI 真实执行命令并把结果落盘：

```bash
python .harness/scripts/ahac.py evidence add --cmd "<复现/验证命令>" --tag before-fail [--timeout 60] [--json]
python .harness/scripts/ahac.py evidence add --cmd "<修复后验证命令>" --tag after-pass [--json]
```

- 证据 id 形如 `<YYYYMMDDHHMMSS>-<safe_tag>`，落在 `.harness/ledger/evidence/<id>/record.json`：含 `cmd`、`cwd`、`exit_code`、`stdout_head`/`stderr_head`（≤2000 字符）、全量 `stdout_sha256`/`stderr_sha256`、`ts`，超时/异常时 `exit_code` 为 null 并写 `error`。
- 证据由命令真实执行产生；不得手写「已验证」或伪造 exit code / 输出摘要。
- 需要人工查看的截图/录屏/日志放与待办同名目录 `plans/<待办文件名去 .md>/`（如 `plans/20261230-启动崩溃/01-报错截图.png`），在待办中用相对路径引用。

## 4. 验证记录与固化校验证据（置 done / checked 前必填）

`status: done`（完成，等待校验）时，`type: bug` 待办在 `验证` 章节给出以下任一种真实验证记录（可兼有）：

1. **用户验证轮次**：每轮写日期时间、验证人、操作/场景、结果「通过／不通过」、备注；不通过则回到修复并继续追加轮次。文本需含关键词（如 `用户验证`、`验证人`、`验收`、`验证轮次`）且有明确「通过」（`不通过`/`未通过` 不算）。
2. **AI 自动验证证据**：引用已落盘证据 id（`.harness/ledger/evidence/<id>/record.json` 必须存在），或引用同名附件目录中的媒体文件文件名（`.png/.jpg/.jpeg/.gif/.webp/.mp4/.mov/.mkv`）。

校验器判定证据已落盘的方式：`验证` 章节出现存在的证据 id、`evidence/<id>/record.json` 路径、用户验证关键词 + 通过结论、或被提及的同名附件目录媒体文件名。

**固化校验证据（置 `checked` 前必填，任意 type）**：`done` 待办经校验后置 `checked`（已校验通过）时，必须把校验证据固化到持久位置，`验证` 章节至少引用其一：

- 已落盘的证据记录 `.harness/ledger/evidence/<id>/record.json`（`ahac evidence add` 产生），或
- 同名附件目录 `plans/<去 .md 名>/` 中已存在的持久文件（截图/录屏/日志等，验证章节提及文件名）。

**校验证据不得放临时目录**：`验证` 章节引用 `tmp/`、`temp/`、`/tmp/`、`%TEMP%`、`%TMP%`、`C:\Users\...\AppData\Local\Temp\...` 等临时路径的，`plans check` 直接报错「校验证据不得位于临时目录」并拒绝归档；临时目录里的文件随时会被清理，不能作为已校验通过的凭证。仅文字「已验证」、用户验证表格而无持久产物，或证据只在临时目录，均不得置 `checked`。

无法实测（缺环境/硬件/需人工确认）：`status` 置 `needs-manual-verify`（设计 §5.9），并在 `验证` / `当前状态 / 下一步` 写明未验证原因与复验步骤；**不得**标 `verified`、`done` 或 `checked`，`plans archive` 也不会归档该状态（留在 `plans/` 顶层待人工复验）；严禁无证据写「已验证」。

## 5. 置状态并自动归档

- 状态流转：`draft` → `in_progress` → `done`（完成，留在 `plans/` 等待校验，**不直接归档**）→ `checked`（已校验通过，固化校验证据到持久位置后归档）→ 自动归档。
- 问题修复完成：`status: done`（须通过 `ahac plans check`），等待校验，不归档。
- 校验通过：`status: checked` 并在 `验证` 章节固化校验证据（已落盘证据 record 或同名附件目录持久文件，禁止临时目录路径）。
- 无法实测：`status: needs-manual-verify`，写明未验证原因与复验步骤；不归档、留在 `plans/` 顶层，人工复验通过后再改 `checked` 并固化证据归档。
- 中止：`status: aborted`，并在文档写明中止原因（不产出经验，除非原因本身可复用）。

```bash
python .harness/scripts/ahac.py plans check plans/20261230-启动崩溃.md [--json]
python .harness/scripts/ahac.py plans archive [--dry-run] [--json]
```

`plans archive` 遍历 `plans/*.md`，对 `status` 为 `checked`/`aborted` 且校验通过的待办，连同同名附件目录 `plans/<去 .md 名>/` 一起移动到 `plans/已归档/`；目标同名冲突时文档与目录同步追加 `-2`、`-3` 后缀；校验不通过、缺验证记录/证据、缺少固化校验证据或校验证据位于临时目录的进入 `refused` 并列出原因；`done`/`draft`/`in_progress`/`needs-manual-verify` 等其余状态进 `skipped`、留在 `plans/` 顶层（`done` 等待校验后再置 `checked` 归档）。归档后 `plans/` 顶层不再保留该待办与目录。

## 6. 经验沉淀

问题关闭后沉淀根因经验（`checked` 归档时根因与处置进经验库；`aborted` 原因本身可复用时也可）：

```bash
python .harness/scripts/ahac.py experience add --slug <slug> --title <标题> --summary <≤1 行摘要> --body <现象/触发/处置/证据> [--json]
# 同类根因合并到已有 slug，并用 lookup/hit 计数提权：
python .harness/scripts/ahac.py experience hit <slug> [--json]
python .harness/scripts/ahac.py experience promote [--json]
```

同根因合并为一个 slug，不建重复篇。跨项目通用根因另写 `.harness/ledger/generalizations.md`（见 [self-learning.md](self-learning.md)）。
