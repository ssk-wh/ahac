# 分层经验库（`/ahac experience`）

经验只在用户主动触发的 `/ahac experience` 或 evolve / issue 收尾流程中登记与整理，不在日常开发会话自动沉淀。下文 `ahac <action>` 即 `python .harness/scripts/ahac.py experience <action>`（Claude Code 用 `/ahac:experience`；Codex 等读取 `AGENTS.md` 的 agent 由用户指示直接运行 CLI，能力一致）。

## 存储与常驻策略

- 单篇详情：`.harness/experience/<slug>.md`，frontmatter 字段
  `slug` / `title` / `summary` / `lookups` / `hits` / `resolved` / `last_lookup` / `last_hit` / `weight` / `status` / `promoted_rule_chars` / `created`；正文为现象、触发条件、处置步骤、验证/证据引用、关联 issue/改进。slug 仅允许字母/数字/下划线/连字符/中文，不含路径分隔符或 `..`；磁盘文件名是 slug 权威来源。
- 索引：`.harness/experience/INDEX.md`，每个 slug 一行（按权重降序）：
  `slug | 主题 | 权重 | lookups/hits | 状态 | 摘要 | 链接`。**只暴露 ≤1 行摘要，单篇详情不常驻上下文**，按需 `lookup` 后才读详情。
- 跨项目通用经验不直接放这里，写 `.harness/ledger/generalizations.md`（见 [self-learning.md](self-learning.md)）。

## 权重公式

```
base   = lookups + 0.5 * hits
days   = 距最近活跃天数（last_lookup，其次 last_hit，最后 created）
factor = max(0.05, decay ** days)        # decay 默认 0.985（config.thresholds.experience_decay）
weight = round(max(0, base) * factor, 3)
```

即 `weight = max(0, lookups + 0.5 * hits) * max(0.05, decay ** days)`。`list` 读取时按当前时间重算权重（不落盘）；`lookup`/`hit`/`add` 会落盘重算后的权重并重写 INDEX。

## 三级处置顺序（硬规则）

1. **先看高权/常见经验**：常驻规则 `.claude/rules/ahac-experience.md` 与高权 INDEX 条目；
2. **常见经验解决不了时再查低权经验**：按 INDEX 选 slug，用 `ahac experience lookup <slug>` 查阅并按需读单篇详情（记数并提权）；
3. **仍无解则自行分析、动手解决**：解决后**再次沉淀**——新建经验篇或合并进已有同根因篇（`add` 合并正文）并 `hit`（必要时 `lookup --resolved`），使该类问题下次权重更高。

## CLI 用法

```bash
# 登记/合并经验（同 slug 合并正文、保留计数；summary 写 INDEX）
ahac experience add --slug <slug> --title <标题> [--summary <摘要>] [--body <正文> | --body-file <文件>] [--json]
# 查阅计数 +1（默认未解决；--resolved 或 --unresolved 互斥），更新 last_lookup 并提权
ahac experience lookup <slug> [--resolved|--unresolved] [--json]
# 解决问题计数 hits +1，更新 last_hit 并提权
ahac experience hit <slug> [--json]
# 按权重列出（默认 weight 降序；--sort weight|lookups|hits|slug|title）
ahac experience list [--sort weight] [--json]
# 达阈经验升为常驻精简规则（幂等）
ahac experience promote [--json]
# 低权/超期 hot 经验移出常驻规则
ahac experience demote [--json]
```

所有子命令支持 `--json` 输出结构化 JSON；默认中文可读文本。

## promote（升入常驻规则）

- 条件：`weight >= config.thresholds.experience_promote`（默认 3.0）且 `status != hot`。
- 写入 `.claude/rules/ahac-experience.md` 的 `<!-- ahac:begin --> ... <!-- ahac:end -->` 区块，每行：
  `- <title>：<summary>（详情：.harness/experience/<slug>.md）`（带 backlink；无 summary 时仅 title）。
- **保留用户内容**：只替换 `begin/end` 标记区块，区块外原有内容原样保留；文件不存在时写固定说明头 + 标记区块。
- 上限：条数 `experience_cap`（默认 12）与字符数 `experience_rule_chars_cap`（默认 1200）；按权重降序挑选，超限者进入 `capped`（不写入常驻规则，`promoted_rule_chars=0`）。
- 幂等：已是 hot 且仍入选的不重复输出到 `promoted`；状态置 `hot` 并记录 `promoted_rule_chars`。

## demote（降级归档）

对 `status: hot` 的经验，若满足任一条件即移出常驻规则：

- `weight < experience_promote / 3`（默认 1.0）；
- 距最近活跃超过 `experience_cold_days`（默认 30 天）。

新状态：`weight < 0.5` 或 `lookups == 0` → `archived`，否则 `cold`；`promoted_rule_chars=0`，重写常驻规则区块与 INDEX；文档与索引保留不删除。

## 配置项（`.harness/config.json` 的 `thresholds`）

`experience_promote`（默认 3.0）、`experience_cap`（默认 12）、`experience_decay`（默认 0.985）、`experience_cold_days`（默认 30）、`experience_rule_chars_cap`（默认 1200）。缺省或非法值回退内置默认。

## 经验净价值

`exp_value = weight × resolved_rate − promoted_rule_chars / 500`，其中 `resolved_rate = resolved / max(1, lookups)`。未 promote 时成本≈0。`ahac value recheck` 对 `hot` 或 `weight ≥ experience_promote` 且 `exp_value ≤ 0` 的经验给出降级/归档建议（见 [value.md](value.md)）。
