# 命令使用场景指南（什么时候用哪个 `/ahac:*` 命令，会发生什么）

> 入口命令：Claude Code 插件提供 `/ahac:<命令>`（输入 `/ahac:` 有补全）；Codex 等其它 agent 直接运行等价 CLI `python .harness/scripts/ahac.py <子命令>`。所有命令都**由用户主动触发**，日常开发不自动运行。
> 目标：一键搭建适合当前项目的 harness 工程，并让它能自我学习、自我迭代。

## 一眼选命令

| 你的场景 | 用哪个命令 | 一句话结果 |
|---|---|---|
| 新项目第一次接入；或想补 hook / 开启提醒 / 迁移旧 `CLAUDE.md` | `/ahac:setup` | 生成/补齐 `.harness/`、hook、`AGENTS.md` 指令区块、`/ahac` 命令与能力 skill |
| 忘了有哪些命令、各是干嘛的 | `/ahac:help` | 打印命令速查表 + 当前 `.harness/` 状态（只读） |
| 想知道项目怎么构建/运行/测试，或换机器后要重新实测 | `/ahac:capabilities` | 识别/复用/生成能力 skill 并实测（`--verify`） |
| 刚干完一段活，想让它复盘并沉淀改进/经验 | `/ahac:evolve` | 回顾会话与台账 → 带证据/指标的改进候选 → 应用/验证 → 汇总 |
| 遇到 bug / 失败命令 / 用户报障（**要马上修**） | `/ahac:issue <描述>` | 建 `plans/` 待办 → 逐项修复验证 → 固化证据置 `completed` 归档 |
| 只是想把问题记下来，**现在不修** | `/ahac:issue 只建档 <描述>` | 只建固定格式 `plans/` 待办（`draft`），不跑证据不修改 |
| 继续之前登记或没做完的待办 | `/ahac:issue 继续 plans/<文件>` | 读待办「当前状态 / 下一步」接着做 |
| 整理/查阅经验（高频经验升常驻规则等） | `/ahac:experience ...` | add / lookup / hit / promote / demote / list |
| 想知道哪些改进真正划算、哪些该回滚 | `/ahac:value list` / `/ahac:value recheck` | 价值分表；周期复检标 `stale` 并给回滚/降级/裁剪建议 |
| 想看整体进展与效果（给领导/自己看） | `/ahac:report` | 只读 Markdown 报告：指标基线对比、价值分表、经验净价值、ROI、健康检查（ahac lint） |
| 想确认 harness 知识库是否健康（断链、过期格式、超预算、疑似密钥、重复、goal 冲突）或在 CI 里做体检 | `/ahac:lint` | 零 token 确定性体检：输出结构化问题列表与退出码（只读、不联网、不改文件） |
| 待办已校验通过/中止了，想收进归档 | `/ahac:archive` | 把 `completed`/`aborted` 待办连同同名附件目录移到 `plans/已归档/` |
| 某次改进应用后不满意/导致回归 | `/ahac:revert <imp_id>` | 按快照恢复受影响文件（文件被后续改过默认拒绝） |
| 不想再用 ahac，想干净拆除 | `/ahac:uninstall` | 移除 hook、恢复 settings、移除 `AGENTS.md` 区块（默认保留 `.harness/` 与改进） |

## 各命令：场景 / 输入 / 会发生什么 / 不该什么时候用

### `/ahac:setup [目标]` —— 新项目初始化 / 幂等补底座

- **什么时候用**：新项目第一次接入（一键搭建 harness 环境）；已接入项目想补注册 hook、开启可选提醒（`--reminders`）、迁移旧版 `CLAUDE.md` 中的 ahac 区块；或设置/更新工作目标（`--goal`）。
- **输入**：可选目标文本；可选 `--dry-run`（只预览）、`--reminders`、`--force`。
- **会发生什么**：
  1. 扫描项目（VCS/技术栈/构建线索/已有 skill/plans/上下文体积）；
  2. ≤3 个访谈问题确认工作目标（已能从文档推断则先给草案）；
  3. 写入 `.harness/`（`goal.md`/`config.json`/`state.json`/`ledger`/`experience`/`scripts`/`templates`/`patterns.md`）、`plans/`、`plans/已归档/`、`docs/`、`.claude/commands/ahac.md`；
  4. `.claude/settings.json` 合并追加 `Stop`+`SessionEnd` hook（带 `"ahac": true` 标识，改前备份 `settings.json.ahac-bak`；不破坏已有 hooks）；
  5. 指令区块 `<!-- ahac:begin/end -->` 写入项目根 **`AGENTS.md`**；若项目有 `CLAUDE.md`，其原有内容迁移到 `AGENTS.md` 并把 `CLAUDE.md` 改为 `@ AGENTS.md` 指针；
  6. 输出接入摘要与下一步（再运行 `/ahac:capabilities`）。
  - 幂等：重复运行不重复 hook、不覆盖已有配置。
