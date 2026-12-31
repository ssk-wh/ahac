# 度量指标与回顾上下文（`/ahac evolve` / `/ahac report`）

## 指标定义、公式与来源

所有指标由 `ahac context` / `ahac report` 只读计算（`metrics.compute`）。会话数据来自 Stop/SessionEnd hook 追加的 `.harness/ledger/sessions.jsonl`：同一 `session_id` 的多条 Stop 记录按会话求和计数、列表去重合并。

| 指标 id | 定义 / 公式 | 来源 | 方向与备注 |
|---|---|---|---|
| `always_context_chars` | 项目常驻上下文有效字符数：CLAUDE.md/AGENTS.md（含 ahac 注入区块）+ 项目 `.claude/rules/*.md`；全局 rules 与 memory 索引在 `scan.global_context` 单列、不计入常驻预算 | `scan_project` | 确定性；越低越好；相对 `config.budgets.context_chars`（默认 8000）预算 |
| `error_rate` | `errors_total / max(1, tool_calls_total)` | sessions.jsonl | 越低越好 |
| `retry_rate` | `retry_extra / max(1, commands_total)`，`retry_extra = Σ_session Σ_cmd max(0, count-1)` | sessions.jsonl | 近似失败重试；越低越好 |
| `repeat_error_sessions` | 相同错误指纹出现在 ≥2 个不同会话的指纹计数 | sessions.jsonl | 重复踩坑核心指标；越低越好 |
| `user_correction_rate` | `user_corrections_total / max(1, assistant_turns_total)`（启发式：user 消息以「不对/不是/错了/别/停/还是/still broken/no, don't/wrong」开头） | hook 从 transcript 统计 | **启发式近似**，报告/context 注明；越低越好 |
| `rework_files_per_task` | `edited_files_total / max(1, n_sessions)`（每会话去重编辑文件数之和 / 会话数） | sessions.jsonl | 越高可能返工；越低越好 |
| `manual_step_repeat` | 跨 ≥2 个会话出现的同一命令指纹个数 | sessions.jsonl | 自动化机会；越低越好 |
| `plan_stall_days` | `status: in_progress` 且最后更新超过 7 天（`scan.STALL_DAYS`）的待办停滞天数：`{"p50": 中位数, "max": 最大}`；无停滞或未检测到 plans/ 时为 `null` | `scan` plans | 需目标项目有 `plans/` 约定；越低越好 |
| `evolve_health` | 按 `improvements.jsonl` 每个 id 最新记录统计 `applied`/`verified-effective`/`provisional`/`verified-ineffective`/`reverted`/`no-data` 计数；`effective_rate = verified-effective / max(1, verified-effective + verified-ineffective + reverted)` | improvements.jsonl | 未定论状态不稀释分母 |

## 原始计数（`raw`）

`metrics.compute` 同时返回 `raw`，报告展示「原始计数 / n」避免只看比值：

- `n_sessions`、`tool_calls_total`、`errors_total`、`error_fingerprint_sessions`（指纹 → 会话数）、`commands_total`、`retry_extra`、`user_corrections_total`、`assistant_turns_total`、`edited_files_total`、`manual_repeat_fingerprints`（跨 ≥2 会话命令指纹列表）、`plan_stalled`（`[{path, days}]`）。

报告把 `user_correction_rate` 等启发式指标显式标注「启发式」；样本量以 `n_sessions` 呈现，不伪造精确「提效倍数」。

## 回顾上下文包（`ahac context`）

```bash
python .harness/scripts/ahac.py context [--sessions N] [--json]
```

`sessions` 默认 5；`--json` 返回 `{pack, metrics, sessions_requested}`。文本包章节固定：

1. 工作目标摘要（`.harness/goal.md` 中 `目标`/`非目标`/`红线` 章节，缺省前 20 行）；
2. 最近 N 条会话摘要（时间、session 前缀、tool_calls、errors、user_corrections、Top 命令）；
3. 待验证/到期改进：`status` 为 `applied`/`provisional`/`no-data` 的改进，按 `verify_after_sessions`（默认 4）计算「已到期/未到期（还需 N 条会话）」；
4. 摩擦 Top：错误指纹 Top5（跨会话数）、重复命令指纹 Top5（≥2 会话，自动化机会）、高频命令 Top5（总次数）；
5. 当前指标快照：9 项指标数值与 `evolve_health` 计数；
6. 经验索引 Top（前 10 行表格）+ **三级处置顺序提示**（先高权常见经验 → 再 lookup 低权经验 → 仍无解自行分析、解决后再沉淀并 hit）；
7. 最近观察：`.harness/ledger/observations.md` 末尾 ≤10 行。

## 状态摘要（`ahac status`）

```bash
python .harness/scripts/ahac.py status [--json]
```

一行中文摘要：`ahac 状态：迭代代数 N | 待验证改进 M | 上次 evolve <时间|从未> | hook <生效|未启用>`。

`--json` 字段：`iteration`（`state.iteration`，兼容 `generation`/`evolve_count`）、`pending_verifications`（最新改进中 `applied`/`provisional`/`no-data` 数量）、`last_evolve`、`hook_enabled`（`config.observe.enabled is True`）、`line`。

## 观测 hook 记录的脱敏约束

`sessions.jsonl` 每条只含聚合计数、命令**指纹**（前两个 token，参数值替换为 `<arg>`）、错误指纹（首行脱敏截断 ≤60 字符）与相对路径；不写工具输出正文、命令参数值、input 内容、环境变量或密钥。hook 失败静默、不联网、不输出（可选 SessionStart 提醒默认关闭，需 `setup --reminders` 显式开启；开启后基于 `sessions.jsonl` 聚合会话数/`applied_at` 判定是否输出 ≤1 行 `additionalContext`，无提醒时静默）。字段明细见 [schemas.md](schemas.md)。

## 报告健康检查（`ahac lint`）

`ahac report` 第 9 节「健康检查（ahac lint）」只读复用 `lint.lint(root, now=now)` 的结果（零 token、不联网）：展示 `summary.errors / warnings / checked` 与最多 10 条 Top 问题（`[severity] code path：message`），并提示运行 `ahac lint` 查看完整列表与修复建议。报告不因存在体检问题而失败；空项目下该节显示「未发现问题」。`ahac lint [--json] [--strict]` 的完整问题代码与退出码见 [schemas.md](schemas.md) 第 12 节。
