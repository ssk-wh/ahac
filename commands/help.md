---
description: 显示 ahac 全部命令的作用与 .harness 状态摘要（只读）
---

输出 ahac 命令速查表（每条命令一句话作用、是否改文件，含 `/ahac:issue` 的「只建档」与「立即执行」两种用法、`/ahac:lint` 零 token 体检）与当前项目 `.harness/` 状态摘要（运行 `python .harness/scripts/ahac.py status`，无 `.harness/` 时提示先 `/ahac:setup`）。指令文件为 `AGENTS.md`；已有 `CLAUDE.md` 由 setup 迁移为 `@ AGENTS.md` 指针。参数（通常留空）：$ARGUMENTS。只读，不修改任何文件。 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