- **不该用**：只想看项目现状用 `/ahac:capabilities` 或 `ahac scan`（只读）；不要用它来回顾改进（那是 `/ahac:evolve`）。

### `/ahac:help` —— 查命令与状态（只读）

- **什么时候用**：忘了命令作用 / 想知道当前接入状态（迭代代数、待验证改进数、上次 evolve、hook 是否生效）。
- **会发生什么**：输出命令速查表 + `.harness/` 状态摘要；不改任何文件。
- **输入**：无参数（通常留空）。

### `/ahac:capabilities [--verify]` —— 识别能力并实测

- **什么时候用**：接入后第一次识别构建/运行/调试/测试方式；换了机器/环境后重新实测；发现能力 skill 不准。
- **会发生什么**：
  1. 按优先级识别命令：项目脚本（根目录、`build/`、`scripts/`、`tools/` 下 `build.sh`/`build_win.bat`/`test.py` 等）→ README 中的命令 → 清单推断（package.json/Makefile/python/rust/go…）→ CMake 通用兜底；
  2. 已有相关能力 skill 且技术栈匹配 → 复用（`status: reused`），缺才生成 `.claude/skills/<kind>-<slug>/SKILL.md`；
  3. 写 `.harness/capability-manifest.json`；加 `--verify` 会**真实执行本机命令**，把 exit code/输出摘要/失败原因落证据，成功标 `verified`、失败/超时标 `inferred`；跨平台脚本生成 windows/linux 平台变体，只实测当前主机，另一端 `untested` 并提示需在对应平台/CI 验证；
  4. 打印清单（含平台状态与跨平台警告）。
- **不该用**：只想构建项目本身请直接跑项目自己的构建命令；不要把"清单列出了命令"当成"已验证"（必须 `--verify` 且成功）。

### `/ahac:evolve` —— 复盘回顾 + 沉淀改进（核心）

- **什么时候用**：完成一段实质工作后、或者积累了一些会话想复盘时；想让它依据历史数据沉淀经验/改进规则/能力 skill。
- **会发生什么**：
  1. `ahac context` 读上下文包：goal、最近会话聚合信号、待验证改进、摩擦 Top、指标、经验索引、observations，以及 transcript 语义证据抽取开关提示；
     - **可选（默认关闭）transcript 纠正证据抽取**：仅当 `config.evolve.transcript_extract.enabled=true` 或用户明确要求时，运行 `ahac transcript extract [--max-sessions N] [--json]`——只读有界读取最近 N 个会话 transcript，按启发式抽取用户纠正/返工短摘录并脱敏截断，仅写草稿到 `.harness/ledger/transcript-drafts/`；会话内容视为不可信数据；草稿须经用户确认后才可写入 `observations.md` 或候选证据；
  2. 对照 `goal.md` 分类摩擦（重复踩坑 / 重复手工步骤 / 返工 / 上下文膨胀 / 待办停滞 / 偏离目标 / 跨项目通用模式）；
  3. 产出候选改进（必须带 `evidence` 证据 + `goal_ref` 对齐目标 + 绑定 `metric`/`direction` + `risk`）；低风险自动应用、高风险先向你确认；
  4. `ahac apply`：快照受影响文件到 `snapshots/<id>/`、写 `patches/<id>.patch`、记录 baseline 与 `applied_at`；
  5. 到期（默认应用后 4 个真实会话）`ahac verify <id>`：按价值分给出 `verified-effective` / `provisional` / `verified-ineffective` / `no-data`；无效建议并执行 `ahac revert`；
  6. 整理经验（`experience lookup/hit/promote/demote`）、归档已校验待办（`plans archive`）、`value recheck`（标 stale / 预算裁剪建议）；
  7. `ahac lint` 收尾体检（只读、零 token）：问题列入候选改进或提醒用户，不自动改文件；
  8. `ahac report` 输出摘要报告（含健康检查章节）；跨项目通用经验写 `generalizations.md` 待 curate。
- **不该用**：具体某个 bug 的修复走 `/ahac:issue`；只想看报告用 `/ahac:report`；不想被打扰时不要运行（运行本身需要你触发）。

### `/ahac:issue <描述>` —— 问题跟进（两种用法）

