"""零 token 确定性体检 ``ahac lint``（调研报告 P0-4）。

只读、零网络、零模型调用、仅标准库；对项目内 ahac 资产做确定性检查，供 CLI / CI /
``ahac report`` / ``/ahac evolve`` 收尾复用。

检查范围：``.claude/rules/ahac-*.md``、带 ``<!-- ahac:generated -->`` 标记的生成
skill ``.claude/skills/*/SKILL.md``、``.harness/experience/*.md``（含 ``INDEX.md``）、
``.harness/patterns.md``、``plans/*.md``（顶层，跳过 ``plans/已归档/``）。

问题代码（``issues[].code``）：

- ``ref-missing``：本地链接 / 相对文件路径缺失（含经验 backlink）
- ``frontmatter-invalid``：经验文档或生成 skill 的 frontmatter 缺失/字段不合法
- ``description-trigger``：生成 skill 的 description 缺可观察触发词
- ``skill-size``：生成 skill 正文超过 500 行
- ``plan-invalid``：``plans/`` 顶层待办未通过 ``plans_cmd.check``
- ``index-orphan`` / ``index-missing``：INDEX 行无对应文档 / 文档未登记 INDEX
- ``context-budget`` / ``rules-cap``：常驻上下文超预算 / 常驻经验规则超条数上限
- ``secret-or-path``：疑似密钥/凭据或真实个人绝对路径
- ``duplicate-entry`` / ``duplicate-pattern`` / ``duplicate-skill``：重复条目/模式/skill 名
- ``goal-conflict``：规则或生成 skill 行命中 goal 红线关键词且无否定词（保守启发式）
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, metrics, plans_cmd

HARNESS_REL = ".harness"
RULES_DIR_REL = ".claude/rules"
SKILLS_DIR_REL = ".claude/skills"
EXPERIENCE_REL = ".harness/experience"
INDEX_REL = ".harness/experience/INDEX.md"
PATTERNS_REL = ".harness/patterns.md"
GOAL_REL = ".harness/goal.md"
CONFIG_REL = ".harness/config.json"
RULES_EXPERIENCE_REL = ".claude/rules/ahac-experience.md"
GENERATED_MARKER = "<!-- ahac:generated -->"
BLOCK_BEGIN = "<!-- ahac:begin -->"
BLOCK_END = "<!-- ahac:end -->"
PLANS_DIR = "plans"

DEFAULT_CONTEXT_BUDGET = 8000
DEFAULT_EXPERIENCE_CAP = 12
MAX_SKILL_LINES = 500
MAX_MESSAGE_CHARS = 300

EXPERIENCE_REQUIRED = (
    "slug",
    "title",
    "lookups",
    "hits",
    "resolved",
    "weight",
    "status",
)
EXPERIENCE_STATUSES = ("cold", "hot", "archived")

# ahac skill 自身的 references 文档名：项目内文档（如复制的 .harness/patterns.md）
# 以裸文件名链接指向它们时视为 skill 参考文档，不报断链。
AHAC_REFERENCE_DOCS = frozenset(
    {
        "setup-protocol.md",
        "evolve-protocol.md",
        "issue-protocol.md",
        "capabilities.md",
        "experience.md",
        "metrics.md",
        "value.md",
        "self-learning.md",
        "patterns.md",
        "schemas.md",
        "commands-guide.md",
    }
)

PATH_EXTENSIONS = frozenset(
    {
        "md",
        "py",
        "json",
        "jsonl",
        "sh",
        "bat",
        "ps1",
        "txt",
        "yaml",
        "yml",
        "toml",
        "cfg",
        "ini",
        "patch",
        "lock",
    }
)

ISSUE_CODES = (
    "ref-missing",
    "frontmatter-invalid",
    "description-trigger",
    "skill-size",
    "plan-invalid",
    "index-orphan",
    "index-missing",
    "context-budget",
    "rules-cap",
    "secret-or-path",
    "duplicate-entry",
    "duplicate-pattern",
    "duplicate-skill",
    "goal-conflict",
)

_TABLE_SEP_RE = re.compile(r"^\|[\s:\-|]+\|?$")
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_TOKEN_SPLIT_RE = re.compile(r"[\s,，;；:：()（）\[\]\"'`]+")
_EXPERIENCE_BACKLINK_RE = re.compile(
    r"\.harness/experience/([A-Za-z0-9_\-\u4e00-\u9fff]+)\.md"
)
_TRIGGER_RE = re.compile(
    r"use\s+when|when|trigger|适用|(?<![适应当相妥恰担充上])当(?![前下然中地时成作选日当])",
    re.IGNORECASE,
)
_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_NEG_START_RE = re.compile(
    r"^(?:不|禁止|不得|不要|不允许|不能|严禁|never\b|do\s+not\b|don't\b)",
    re.IGNORECASE,
)
_NEG_PREFIX_RE = re.compile(
    r"^(?:不允许|不要|不得|不能|不可|禁止|严禁|不|never\s+|do\s+not\s+|don't\s+)",
    re.IGNORECASE,
)
_NEG_ANY_RE = re.compile(
    r"不|禁止|不得|不要|不允许|不能|严禁|无需|避免|never\b|do\s+not\b|don't\b|\bno\b",
    re.IGNORECASE,
)

_SECRET_LABEL_PATTERNS = (
    ("sk-", re.compile(r"sk-[A-Za-z0-9]{16,}")),
    ("ghp_", re.compile(r"ghp_[A-Za-z0-9]{20,}")),
    ("github_pat_", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("Bearer", re.compile(r"(?i)(?<![A-Za-z0-9_])Bearer\s+[A-Za-z0-9._\-]{20,}")),
)
_PASSWORD_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:password|passwd)\s*[=:]\s*(\S+)"
)
_TOKEN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])token\s*[=:]\s*([A-Za-z0-9._\-]{16,})"
)
_WIN_USER_RE = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]+([^\\/\s`'\",;|<>*()（）]+)"
)
_UNIX_HOME_RE = re.compile(r"/(?:Users|home)/([^/\s`'\",;|<>*()（）]+)")
_PLACEHOLDER_NAMES = frozenset(
    {
        "user",
        "username",
        "name",
        "yourname",
        "your-name",
        "your_name",
        "someone",
        "example",
        "redacted",
        "xxx",
        "administrator",
        "public",
        "shared",
        "default",
    }
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _read_text(path: Path) -> Optional[str]:
    path = Path(path)
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def _one_line(text: Any, limit: int = MAX_MESSAGE_CHARS) -> str:
    value = " ".join(str(text if text is not None else "").split())
    if len(value) > limit:
        value = value[: limit - 1] + "…"
    return value


def _norm(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).strip().lower()


def _clean_value(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        text = text[1:-1].strip()
    return text


def _parse_frontmatter(text: str) -> Tuple[Optional[Dict[str, str]], str]:
    """解析首行 ``---`` 包裹的简单 key: value frontmatter；缺失/未闭合返回 None。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text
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
                    meta[key] = value.strip()
            return meta, "\n".join(lines[i + 1 :]).strip("\n")
    return None, text


