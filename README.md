# ahac

ahac 是一套面向编程项目的**自我迭代 harness skill**：为项目补齐「轻观测 hook + 显式进化命令 + 度量台账」，让 AI 协作过程中的摩擦信号被记录、改进带证据可回滚、经验可沉淀复用，并按指标验证效果。

核心组成：

1. **观测 hook**：Stop / SessionEnd 时静默把会话聚合计数追加到 `.harness/ledger/sessions.jsonl`（不输出、不联网、不记录正文与密钥）；
2. **显式进化命令**：用户在需要时触发 `/ahac`（evolve / issue / experience / report / revert / uninstall 等），按 `references/` 协议回顾信号、沉淀改进/经验、用指标验证并生成报告；
3. **证据与回滚**：所有改进带证据、带快照可回滚；卸载后项目恢复原样。

> 详细协议与数据结构见 [SKILL.md](SKILL.md) 与 `references/`。

## 最简单的安装方式（3 步）

只需要 git 一条命令，把本仓库克隆到 Claude Code 的 skills 目录：

**Windows（PowerShell）**

```powershell
git clone https://github.com/ssk-wh/ahac.git "$env:USERPROFILE\.claude\skills\ahac"
```

**macOS / Linux**

```bash
git clone https://github.com/ssk-wh/ahac.git ~/.claude/skills/ahac
```

然后重开 Claude Code（或新开一个会话），输入 `/ahac help` 能看到命令列表就装好了。以后更新只需在该目录执行 `git pull`。

> 没有 git？在 GitHub 页面点 **Code → Download ZIP**，解压后把整个文件夹改名为 `ahac` 放到 `~/.claude/skills/ahac`（即该目录里能直接看到 `SKILL.md`），效果相同。

## 安装（脚本方式 / 自定义目录 / 卸载）

也可以使用安装脚本把 skill 包复制到 Claude Code skills 目录：

```bash
python install.py                      # 默认安装到 ~/.claude/skills/ahac
python install.py --target <目录>      # 自定义目标目录
python install.py --dry-run            # 只打印计划，不写盘
python install.py --uninstall          # 卸载（删除目标目录；目标不存在时幂等）
```

- 拷贝内容：`SKILL.md`、`README.md`、`LICENSE`、`references/`、`scripts/`、`templates/`；不拷贝 `tests/` 与 `install.py`，跳过 `__pycache__`/`*.pyc`。
- 目标目录已存在时先做 ahac 身份校验：仅当 `SKILL.md` frontmatter `name: ahac` 且存在 `scripts/ahac.py` 才视为 ahac skill，否则（包括其它 skill 目录）拒绝安装与 `--uninstall`，不改动该目录；替换采用「旧目录移入临时备份 → 新目录就位 → 成功后才删备份/失败恢复」的原子流程，符号链接目标只操作链接本身。
- 安装后重启 / 新开 Claude Code 会话即可使用 skill `ahac` 与 `/ahac` 命令。

## 目标项目一键接入流程

1. **扫描与确认目标**：在目标项目根运行 `python <skill目录>/scripts/ahac.py scan --json` 查看项目画像；确认工作目标（goal）与红线。
2. **接入（`/ahac setup`）**：

   ```bash
   python <skill目录>/scripts/ahac.py setup --goal "<工作目标>" --dry-run
   python <skill目录>/scripts/ahac.py setup --goal "<工作目标>" [--reminders]
   ```

   生成 `.harness/`（goal/config/state/台账/经验/脚本副本/模板副本/模式库 `patterns.md`）、`plans/`、`docs/`、`.claude/commands/ahac.md`；合并追加 Stop/SessionEnd hook（改前备份 `settings.json.ahac-bak`）；在 `CLAUDE.md` 追加 `<!-- ahac:begin/end -->` 指令区块。默认不注册 SessionStart 提醒（零打扰）；需要可选 ≤1 行提醒时显式加 `--reminders`（注册 SessionStart hook 并使新配置 `reminders.enabled=true`）。幂等，已有配置非破坏合并；之后统一使用项目内自包含副本 `python .harness/scripts/ahac.py ...`。
3. **能力识别与实测**：`python .harness/scripts/ahac.py capabilities --verify`，复用已有 skill、缺失才生成 `.claude/skills/<kind>-<slug>/SKILL.md`，实测通过标 `verified`、失败如实标 `inferred` 并记录证据 id。识别优先级：项目脚本（根/build/scripts/tools 下 build.sh/build.bat 等）→ README 命令 → 清单推断（package.json/Makefile 等）→ CMake 兜底。
4. **日常迭代（用户主动触发）**：`/ahac evolve`（回顾会话 → 候选改进 → apply → 到期 verify → revert/report）、`/ahac issue <描述>`（plans 待办 + 真实证据 + 归档）、`/ahac experience ...`（分层经验）、`/ahac report`（只读迭代报告）、`/ahac revert <imp_id>`、`/ahac uninstall [--revert-all] [--purge]`。

## 命令速查

