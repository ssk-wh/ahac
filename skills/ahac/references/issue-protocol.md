# Issue 协议（`/ahac issue`）：报障 → 待办 → 证据 → 修复验证 → 归档 → 经验

触发：用户报障（`/ahac:issue <描述>`）、检测到失败命令、或 evolve 回顾中的摩擦信号需要跟踪。**没有独立的 issue CLI 子命令**；问题用项目 `plans/` 待办文档跟踪，证据/校验/归档用 `ahac` 的 `evidence` / `plans` / `experience` 子命令（下文 `ahac evidence add` / `ahac plans check` / `ahac plans archive` 均指 `python .harness/scripts/ahac.py <子命令>`）。

> 多 agent：Claude Code 用 `/ahac:issue`；Codex 等读取 `AGENTS.md` 的 agent 由用户指示（或按 `AGENTS.md` 约定）直接运行 `python .harness/scripts/ahac.py <子命令>`，plans/证据/经验流程完全一致，但无自动 hook 观测。

## 0. 两种用法（只建档 vs 立即执行）

`/ahac:issue` 明确拆成两种用法，触发词写明时按用户意图选择：

### 模式 A：只建档（登记待办，不执行）

- 用法：`/ahac:issue 只建档 <描述>`，或用户说「只建待办 / 先登记，不执行 / 只记录 / 建个待办」。
- 动作：**只**创建 `plans/YYYYMMDD-简述.md`（按第 1 节固定模板），`status` 置 `draft` 或 `in_progress`，写明已掌握的重现线索、当前状态与下一步；落盘即停。
- 不做：不开始修复、不改代码、不跑 `ahac evidence add`、不置 `completed`、不归档。
- 回执：告诉用户待办路径，以及继续方式 `/ahac:issue 继续 plans/<文件>` 或 `/ahac:issue 执行 <描述>`。

### 模式 B：立即执行（建档后继续到验证/归档）

- 用法：`/ahac:issue <描述>` 或 `/ahac:issue 执行 <描述>`；继续已有待办用 `/ahac:issue 继续 plans/<文件>`。
- 动作：先按第 1 节建待办（或读取已有待办）→ 复现/证据（`ahac evidence add`）→ 定位并修复 → 修复后验证证据 → 固化持久校验证据并置 `completed`（终态，已校验通过）或无法实测置 `need-manual-verify` → `ahac plans archive` → 按需沉淀经验。
- 任一环节受阻（缺环境/需人工确认）如实置 `need-manual-verify` 并在待办写明原因，不得伪造证据。

### 判定规则

- 用户明确说「只建档 / 只建待办 / 先登记 / 只记录 / 不执行」→ **模式 A 只建档**；
- 其余 `/ahac:issue <描述>` 与「执行」「继续已有待办」→ 默认 **模式 B 立即执行**；
- 命令参数形如 `/ahac:issue 继续 plans/<文件>` 时直接进入模式 B 续做该待办，不新建重复待办。

## 1. 先建待办文档（固定格式）

路径 `plans/YYYYMMDD-简述.md`（如 `plans/20261230-启动崩溃.md`），格式**固定**（模板 `templates/plans-todo.md`，不可增删字段/章节，校验器 `ahac plans check` 强制）：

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
| 任务项 | 验收标准 |
| --- | --- |
| [ ] 复现并留证据 | 执行复现命令并 `ahac evidence add`，证据 id 落盘且 exit_code 符合预期 |
| [ ] 定位根因并修复 | 修复后执行验证命令 `ahac evidence add` 留证据 id，日志附件断言通过 |
| [ ] 修复后验证 | 验证章节引用已落盘证据 id 或同名附件目录截图/日志文件 |

## 验证
（验证方式与真实验证记录，见下）

## 当前状态 / 下一步
- 复现中

