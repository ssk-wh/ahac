---
description: 初始化 ahac 自我迭代 harness 环境（新项目接入 / 幂等补充底座；已有 CLAUDE.md 迁移到 AGENTS.md 并改为 @ AGENTS.md 指针）
---

按 ahac skill `references/setup-protocol.md` 执行 setup：扫描项目 → ≤3 问确认工作目标 → `ahac setup --goal ...`（可 `--dry-run`、`--reminders`）→ `ahac capabilities --verify` → 输出接入摘要。指令区块写入 `AGENTS.md`（跨 agent 通用）；若项目根已有 `CLAUDE.md`，setup 会先把其中原有内容（除 ahac 区块与 `@ AGENTS.md` 指针外，已包含则不重复）迁移到 `AGENTS.md`，再把 `CLAUDE.md` 改为固定指针 `@ AGENTS.md`；项目没有 `CLAUDE.md` 则不创建。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
