# 自学习：跨项目经验与模式库回写

目标：把在单个项目中验证有效的通用模式回写到 skill 自身的 `references/patterns.md`，让下一次 setup 的新项目自动受益。

## 1. 识别跨项目通用经验（skill-pattern）

evolve 回顾时，满足以下条件的经验归为 `skill-pattern`（跨项目通用）：

- 与具体项目业务/代码路径无关，而是关于「如何与 AI 协作 / 如何搭 harness / 如何验证 / 如何写规则与 skill」的可迁移做法；
- 有证据支撑（真实会话、证据 id、指标变化或已落盘经验 slug）；
- 已在当前项目至少一次被证明有效（例如经验被 `hit` 或被改进验证为 `verified-effective`）。

项目特定踩坑（库路径、某版本缺陷等）只留在项目 `.harness/experience/`，不上回模式库。

## 2. 写入 generalizations.md

每条 `skill-pattern` 立即写入项目 `.harness/ledger/generalizations.md`，一行一条（文件头已规定格式）：

```
- YYYY-MM-DD HH:MM:SS <模式一句话：情境 → 做法 → 效果>（evidence: <路径/id>）
```

- 时间取真实系统时间；
- `evidence` 给出项目内证据路径/证据 id/经验 slug，便于 curate 时核对；
- 不写密钥、凭据、个人隐私或具体内部业务信息。

## 3. Curate（回写 `references/patterns.md`）

触发条件（满足其一）：

- 用户明确要求（如 `/ahac evolve` 中说「整理通用模式」或专门命令）；或
- `generalizations.md` 中未回写条目累计 **≥ 3 条**。

Curate 步骤：

1. 读取 `.harness/ledger/generalizations.md` 中未回写条目，逐条与 skill `references/patterns.md` 现有模式比对去重/合并；
2. 在 `references/patterns.md` 表格追加/更新行，**带日期与来源项目**（项目目录名或简短标识）与证据摘要；
3. 仅在用户确认修改 skill 源码时更新 skill 仓库文件；默认只做本地修改，不自动 `git commit`/push（按 skill 仓库所在工作区规范，需用户明确要求才提交/推送；若 skill 以副本安装到 `~/.claude/skills/ahac/`，需用户确认后同步）；
4. 在 `generalizations.md` 对应条目后标注已回写（如追加 `→ patterns.md YYYY-MM-DD`），避免重复回写。

## 4. 新项目 setup 引用 patterns

setup 会把 skill 自身的 `references/patterns.md` 复制到项目 `.harness/patterns.md`（目标已存在时跳过不覆盖，保留项目内追加/修改的模式；从目标项目内 `.harness/scripts/ahac.py` 离线重跑 setup 时无 skill `references/`，跳过复制且不报错）。访谈草案、候选能力与规则建议可参考 `.harness/patterns.md` 中与当前项目相关的模式，并在接入摘要说明引用了哪些通用模式；不盲目照搬不适用条目，不把模式库内容自动写入项目规则（需符合 goal 并经 evolve 候选流程）。

curate 回写 skill `references/patterns.md` 后，下次对新项目 setup 会自动带上新条目（skill 以副本安装到 `~/.claude/skills/ahac/` 时需确认同步后再安装/重装）；已有项目的 `.harness/patterns.md` 不会被再次 setup 覆盖，需要新条目时由用户手动同步。