## 进展
- 261230 10:00:00 ✅创建待办：已登记背景、目标与任务表，开始复现。
```

校验规则（`ahac plans check` 会强制）：

- frontmatter **仅允许** `type` / `status` / `priority` / `created` 四字段，缺一不可、不得加未知字段（模板里的行内 `#` 指引注释允许）：`type` ∈ `bug|feature|chore|docs`；`status` ∈ `draft|in_progress|need-manual-verify|completed|aborted`（**旧 `done`、`checked` 与旧写法 `needs-manual-verify` 均为非法状态**，会报 `status 非法`；旧的 `done`/`checked` 语义已合并为 `completed`）；`priority` ∈ `P0|P1|P2`；`created` 为真实日期 `YYYY-MM-DD`（`type: bug` 且 `status: completed` 还需真实验证记录；`completed` 任意 type 均需固化校验证据）。
- H1 标题位于 frontmatter 之后、章节之前；章节固定且顺序固定：`背景` → `目标` → `设计` → `任务` → `验证` → `当前状态 / 下一步` → `进展`（`当前状态/下一步` 无空格等价）；不得出现未知章节或重复章节。
- `任务` 必须是**两列 Markdown 表格**：第一行表头固定为「任务项」「验收标准」（`| 任务项 | 验收标准 |`），第二行分隔行（`| --- | --- |`，也允许 `:---:` 等写法），之后至少一行数据；每行固定两列；可省略首尾竖线但单元格内不要再出现 `|`。章节内除空行、单行 HTML 注释 `<!-- ... -->` 与围栏代码块外，**不允许非表格行**（旧复选列表 `- [ ] 任务` 或普通文本行都会被拒绝，报错会提示改为表格行 `| [ ] 任务 | 验收标准 |`）。
- **完成标记用对勾 `[✓]`，不是 x/❌**：任务项列必须以 `[ ]`（未完成）或 `[✓]`（已完成，U+2713 对勾）开头，标记后须有非空的任务内容（任务项是对「目标」的细化拆分，写清动作与对象）。为兼容历史待办，解析器仍接受旧写法 `[x]`、`[X]`、`[✔]`（以及单元格内带 `- ` 前缀的 `- [ ]`、`- [x]`）作为已完成标记，但新待办一律推荐 `[✓]`；`[❌]`/`[y]` 等标记报错。
- **验收标准必须是有实际材料证明的验收条件**：第二列不能为空、不得只保留模板占位符 `（...）`；`ahac plans check` 做确定性校验：
  - 通用：去掉空白与句末标点后至少 8 个字符，不得是空泛结论（`完成`、`已完成`、`通过`、`正常`、`验证通过`、`已验证`、`测试通过`、`有构建脚本`、`有命令`、`识别到能力` 等）；须包含至少一种材料标记：`证据`/`evidence`/`截图`/`录屏`/`日志`/`产物`/`artifact`/`exit_code`/`文件`/`附件`/`命令`/`哈希`/`版本`/`测试`/`用例`/`断言`（或对应英文 `log`/`screenshot`/`file`/`command`/`test`/`assert`/`hash`/`version`/`diff`/`attachment`）。
  - **「有构建脚本 / 能力清单里列出命令 / 识别到能力」不算验收通过**：验收标准出现这些词但没有任何实际执行词（执行/运行/实测/实际/真实/exit_code/退出码/构建成功/编译成功/产物/截图/录屏/日志/哈希/版本/证据等；`尚未执行` 之类的否定表述不算）时拒绝。
  - 构建类（任务项或验收标准提及 `构建`/`build`/`编译`/`compile`）：验收标准须同时含**产物**词（`产物`/`artifact`/`生成文件`/`artifact_found`）与**实际执行/成功**词（`exit_code`/`退出码`/`构建成功`/`编译成功`/`实际构建`/`真实构建`/`执行`/`实测`），例如「真实执行构建命令成功（`exit_code=0`）且检测到新构建产物（`--artifact`，`artifact_found=true`，产物 mtime/路径为本次构建）」。
  - 部署/安装类（任务项或验收标准提及 `部署`/`deploy`/`安装`/`install`；`安装依赖`/`npm install` 等依赖安装不算部署）：验收标准须写出**新版本确认**：含 `版本`/`哈希`/`hash`/`校验`/`时间戳`/`路径`/`md5`/`sha256` 之一，并含 `成功`/`一致`/`确认`/`核对`/`比对`/`匹配`/`相同`/`吻合` 之一，例如「确认部署成功，且部署位置确实为新部署版本（核对部署路径的文件版本号/哈希/时间戳与本次产物一致，留证据）」。
  - 界面/文字类（任务项或验收标准提及 `界面`/`文字`/`文案`/`UI`/`显示`/`弹窗`/`按钮`/`页面`）：验收标准须含 `截图`/`录屏`/`对比`，例如「有修复前后对比截图（同名附件目录或持久证据，前后各一张）」。
