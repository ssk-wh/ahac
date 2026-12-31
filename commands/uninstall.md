---
description: 拆除 ahac 注入的 hook 与指令区块（默认保留台账与改进；不改写 CLAUDE.md 的 @ AGENTS.md 指针）
---

按 ahac skill `references/setup-protocol.md` 运行 `python .harness/scripts/ahac.py uninstall`（可选 `--revert-all` / `--purge`，会删除审计数据前先向用户确认）：移除 `AGENTS.md` 中的 ahac 指令区块（保留迁移来的原有内容），保留 `CLAUDE.md` 中的 `@ AGENTS.md` 指针文件不改写不删除。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
