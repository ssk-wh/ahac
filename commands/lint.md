---
description: 零 token 确定性体检 ahac lint（断链、frontmatter、触发词、预算、密钥/个人路径、重复、goal 冲突；只读）
---

按 ahac skill `references/commands-guide.md` 与 `references/schemas.md` 运行 `python .harness/scripts/ahac.py lint`（可加 `--json` 输出结构化问题列表与退出码、`--strict` 让警告也返回非 0），按严重级与问题代码向用户汇总问题并给出修复建议；只读、零 token、不联网、不修改任何文件。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