- **任务必须可执行、可验收**：每条任务项写清执行命令/操作与期望落盘证据（对应 `evidence id`、同名附件目录持久文件、截图/录屏、日志、产物等）；勾选 `[✓]` 前必须已有实际执行证据。**「有构建脚本 / 能力清单里列出了命令 / 识别到能力」不算完成**，必须真实执行并成功、检测到产物，才可在验证章节引用并勾选。
- **跨平台需求按端拆任务**：标题/`背景`/`目标`/`验证` 命中跨平台需求（`双端`/`跨平台`/`多端`/`双平台`，或同时提及 Windows 与 Linux）时，`任务` 表格必须按端拆成独立数据行：至少一行 Windows 端任务 + 一行 Linux 端任务（如 `| [ ] 在 Windows 实机构建并留产物证据 | 真实执行构建 exit_code=0 且 --artifact 检测到 Windows 产物 |`、`| [ ] 在 Linux 实机/CI 构建并留产物证据 | 真实执行构建 exit_code=0 且 --artifact 检测到 Linux 产物 |`）；同一行同时写两端不算拆分。校验器缺失时报告 `跨平台待办的任务需按端拆分（分别列出 Windows 端与 Linux 端任务）`。
- 跨平台待办某端未实际执行时，该端任务保持 `[ ]` 未勾选，整条待办状态必须为 `need-manual-verify`（写明未验证端与复验步骤），不得置 `completed`、不得归档；`completed` 下仍有未勾选的 `[ ]` 分端任务会被 `ahac plans check` 拒绝。
- **`completed` 终态要求任务表所有行已勾选 `[✓]`**：任何未勾选 `[ ]` 的任务行都会使 `completed` 校验失败（存在未完成任务时应为 `in_progress`，未实测端任务保持 `[ ]` 时整条待办应为 `need-manual-verify`）。
- **`进展` 每条固定格式**（每条顶格 `- ` 开头，至少一条）：
  `- {datetime} {标识}{一句话结论}：{详细说明}`
  - `datetime` 新规范为 `yyMMdd HH:mm:ss`（2 位年 + 2 位月 + 2 位日 + 空格 + 24 小时时分秒，如 `261231 09:05:30`，即 `%y%m%d %H:%M:%S`）；为兼容历史，解析器同时接受旧 `YYYY-MM-DD HH:MM:SS` 与 `YYYYMMDD HH:mm:ss`，但**新建一律用 `yyMMdd HH:mm:ss`**；日期时间须真实合法。模板占位符 `{{datetime}}` 跳过时间校验。
  - `标识` 必须是 emoji：`✅` 表示完成/通过（强调用绿色对勾 emoji ✅，任务完成用明显提示如 `✅已完成任务4`；不要用 `√`、`x`），`❌` 表示失败/方案不可行（如 `❌方案A不可行`），`ℹ️` 可作中性进展。
  - 标识后紧跟**一句话结论**（非空，如 `已完成任务4`、`方案A不可行`、`已完成Windows端构建`，建议 ≤40 字）。
  - 结论后必须有 `：`（中文冒号，也兼容英文 `:`），之后为**详细说明**：非空且**长度 ≤150 字符**（超过 150 报错并提示精简）。
  - 示例：`- 261231 09:05:30 ✅已完成任务4：在 Windows 实机构建通过并检测到新产物，已固化证据 ev-xxx。`；`- 261231 10:12:00 ❌方案A不可行：gdb 交互模式挂死，改用批处理模式采集日志。`；`- 261231 11:00:00 ℹ️补充信息：已核对日志时间戳，下一步复验 Linux 端。`
  - 旧格式 `- YYYY-MM-DD HH:MM:SS 创建待办`（无标识/结论/详细说明）不再被接受；缩进续行、单行 `<!-- ... -->` 注释与围栏代码块允许。