def _strip_fences(text: str) -> str:
    out: List[str] = []
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        out.append("" if in_fence else line)
    return "\n".join(out)


class _Issues:
    """问题收集器：去重、单行化、按严重级排序。"""

    def __init__(self) -> None:
        self._items: Dict[Tuple[str, str, str], Dict[str, str]] = {}

    def add(
        self,
        severity: str,
        code: str,
        path: str,
        message: str,
        hint: Optional[str] = None,
    ) -> None:
        key = (code, path, message)
        if key in self._items:
            return
        item: Dict[str, str] = {
            "severity": severity,
            "code": code,
            "path": path,
            "message": _one_line(message),
        }
        if hint:
            item["hint"] = _one_line(hint)
        self._items[key] = item

    def sorted(self) -> List[Dict[str, str]]:
        order = {"error": 0, "warning": 1}
        return sorted(
            self._items.values(),
            key=lambda item: (
                order.get(item["severity"], 2),
                item["code"],
                item["path"],
                item["message"],
            ),
        )


# ---------------------------------------------------------------------------
# 文件收集
# ---------------------------------------------------------------------------


def _collect(root: Path) -> Dict[str, Any]:
    rules: List[Tuple[Path, str]] = []
    rules_dir = root / RULES_DIR_REL
    if rules_dir.is_dir():
        for path in sorted(rules_dir.glob("ahac-*.md")):
            if path.is_file():
                rules.append((path, _read_text(path) or ""))

    skills: List[Tuple[Path, str]] = []
    skills_dir = root / SKILLS_DIR_REL
    if skills_dir.is_dir():
        for path in sorted(skills_dir.glob("*/SKILL.md")):
            if not path.is_file():
                continue
            text = _read_text(path) or ""
            if GENERATED_MARKER in text:
                skills.append((path, text))

    docs: List[Tuple[Path, str]] = []
    exp_dir = root / EXPERIENCE_REL
    if exp_dir.is_dir():
        for path in sorted(exp_dir.glob("*.md")):
            if path.is_file() and path.name != "INDEX.md":
                docs.append((path, _read_text(path) or ""))

    index_path = root / INDEX_REL
    index_text = _read_text(index_path)
    patterns_path = root / PATTERNS_REL
    patterns_text = _read_text(patterns_path)

    plans: List[Path] = []
    plans_dir = root / PLANS_DIR
    if plans_dir.is_dir():
        for path in sorted(plans_dir.glob("*.md")):
            if path.is_file():
                plans.append(path)

    return {
        "rules": rules,
        "skills": skills,
        "docs": docs,
        "index_path": index_path if index_text is not None else None,
        "index_text": index_text,
        "patterns_path": patterns_path if patterns_text is not None else None,
        "patterns_text": patterns_text,
        "plans": plans,
    }


