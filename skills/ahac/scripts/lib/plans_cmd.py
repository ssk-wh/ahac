"""plans 待办文档校验与自动归档（设计 §5.9）。

- ``check(root, path) -> list[str]``：校验固定待办格式（模板 ``templates/plans-todo.md``）：
  - frontmatter 固定四字段 ``type``/``status``/``priority``/``created``（不允许未知字段，
    允许 YAML 行内 ``#`` 注释）；``type`` ∈ bug|feature|chore|docs，``status`` ∈
    draft|in_progress|need-manual-verify|completed|aborted（旧 ``done``/``checked``/
    ``needs-manual-verify`` 均为非法状态），``priority`` ∈ P0|P1|P2，``created`` 为真实
    ``YYYY-MM-DD`` 日期；
  - H1 标题 + 固定章节顺序（背景 → 目标 → 设计 → 任务 → 验证 → 当前状态 / 下一步 → 进展），
    不允许未知/重复章节；
  - 「任务」为两列 Markdown 表格（表头「任务项」「验收标准」+ 分隔行 ``| --- | --- |`` + 至少一行）：
    任务项第一列以完成标记 ``[ ]``（未完成）或 ``[✓]``（已完成，U+2713 对勾）开头，兼容旧写法
    ``- [ ]``/``- [x]``/``[X]``/``[✔]``；验收标准第二列非空且须写明实际材料证明（不得为空泛词、
    仅「有构建脚本/能力清单/识别到能力」或模板占位符）：
    · 构建类（任务或验收提及 构建/build/编译/compile）须含产物（产物/artifact/生成文件）且含
      实际执行证据（exit_code/退出码/构建成功/实际构建/真实构建/执行/实测）；
    · 部署类（部署/deploy/安装/install，排除安装依赖）须含新版本确认（版本/哈希/校验/时间戳/路径
      + 成功/一致/确认/核对/比对/匹配等）；
    · 界面/文字类（界面/文字/文案/UI/显示/弹窗/按钮/页面）须含 截图/录屏/对比；
    · 通用：须含证据/截图/录屏/日志/产物/文件/附件/命令/哈希/版本/测试/用例/断言等材料标记；
    非表格行（如旧复选列表 ``- [ ] 任务``）、列数不是 2、缺标记、验收空/占位符均报错；
  - 「进展」至少一条，每条须顶格 ``- {时间} {标识}{一句话结论}：{详细说明}``：
    时间新规范 ``yyMMdd HH:mm:ss``（如 ``261231 09:05:30``，``%y%m%d %H:%M:%S``；兼容旧
    ``YYYY-MM-DD HH:mm:ss`` 与 ``YYYYMMDD HH:mm:ss``），标识 ∈ ``✅``/``❌``/``ℹ️``，
    标识后一句话结论非空，中文/英文冒号后详细说明非空且 ≤150 字符；缩进续行、空行与单行
    HTML 注释允许；模板占位符 ``{{datetime}}`` 跳过时间校验；
  - ``status: completed`` 为终态（已校验通过并固化证据）：须固化校验证据（验证章节引用已落盘
    证据 record.json 或同名附件目录持久文件，且不得引用 tmp/temp/%TEMP% 等临时目录），任意 type
    均要求；``type: bug`` 还需真实验证记录（证据引用、用户验证轮次/表格，或验证章节提及同名附件
    目录中的媒体文件）；任务表所有行必须已勾选 ``[✓]``（含分端任务）；跨平台待办须两端各自
    持久证据（旧证据无 platform 视为未知）；构建类验收引用的证据记录至少一条满足
    ``exit_code == 0`` 且检测到构建产物（``artifact_found`` / ``artifacts[].exists``），跨平台
    构建类须 Windows 与 Linux 两端各自满足（仅构建脚本、能力清单列出命令或 exit 0 无产物都不算
    通过）。返回问题列表，空=通过；
  - 跨平台待办（标题/背景/目标/验证命中跨平台需求）：任务表须按端拆行，至少一行 Windows 端
    与一行 Linux 端任务（文本仅提 macOS 时至少两行不同平台任务），否则报
    ``跨平台待办的任务需按端拆分（分别列出 Windows 端与 Linux 端任务）``；未实测端保持 ``[ ]``
    且状态为 ``need-manual-verify``，不得 completed。
  ``need-manual-verify``（无法实测、待人工复验）仅校验格式，不要求验证记录，不归档。
- ``archive(root, dry_run=False) -> dict``：遍历 `plans/*.md`，仅 `status` 为 completed/aborted 的
  待办先过 ``check``，通过则连同同名附件目录移动到 `plans/已归档/`；目标同名冲突时文档与目录
  同步追加 ``-2``、``-3`` 后缀；拒绝项进 ``refused: [{path, reasons}]``；其余状态（含
  need-manual-verify、in_progress、draft）进 ``skipped``，留在 `plans/` 顶层不归档。
- CLI：``ahac plans check <file> [--json]``、``ahac plans archive [--dry-run] [--json]``。
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

PLANS_DIR = "plans"
ARCHIVE_DIR_NAME = "已归档"
EVIDENCE_REL = ".harness/ledger/evidence"

REQUIRED_FRONTMATTER = ("type", "status", "priority", "created")
ALLOWED_TYPES = ("bug", "feature", "chore", "docs")
ALLOWED_STATUS = (
    "draft",
    "in_progress",
    "need-manual-verify",
    "completed",
    "aborted",
)
ALLOWED_PRIORITY = ("P0", "P1", "P2")
ARCHIVE_STATUS = ("completed", "aborted")

# 章节名按去除空白后的形式比较，因此 `当前状态 / 下一步` 与 `当前状态/下一步` 等价
REQUIRED_SECTIONS = ("背景", "目标", "设计", "任务", "验证", "当前状态/下一步", "进展")
SECTION_DISPLAY = {
    "背景": "背景",
    "目标": "目标",
    "设计": "设计",
    "任务": "任务",
    "验证": "验证",
    "当前状态/下一步": "当前状态 / 下一步",
    "进展": "进展",
}
MEDIA_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".mp4", ".mov", ".mkv")

HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
H1_RE = re.compile(r"^#(?!#)\s+\S")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TASK_HEADER_COLUMNS = ("任务项", "验收标准")
TASK_TABLE_SEP_RE = re.compile(r"^:?-{3,}:?$")
TASK_MARKER_RE = re.compile(r"^(?:-\s+)?\[([ ✓✔xX])\](?P<rest>.*)$")
COMPLETED_MARKS = frozenset({"✓", "✔", "x", "X"})
PLACEHOLDER_ONLY_RE = re.compile(r"^（[^（）]*）$")
# 进展行时间格式：新规范 yyMMdd HH:mm:ss（%y%m%d %H:%M:%S）；兼容旧 YYYY-MM-DD HH:mm:ss 与
# YYYYMMDD HH:mm:ss；模板占位符 {{datetime}} 跳过时间校验。
PROGRESS_TIME_SPECS = (
    ("%y%m%d %H:%M:%S", re.compile(r"^\d{6} \d{2}:\d{2}:\d{2}$")),
    ("%Y-%m-%d %H:%M:%S", re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")),
    ("%Y%m%d %H:%M:%S", re.compile(r"^\d{8} \d{2}:\d{2}:\d{2}$")),
)
PROGRESS_TIME_RE = re.compile(
    r"^(?P<ts>{{datetime}}|\d{6} \d{2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}|"
    r"\d{8} \d{2}:\d{2}:\d{2})(?=\s)(?P<rest>.*)$"
)
PROGRESS_MARKERS = ("✅", "❌", "ℹ️", "ℹ")
PROGRESS_MARKER_RE = re.compile(r"^(?P<mark>✅|❌|ℹ️|ℹ)(?P<body>.*)$")
PROGRESS_DETAIL_MAX_CHARS = 150
PROGRESS_FORMAT_HINT = (
    "`- yyMMdd HH:mm:ss {标识}{一句话结论}：{详细说明}`"
    "（标识 ✅ 完成/通过、❌ 失败/方案不可行、ℹ️ 中性；详细说明 ≤150 字符）"
)
EVIDENCE_ID_RE = re.compile(r"(?<![A-Za-z0-9_-])(\d{8}\d{6})-[A-Za-z0-9_-]+")
EVIDENCE_PATH_RE = re.compile(r"evidence/([^/`\s)\]]+)/record\.json")
USER_VERIFY_KEYWORDS = ("用户验证", "验证人", "验收", "验证轮次", "轮次")
PASS_RE = re.compile(r"(?<![不未])通过")
# 临时目录路径引用（大小写不敏感）：tmp/、temp/、tmp\、temp\、%TEMP%、%TMP%
# 要求带路径分隔符或环境变量包裹，避免把 "template" 等普通词误判为临时目录。
TEMP_PATH_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:tmp|temp)[\\/]|%temp%|%tmp%"
)
# 跨平台需求识别：关键词或同时提及 Windows/Linux（及 macOS）
CROSS_PLATFORM_KEYWORD_RE = re.compile(r"双端|跨平台|多端|双平台")
WINDOWS_MENTION_RE = re.compile(r"(?i)(?<![a-z0-9])(?:windows|win32|win)(?![a-z0-9])")
LINUX_MENTION_RE = re.compile(r"(?i)(?<![a-z0-9])(?:linux|ubuntu|uos|kylin)(?![a-z0-9])")
MACOS_MENTION_RE = re.compile(r"(?i)(?<![a-z0-9])(?:macos|osx|darwin|mac)(?![a-z0-9])")
CROSS_PLATFORM_PLATFORMS = ("windows", "linux", "macos")
PLATFORM_LABELS = {"windows": "Windows", "linux": "Linux", "macos": "macOS"}
# 构建类验收识别：构建 / build（整词） / 编译 / compile
BUILD_KEYWORD_RE = re.compile(
    r"(构建|(?<![a-z])build(?![a-z])|编译|compile)", re.IGNORECASE
)
# 验收标准材料证明校验（确定性、保守启发式）
MIN_ACCEPTANCE_CHARS = 8
VAGUE_ACCEPTANCE_VALUES = frozenset(
    {
        "完成",
        "已完成",
        "通过",
        "正常",
        "验证通过",
        "已验证",
        "测试通过",
        "成功",
        "已修复",
        "修复完成",
        "有构建脚本",
        "有命令",
        "识别到能力",
        "已完成任务",
        "没问题",
        "符合预期",
        "ok",
    }
)
NO_EXEC_PHRASES = ("有构建脚本", "能力清单", "识别到能力")
NEGATED_EXEC_RE = re.compile(
    r"(?:未|尚未|没有|还没|未实际|未真实|不)\s*(?:实际|真实)?(?:执行|运行|实测|构建|编译|跑)"
)
EXECUTION_WORDS_RE = re.compile(
    r"(执行|运行|实测|实际|真实|exit_code|退出码|构建成功|编译成功|产物|artifact|"
    r"截图|录屏|日志|哈希|版本|证据|evidence|(?<![A-Za-z])(?:run|execut\w*|actual|real)(?![A-Za-z]))",
    re.IGNORECASE,
)
# 部署关键词：排除「安装依赖 / npm install 等依赖安装」上下文，避免误判为部署类
DEPLOY_KEYWORD_RE = re.compile(r"(部署|deploy|安装|install)", re.IGNORECASE)
DEPENDENCY_INSTALL_RE = re.compile(
    r"(安装[^，。；;,\n]{0,8}依赖|依赖安装|"
    r"(?:npm|yarn|pnpm|pip|pip3|apt|apt-get|brew|conda)\s+install(?![A-Za-z])|"
    r"install\s+(?:dependenc\w*|requirements|packages))",
    re.IGNORECASE,
)
DEPLOY_VERSION_RE = re.compile(r"(版本|哈希|hash|校验|时间戳|路径|md5|sha256)", re.IGNORECASE)
DEPLOY_CONFIRM_RE = re.compile(r"(成功|一致|确认|核对|比对|匹配|相同|吻合|verify|compare)", re.IGNORECASE)
UI_KEYWORD_RE = re.compile(r"(界面|文字|文案|显示|弹窗|按钮|页面)")
UI_ASCII_RE = re.compile(r"(?i)(?<![A-Za-z])ui(?![A-Za-z])")
UI_EVIDENCE_RE = re.compile(r"(截图|录屏|对比)")
BUILD_ACCEPT_ARTIFACT_RE = re.compile(r"(产物|artifact|生成文件|artifact_found)", re.IGNORECASE)
BUILD_ACCEPT_EXEC_RE = re.compile(
    r"(exit_code|退出码|构建成功|编译成功|实际构建|真实构建|执行|实测)", re.IGNORECASE
)
GENERAL_EVIDENCE_RE = re.compile(
    r"(证据|截图|录屏|日志|产物|文件|附件|命令|哈希|版本|测试|用例|断言|"
    r"evidence|artifact|exit_code|screenshot|recording|logs?|files?|commands?|"
    r"tests?|assert|hash|version|diff|attachment)",
    re.IGNORECASE,
)
TASK_TABLE_HINT = (
    "任务 章节须为两列 Markdown 表格（表头「任务项」「验收标准」，数据行如 "
    "`| [ ] 任务 | 验收标准 |` 或 `| [✓] 任务 | 验收标准 |`）"
)
ACCEPTANCE_MATERIAL_PROBLEM = (
    "验收标准须写明实际材料证明（执行命令/操作 + 期望落盘证据：证据 id、持久文件、截图/录屏、日志、产物等；"
    "仅「完成/通过/有构建脚本/能力清单/识别到能力」不算验收通过）"
)
BUILD_ACCEPTANCE_MATERIAL_PROBLEM = (
    "构建类任务验收须写明实际材料证明：真实执行构建/编译命令并成功（exit_code=0/退出码 0）"
    "且检测到构建产物（产物路径/--artifact/artifact_found）"
)
DEPLOY_ACCEPTANCE_MATERIAL_PROBLEM = (
    "部署/安装类任务验收须写明新版本材料证明：核对部署路径的文件版本号/哈希/时间戳与本次产物一致，"
    "并留证据（截图/日志/记录）"
)
UI_ACCEPTANCE_MATERIAL_PROBLEM = (
    "界面/文字类任务验收须有实际材料证明：修复前后对比截图/录屏（同名附件目录或持久证据）"
)
BUILD_ACCEPTANCE_PROBLEM = (
    "构建验收需要证据：真实构建成功（exit_code=0）且检测到构建产物"
    "（evidence add --artifact <产物路径>）；仅有构建脚本/命令清单或 exit 0 无产物不算通过"
)
CROSS_TASK_SPLIT_PROBLEM = "跨平台待办的任务需按端拆分（分别列出 Windows 端与 Linux 端任务）"


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


def _normalize_heading(name: str) -> str:
    return re.sub(r"\s+", "", name.strip())


def _display_section(norm: str) -> str:
    return SECTION_DISPLAY.get(norm, norm)


def _clean_frontmatter_value(value: str) -> str:
    """清理 frontmatter 单值：去引号、去 YAML 行内 ``#`` 注释（模板指引注释可保留）。"""
    value = value.strip()
    if value[:1] in ("'", '"'):
        if len(value) >= 2 and value[-1] == value[0]:
            return value[1:-1]
        match = re.match(r"^(['\"])(.*?)\1\s*(?:#.*)?$", value)
        if match:
            return match.group(2)
        return value
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def _split_frontmatter(text: str) -> Tuple[Optional[Dict[str, str]], List[str]]:
    """拆出 YAML 简单 ``key: value`` frontmatter；无合法区块返回 (None, 全部行)。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, lines
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta: Dict[str, str] = {}
            for raw in lines[1:i]:
                line = raw.strip()
                if not line or line.startswith("#") or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                if key:
                    meta[key] = _clean_frontmatter_value(value)
            return meta, lines[i + 1:]
    return None, lines


def _read_doc(path: Path) -> Tuple[Optional[Dict[str, str]], List[str], Optional[str]]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return None, [], "读取失败: {}: {}".format(exc.__class__.__name__, exc)
    meta, body_lines = _split_frontmatter(text)
    return meta, body_lines, None


def _parse_sections(body_lines: List[str]) -> Tuple[bool, List[Tuple[str, str, str]]]:
    """解析二级标题及正文；返回 (首行是否为 H1 标题, [(norm, raw, body_text)])。

    忽略围栏代码块中的 ``##``。
    """
    title_ok = False
    first_content_seen = False
    sections: List[Tuple[str, str, int]] = []
    current: Optional[Tuple[str, str]] = None
    buf: List[str] = []
    in_fence = False

    def flush() -> None:
        if current is not None:
            sections.append((current[0], current[1], "\n".join(buf)))

    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            if current is not None:
                buf.append(line)
            continue
        if not in_fence:
            heading = HEADING_RE.match(line)
            if heading:
                flush()
                raw_name = heading.group(1).strip()
                current = (_normalize_heading(raw_name), raw_name)
                buf = []
                first_content_seen = True
                continue
            if not first_content_seen and stripped:
                first_content_seen = True
                if H1_RE.match(stripped):
                    title_ok = True
                continue
        if current is not None:
            buf.append(line)
    flush()
    return title_ok, sections


def _rel_posix(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_attach_files(attach_dir: Path) -> List[Path]:
    if not attach_dir.is_dir():
        return []
    files: List[Path] = []
    try:
        candidates = sorted(attach_dir.rglob("*"))
    except OSError:
        return []
    for item in candidates:
        try:
            if item.is_file():
                files.append(item)
        except OSError:
            continue
    return files


def _iter_media(attach_dir: Path) -> List[Path]:
    return [
        item
        for item in _iter_attach_files(attach_dir)
        if item.suffix.lower() in MEDIA_EXTS
    ]


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _check_frontmatter(meta: Optional[Dict[str, str]]) -> List[str]:
    if meta is None:
        return ["缺少 frontmatter（文件开头 --- 区块）"]
    problems: List[str] = []
    for key in REQUIRED_FRONTMATTER:
        if not meta.get(key):
            problems.append("frontmatter 缺少字段: {}".format(key))
    unknown = sorted(key for key in meta.keys() if key not in REQUIRED_FRONTMATTER)
    if unknown:
        problems.append(
            "frontmatter 存在未知字段: {}（固定字段仅 type/status/priority/created）".format(
                "、".join(unknown)
            )
        )
    doc_type = (meta.get("type") or "").strip()
    if doc_type and doc_type not in ALLOWED_TYPES:
        problems.append(
            "type 非法: {}（允许 {}）".format(doc_type, "|".join(ALLOWED_TYPES))
        )
    status = (meta.get("status") or "").strip()
    if status and status not in ALLOWED_STATUS:
        problems.append(
            "status 非法: {}（允许 {}）".format(status, "|".join(ALLOWED_STATUS))
        )
    priority = (meta.get("priority") or "").strip()
    if priority and priority not in ALLOWED_PRIORITY:
        problems.append(
            "priority 非法: {}（允许 {}）".format(
                priority, "|".join(ALLOWED_PRIORITY)
            )
        )
    created = (meta.get("created") or "").strip()
    if created:
        valid_created = False
        if DATE_RE.match(created):
            try:
                datetime.strptime(created, "%Y-%m-%d")
                valid_created = True
            except ValueError:
                valid_created = False
        if not valid_created:
            problems.append(
                "created 非法: {}（须为真实日期 YYYY-MM-DD）".format(created)
            )
    return problems


def _check_sections(
    title_ok: bool, sections: List[Tuple[str, str, str]]
) -> Tuple[List[str], Dict[str, str]]:
    problems: List[str] = []
    bodies: Dict[str, str] = {}
    if not title_ok:
        problems.append("缺少标题（H1，应位于 frontmatter 之后、章节之前）")

    found_sequence: List[str] = []
    for norm, raw_name, body in sections:
        if norm in REQUIRED_SECTIONS:
            if norm in bodies:
                problems.append("章节重复: ## {}".format(_display_section(norm)))
                continue
            bodies[norm] = body
            found_sequence.append(norm)
        else:
            problems.append(
                "未知章节: ## {}（固定章节为 背景/目标/设计/任务/验证/当前状态 / 下一步/进展）".format(
                    raw_name
                )
            )

    for sec in REQUIRED_SECTIONS:
        if sec not in bodies:
            problems.append("缺少章节: ## {}".format(_display_section(sec)))

    expected_order = [s for s in REQUIRED_SECTIONS if s in bodies]
    if found_sequence != expected_order:
        for actual, expected in zip(found_sequence, expected_order):
            if actual != expected:
                problems.append(
                    "章节顺序错误: ## {} 应位于 ## {} 之前".format(
                        _display_section(expected), _display_section(actual)
                    )
                )
                break
    return problems, bodies


def _split_table_row(stripped: str) -> Optional[List[str]]:
    """按 Markdown 表格行拆单元格（允许省略首尾竖线）；不含 ``|`` 返回 None。"""
    if "|" not in stripped:
        return None
    body = stripped
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip() for cell in body.split("|")]


def _acceptance_material_problem(task_text: str, accept_text: str) -> Optional[str]:
    """验收标准须有实际材料证明；返回问题描述，None=通过。"""
    compact = re.sub(r"\s+", "", accept_text).strip("。，,.;；!！")
    if len(compact) < MIN_ACCEPTANCE_CHARS:
        return "{}（验收标准过短）".format(ACCEPTANCE_MATERIAL_PROBLEM)
    if compact.lower() in VAGUE_ACCEPTANCE_VALUES:
        return "{}（`{}` 为空泛结论）".format(ACCEPTANCE_MATERIAL_PROBLEM, compact)
    for phrase in NO_EXEC_PHRASES:
        if phrase in accept_text and not EXECUTION_WORDS_RE.search(
            NEGATED_EXEC_RE.sub("", accept_text)
        ):
            return "{}（仅提及「{}」而无实际执行/材料）".format(
                ACCEPTANCE_MATERIAL_PROBLEM, phrase
            )
    combined = "{} {}".format(task_text, accept_text)
    if BUILD_KEYWORD_RE.search(combined):
        if not (
            BUILD_ACCEPT_ARTIFACT_RE.search(accept_text)
            and BUILD_ACCEPT_EXEC_RE.search(accept_text)
        ):
            return BUILD_ACCEPTANCE_MATERIAL_PROBLEM
    deploy_text = DEPENDENCY_INSTALL_RE.sub("", combined)
    if DEPLOY_KEYWORD_RE.search(deploy_text):
        if not (
            DEPLOY_VERSION_RE.search(accept_text)
            and DEPLOY_CONFIRM_RE.search(accept_text)
        ):
            return DEPLOY_ACCEPTANCE_MATERIAL_PROBLEM
    if UI_KEYWORD_RE.search(combined) or UI_ASCII_RE.search(combined):
        if not UI_EVIDENCE_RE.search(accept_text):
            return UI_ACCEPTANCE_MATERIAL_PROBLEM
    if not GENERAL_EVIDENCE_RE.search(accept_text):
        return ACCEPTANCE_MATERIAL_PROBLEM
    return None


def _parse_tasks(tasks_body: str) -> Tuple[List[Tuple[str, str, bool]], List[str]]:
    """解析「任务」表格：返回 ([(任务文本, 验收标准, 是否勾选)], 问题列表)。"""
    problems: List[str] = []
    rows: List[Tuple[str, List[str]]] = []
    in_fence = False
    for raw_line in tasks_body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        cells = _split_table_row(stripped)
        if cells is None:
            problems.append(
                "{}；不接受旧复选列表（`- [ ] 任务`）或普通文本行，请改为表格行 "
                "`| [ ] 任务 | 验收标准 |`: {}".format(TASK_TABLE_HINT, stripped[:60])
            )
            continue
        rows.append((stripped, cells))

    items: List[Tuple[str, str, bool]] = []
    if not rows:
        problems.append(
            "{}，至少需要一行任务数据（如 `| [ ] 任务 | 验收标准 |`）".format(
                TASK_TABLE_HINT
            )
        )
        return items, problems

    header_line, header_cells = rows[0]
    if tuple(header_cells) != TASK_HEADER_COLUMNS:
        problems.append(
            "任务 表格表头须为两列「任务项」「验收标准」（如 `| 任务项 | 验收标准 |`），当前: {}".format(
                " | ".join(header_cells)[:60]
            )
        )
    if len(rows) < 2:
        problems.append("任务 表格缺少表头分隔行（第二行应为 `| --- | --- |`）")
        return items, problems
    sep_line, sep_cells = rows[1]
    if len(sep_cells) != 2 or not all(
        TASK_TABLE_SEP_RE.match(cell) for cell in sep_cells
    ):
        problems.append(
            "任务 表格第二行须为表头分隔行 `| --- | --- |`: {}".format(sep_line[:60])
        )
    data_rows = rows[2:]
    if not data_rows:
        problems.append(
            "任务 表格至少需要一行任务数据（`| [ ] 任务 | 验收标准 |` 或 `| [✓] 任务 | 验收标准 |`）"
        )
        return items, problems

    for line, cells in data_rows:
        if len(cells) != 2:
            problems.append(
                "任务 表格每行须固定两列「任务项」「验收标准」，当前 {} 列: {}".format(
                    len(cells), line[:60]
                )
            )
            continue
        cell_task, cell_accept = cells[0], cells[1]
        if not cell_task:
            problems.append(
                "任务 行第一列（任务项）不能为空，须以完成标记 `[ ]` 或 `[✓]` 开头: {}".format(
                    line[:60]
                )
            )
            continue
        match = TASK_MARKER_RE.match(cell_task)
        if not match:
            problems.append(
                "任务项列须以完成标记 `[ ]`（未完成）或 `[✓]`（已完成，对勾 ✓；兼容旧写法 "
                "`- [ ]`/`- [x]`/`[✔]`）开头，不要用 x/❌: {}".format(line[:60])
            )
            continue
        task_text = match.group("rest").strip()
        checked = match.group(1) in COMPLETED_MARKS
        if not task_text:
            problems.append("任务 行完成标记后缺少任务内容: {}".format(line[:60]))
            continue
        if not cell_accept:
            problems.append(
                "任务 行第二列（验收标准）不能为空: {}".format(line[:60])
            )
            continue
        items.append((task_text, cell_accept, checked))
        if PLACEHOLDER_ONLY_RE.match(cell_accept):
            problems.append(
                "任务 行验收标准不得只保留模板占位符（...），须写实际材料证明: {}".format(
                    line[:60]
                )
            )
            continue
        material = _acceptance_material_problem(task_text, cell_accept)
        if material:
            problems.append("{}: {}".format(material, line[:60]))
    return items, problems


def _check_tasks(tasks_body: str) -> List[str]:
    """任务章节：两列 Markdown 表格（任务项/验收标准）及验收材料证明校验。"""
    return _parse_tasks(tasks_body)[1]


def _task_rows(tasks_body: str) -> List[Tuple[str, str, bool]]:
    """提取任务表格有效行 (任务文本, 验收标准, 是否勾选)，忽略围栏代码块与单行注释。"""
    return _parse_tasks(tasks_body)[0]


def _text_platforms(text: str) -> List[str]:
    hits: List[str] = []
    if WINDOWS_MENTION_RE.search(text):
        hits.append("windows")
    if LINUX_MENTION_RE.search(text):
        hits.append("linux")
    if MACOS_MENTION_RE.search(text):
        hits.append("macos")
    return hits


def _check_cross_platform_task_split(
    tasks_body: str, required: List[str]
) -> List[str]:
    """跨平台待办的任务需按端拆分：至少两条不同任务行分别匹配所需平台。"""
    items = _task_rows(tasks_body)
    lines = [(_text_platforms(task_text), task_text) for task_text, _a, _c in items]
    if required == ["two-distinct"]:
        for i in range(len(lines)):
            for j in range(i + 1, len(lines)):
                if len(set(lines[i][0]) | set(lines[j][0])) >= 2:
                    return []
        return [CROSS_TASK_SPLIT_PROBLEM]
    win_lines = [i for i, (hits, _) in enumerate(lines) if "windows" in hits]
    linux_lines = [i for i, (hits, _) in enumerate(lines) if "linux" in hits]
    if any(i != j for i in win_lines for j in linux_lines):
        return []
    return [CROSS_TASK_SPLIT_PROBLEM]


def _unchecked_task_texts(tasks_body: str) -> List[str]:
    """任务表中仍未勾选 `[ ]` 的任务项文本。"""
    return [
        task_text
        for task_text, _accept, checked in _task_rows(tasks_body)
        if not checked
    ]


def _record_exit_ok(record: Dict[str, Any]) -> bool:
    value = record.get("exit_code")
    return isinstance(value, int) and not isinstance(value, bool) and value == 0


def _record_artifact_found(record: Dict[str, Any]) -> bool:
    artifacts = record.get("artifacts")
    if isinstance(artifacts, list) and any(
        isinstance(item, dict) and item.get("exists") is True for item in artifacts
    ):
        return True
    return record.get("artifact_found") is True


def _build_accept_record(record: Dict[str, Any]) -> bool:
    """构建类验收是否满足：真实 exit_code=0 且检测到构建产物。"""
    return _record_exit_ok(record) and _record_artifact_found(record)


def _check_platform_evidence(
    records: List[Dict[str, Any]], required: List[str], status_label: str
) -> List[str]:
    platforms: List[str] = []
    for record in records:
        plat = _evidence_record_platform(record)
        if plat and plat not in platforms:
            platforms.append(plat)
    found_text = "、".join(platforms) or "无"
    if required == ["two-distinct"]:
        if len(platforms) < 2:
            return [
                "跨平台待办 {} 需要至少两个不同平台的持久证据（已发现平台：{}）".format(
                    status_label, found_text
                )
            ]
        return []
    missing = [p for p in required if p not in platforms]
    if missing:
        return [
            "跨平台待办 {} 需要 Windows 与 Linux 各自持久证据（已发现平台：{}）".format(
                status_label, found_text
            )
        ]
    return []


def _check_cross_platform_build(
    records: List[Dict[str, Any]], required: List[str]
) -> List[str]:
    """跨平台构建类 completed：Windows 与 Linux 两端各自需 exit_code=0 且有构建产物。"""
    if required == ["two-distinct"]:
        found: List[str] = []
        for record in records:
            plat = _evidence_record_platform(record)
            if plat and _build_accept_record(record) and plat not in found:
                found.append(plat)
        if len(found) < 2:
            return [
                "跨平台构建验收需要至少两个不同平台各自真实构建成功（exit_code=0）且检测到构建产物"
                "（evidence add --artifact <产物路径>）（已满足平台：{}）".format(
                    "、".join(found) or "无"
                )
            ]
        return []
    missing: List[str] = []
    for platform in required:
        if not any(
            _evidence_record_platform(record) == platform
            and _build_accept_record(record)
            for record in records
        ):
            missing.append(platform)
    if missing:
        detail = "、".join(
            "{} 端（platform={}、exit_code=0、artifact_found=true）".format(
                PLATFORM_LABELS.get(p, p), p
            )
            for p in missing
        )
        return [
            "跨平台构建验收需要 Windows 与 Linux 两端各自真实构建成功（exit_code=0）且检测到构建产物"
            "（evidence add --artifact <产物路径>）；缺少：{}".format(detail)
        ]
    return []


def _progress_line_problem(inner: str) -> Optional[str]:
    """校验单条进展行内容（已去掉行首 ``- ``）；返回问题描述，None=通过。

    固定格式：``{datetime} {标识}{一句话结论}：{详细说明}``；时间新规范
    ``yyMMdd HH:mm:ss``（如 261231 09:05:30），兼容旧 ``YYYY-MM-DD HH:mm:ss`` 与
    ``YYYYMMDD HH:mm:ss``；标识 ∈ ✅/❌/ℹ️；一句话结论非空；详细说明非空且 ≤150 字符。
    """
    match = PROGRESS_TIME_RE.match(inner)
    if not match:
        return (
            "进展 行时间戳须为 yyMMdd HH:mm:ss（如 261231 09:05:30；兼容旧 "
            "YYYY-MM-DD HH:mm:ss / YYYYMMDD HH:mm:ss）: {}".format(inner[:60])
        )
    ts = match.group("ts")
    rest = match.group("rest").lstrip(" ")
    if ts != "{{datetime}}":
        valid = False
        for fmt, pattern in PROGRESS_TIME_SPECS:
            if pattern.match(ts):
                try:
                    datetime.strptime(ts, fmt)
                    valid = True
                except ValueError:
                    return "进展 行时间戳非法（需为真实日期时间）: {}".format(
                        inner[:60]
                    )
                break
        if not valid:
            return "进展 行时间戳格式非法（应为 yyMMdd HH:mm:ss）: {}".format(
                inner[:60]
            )
    if not rest:
        return "进展 行缺少标识、一句话结论与详细说明（格式 {}）: {}".format(
            PROGRESS_FORMAT_HINT, inner[:60]
        )
    mark = PROGRESS_MARKER_RE.match(rest)
    if not mark:
        return (
            "进展 行标识须为 ✅（完成/通过）、❌（失败/方案不可行）或 ℹ️（中性），"
            "且紧跟时间之后（不要用 √/x 等）: {}".format(inner[:60])
        )
    body = mark.group("body")
    sep = -1
    for idx, ch in enumerate(body):
        if ch in ("：", ":"):
            sep = idx
            break
    if sep < 0:
        return "进展 行缺少 `：` 分隔（格式 {}）: {}".format(
            PROGRESS_FORMAT_HINT, inner[:60]
        )
    conclusion = body[:sep].strip()
    detail = body[sep + 1 :].strip()
    if not conclusion:
        return "进展 行标识后缺少一句话结论（如 ✅已完成任务4：详细说明）: {}".format(
            inner[:60]
        )
    if not detail:
        return "进展 行 `：` 后缺少详细说明（须非空且 ≤150 字符）: {}".format(
            inner[:60]
        )
    if len(detail) > PROGRESS_DETAIL_MAX_CHARS:
        return (
            "进展 行详细说明超过 {} 字符（当前 {} 字符，请精简到 ≤{}）: {}".format(
                PROGRESS_DETAIL_MAX_CHARS,
                len(detail),
                PROGRESS_DETAIL_MAX_CHARS,
                inner[:60],
            )
        )
    return None


def _check_progress(progress_body: str) -> List[str]:
    """进展章节：至少一条，每条顶格 ``- `` 且符合新进展行格式（含 ✅/❌/ℹ️ 标识）。"""
    problems: List[str] = []
    count = 0
    in_fence = False
    for raw_line in progress_body.splitlines():
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        if raw_line[:1] in (" ", "\t"):
            # 缩进续行允许；缩进的项目符号行不允许
            if stripped.startswith("-"):
                problems.append(
                    "进展 行须顶格以 `- yyMMdd HH:mm:ss ✅一句话结论：详细说明` 开头: {}".format(
                        stripped[:60]
                    )
                )
            continue
        if not stripped.startswith("- "):
            problems.append(
                "进展 行须顶格以 `- ` 开头（格式 {}）: {}".format(
                    PROGRESS_FORMAT_HINT, stripped[:60]
                )
            )
            continue
        inner = stripped[2:].strip()
        problem = _progress_line_problem(inner)
        if problem:
            problems.append(problem)
            continue
        count += 1
    if count == 0:
        problems.append(
            "进展 章节至少需要一条 `- yyMMdd HH:mm:ss ✅一句话结论：详细说明` 进展记录"
        )
    return problems


def _body_title(body_lines: List[str]) -> str:
    """取 H1 标题文本（忽略围栏代码块）。"""
    in_fence = False
    for line in body_lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if H1_RE.match(stripped):
            return re.sub(r"^#\s+", "", stripped)
    return ""


def _cross_platform_requirement(text: str) -> Optional[List[str]]:
    """从待办文本判定跨平台需求。

    返回需要的平台列表：``["windows", "linux"]``（默认要求双端）或
    ``["two-distinct"]``（文本明确只提 macOS 时要求任意两个不同平台）；非跨平台返回 None。
    """
    if not text:
        return None
    keyword = bool(CROSS_PLATFORM_KEYWORD_RE.search(text))
    has_win = bool(WINDOWS_MENTION_RE.search(text))
    has_linux = bool(LINUX_MENTION_RE.search(text))
    has_mac = bool(MACOS_MENTION_RE.search(text))
    pair = (has_win and has_linux) or (has_mac and (has_win or has_linux))
    if not (keyword or pair):
        return None
    if has_mac and not has_win and not has_linux:
        return ["two-distinct"]
    return ["windows", "linux"]


def _referenced_evidence_records(root: Path, verify_body: str) -> List[Dict[str, Any]]:
    """提取验证章节引用的已落盘证据 record.json（同 ``_has_evidence_record`` 的引用方式）。"""
    evidence_root = root / EVIDENCE_REL
    paths: List[Path] = []
    seen = set()

    def _add(path: Path) -> None:
        key = str(path)
        if key in seen:
            return
        try:
            if path.is_file():
                seen.add(key)
                paths.append(path)
        except OSError:
            return

    for match in EVIDENCE_ID_RE.finditer(verify_body):
        _add(evidence_root / match.group(0) / "record.json")
    if evidence_root.is_dir():
        try:
            for entry in evidence_root.iterdir():
                if (
                    entry.is_dir()
                    and (entry / "record.json").is_file()
                    and entry.name
                    and re.search(
                        r"(?<![A-Za-z0-9_])"
                        + re.escape(entry.name)
                        + r"(?![A-Za-z0-9_])",
                        verify_body,
                    )
                ):
                    _add(entry / "record.json")
        except OSError:
            pass
    for match in EVIDENCE_PATH_RE.finditer(verify_body):
        _add(evidence_root / match.group(1) / "record.json")

    records: List[Dict[str, Any]] = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            records.append(data)
    return records


def _evidence_record_platform(record: Dict[str, Any]) -> str:
    """读取证据记录的归一化平台；缺失/any 视为未知（旧记录 legacy）。"""
    value = str(record.get("platform") or "").strip().lower()
    if value and value not in ("any", "unknown"):
        return value
    return ""


def _has_evidence_record(root: Path, verify_body: str) -> bool:
    """验证章节是否引用了已落盘的真实证据（.harness/ledger/evidence/<id>/record.json 存在）。"""
    evidence_root = root / EVIDENCE_REL
    for match in EVIDENCE_ID_RE.finditer(verify_body):
        if (evidence_root / match.group(0) / "record.json").is_file():
            return True
    if evidence_root.is_dir():
        try:
            for entry in evidence_root.iterdir():
                if (
                    entry.is_dir()
                    and (entry / "record.json").is_file()
                    and entry.name
                    and re.search(
                        r"(?<![A-Za-z0-9_])"
                        + re.escape(entry.name)
                        + r"(?![A-Za-z0-9_])",
                        verify_body,
                    )
                ):
                    return True
        except OSError:
            pass
    for match in EVIDENCE_PATH_RE.finditer(verify_body):
        if (evidence_root / match.group(1) / "record.json").is_file():
            return True
    return False


def _has_persistent_evidence(root: Path, doc_path: Path, verify_body: str) -> bool:
    """``status: completed`` 的固化校验证据判据：已落盘证据记录或同名附件目录中存在的持久文件。"""
    if _has_evidence_record(root, verify_body):
        return True
    attach_dir = doc_path.parent / doc_path.stem
    for item in _iter_attach_files(attach_dir):
        if item.name and item.name in verify_body:
            return True
    return False


def _temp_path_refs(verify_body: str) -> List[str]:
    """返回验证章节中引用临时目录的路径片段（去重、保序）。"""
    refs: List[str] = []
    for match in TEMP_PATH_RE.finditer(verify_body):
        token = match.group(0)
        if token not in refs:
            refs.append(token)
    return refs


def _has_verification_record(
    root: Path, doc_path: Path, verify_body: str
) -> bool:
    """``type: bug`` + ``status`` 为 completed 的真实验证记录判据。"""
    # ① 证据引用：必须是已落盘的真实证据（record.json 存在）
    if _has_evidence_record(root, verify_body):
        return True

    # ② 用户验证轮次 / 表格（须有真实通过结论，排除「不通过」「未通过」）
    if any(kw in verify_body for kw in USER_VERIFY_KEYWORDS) and PASS_RE.search(
        verify_body
    ):
        return True

    # ③ 同名附件目录中的媒体文件且在验证章节被提及
    attach_dir = doc_path.parent / doc_path.stem
    for media in _iter_media(attach_dir):
        if media.name and media.name in verify_body:
            return True
    return False


def check(root: Any, path: Any) -> List[str]:
    """校验单份待办文档；返回问题列表（空=通过）。"""
    root_path = Path(root).resolve()
    doc_path = Path(path)
    if not doc_path.is_absolute():
        rooted = root_path / doc_path
        doc_path = rooted if rooted.exists() else Path.cwd() / doc_path
    if not doc_path.is_file():
        return ["待办文档不存在: {}".format(_rel_posix(doc_path, root_path))]

    meta, body_lines, error = _read_doc(doc_path)
    if error:
        return [error]
    problems = _check_frontmatter(meta)
    title_ok, raw_sections = _parse_sections(body_lines)
    section_problems, bodies = _check_sections(title_ok, raw_sections)
    problems.extend(section_problems)

    title_text = _body_title(body_lines)
    cross_text = "\n".join(
        [
            title_text,
            bodies.get("背景", ""),
            bodies.get("目标", ""),
            bodies.get("验证", ""),
        ]
    )
    required = _cross_platform_requirement(cross_text)

    if "任务" in bodies:
        problems.extend(_check_tasks(bodies["任务"]))
        if required:
            problems.extend(
                _check_cross_platform_task_split(bodies["任务"], required)
            )
    if "进展" in bodies:
        problems.extend(_check_progress(bodies["进展"]))

    doc_type = ((meta or {}).get("type") or "").strip().lower()
    status = ((meta or {}).get("status") or "").strip().lower()

    if status == "completed" and "任务" in bodies:
        unchecked = _unchecked_task_texts(bodies["任务"])
        if unchecked:
            problems.append(
                "completed 待办的任务表所有行必须已勾选 `[✓]`（仍有未勾选 `[ ]` 的任务：{}）；"
                "未实测端/未完成任务保持 `[ ]` 时整条待办应为 need-manual-verify 或 in_progress，"
                "不得 completed".format("、".join(item[:60] for item in unchecked))
            )

    if "验证" in bodies:
        verify_body = bodies["验证"]
        if status == "completed":
            temp_refs = _temp_path_refs(verify_body)
            if temp_refs:
                problems.append(
                    "校验证据不得位于临时目录（发现临时路径引用: {}）；"
                    "请把校验证据固化到 .harness/ledger/evidence/<id>/record.json "
                    "或同名附件目录 plans/<同名>/".format("、".join(temp_refs))
                )
            if not _has_persistent_evidence(root_path, doc_path, verify_body):
                problems.append(
                    "缺少固化校验证据（completed 待办需在「验证」章节引用已落盘证据 id "
                    "或同名附件目录 plans/<同名>/ 中的持久文件；仅文字声明或临时目录不算）"
                )
            records = _referenced_evidence_records(root_path, verify_body)
            build_text = "\n".join(
                [
                    title_text,
                    bodies.get("背景", ""),
                    bodies.get("目标", ""),
                    bodies.get("任务", ""),
                    verify_body,
                ]
            )
            build_related = bool(BUILD_KEYWORD_RE.search(build_text))
            if required:
                problems.extend(
                    _check_platform_evidence(records, required, "completed")
                )
                if build_related:
                    problems.extend(
                        _check_cross_platform_build(records, required)
                    )
            elif build_related and not any(
                _build_accept_record(record) for record in records
            ):
                problems.append(BUILD_ACCEPTANCE_PROBLEM)
            if doc_type == "bug" and not _has_verification_record(
                root_path, doc_path, verify_body
            ):
                problems.append(
                    "缺少验证记录/证据（completed 的 bug 待办需在「验证」章节给出已落盘证据 id、"
                    "用户验证轮次/表格，或引用同名附件目录中的截图/录屏等媒体文件）"
                )
    return problems


# ---------------------------------------------------------------------------
# 自动归档
# ---------------------------------------------------------------------------


def _resolve_archive_target(
    archive_dir: Path, md_path: Path
) -> Tuple[Path, Path, int]:
    stem = md_path.stem
    suffix = 1
    while True:
        cand_stem = stem if suffix == 1 else "{}-{}".format(stem, suffix)
        dst_md = archive_dir / (cand_stem + md_path.suffix)
        dst_dir = archive_dir / cand_stem
        if not dst_md.exists() and not dst_dir.exists():
            return dst_md, dst_dir, suffix
        suffix += 1


def archive(root: Any, dry_run: bool = False) -> Dict[str, Any]:
    """把 completed/aborted 且校验通过的待办连同同名附件目录归档到 ``plans/已归档/``。"""
    root_path = Path(root).resolve()
    plans_dir = root_path / PLANS_DIR
    archive_dir = plans_dir / ARCHIVE_DIR_NAME
    result: Dict[str, Any] = {
        "dry_run": bool(dry_run),
        "archived": [],
        "refused": [],
        "skipped": [],
    }
    if not plans_dir.is_dir():
        return result

    try:
        entries = sorted(
            p
            for p in plans_dir.iterdir()
            if p.is_file() and p.suffix.lower() == ".md"
        )
    except OSError:
        return result

    for md_path in entries:
        rel = _rel_posix(md_path, root_path)
        meta, _, error = _read_doc(md_path)
        status = ((meta or {}).get("status") or "").strip().lower()
        if error is not None or status not in ARCHIVE_STATUS:
            result["skipped"].append(rel)
            continue

        problems = check(root_path, md_path)
        if problems:
            result["refused"].append({"path": rel, "reasons": problems})
            continue

        src_dir = plans_dir / md_path.stem
        has_dir = src_dir.is_dir()
        dst_md, dst_dir, suffix = _resolve_archive_target(archive_dir, md_path)
        entry: Dict[str, Any] = {
            "src": rel,
            "dst": _rel_posix(dst_md, root_path),
        }
        if has_dir:
            entry["dir_src"] = _rel_posix(src_dir, root_path)
            entry["dir_dst"] = _rel_posix(dst_dir, root_path)
        if suffix > 1:
            entry["suffix"] = "-{}".format(suffix)

        if not dry_run:
            # 先移附件目录再移文档；文档移动失败则回滚附件目录，避免半归档状态。
            moved_dir = False
            try:
                archive_dir.mkdir(parents=True, exist_ok=True)
                if has_dir:
                    shutil.move(str(src_dir), str(dst_dir))
                    moved_dir = True
                try:
                    shutil.move(str(md_path), str(dst_md))
                except Exception:
                    if moved_dir:
                        try:
                            shutil.move(str(dst_dir), str(src_dir))
                        except Exception:
                            pass
                    raise
            except Exception as exc:  # shutil.Error/OSError 等一律拒绝本条，继续下一条
                result["refused"].append(
                    {
                        "path": rel,
                        "reasons": [
                            "归档移动失败: {}: {}".format(exc.__class__.__name__, exc)
                        ],
                    }
                )
                continue
        result["archived"].append(entry)

    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _resolve_cli_path(root_path: Path, raw: str) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    rooted = root_path / candidate
    if rooted.exists():
        return rooted
    cwd_candidate = Path.cwd() / candidate
    return cwd_candidate if cwd_candidate.exists() else rooted


def _format_archive(result: Dict[str, Any]) -> str:
    prefix = "[dry-run] " if result.get("dry_run") else ""
    lines: List[str] = []
    archived = result.get("archived") or []
    refused = result.get("refused") or []
    skipped = result.get("skipped") or []
    if not archived and not refused:
        lines.append(
            "{}无可归档待办（跳过 {} 个未到 completed/aborted 状态的文档）".format(
                prefix, len(skipped)
            )
        )
        return "\n".join(lines)
    for entry in archived:
        line = "{}已归档: {} -> {}".format(prefix, entry.get("src"), entry.get("dst"))
        if entry.get("suffix"):
            lines.append(line + "（同名冲突，追加后缀 {}）".format(entry["suffix"]))
        else:
            lines.append(line)
    for item in refused:
        lines.append("{}拒绝归档: {}".format(prefix, item.get("path")))
        for reason in item.get("reasons") or []:
            lines.append("  - {}".format(reason))
    lines.append("{}跳过: {} 个".format(prefix, len(skipped)))
    return "\n".join(lines)


def run(args: Any) -> int:
    """``ahac plans check <file>`` / ``ahac plans archive`` 处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    root_path = Path(root).resolve()
    action = getattr(args, "action", None)
    as_json = bool(getattr(args, "json", False))

    if action is None:
        print("ahac plans check <file> [--json]")
        print("ahac plans archive [--dry-run] [--json]")
        print(
            "  check：按模板 templates/plans-todo.md 校验固定待办格式"
            "（四字段 frontmatter 与枚举值/固定章节顺序/任务两列表格（任务项/验收标准）与材料证明/"
            "进展 `- yyMMdd HH:mm:ss ✅一句话结论：详细说明` 行/完成态校验证据）；"
            "archive：归档 completed/aborted 待办（need-manual-verify 等留在 plans/）"
        )
        return 0

    if action == "check":
        raw_path = getattr(args, "path", None)
        if not raw_path:
            print("ahac plans check: 缺少待办文档路径", file=sys.stderr)
            return 2
        doc_path = _resolve_cli_path(root_path, raw_path)
        problems = check(root_path, doc_path)
        ok = not problems
        if as_json:
            print(
                json.dumps(
                    {
                        "path": _rel_posix(doc_path, root_path),
                        "ok": ok,
                        "problems": problems,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if ok:
                print("通过: {}".format(_rel_posix(doc_path, root_path)))
            else:
                print("未通过: {}".format(_rel_posix(doc_path, root_path)))
                for problem in problems:
                    print("- {}".format(problem))
        return 0 if ok else 1

    if action == "archive":
        result = archive(root_path, dry_run=bool(getattr(args, "dry_run", False)))
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(_format_archive(result))
        return 0

    print("ahac plans: 未知动作 {}（支持 check / archive）".format(action), file=sys.stderr)
    return 2