- `status: completed` 的 `type: bug` 待办必须有真实验证记录（见第 4 节），否则校验失败；`status: completed` 的任意 type 待办还必须固化校验证据且不得引用临时目录（见第 4、5 节），否则校验失败并拒绝归档。

**分工边界**：待办文档只记录要做的事（任务项/验收标准清单、验证口径、状态与进展）；分析、设计、调研、报告等过程文档放项目 `docs/YYYYMMDD-简述.md`（非 md 附件随放 `docs/`），待办内用相对链接引用。不把过程文档塞进待办。

## 2. 实时更新

- 每完成一步立刻把对应任务项的 `[ ]` 改为 `[✓]`；勾选前必须已有实际执行证据（证据 id 或同名附件目录文件），仅有脚本/命令清单/能力识别不算完成。
- 每个关键动作立刻在 `进展` 追加一行，严格按新格式 `- {yyMMdd HH:mm:ss} {标识}{一句话结论}：{详细说明}`：完成任务用 `✅已完成任务N：...`（明显提示完成，对勾用 ✅ emoji），方案不可行/失败用 `❌某某方案不可行：...`，中性进展可用 `ℹ️...`；详细说明控制在 **150 字以内**；时间取**系统真实时间**（`%y%m%d %H:%M:%S`），不手写估算时间。
- `当前状态 / 下一步` 始终反映此刻，保证任意时刻中断都能只读文档继续。
- 改完可跑 `ahac plans check <file>` 校验固定格式（字段/章节/任务表格/验收标准/进展行格式）。

## 3. 复现证据（不做假）

修复类问题至少要有「修复前失败」与「修复后通过」两侧**真实输出**。用 CLI 真实执行命令并把结果落盘：

```bash
python .harness/scripts/ahac.py evidence add --cmd "<复现/验证命令>" --tag before-fail [--timeout 60] [--json]
python .harness/scripts/ahac.py evidence add --cmd "<修复后验证命令>" --tag after-pass [--json]
# 构建类验收：真实执行构建命令并检测产物（--artifact 可重复指定）
python .harness/scripts/ahac.py evidence add --cmd "<构建命令>" --tag build-win --artifact "<产物路径>" [--json]
```

- 证据 id 形如 `<YYYYMMDDHHMMSS>-<safe_tag>`，落在 `.harness/ledger/evidence/<id>/record.json`：含 `cmd`、`cwd`、`platform`（归一化 windows/linux/macos）、`platform_raw`、`exit_code`、`stdout_head`/`stderr_head`（≤2000 字符）、全量 `stdout_sha256`/`stderr_sha256`、`ts`、`artifacts`、`artifact_found`，超时/异常时 `exit_code` 为 null 并写 `error`（如 `timeout after 60s`）。执行器关闭 stdin（防交互命令挂起）并在超时后杀整个进程树。
- `--artifact <路径>` 可重复：相对路径相对项目根解析，仅项目根内路径参与检测（根外路径记 `exists: false` 并带 `note`）；每条产物记 `{path, exists, kind: file|dir|null, size, sha256}`（目录 size/sha256 为 null；存在即算检测到，0 字节文件也算存在），`artifact_found` 为任一产物存在；未指定产物时 `artifacts: []`、`artifact_found: false`。
- 证据由命令真实执行产生；不得手写「已验证」或伪造 exit code / 输出摘要。
- 需要人工查看的截图/录屏/日志放与待办同名目录 `plans/<待办文件名去 .md>/`（如 `plans/20261230-启动崩溃/01-报错截图.png`），在待办中用相对路径引用。

## 4. 验证记录与固化校验证据（置 completed 前必填）

`status: completed`（终态：验证通过并固化证据）时，`type: bug` 待办在 `验证` 章节给出以下任一种真实验证记录（可兼有）：