# ---------------------------------------------------------------------------
# 1. 引用 / 断链
# ---------------------------------------------------------------------------


def _looks_like_rel_path(token: str) -> bool:
    token = token.strip().strip("。，,；;:：")
    if not token or "/" not in token:
        return False
    if "://" in token or token.startswith(("/", "~", "\\", "-")) or _DRIVE_RE.match(token):
        return False
    if any(ch in token for ch in ("<", ">", "*", "{", "}", "$", "…", "\\", "`", "%")):
        return False
    if "..." in token or re.search(r"YYYY|MMDD|XX", token):
        return False
    if token.startswith("./"):
        token = token[2:]
    parts = token.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    name = parts[-1]
    if "." not in name:
        return False
    ext = name.rsplit(".", 1)[1].lower()
    return ext in PATH_EXTENSIONS


def _ref_exists(root: Path, src_path: Path, target: str) -> bool:
    clean = target.replace("\\", "/")
    if clean.startswith("./"):
        clean = clean[2:]
    if clean.endswith("/"):
        clean = clean.rstrip("/")
    for base in (root, src_path.parent):
        try:
            if (base / clean).exists():
                return True
        except OSError:
            continue
    return False


def _clean_link_target(raw: str) -> str:
    target = raw.strip()
    if target.startswith("<") and ">" in target:
        target = target[1 : target.index(">")].strip()
    else:
        target = target.split()[0] if target.split() else ""
    for sep in ("#", "?"):
        if sep in target:
            target = target.split(sep, 1)[0]
    return target.strip()


def _markdown_link_targets(text: str) -> List[str]:
    targets: List[str] = []
    for match in _MD_LINK_RE.finditer(text):
        target = _clean_link_target(match.group(1))
        if not target:
            continue
        low = target.lower()
        if low.startswith(("http://", "https://", "mailto:", "tel:", "data:", "//", "/", "~")):
            continue
        if _DRIVE_RE.match(target):
            continue
        if any(ch in target for ch in ("<", ">", "*", "{", "}", "…")):
            continue
        if "..." in target:
            continue
        targets.append(target)
    return targets


def _backtick_path_tokens(text: str) -> List[str]:
    tokens: List[str] = []
    for match in _BACKTICK_RE.finditer(text):
        span = match.group(1)
        for piece in _TOKEN_SPLIT_RE.split(span):
            token = piece.strip().strip("。，,；;：")
            if token.startswith("./"):
                token = token[2:]
            if _looks_like_rel_path(token):
                tokens.append(token)
    return tokens


def _check_refs(
    root: Path, scanned: List[Tuple[Path, str, str]], issues: _Issues
) -> None:
    for path, text, kind in scanned:
        rel = _rel(path, root)
        body = _strip_fences(text)
        for target in _markdown_link_targets(body):
            if (
                "/" not in target
                and target.lower() in AHAC_REFERENCE_DOCS
                and not _ref_exists(root, path, target)
            ):
                continue
            if not _ref_exists(root, path, target):
                issues.add(
                    "error",
                    "ref-missing",
                    rel,
                    "断链引用不存在：{}".format(target),
                    "检查相对路径（相对仓库根或文件所在目录）是否写错或目标已删除",
                )
        for token in _backtick_path_tokens(body):
            if not _ref_exists(root, path, token):
                issues.add(
                    "error",
                    "ref-missing",
                    rel,
                    "断链引用不存在：{}".format(token),
                    "检查相对路径（相对仓库根或文件所在目录）是否写错或目标已删除",
                )
        # 经验 backlink（规则里常见 `详情：.harness/experience/<slug>.md` 纯文本或
        # Markdown 链接）；缺失同样按 ref-missing 报告。
        for match in _EXPERIENCE_BACKLINK_RE.finditer(body):
            token = match.group(0)
            if not _ref_exists(root, path, token):
                issues.add(
                    "error",
                    "ref-missing",
                    rel,
                    "断链引用不存在：{}".format(token),
                    "经验 backlink 必须指向已存在的 .harness/experience/<slug>.md",
                )


