---
description: 归档已校验通过或中止的 plans 待办（连同同名附件目录）
---

按 ahac skill `references/issue-protocol.md` 运行 `ahac plans check` 与 `ahac plans archive`：仅 `status: completed`（终态：验证通过并固化持久证据，任务全部 `[✓]`）或 `aborted` 的待办连同同名附件目录移入 `plans/已归档/`；`need-manual-verify`/`in_progress`/`draft` 留在 `plans/`。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