1. **用户验证轮次**：每轮写日期时间、验证人、操作/场景、结果「通过／不通过」、备注；不通过则回到修复并继续追加轮次。文本需含关键词（如 `用户验证`、`验证人`、`验收`、`验证轮次`）且有明确「通过」（`不通过`/`未通过` 不算）。
2. **AI 自动验证证据**：引用已落盘证据 id（`.harness/ledger/evidence/<id>/record.json` 必须存在），或引用同名附件目录中的媒体文件文件名（`.png/.jpg/.jpeg/.gif/.webp/.mp4/.mov/.mkv`）。

校验器判定证据已落盘的方式：`验证` 章节出现存在的证据 id、`evidence/<id>/record.json` 路径、用户验证关键词 + 通过结论、或被提及的同名附件目录媒体文件名。

**固化校验证据（置 `completed` 前必填，任意 type）**：`completed` 是终态（已校验通过），必须把校验证据固化到持久位置，`验证` 章节至少引用其一：

- 已落盘的证据记录 `.harness/ledger/evidence/<id>/record.json`（`ahac evidence add` 产生），或
- 同名附件目录 `plans/<去 .md 名>/` 中已存在的持久文件（截图/录屏/日志等，验证章节提及文件名）。

**校验证据不得放临时目录**：`验证` 章节引用 `tmp/`、`temp/`、`/tmp/`、`%TEMP%`、`%TMP%`、`C:\Users\...\AppData\Local\Temp\...` 等临时路径的，`plans check` 直接报错「校验证据不得位于临时目录」并拒绝归档；临时目录里的文件随时会被清理，不能作为已校验通过的凭证。仅文字「已验证」、用户验证表格而无持久产物，或证据只在临时目录，均不得置 `completed`。

无法实测（缺环境/硬件/需人工确认）：`status` 置 `need-manual-verify`（设计 §5.9），并在 `验证` / `当前状态 / 下一步` 写明未验证原因与复验步骤；**不得**标 `verified`、`completed`，`plans archive` 也不会归档该状态（留在 `plans/` 顶层待人工复验）；严禁无证据写「已验证」。人工复验通过并固化证据后再置 `completed` 归档。

### 4.1 构建类验收（构建 / 编译）

标题/`背景`/`目标`/`任务`/`验证` 提及 `构建`/`build`/`编译`/`compile` 的待办视为构建类验收，**`status: completed` 前必须满足**：

- 「验证」章节写明**构建脚本或明确构建命令 + 真实构建环境 + 期望产物路径**，任务表格的验收标准也须写明真实构建 `exit_code=0` 且检测到产物（见第 1 节）；
- 在真实构建环境实际执行构建命令并留证据：`ahac evidence add --cmd "<构建命令>" --tag <标签> --artifact <产物路径>`，证据 record 必须 `exit_code == 0` **且** `artifact_found == true`（或 `artifacts[]` 中有 `exists: true` 的产物）；
- **「有构建脚本」「能力清单里列出了命令」「识别到能力」「`capabilities --verify` 跑过」「exit_code=0 但没有检测到产物」都不算验收通过**；`plans check` 对不满足的 `completed` 待办报 `构建验收需要证据：真实构建成功（exit_code=0）且检测到构建产物（evidence add --artifact <产物路径>）；仅有构建脚本/命令清单或 exit 0 无产物不算通过` 并拒绝归档；
- 跨平台构建类待办须 **Windows 与 Linux 两端各自** 有 `exit_code=0` 且检测到产物的证据（`platform` 匹配、缺一端即报 `跨平台构建验收需要 Windows 与 Linux 两端各自真实构建成功...；缺少：<端> 端...`）；文本仅提 macOS 时要求至少两个不同平台各自满足。

### 4.2 跨平台需求验收（双端 / 跨平台）

