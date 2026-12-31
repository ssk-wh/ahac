---
type: bug            # bug | feature | chore | docs
status: in_progress  # draft | in_progress | needs-manual-verify | done | checked | aborted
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
- [ ] （任务项：本节只能写复选项 `- [ ]` / `- [x]`，至少一项；每条任务须写明执行命令/验证方式与证据要求，勾选 `- [x]` 前必须有实际执行证据（evidence id 或同名附件目录文件）；「有构建脚本 / 能力清单列出命令 / 识别到能力」不算完成，必须真实执行成功并检测到产物；跨平台/双端需求按端拆成独立任务——至少一条 Windows 端任务 + 一条 Linux 端任务，某端未实际执行时该端任务保持 `- [ ]` 且整条待办置 needs-manual-verify）

## 验证
（验证方式与真实验证记录：证据 id、用户验证轮次、同名附件目录文件名）
（构建类验收必须写明：构建脚本或明确构建命令 + 真实构建环境 + 期望产物路径；验证时执行 `ahac evidence add --cmd "<构建命令>" --tag <标签> --artifact <产物路径>`，checked 需 exit_code=0 且 artifact_found=true（产物存在）；跨平台/双端需 Windows 与 Linux 两端各自构建成功并留产物证据；仅列出构建脚本/命令、exit 0 无产物均不算通过；未实测端写明明未验证端与复验步骤并置 needs-manual-verify）

## 当前状态 / 下一步
- （下一步动作，随时反映当前状态）

## 进展
- {{datetime}} 创建待办