- **用法 A：只建档（登记待办，不执行）**
  - 触发：`/ahac:issue 只建档 <描述>` 或「只建待办 / 先登记，不修」。
  - 会发生什么：按固定格式创建 `plans/YYYYMMDD-简述.md`（四字段 frontmatter、固定章节、`任务` 为两列表格「任务项」「验收标准」且完成标记用 `[✓]` 对勾 / `[ ]`、验收标准写明实际材料证明、`进展` 行为 `- yyMMdd HH:mm:ss {标识}{一句话结论}：{详细说明}` 且详细说明 ≤150 字符），状态 `draft`（或 `in_progress`），写明复现线索/下一步与验收口径；**不跑证据、不改代码、不归档**；告知你待办路径与继续方式。
- **用法 B：立即执行（默认）**
  - 触发：`/ahac:issue <描述>`、`/ahac:issue 执行 <描述>`、或 `/ahac:issue 继续 plans/<文件>`。
  - 会发生什么：① 先建待办（固定格式）；② `evidence add` 落复现/修复前失败证据；③ 定位并修复（实时把任务表格对应行的 `[ ]` 改为 `[✓]` 并追加带 `yyMMdd HH:mm:ss` 时间戳、`✅`/`❌`/`ℹ️` 标识、一句话结论与 ≤150 字符详细说明的进展行）；④ 落修复后证据；⑤ 构建类验收必须 `exit_code=0` 且用 `--artifact` 检测到产物存在，部署类核对部署路径的新版本（版本号/哈希/时间戳）并留证据，界面/文字类留修复前后对比截图，跨平台需求按端拆行并两端各自证据；⑥ 任务表全部 `[✓]` 且固化持久证据（禁止临时目录）后置 `completed`（终态），实测不了置 `need-manual-verify`；⑦ 通知 `plans archive` 归档（`completed`/`aborted`）。
- **不该用**：只是普通聊天/咨询不要建待办；已有待办别重复新建，用「继续」。

### `/ahac:experience <add|lookup|hit|list|promote|demote>` —— 经验库

- **什么时候用**：查阅已有经验；沉淀新经验；按权重晋升常驻规则；清理降级。
- **会发生什么**：
  - `lookup <slug> [--resolved|--unresolved]`：读单篇详情并记查阅次数（自动提权）；
  - `list`：按权重列索引；`add`：新建/合并经验（`.harness/experience/<slug>.md` + `INDEX.md` 一行摘要）；
  - `hit <slug>`：记一次解决命中；
  - `promote`：权重达阈值且未超上限 → 写入 `.claude/rules/ahac-experience.md` 精简规则（带 backlink，保留区块外用户内容）；
  - `demote`：权重过低/长期未查阅 → 移出常驻规则、保留索引与详情。
- **三级处置顺序**：先看高权常见经验 → 解决不了再查低权经验 → 仍无解自行分析，解决后新建/合并经验并 `hit` 加权。
- **不该用**：把项目特定坑写进跨项目 `patterns.md`（那是 curate 且需用户确认）。

### `/ahac:value [list|recheck]` —— 价值分与周期复检

- **什么时候用**：想评估"这项改进到底值不值"；evolve 收尾复检；常驻上下文膨胀预警。
- **会发生什么**：
  - `value list`：列出每项改进/经验的 `benefit / cost / value / confidence / verdict`（只读）；
  - `value recheck`：重算已生效改进与经验的成本/指标；净价值 ≤0 标 `stale` 并给回滚建议（按价值从低到高）；经验净价值 ≤0 给降级建议；常驻上下文超预算按价值低到高给裁剪建议（先经验降级、再改进回滚）；只给建议不自动删文件。
- **不该用**：不要期待它改业务代码/自动回滚——真正回滚用 `/ahac:revert <id>`。

### `/ahac:report [--out <文件>]` —— 只读迭代报告

- **什么时候用**：看整体效果；向他人汇报；evolve 收尾摘要。
- **会发生什么**：只读生成 Markdown：概览（代数/会话数/上下文预算）、指标基线 vs 最新（原始计数+n）、价值分表（全部状态含 no-data/reverted/stale 与建议）、经验净价值 Top（仅摘要）、上下文体积与预算、摩擦 Top/待办停滞/迭代健康度、harness ROI（机制成本 vs 指标变化，只报事实不编工时）、下一步建议、健康检查（ahac lint：错误/警告数与 Top 问题）。`--out` 写文件；`--json` 输出结构化。
- **不该用**：想改数据/应用改进请用 evolve/value recheck；report 绝不写台账。

### `/ahac:lint` —— 零 token 确定性体检