| 命令 | 作用 |
|---|---|
| `ahac scan [--json]` | 只读扫描项目画像（VCS/技术栈/命令线索/常驻上下文/plans/hooks 等） |
| `ahac setup --goal <目标> [--dry-run] [--force] [--reminders]` | 幂等接入底座、hook、指令区块与 `/ahac` 命令；`--reminders` 启用可选 SessionStart 提醒（默认关闭） |
| `ahac capabilities [--verify] [--json]` | 识别/复用/生成 build/run/debug/test 能力 skill，`--verify` 实测落证据 |
| `ahac evidence add --cmd <命令> --tag <标签> [--json]` | 真实执行命令并把 exit_code/输出摘要/sha256 落盘为证据 |
| `ahac plans check <文件>` / `ahac plans archive [--dry-run]` | 校验待办格式/验证记录/固化校验证据；归档 `checked`/`aborted` 待办（连同同名附件目录），`done` 留在 `plans/` 等待校验 |
| `ahac experience <add\|lookup\|hit\|promote\|demote\|list>` | 分层经验维护、权重与常驻规则整理 |
| `ahac context [--sessions N] [--json]` | 生成 evolve 回顾上下文包（goal 摘要 + 会话摘要 + 指标 + 经验索引，不含详情正文） |
| `ahac apply --candidate <JSON\|-> [--json]` | 校验候选、计算 baseline、快照、落 edits、写补丁与台账 |
| `ahac verify <imp_id> [--json]` | 按价值分与绑定指标给出验证结论（verified-effective / provisional / no-data 等） |
| `ahac revert <imp_id> [--force] [--json]` | 按快照回滚改进；文件漂移默认拒绝，`--force` 才覆盖 |
| `ahac value <list\|recheck> [--json]` | 净价值表；周期复检（标 stale、回滚/裁剪建议） |
| `ahac report [--out <文件>] [--json]` | 只读生成 Markdown 迭代报告（指标基线 vs 最新、价值分表、ROI） |
| `ahac status [--json]` | 一行状态摘要 |
| `ahac hook <stop\|session-end\|session-start>` | hook 入口（也可直接运行 `.harness/scripts/observe_hook.py`；`observe_hook.py` 对 SessionStart 输出 `additionalContext`，无提醒时静默） |
| `ahac uninstall [--revert-all] [--purge]` | 移除 hook、恢复 settings、移除指令区块与命令；默认保留 `.harness/` |

全局选项：`--root <项目根>`（缺省从当前目录向上查找 `.harness/` 或 `.git/`）、`--json`（机器可读输出）。默认输出中文可读文本。

## 目录结构

```text
code/ahac/
├── SKILL.md                 # skill 入口：模式路由与硬规则
├── README.md                # 本说明
├── LICENSE                  # LGPL-3.0 许可证
├── install.py               # 安装/卸载到 ~/.claude/skills/ahac
├── references/              # 协议与参考文档（setup/evolve/issue/capabilities/experience/metrics/value/patterns/schemas/self-learning）
├── scripts/
│   ├── ahac.py              # CLI 入口（15 个子命令）
│   ├── observe_hook.py      # 观测 hook 独立入口（失败静默）
│   └── lib/                 # 核心实现：paths/ledger/scan/setup_cmd/observe/capabilities/evidence/plans_cmd/experience/metrics/value/improve/report
├── templates/               # setup 生成物模板（goal/config/claude-block/ahac-command/capability-skill/plans-todo）
└── tests/                   # unittest 测试（含端到端 fixture 测试）
```

目标项目接入后新增（均在项目内）：

```text
.harness/          # goal/config/state、ledger（sessions/improvements/observations/evidence/snapshots/patches）、experience、脚本副本、templates 副本、patterns.md 模式库快照
plans/             # 待办 YYYYMMDD-简述.md 与同名附件目录；plans/已归档/
docs/              # 设计文档与迭代报告
.claude/           # settings.json（合并 hook）、commands/ahac.md、skills/<kind>-<slug>/、rules/ahac-experience.md
```

## 开发与测试

- Python 3.7+，仅标准库；支持 Windows / Linux；源码与台账均为 UTF-8。
- 在 `code/ahac/` 下运行全量测试：

  ```bash
  python -m unittest discover -s tests -v
  ```

  端到端 fixture 测试：`python -m unittest tests.test_e2e_fixture -v`（在临时项目上跑完整生命周期与 install.py 安装/卸载，不触碰真实项目与 `~/.claude`）。

## 约束

- **仅 Claude Code**：依赖 hooks / skills / settings.json / CLAUDE.md；其他运行时后续支持。
- **用户主动触发**：只有用户输入 `/ahac ...` 或明确要求时才执行回顾、沉淀、报告、归档、能力生成；日常会话不自动运行、不打扰。
- **证据不做假**：无落盘持久证据（临时目录不算）不得宣称 verified/done/checked/修复通过；`verify` 结论只由 `ahac verify` 按价值分给出；样本不足如实标 `no-data`。
- **待办放 `plans/`**：固定章节顺序，进展行首带真实时间戳；生命周期 `draft` → `in_progress` → `done`（等待校验，不归档）→ `checked`（已校验通过，需固化校验证据到持久位置，禁止临时目录）→ 归档；`checked`/`aborted` 由 `ahac plans archive` 归档；无法实测置 `needs-manual-verify`（不归档）。
- **只改项目内文件**：全局 `~/.claude` 只读（安装脚本仅写目标 skill 目录）；不修改与目标无关的产品代码与业务逻辑；未经用户明确要求不 commit/push。
- **不写密钥/凭据**：台账、经验、规则、证据与文档中不得写入密码、令牌或凭据；观测 hook 只记录聚合计数与脱敏指纹。

## 许可证

本项目以 **LGPL-3.0** 开源免费使用，见 [LICENSE](LICENSE)。欢迎自由使用、修改与分发；修改后再分发请遵循 LGPL-3.0 条款。