# ---------------------------------------------------------------------------
# 2. frontmatter / 结构
# ---------------------------------------------------------------------------


def _check_experience_docs(
    root: Path, docs: List[Tuple[Path, str]], issues: _Issues
) -> List[Dict[str, str]]:
    """校验经验 frontmatter；返回已解析的 meta（含 path/slug）供重复/INDEX 检查。"""
    parsed: List[Dict[str, str]] = []
    for path, text in docs:
        rel = _rel(path, root)
        stem = path.stem
        meta, _ = _parse_frontmatter(text)
        if meta is None:
            issues.add(
                "error",
                "frontmatter-invalid",
                rel,
                "经验文档 frontmatter 不合法：缺少首行 --- 与结束 --- 的 frontmatter",
                "按 references/schemas.md 第 4 节补齐 slug/title/lookups/hits/resolved/weight/status",
            )
            parsed.append({"path": rel, "slug": stem, "title": "", "summary": ""})
            continue
        problems: List[str] = []
        missing = [key for key in EXPERIENCE_REQUIRED if not _clean_value(meta.get(key))]
        if missing:
            problems.append("缺字段或为空：{}".format("、".join(missing)))
        slug = _clean_value(meta.get("slug"))
        if slug and slug != stem:
            problems.append("slug 与文件名不一致（{}≠{}）".format(slug, stem))
        status = _clean_value(meta.get("status")).lower()
        if status and status not in EXPERIENCE_STATUSES:
            problems.append(
                "status 非法：{}（应为 {}）".format(
                    meta.get("status"), "|".join(EXPERIENCE_STATUSES)
                )
            )
        for key in ("lookups", "hits", "resolved"):
            value = _clean_value(meta.get(key))
            if value:
                try:
                    int(float(value))
                except ValueError:
                    problems.append("{} 需为整数：{}".format(key, value))
        weight = _clean_value(meta.get("weight"))
        if weight:
            try:
                float(weight)
            except ValueError:
                problems.append("weight 需为数字：{}".format(weight))
        if problems:
            issues.add(
                "error",
                "frontmatter-invalid",
                rel,
                "经验 frontmatter 不合法：{}".format("；".join(problems)),
                "按 references/schemas.md 第 4 节修正；经验文件由 ahac experience add 生成",
            )
        parsed.append(
            {
                "path": rel,
                "slug": slug or stem,
                "title": _clean_value(meta.get("title")),
                "summary": _clean_value(meta.get("summary")),
            }
        )
    return parsed


def _check_generated_skills(
    root: Path, scanned: List[Tuple[Path, str, str]], issues: _Issues
) -> List[Dict[str, str]]:
    skills: List[Dict[str, str]] = []
    for path, text, kind in scanned:
        if kind != "skill":
            continue
        rel = _rel(path, root)
        meta, body = _parse_frontmatter(text)
        name = ""
        problems: List[str] = []
        if meta is None:
            issues.add(
                "error",
                "frontmatter-invalid",
                rel,
                "生成 skill frontmatter 不合法：缺少首行 --- 与结束 --- 的 frontmatter",
                "生成 skill 必须含 name 与非空 description 的 frontmatter",
            )
        else:
            name = _clean_value(meta.get("name"))
            description = _clean_value(meta.get("description"))
            if not name:
                problems.append("缺 name")
            if not description:
                problems.append("缺非空 description")
            if problems:
                issues.add(
                    "error",
                    "frontmatter-invalid",
                    rel,
                    "生成 skill frontmatter 不合法：{}".format("；".join(problems)),
                    "生成 skill 必须含 name 与非空 description 的 frontmatter",
                )
            elif not _TRIGGER_RE.search(description):
                issues.add(
                    "warning",
                    "description-trigger",
                    rel,
                    "生成 skill 的 description 缺少可观察触发词（when / Use when / 当 / 适用 / trigger）",
                    "在 description 写明「Use when 需要…时」等可观察触发条件",
                )
        line_count = len([ln for ln in body.splitlines() if ln.strip()]) if body else 0
        if line_count > MAX_SKILL_LINES:
            issues.add(
                "warning",
                "skill-size",
                rel,
                "生成 skill 正文 {} 行超过上限 {} 行".format(line_count, MAX_SKILL_LINES),
                "把细节迁移到 references/ 或精简正文",
            )
        skills.append({"path": rel, "name": name or path.parent.name})
    return skills


