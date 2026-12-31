---
description: 用户主动触发 ahac 自我迭代 harness（help / setup / evolve / issue / capabilities / experience / value / report / lint / archive / revert / uninstall）；插件方式安装后推荐直接用 /ahac:<命令>（有补全）
---

<!-- ahac:generated -->
# /ahac 命令

按 `$ARGUMENTS` 路由到 ahac 自我迭代 harness 协议（详见 skill `ahac` 的 `SKILL.md` 与 `references/`）。推荐插件方式安装后直接使用 `/ahac:help`、`/ahac:setup`、`/ahac:evolve` 等带补全的命令；本命令 `/ahac <子命令>` 为等价兼容入口：

- 空 / `help`：列出本表每个命令的作用与用法，并附当前 `.harness/` 状态摘要（只读）。
- `setup [目标]`：新项目初始化——扫描项目、确认工作目标，创建 `.harness/`、观测 hook、指令区块与 `/ahac` 命令，并识别/生成能力 skill；幂等，已接入项目可重复运行（`--reminders` 开启可选提醒）。
- `evolve`：回顾上次以来的会话与台账，产出带证据/指标的改进候选并应用（低风险自动、高风险先确认），到期用指标验证有效/无效，整理经验与待办，最后给出摘要。
- `issue <描述>`：问题跟进，两种用法——`issue 只建档 <描述>` 只建固定格式 `plans/` 待办（落盘即停，不修复不跑证据）；`issue <描述>` / `issue 执行 <描述>` 立即执行（建档 → 真实证据 → 修复验证 → 固化校验证据并置 `completed` 终态 → 归档）；`issue 继续 plans/<文件>` 续做已有待办。
- `capabilities [--verify]`：识别构建/运行/调试/测试能力 skill，复用已有，缺才生成并实测。
- `experience [add|lookup|hit|list|promote|demote] <slug>`：分层经验——登记、查阅提权、命中、升为常驻规则、降级。
- `value [list|recheck]`：查看改进/经验的价值分；`recheck` 周期复检标 stale 并给回滚/降级/裁剪建议。
- `report`：生成只读迭代报告（指标基线对比、价值分表、经验净价值、harness ROI、健康检查 ahac lint）。
- `lint`：零 token 确定性体检（只读、不联网）：断链、frontmatter/触发词/正文行数、plans 格式、INDEX 孤儿、上下文预算、疑似密钥/个人路径、重复与 goal 冲突；`--json`/`--strict`。
- `archive`：把 `status: completed/aborted` 的 `plans/` 待办连同同名附件目录归档到 `plans/已归档/`；`completed` 需固化校验证据到持久位置且任务全部 `[✓]`（禁止临时目录），`need-manual-verify` 等其余状态留在 `plans/`。
- `revert <imp_id>`：按快照回滚某项改进（文件漂移默认拒绝，`--force` 覆盖）。
- `uninstall [--revert-all] [--purge]`：移除 ahac 注入的 hooks 与指令区块；默认保留台账与改进。

约束：只在用户触发时执行；不自动 git commit / push；不修改与目标无关的产品代码。本命令（`.claude/commands/ahac.md`）为 Claude Code 入口；Codex 等其它 agent 读取项目根 `AGENTS.md` 的 ahac 区块并直接运行 `python .harness/scripts/ahac.py <子命令>`。