- 标题、`背景`、`目标` 或 `验证` 命中跨平台需求（`双端`/`跨平台`/`多端`/`双平台`，或同时提及 Windows 与 Linux）时，**任务必须按端拆分**（见第 1 节）、**两端必须各自在真实机器/CI 上构建/验证并各自留下持久证据**：每端用 `ahac evidence add` 执行真实命令，证据 record 自带 `platform`（Windows 端 `windows`、Linux 端 `linux`），`验证` 章节引用两端证据 id；构建类还需各自 `--artifact` 产物（见 4.1）。
- **本机缺另一端环境时**：该端任务保持 `[ ]` 未勾选，待办状态必须是 `need-manual-verify`，在 `验证` / `当前状态 / 下一步` 写明未验证端（如 `Linux 端未实测`）与具体复验步骤（在目标平台/CI 执行什么命令、把证据 id 回填到验证章节）；**不得**标 `completed` 或归档，`plans check` / `plans archive` 也会拒绝。
- **技能/能力清单里列出两端命令只说明「已识别」，不等于「已实测」**：`capabilities --verify` 只实测当前主机（另一端变体保持 `untested`、条目为 `partial`），不能据此把双端构建标 `completed` 或声称「双端构建支持」。未实测端必须在对应平台实机/CI 重跑 `--verify` 或 `evidence add` 并留证据。
- 强制校验：跨平台待办 `status: completed` 时，`ahac plans check` 要求 `验证` 章节引用的已落盘证据记录至少含一条 `platform=windows` 与一条 `platform=linux`（文本明确只提 macOS 时要求至少两个不同平台）；缺失报错 `跨平台待办 completed 需要 Windows 与 Linux 各自持久证据（已发现平台：...）` 并拒绝归档。旧证据记录无 `platform` 视为未知，不能替代另一端。

## 5. 置状态并自动归档

- 状态枚举仅 5 个：`draft` → `in_progress` → `completed`（终态，验证通过并固化校验证据后）→ 归档；`aborted` 直接归档；`need-manual-verify`（无法实测、待人工复验）不归档，人工复验通过并固化证据后再置 `completed` 归档。旧 `done` / `checked` / `needs-manual-verify` 均非法。
- 问题修复完成并验证通过：置 `status: completed`（须通过 `ahac plans check`），全部任务行勾选 `[✓]`，并在 `验证` 章节固化校验证据（已落盘证据 record 或同名附件目录持久文件，禁止临时目录路径）；构建类还须 `exit_code=0` 且有产物检测证据（跨平台两端各自），否则拒绝 `completed` 与归档。
- 无法实测：`status: need-manual-verify`，写明未验证端/未验证原因与复验步骤；跨平台某端未执行时该端任务保持 `[ ]`，不归档、留在 `plans/` 顶层，人工复验通过后再改 `completed` 并固化证据归档。
- 中止：`status: aborted`，并在文档写明中止原因（不产出经验，除非原因本身可复用）。

```bash
python .harness/scripts/ahac.py plans check plans/20261230-启动崩溃.md [--json]
python .harness/scripts/ahac.py plans archive [--dry-run] [--json]
```

`plans archive` 遍历 `plans/*.md`，对 `status` 为 `completed`/`aborted` 且校验通过的待办，连同同名附件目录 `plans/<去 .md 名>/` 一起移动到 `plans/已归档/`；目标同名冲突时文档与目录同步追加 `-2`、`-3` 后缀；校验不通过、缺验证记录/证据、缺少固化校验证据或校验证据位于临时目录的进入 `refused` 并列出原因；`need-manual-verify`/`draft`/`in_progress` 等其余状态进 `skipped`、留在 `plans/` 顶层。归档后 `plans/` 顶层不再保留该待办与目录。

## 6. 经验沉淀

问题关闭后沉淀根因经验（`completed` 归档时根因与处置进经验库；`aborted` 原因本身可复用时也可）：

```bash
python .harness/scripts/ahac.py experience add --slug <slug> --title <标题> --summary <≤1 行摘要> --body <现象/触发/处置/证据> [--json]
# 同类根因合并到已有 slug，并用 lookup/hit 计数提权：
python .harness/scripts/ahac.py experience hit <slug> [--json]
python .harness/scripts/ahac.py experience promote [--json]
```

同根因合并为一个 slug，不建重复篇。跨项目通用根因另写 `.harness/ledger/generalizations.md`（见 [self-learning.md](self-learning.md)）。