def _index_rows(text: Optional[str]) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    if not text:
        return rows
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("|") or _TABLE_SEP_RE.match(line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not cells:
            continue
        slug = cells[0].strip().strip("`")
        if (
            not slug
            or slug.lower() == "slug"
            or slug.startswith("#")
            or slug.startswith("<!--")
        ):
            continue
        rows.append({"slug": slug, "title": cells[1] if len(cells) > 1 else ""})
    return rows


def _check_index(
    root: Path,
    index_text: Optional[str],
    docs: List[Dict[str, str]],
    issues: _Issues,
) -> None:
    rows = _index_rows(index_text)
    index_slugs = set()
    for row in rows:
        slug = row["slug"]
        index_slugs.add(slug)
        doc_path = root / EXPERIENCE_REL / (slug + ".md")
        if not doc_path.is_file():
            issues.add(
                "warning",
                "index-orphan",
                INDEX_REL,
                "INDEX 引用了不存在的经验文档：{}.md".format(slug),
                "删除孤儿 INDEX 行，或补回 .harness/experience/{}.md".format(slug),
            )
    for doc in docs:
        if doc["slug"] not in index_slugs:
            issues.add(
                "warning",
                "index-missing",
                doc["path"],
                "经验文档未登记到 INDEX.md：{}".format(doc["slug"]),
                "运行 ahac experience add 或手工在 .harness/experience/INDEX.md 补一行",
            )


def _check_plans(root: Path, plan_files: List[Path], issues: _Issues) -> None:
    for path in plan_files:
        rel = _rel(path, root)
        problems = plans_cmd.check(root, path)
        for problem in problems:
            issues.add(
                "error",
                "plan-invalid",
                rel,
                "待办未通过 plans check：{}".format(problem),
                "运行 ahac plans check <路径> 查看并修正固定格式/证据",
            )


# ---------------------------------------------------------------------------
# 3. 上下文预算 / 规则条数
# ---------------------------------------------------------------------------


def _load_config(root: Path) -> Dict[str, Any]:
    cfg = ledger.read_json(root / CONFIG_REL, default={})
    return cfg if isinstance(cfg, dict) else {}


def _context_budget(cfg: Dict[str, Any]) -> int:
    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    value_cfg = thresholds.get("value") if isinstance(thresholds.get("value"), dict) else {}
    budgets = value_cfg.get("budgets") if isinstance(value_cfg.get("budgets"), dict) else None
    if not isinstance(budgets, dict):
        budgets = cfg.get("budgets") if isinstance(cfg.get("budgets"), dict) else {}
    limit = _safe_int(budgets.get("context_chars"), DEFAULT_CONTEXT_BUDGET)
    return limit if limit > 0 else DEFAULT_CONTEXT_BUDGET


def _experience_cap(cfg: Dict[str, Any]) -> int:
    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    cap = _safe_int(thresholds.get("experience_cap"), DEFAULT_EXPERIENCE_CAP)
    return cap if cap >= 1 else DEFAULT_EXPERIENCE_CAP


def _experience_rule_lines(text: str) -> Optional[List[str]]:
    start = text.find(BLOCK_BEGIN)
    if start == -1:
        return None
    end = text.find(BLOCK_END, start + len(BLOCK_BEGIN))
    if end == -1:
        return None
    block = text[start + len(BLOCK_BEGIN) : end]
    return [line for line in block.splitlines() if line.strip()]


def _check_budget(
    root: Path, cfg: Dict[str, Any], rules: List[Tuple[Path, str]], issues: _Issues, now: Any
) -> None:
    try:
        chars = _safe_int(metrics.compute(root, now=now).get("always_context_chars"))
    except Exception:  # noqa: BLE001 - 指标不可得时不阻断其余确定性体检
        chars = None
    if chars is not None:
        limit = _context_budget(cfg)
        if chars > limit:
            issues.add(
                "warning",
                "context-budget",
                RULES_DIR_REL,
                "常驻上下文（AGENTS.md/CLAUDE.md + .claude/rules）{} 字符超过预算 {} 字符（超出 {}）".format(
                    chars, limit, chars - limit
                ),
                "按价值裁剪规则/经验（ahac value recheck 可给降级/裁剪建议）",
            )
    rules_text = None
    for path, text in rules:
        if _rel(path, root) == RULES_EXPERIENCE_REL:
            rules_text = text
            break
    if rules_text is not None:
        lines = _experience_rule_lines(rules_text)
        if lines is not None:
            cap = _experience_cap(cfg)
            if len(lines) > cap:
                issues.add(
                    "warning",
                    "rules-cap",
                    RULES_EXPERIENCE_REL,
                    "常驻经验规则 {} 条超过上限 {} 条".format(len(lines), cap),
                    "运行 ahac experience demote 或手工裁剪常驻经验规则区块",
                )


# ---------------------------------------------------------------------------
# 4. 密钥 / 个人路径
# ---------------------------------------------------------------------------


def _mask(text: str) -> str:
    text = text.strip()
    if len(text) <= 4:
        return "***"
    return text[:4] + "..."


def _is_placeholder_value(value: str) -> bool:
    text = value.strip().strip("\"'`")
    if not text:
        return True
    if text[0] in ("<", "*", "$", "{", "%", "…"):
        return True
    if "..." in text or "…" in text or "<" in text or "***" in text:
        return True
    low = text.lower()
    if low in {"xxx", "xxxx", "xxxxx", "redacted", "changeme", "placeholder", "none", "null"}:
        return True
    return low.startswith("your")


def _check_secrets(root: Path, scanned: List[Tuple[Path, str, str]], issues: _Issues) -> None:
    for path, text, _kind in scanned:
        rel = _rel(path, root)
        seen = set()
        for label, pattern in _SECRET_LABEL_PATTERNS:
            for match in pattern.finditer(text):
                masked = _mask(match.group(0))
                key = (label, masked)
                if key in seen:
                    continue
                seen.add(key)
                issues.add(
                    "error",
                    "secret-or-path",
                    rel,
                    "疑似密钥/凭据（{}）：{}".format(label, masked),
                    "移除密钥/凭据；文档中只写占位符（如 <redacted> 或 ***）",
                )
        for regex, label in ((_PASSWORD_RE, "password="), (_TOKEN_RE, "token=")):
            for match in regex.finditer(text):
                value = match.group(1)
                if _is_placeholder_value(value):
                    continue
                full = match.group(0)
                masked = _mask(full)
                key = (label, masked)
                if key in seen:
                    continue
                seen.add(key)
                issues.add(
                    "error",
                    "secret-or-path",
                    rel,
                    "疑似密钥/凭据（{}）：{}".format(label, masked),
                    "移除密钥/凭据；文档中只写占位符（如 <redacted> 或 ***）",
                )
        path_seen = set()
        for regex in (_WIN_USER_RE, _UNIX_HOME_RE):
            for match in regex.finditer(text):
                if regex is _UNIX_HOME_RE and match.start() > 0:
                    if text[match.start() - 1] == ":":
                        continue
                name = match.group(1).strip()
                if (
                    not name
                    or name.lower() in _PLACEHOLDER_NAMES
                    or "<" in name
                    or "*" in name
                ):
                    continue
                masked = _mask(match.group(0))
                if masked in path_seen:
                    continue
                path_seen.add(masked)
                issues.add(
                    "error",
                    "secret-or-path",
                    rel,
                    "疑似个人绝对路径：{}".format(masked),
                    "改用相对路径或占位符（如 C:\\Users\\<user>\\、/home/<user>/）",
                )


# ---------------------------------------------------------------------------
# 5. 重复条目 / 模式 / skill 名
# ---------------------------------------------------------------------------


def _patterns_rows(text: Optional[str]) -> List[str]:
    rows: List[str] = []
    if not text:
        return rows
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("|") or _TABLE_SEP_RE.match(line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if not cells:
            continue
        if cells[0] == "日期" or cells[0].startswith("<!--"):
            continue
        if any("<" in cell or "*" in cell for cell in cells):
            continue
        pattern = cells[1] if len(cells) > 1 else cells[0]
        if pattern:
            rows.append(pattern)
    return rows


def _check_duplicates(
    index_text: Optional[str],
    docs: List[Dict[str, str]],
    patterns_text: Optional[str],
    skills: List[Dict[str, str]],
    issues: _Issues,
) -> None:
    seen_slugs: Dict[str, str] = {}
    seen_titles: Dict[str, str] = {}
    for row in _index_rows(index_text):
        slug = row["slug"]
        if slug in seen_slugs:
            issues.add(
                "warning",
                "duplicate-entry",
                INDEX_REL,
                "INDEX 中 slug 重复：{}".format(slug),
                "合并或删除重复的 INDEX 行",
            )
        else:
            seen_slugs[slug] = slug
        title_norm = _norm(row["title"])
        if title_norm and row["title"].strip() not in ("-", "—"):
            if title_norm in seen_titles:
                issues.add(
                    "warning",
                    "duplicate-entry",
                    INDEX_REL,
                    "INDEX 中主题重复：{}".format(_one_line(row["title"], 60)),
                    "合并语义重复的经验条目",
                )
            else:
                seen_titles[title_norm] = slug

    doc_titles: Dict[str, str] = {}
    doc_summaries: Dict[str, str] = {}
    for doc in sorted(docs, key=lambda item: item["path"]):
        title_norm = _norm(doc.get("title"))
        if title_norm:
            if title_norm in doc_titles:
                issues.add(
                    "warning",
                    "duplicate-entry",
                    doc["path"],
                    "经验标题重复：{} 与 {} 的标题相同".format(
                        doc.get("slug") or doc["path"], doc_titles[title_norm]
                    ),
                    "合并同根因/同主题经验，或在 ahac experience add 时复用同 slug",
                )
            else:
                doc_titles[title_norm] = doc.get("slug") or doc["path"]
        summary_norm = _norm(doc.get("summary"))
        if summary_norm:
            if summary_norm in doc_summaries:
                issues.add(
                    "warning",
                    "duplicate-entry",
                    doc["path"],
                    "经验摘要重复：{} 与 {} 的摘要相同".format(
                        doc.get("slug") or doc["path"], doc_summaries[summary_norm]
                    ),
                    "合并同根因/同主题经验，或在 ahac experience add 时复用同 slug",
                )
            else:
                doc_summaries[summary_norm] = doc.get("slug") or doc["path"]

    seen_patterns: Dict[str, int] = {}
    for pattern in _patterns_rows(patterns_text):
        norm = _norm(pattern)
        if not norm:
            continue
        seen_patterns[norm] = seen_patterns.get(norm, 0) + 1
        if seen_patterns[norm] == 2:
            issues.add(
                "warning",
                "duplicate-pattern",
                PATTERNS_REL,
                "patterns 模式重复：{}".format(_one_line(pattern, 60)),
                "合并重复模式行（保留原日期，多来源用「、」分隔）",
            )

    seen_skills: Dict[str, str] = {}
    for item in skills:
        name = item["name"]
        if not name:
            continue
        if name.lower() in seen_skills:
            issues.add(
                "warning",
                "duplicate-skill",
                item["path"],
                "生成 skill 名称重复：{}（与 {}）".format(name, seen_skills[name.lower()]),
                "删除重复生成 skill 或合并能力条目后重跑 ahac capabilities",
            )
        else:
            seen_skills[name.lower()] = item["path"]


# ---------------------------------------------------------------------------
# 6. goal 红线冲突提示（保守启发式）
# ---------------------------------------------------------------------------


def _goal_redline_clauses(root: Path) -> List[Tuple[str, str]]:
    text = _read_text(root / GOAL_REL)
    if not text:
        return []
    in_section = False
    out: List[Tuple[str, str]] = []
    seen = set()
    for raw in text.splitlines():
        if raw.startswith("## "):
            heading = raw[3:].strip()
            in_section = ("非目标" in heading) or ("红线" in heading)
            continue
        if raw.startswith("# "):
            in_section = False
            continue
        if not in_section:
            continue
        line = raw.strip()
        if not line.startswith(("-", "*", "+")):
            continue
        content = re.sub(r"^[-*+]\s*", "", line)
        for part in re.split(r"[；;。、]", content):
            part = part.strip()
            if not part or not _NEG_START_RE.match(part):
                continue
            clause = _NEG_PREFIX_RE.sub("", part).strip()
            clause = clause.strip("，,：:（）()「」“”\"'` ")
            clause = " ".join(clause.split())
            norm = _norm(clause)
            if len(norm) < 4 or norm in seen:
                continue
            seen.add(norm)
            out.append((part, clause))
    return out


def _check_goal_conflicts(
    root: Path, scanned: List[Tuple[Path, str, str]], issues: _Issues
) -> None:
    clauses = _goal_redline_clauses(root)
    if not clauses:
        return
    for path, text, kind in scanned:
        if kind not in ("rules", "skill"):
            continue
        rel = _rel(path, root)
        if kind == "skill":
            meta, body = _parse_frontmatter(text)
            content = body if meta is not None else text
        else:
            content = text
        for clause_part, clause in clauses:
            clause_norm = _norm(clause)
            for raw_line in content.splitlines():
                line = raw_line.strip()
                if not line or _NEG_ANY_RE.search(line):
                    continue
                if clause_norm and clause_norm in _norm(line):
                    issues.add(
                        "warning",
                        "goal-conflict",
                        rel,
                        "规则可能与 goal 红线冲突：{}".format(clause),
                        "命中行：{}（goal 红线：{}）".format(
                            _one_line(line, 100), _one_line(clause_part, 80)
                        ),
                    )
                    break


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def lint(root: Any, now: Any = None) -> Dict[str, Any]:
    """只读运行全部确定性体检，返回 ``{"issues": [...], "summary": {...}}``。"""
    root_p = Path(root).resolve()
    collected = _collect(root_p)
    issues = _Issues()

    scanned: List[Tuple[Path, str, str]] = []
    for path, text in collected["rules"]:
        scanned.append((path, text, "rules"))
    for path, text in collected["skills"]:
        scanned.append((path, text, "skill"))
    for path, text in collected["docs"]:
        scanned.append((path, text, "experience"))
    if collected["index_text"] is not None:
        scanned.append((collected["index_path"], collected["index_text"], "index"))
    if collected["patterns_text"] is not None:
        scanned.append((collected["patterns_path"], collected["patterns_text"], "patterns"))

    checked_paths = { _rel(path, root_p) for path, _, _ in scanned }
    checked_paths.update(_rel(path, root_p) for path in collected["plans"])

    _check_refs(root_p, scanned, issues)
    parsed_docs = _check_experience_docs(root_p, collected["docs"], issues)
    skills = _check_generated_skills(root_p, scanned, issues)
    _check_index(root_p, collected["index_text"], parsed_docs, issues)
    _check_plans(root_p, collected["plans"], issues)
    _check_budget(root_p, _load_config(root_p), collected["rules"], issues, now)
    _check_secrets(root_p, scanned, issues)
    _check_duplicates(
        collected["index_text"], parsed_docs, collected["patterns_text"], skills, issues
    )
    _check_goal_conflicts(root_p, scanned, issues)

    ordered = issues.sorted()
    errors = sum(1 for item in ordered if item["severity"] == "error")
    warnings = sum(1 for item in ordered if item["severity"] == "warning")
    return {
        "issues": ordered,
        "summary": {
            "errors": errors,
            "warnings": warnings,
            "checked": len(checked_paths),
        },
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def _print_text(result: Dict[str, Any], root: Path, strict: bool) -> None:
    summary = result["summary"]
    issues = result["issues"]
    print("ahac lint 体检结果（只读、零 token、不联网）")
    print("项目根：{}".format(root))
    print(
        "检查文件：{} 个；错误：{} 条；警告：{} 条".format(
            summary["checked"], summary["errors"], summary["warnings"]
        )
    )
    if not issues:
        print("未发现问题（体检通过）。")
        return
    last_group = None
    for item in issues:
        group = (item["severity"], item["code"])
        if group != last_group:
            label = "错误" if item["severity"] == "error" else "警告"
            print("[{}] {}".format(label, item["code"]))
            last_group = group
        print("  - {}：{}".format(item["path"], item["message"]))
        if item.get("hint"):
            print("    hint: {}".format(item["hint"]))
    if strict and summary["warnings"] > 0 and summary["errors"] == 0:
        print("（--strict：存在警告，退出码非 0）")


def run(args: Any) -> int:
    """``ahac lint [--json] [--strict]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    strict = bool(getattr(args, "strict", False))
    result = lint(root_p)
    summary = result["summary"]
    if getattr(args, "json", False):
        payload = {"root": str(root_p), "strict": strict}
        payload.update(result)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_text(result, root_p, strict)
    if summary["errors"] > 0:
        return 1
    if strict and summary["warnings"] > 0:
        return 1
    return 0
