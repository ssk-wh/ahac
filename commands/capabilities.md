---
description: 识别/复用/生成 build、run、debug、test 能力 skill 并实测
---

按 ahac skill `references/capabilities.md` 执行：`python .harness/scripts/ahac.py capabilities --verify`（优先项目根/构建目录脚本与 README 命令，其次清单推断；复用已有能力 skill，缺失才生成并实测标 verified/inferred）。参数：$ARGUMENTS 请先调用 Skill 工具加载 `ahac` skill 并按其协议执行。
