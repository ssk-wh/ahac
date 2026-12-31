---
type: bug            # bug | feature | chore | docs
status: in_progress  # draft | in_progress | completed | needs-manual-verify | checked | aborted
priority: P1         # P0 | P1 | P2
created: {{date}}    # YYYY-MM-DD
---

# {{title}}

## 背景
（现象 / 需求来源 / 复现环境）

## 目标
- （可验证的目标）

## 设计
（方案、根因与取舍）

## 任务
<!-- 完成标记：[ ] 未完成、[✓] 已完成（对勾 U+2713，不是 x/❌；历史写法 [x]/[✔] 兼容）；每行固定两列「任务项」「验收标准」，验收标准须写明实际材料证明 -->
| 任务项 | 验收标准 |
| --- | --- |
| [ ] 任务 1（目标细化拆出的可执行项，写清动作与对象） | 实际材料证明：执行什么命令/操作 + 期望落盘证据（如构建：真实构建 exit_code=0 且 `--artifact` 检测到新构建产物；部署：核对部署后路径版本/哈希为新版本并留证据；界面修改：修复前后对比截图）。勾选前必须已有对应证据；跨平台/双端需求按端拆行（至少一行 Windows 端任务 + 一行 Linux 端任务，未实测端保持 `[ ]` 且待办置 needs-manual-verify）。 |

## 验证
（验证方式与真实验证记录：证据 id、用户验证轮次、同名附件目录文件名）
（构建类验收必须写明：构建脚本或明确构建命令 + 真实构建环境 + 期望产物路径；验证时执行 `ahac evidence add --cmd "<构建命令>" --tag <标签> --artifact <产物路径>`，checked 需 exit_code=0 且 artifact_found=true（产物存在）；跨平台/双端需 Windows 与 Linux 两端各自构建成功并留产物证据；仅列出构建脚本/命令、exit 0 无产物均不算通过；未实测端写明未验证端与复验步骤并置 needs-manual-verify）

## 当前状态 / 下一步
- （下一步动作，随时反映当前状态）

## 进展
- {{datetime}} 创建待办
