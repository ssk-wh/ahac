---
description: 问题跟进（两种用法：只建档登记待办 / 立即执行修复验证归档）
---

按 ahac skill `references/issue-protocol.md` 处理问题，明确拆成两种用法：

- **只建档**：`/ahac:issue 只建档 <描述>`（或「只建待办 / 先登记，不执行 / 只记录」）→ 只创建 `plans/YYYYMMDD-简述.md` 待办（固定格式，`status: draft` 或 `in_progress`，写明重现线索/下一步），落盘即停：不开始修复、不跑 `ahac evidence add`；完成后告诉用户待办路径与继续方式 `/ahac:issue 继续 plans/<文件>`。
- **立即执行**：`/ahac:issue <描述>` 或 `/ahac:issue 执行 <描述>` → 建档后立即继续：复现/证据（`ahac evidence add`）→ 修复 → 验证证据 → 固化持久校验证据并置 `completed`（终态）或无法实测置 `need-manual-verify` → `ahac plans archive`；继续已有待办用 `/ahac:issue 继续 plans/<文件>`。

待办格式固定（模板 `templates/plans-todo.md`）：frontmatter 仅 `type`/`status`/`priority`/`created` 四字段（`status` ∈ `draft|in_progress|need-manual-verify|completed|aborted`），章节固定顺序（背景/目标/设计/任务/验证/当前状态 / 下一步/进展），`任务` 为两列 Markdown 表格（列固定为「任务项」「验收标准」，任务项以 `[ ]` 未完成 / `[✓]` 对勾已完成开头，验收标准须写实际材料证明），`进展` 每条顶格 `- yyMMdd HH:mm:ss {标识}{一句话结论}：{详细说明}`（标识 ✅/❌/ℹ️，详细说明 ≤150 字符）。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