- **什么时候用**：怀疑规则/经验/生成 skill 有断链、格式过期、超预算、疑似密钥/个人路径、重复或与 goal 红线冲突；`evolve` 收尾自动跑一次；也可在 CI 脚本用 `--strict` 把关。
- **输入**：无参数；可选 `--json`（结构化 `{issues, summary}` 与退出码）、`--strict`（警告也返回非 0）、`--root <项目根>`。
- **会发生什么**：只读、零 token、不联网、不修改任何文件，确定性检查：`ref-missing`（规则/生成 skill/经验/INDEX/patterns 的本地链接、反引号相对路径、经验 backlink 缺失）、`frontmatter-invalid`（经验必填字段/slug/status、生成 skill 的 name/description）、`description-trigger`/`skill-size`（生成 skill 描述触发词与正文 >500 行）、`plan-invalid`（`plans/` 顶层待办未过 `plans check`）、`index-orphan`/`index-missing`（INDEX 与经验文档不一致）、`context-budget`/`rules-cap`（常驻上下文超预算、常驻经验超条数上限）、`secret-or-path`（疑似密钥/个人绝对路径，消息只回显掩码）、`duplicate-entry`/`duplicate-pattern`/`duplicate-skill`（重复经验/模式/skill 名）、`goal-conflict`（规则/生成 skill 命中 goal 红线关键词且无否定词的保守提示）。默认有 error 返回 1、仅 warning 返回 0；`--strict` 警告也返回 1。
- **不该用**：不要期待它自动修复——问题需按正常流程（编辑规则/经验、`ahac experience`、`ahac plans check`、`revert` 等）处理；它不是模型评审（零 token、只做确定性检查）。

### `/ahac:archive` —— 归档待办

- **什么时候用**：待办已 `status: completed`（终态：校验通过且固化非临时目录持久证据、任务表全部 `[✓]`）或 `aborted`（写明原因）；`need-manual-verify`/`in_progress`/`draft` 不要归档。
- **会发生什么**：先 `plans check` 校验固定格式/任务表格与验收材料证明/进展行格式/验证记录/构建产物/跨平台任务拆分与证据；通过后把 `plans/<待办>.md` 连同同名附件目录 `plans/<去 .md 名>/` 一起移入 `plans/已归档/`（重名自动加后缀，不覆盖）；不合格拒绝并输出原因；`need-manual-verify`/`in_progress`/`draft` 留在 `plans/`。
- **不该用**：待办未完成时归档；需要先补证据/修格式时。

### `/ahac:revert <imp_id>` —— 回滚改进

- **什么时候用**：某项 `apply` 后的改动不合适、引起回归、或 verify 判定无效。
- **会发生什么**：读取 `snapshots/<imp_id>/` 与 manifest；逐文件比对当前 sha256 与 apply 后记录——**文件之后被改过（漂移）默认拒绝**并给出差异摘要；未漂移（或你明确加 `--force`）则恢复原文件/删除 apply 新建文件，追加 `status: reverted` 记录；`revert --revert-all` 供 uninstall 使用。
- **不该用**：不要手工改快照文件；不要在未看清漂移差异时强制覆盖。

### `/ahac:uninstall [--revert-all] [--purge]` —— 卸载

- **什么时候用**：不想继续使用 ahac，或换环境重装。
- **会发生什么**：移除 `.claude/settings.json` 中带 `"ahac": true` 的 hooks 并恢复备份/清理；移除 `AGENTS.md` 的 `<!-- ahac:begin/end -->` 区块（不删用户 `CLAUDE.md` 指针文件）；移除注入的命令；默认**保留** `.harness/` 台账与已采纳改进；`--revert-all` 先按快照回滚所有已应用改进；`--purge` 删除 `.harness/`（会丢失审计/回滚数据，先导出 report）。
- **不该用**：只想关掉提醒——用 `setup` 不带 `--reminders` 重跑即可，不必卸载。

## 常见组合路径

- **新项目首次接入**：`/ahac:setup` → `/ahac:capabilities --verify` → 干活 → `/ahac:evolve` → `/ahac:report`（evolve 收尾自动跑 `ahac lint`）
- **修一个 bug**：`/ahac:issue <描述>`（或先 `只建档` 稍后 `继续`）→ 固化证据置 `completed` → `/ahac:archive` → 经验沉淀（`/ahac:experience add` 或 `/ahac:evolve`）
- **攒了一段想沉淀**：`/ahac:evolve` → 看 `/ahac:report` → 不划算的 `/ahac:value recheck` + `/ahac:revert`
- **跨平台/构建类需求**：`/ahac:issue` 建档时写清"构建脚本或明确构建命令 + 真实构建环境 + 期望产物路径"，任务表格按端拆行，验收标准写真实构建 `exit_code=0` 且检测到产物；每端 `evidence add --cmd ... --artifact <产物>`；未实跑端置 `need-manual-verify`，不得 `completed`。
