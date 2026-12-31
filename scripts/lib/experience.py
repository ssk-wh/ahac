"""分层经验库（设计 §5.10 / §5.11）。

- 单篇经验：``.harness/experience/<slug>.md``（frontmatter 含
  slug/title/summary/lookups/hits/resolved/last_lookup/last_hit/weight/status/
  promoted_rule_chars/created，正文为现象/触发/处置/证据等详情）；
- 索引：``.harness/experience/INDEX.md``，每个 slug 一行（权重降序，只含 ≤1 行摘要与
  详情链接，常驻上下文不加载正文）；
- 权重：``base = lookups + 0.5 * hits``，按距最近活跃（last_lookup，其次 last_hit，
  最后 created）的天数衰减 ``max(0.05, decay ** days)``，保留 3 位小数；
- ``add`` 同 slug 合并正文并保计数；``lookup`` 计数并提权；``hit`` 解决计数；
  ``promote`` 把 ``weight >= experience_promote`` 的经验写入常驻规则
  ``.claude/rules/ahac-experience.md`` 的 ``<!-- ahac:begin/end -->`` 区块（含 backlink，
  受 ``experience_cap`` 与 ``experience_rule_chars_cap`` 上限约束）；``demote`` 把
  权重低于 ``experience_promote / 3`` 或超过 ``experience_cold_days``（默认 30 天）
  未查阅的 hot 经验移出常驻规则，状态置为 ``cold``/``archived``，索引与文档保留。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger

EXPERIENCE_REL = ".harness/experience"
INDEX_NAME = "INDEX.md"
RULES_REL = ".claude/rules/ahac-experience.md"
BLOCK_BEGIN = "<!-- ahac:begin -->"
BLOCK_END = "<!-- ahac:end -->"

DEFAULT_PROMOTE = 3.0
DEFAULT_CAP = 12
DEFAULT_DECAY = 0.985
DEFAULT_COLD_DAYS = 30.0
DEFAULT_RULE_CHARS_CAP = 1200
MIN_DECAY_FACTOR = 0.05

FIELD_ORDER = (
    "slug",
    "title",
    "summary",
    "lookups",
    "hits",
    "resolved",
    "last_lookup",
    "last_hit",
    "weight",
    "status",
    "promoted_rule_chars",
    "created",
)

SLUG_RE = re.compile(r"^[A-Za-z0-9_\-\u4e00-\u9fff]+$")
HEADING_RE = re.compile(r"^#{1,6}\s")

INDEX_HEADER = (
    "# 经验索引\n\n"
    "| slug | 主题 | 权重 | lookups/hits | 状态 | 摘要 | 链接 |\n"
    "|------|------|------|--------------|------|------|------|\n"
)

RULES_HEADER = (
    "# ahac 常驻经验（自动整理）\n\n"
    "> 由 ahac 自动整理，用户主动触发（`ahac experience promote` / `ahac evolve`）。"
    "高权重经验合并为常驻精简规则，低权经验仅保留在 `.harness/experience/INDEX.md`。\n\n"
)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


RESERVED_SLUG_RE = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.IGNORECASE)


def _validate_slug(slug: Any) -> str:
    text = str(slug or "").strip()
    if not text or ".." in text or "/" in text or "\\" in text or not SLUG_RE.match(text):
        raise ValueError(
            "非法 slug: {!r}（仅允许字母/数字/下划线/连字符/中文，不含路径分隔符或 ..）".format(
                slug
            )
        )
    # 保留名：索引文件名 INDEX（大小写不敏感，避免 <slug>.md 覆盖 INDEX.md）
    # 与 Windows 设备名（CON/PRN/AUX/NUL/COM1-9/LPT1-9，大小写不敏感）。
    if text.upper() == "INDEX" or RESERVED_SLUG_RE.match(text):
        raise ValueError(
            "非法 slug: {!r}（INDEX 与 Windows 设备名等保留名不可用）".format(slug)
        )
    return text


def _single_line(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _cell(value: Any) -> str:
    return _single_line(value).replace("|", "\\|")


def _norm_now(now: Optional[datetime]) -> datetime:
    if now is None:
        dt = datetime.now()
    elif isinstance(now, datetime):
        dt = now
    else:
        raise TypeError("now 需为 datetime 或 None")
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _parse_ts(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    candidate = text
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    dt: Optional[datetime] = None
    for parser in (
        lambda s: datetime.fromisoformat(s),
        lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S"),
        lambda s: datetime.strptime(s, "%Y-%m-%d"),
    ):
        try:
            dt = parser(candidate)
            break
        except ValueError:
            continue
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if isinstance(value, bool):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if isinstance(value, bool):
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _load_thresholds(root: Path) -> Dict[str, Any]:
    cfg = ledger.read_json(root / ".harness" / "config.json", default={})
    thresholds = cfg.get("thresholds") if isinstance(cfg, dict) else None
    if not isinstance(thresholds, dict):
        thresholds = {}

    promote = _safe_float(thresholds.get("experience_promote"), DEFAULT_PROMOTE)
    if promote <= 0:
        promote = DEFAULT_PROMOTE

    cap = _safe_int(thresholds.get("experience_cap"), DEFAULT_CAP)
    if cap < 1:
        cap = DEFAULT_CAP

    decay = _safe_float(thresholds.get("experience_decay"), DEFAULT_DECAY)
    if not (0 < decay <= 1):
        decay = DEFAULT_DECAY

    cold_days = _safe_float(thresholds.get("experience_cold_days"), DEFAULT_COLD_DAYS)
    if cold_days < 0:
        cold_days = DEFAULT_COLD_DAYS

    chars_cap = _safe_int(
        thresholds.get("experience_rule_chars_cap"), DEFAULT_RULE_CHARS_CAP
    )
    if chars_cap < 0:
        chars_cap = DEFAULT_RULE_CHARS_CAP

    return {
        "experience_promote": promote,
        "experience_cap": cap,
        "experience_decay": decay,
        "experience_cold_days": cold_days,
        "experience_rule_chars_cap": chars_cap,
    }


# ---------------------------------------------------------------------------
# 文档读写
# ---------------------------------------------------------------------------


def _doc_path(root: Path, slug: str) -> Path:
    return Path(root) / EXPERIENCE_REL / (_validate_slug(slug) + ".md")


def _doc_rel(slug: str) -> str:
    return "{}/{}.md".format(EXPERIENCE_REL, _validate_slug(slug))


def _split_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text.strip("\n")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta: Dict[str, str] = {}
            for raw in lines[1:i]:
                line = raw.strip()
                if not line or line.startswith("#") or ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                value = value.strip()
                if key:
                    meta[key] = value
            return meta, "\n".join(lines[i + 1 :]).strip("\n")
    return {}, text.strip("\n")


def _entry_from_meta(meta: Dict[str, str], fallback_slug: str) -> Dict[str, Any]:
    # 磁盘文件名（path.stem）是 slug 的唯一权威来源：忽略 frontmatter 里的 slug，
    # 避免文档实际路径与索引/规则链接不一致，或伪造 slug 造成越界写入。
    slug = _validate_slug(fallback_slug)
    status = (meta.get("status") or "cold").strip() or "cold"
    return {
        "slug": slug,
        "title": _single_line(meta.get("title")),
        "summary": _single_line(meta.get("summary")),
        "lookups": _safe_int(meta.get("lookups"), 0),
        "hits": _safe_int(meta.get("hits"), 0),
        "resolved": _safe_int(meta.get("resolved"), 0),
        "last_lookup": (meta.get("last_lookup") or "").strip(),
        "last_hit": (meta.get("last_hit") or "").strip(),
        "weight": _safe_float(meta.get("weight"), 0.0),
        "status": status,
        "promoted_rule_chars": _safe_int(meta.get("promoted_rule_chars"), 0),
        "created": (meta.get("created") or "").strip(),
    }


def _read_doc_file(path: Path) -> Tuple[Dict[str, Any], str]:
    stem = _validate_slug(path.stem)
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = _split_frontmatter(text)
    entry = _entry_from_meta(meta, stem)
    return entry, body


def _format_doc(entry: Dict[str, Any], body: str) -> str:
    lines = ["---"]
    for key in FIELD_ORDER:
        value = entry.get(key, "")
        if key == "weight":
            value = str(round(_safe_float(value, 0.0), 3))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        else:
            value = _single_line(value)
        lines.append("{}: {}".format(key, value))
    lines.append("---")
    text = "\n".join(lines) + "\n"
    cleaned_body = (body or "").strip("\n")
    if cleaned_body:
        text += "\n" + cleaned_body + "\n"
    return text


def _write_doc(root: Path, entry: Dict[str, Any], body: str) -> None:
    path = _doc_path(root, _validate_slug(entry.get("slug")))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(_format_doc(entry, body))


def _public(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {key: entry.get(key) for key in FIELD_ORDER}


def _load_all_docs(root: Path) -> List[Tuple[Dict[str, Any], str]]:
    exp_dir = Path(root) / EXPERIENCE_REL
    if not exp_dir.is_dir():
        return []
    docs: List[Tuple[Dict[str, Any], str]] = []
    try:
        candidates = sorted(exp_dir.iterdir())
    except OSError:
        return []
    for path in candidates:
        if not path.is_file() or path.suffix.lower() != ".md":
            continue
        if path.name == INDEX_NAME:
            continue
        try:
            entry, body = _read_doc_file(path)
        except (OSError, ValueError):
            # 文件名不是合法 slug 的孤立文件直接跳过，绝不据此构造写入路径
            continue
        docs.append((entry, body))
    return docs


# ---------------------------------------------------------------------------
# 权重计算
# ---------------------------------------------------------------------------


def _days_since(entry: Dict[str, Any], now: datetime) -> float:
    ref = (
        _parse_ts(entry.get("last_lookup"))
        or _parse_ts(entry.get("last_hit"))
        or _parse_ts(entry.get("created"))
    )
    if ref is None:
        return 0.0
    return max(0.0, (now - ref).total_seconds() / 86400.0)


def _compute_weight(entry: Dict[str, Any], now: datetime, decay: float) -> float:
    base = float(entry.get("lookups", 0) or 0) + 0.5 * float(entry.get("hits", 0) or 0)
    days = _days_since(entry, now)
    try:
        factor = decay ** days
    except OverflowError:
        factor = 0.0
    factor = max(MIN_DECAY_FACTOR, factor)
    return round(max(0.0, base) * factor, 3)


def _load_all(
    root: Path, now: datetime, thresholds: Dict[str, Any]
) -> List[Dict[str, Any]]:
    decay = thresholds["experience_decay"]
    entries: List[Dict[str, Any]] = []
    for entry, _body in _load_all_docs(root):
        weighted = dict(entry)
        weighted["weight"] = _compute_weight(weighted, now, decay)
        entries.append(weighted)
    return entries


def _load_doc(root: Path, slug: str) -> Tuple[Dict[str, Any], str]:
    path = _doc_path(root, slug)
    if not path.is_file():
        raise FileNotFoundError("经验不存在: {}".format(slug))
    entry, body = _read_doc_file(path)
    entry["slug"] = slug
    return entry, body


def _load_one(root: Path, slug: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """内部/测试辅助：返回单篇经验（weight 按 now 重算，不落盘）。"""
    root_p = Path(root).resolve()
    slug = _validate_slug(slug)
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    entry, _body = _load_doc(root_p, slug)
    entry["weight"] = _compute_weight(entry, now_dt, thresholds["experience_decay"])
    return _public(entry)


# ---------------------------------------------------------------------------
# 索引与常驻规则
# ---------------------------------------------------------------------------


def _write_index(root: Path, entries: List[Dict[str, Any]]) -> None:
    ordered = sorted(entries, key=lambda e: (-float(e.get("weight", 0.0)), e["slug"]))
    lines = [INDEX_HEADER.rstrip("\n")]
    for entry in ordered:
        lines.append(
            "| {} | {} | {:.3f} | {}/{} | {} | {} | [详情]({}.md) |".format(
                entry["slug"],
                _cell(entry.get("title")),
                float(entry.get("weight", 0.0)),
                int(entry.get("lookups", 0)),
                int(entry.get("hits", 0)),
                _single_line(entry.get("status")) or "cold",
                _cell(entry.get("summary")),
                entry["slug"],
            )
        )
    index_path = Path(root) / EXPERIENCE_REL / INDEX_NAME
    index_path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(index_path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def _rule_line(entry: Dict[str, Any]) -> str:
    title = _single_line(entry.get("title")) or entry["slug"]
    summary = _single_line(entry.get("summary"))
    core = "{}：{}".format(title, summary) if summary else title
    return "- {}（详情：{}）".format(core, _doc_rel(entry["slug"]))


def _select_lines(
    items: List[Dict[str, Any]], cap: int, chars_cap: int
) -> Tuple[List[Tuple[Dict[str, Any], str]], List[Dict[str, Any]]]:
    """按给定顺序（应为权重降序）挑选可写入常驻规则的经验；超限进 overflow。"""
    selected: List[Tuple[Dict[str, Any], str]] = []
    overflow: List[Dict[str, Any]] = []
    used_chars = 0
    for entry in items:
        line = _rule_line(entry)
        if len(selected) < cap and used_chars + len(line) <= chars_cap:
            selected.append((entry, line))
            used_chars += len(line)
        else:
            overflow.append(entry)
    return selected, overflow


def _rules_block(lines: List[str]) -> str:
    if lines:
        return "{}\n{}\n{}".format(BLOCK_BEGIN, "\n".join(lines), BLOCK_END)
    return "{}\n{}".format(BLOCK_BEGIN, BLOCK_END)


def _rules_content(lines: List[str]) -> str:
    """新建规则文件时的完整内容（固定说明头 + 标记区块）。"""
    return RULES_HEADER + _rules_block(lines) + "\n"


def _replace_marker_block(existing: str, block: str) -> str:
    """只替换 begin/end 标记区块；区块外用户内容原样保留。"""
    start = existing.find(BLOCK_BEGIN)
    end = (
        existing.find(BLOCK_END, start + len(BLOCK_BEGIN))
        if start != -1
        else -1
    )
    if start != -1 and end != -1:
        text = existing[:start] + block + existing[end + len(BLOCK_END):]
        if not text.endswith("\n"):
            text += "\n"
        return text
    # 已有文件但没有完整标记区块：保留原内容，把区块追加到末尾，不覆盖
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix:
        prefix += "\n"
    return prefix + block + "\n"


def _write_rules(root: Path, lines: List[str]) -> None:
    path = Path(root) / RULES_REL
    block = _rules_block(lines)
    if path.is_file():
        existing = path.read_text(encoding="utf-8", errors="replace")
        text = _replace_marker_block(existing, block)
    else:
        text = _rules_content(lines)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _rewrite_rules_for_hot(
    root: Path,
    entries: List[Dict[str, Any]],
    thresholds: Dict[str, Any],
    bodies: Dict[str, str],
) -> None:
    """按当前 hot 条目重写常驻规则区块，并同步各条 promoted_rule_chars。"""
    hot = sorted(
        (e for e in entries if e.get("status") == "hot"),
        key=lambda e: (-float(e.get("weight", 0.0)), e["slug"]),
    )
    selected, overflow = _select_lines(
        hot, thresholds["experience_cap"], thresholds["experience_rule_chars_cap"]
    )
    for entry, line in selected:
        if int(entry.get("promoted_rule_chars", 0)) != len(line):
            entry["promoted_rule_chars"] = len(line)
            if entry["slug"] in bodies:
                _write_doc(root, entry, bodies[entry["slug"]])
    for entry in overflow:
        if int(entry.get("promoted_rule_chars", 0)) != 0:
            entry["promoted_rule_chars"] = 0
            if entry["slug"] in bodies:
                _write_doc(root, entry, bodies[entry["slug"]])
    if selected or (Path(root) / RULES_REL).is_file():
        _write_rules(root, [line for _, line in selected])


# ---------------------------------------------------------------------------
# 正文合并
# ---------------------------------------------------------------------------


def _body_chunks(body: str) -> List[str]:
    chunks: List[str] = []
    current: List[str] = []
    for line in body.splitlines():
        if HEADING_RE.match(line.strip()) and current:
            chunk = "\n".join(current).strip()
            if chunk:
                chunks.append(chunk)
            current = [line]
        else:
            current.append(line)
    if current:
        chunk = "\n".join(current).strip()
        if chunk:
            chunks.append(chunk)
    return chunks


def _merge_body(existing: str, new: str) -> str:
    existing = (existing or "").strip()
    new = (new or "").strip()
    if not new:
        return existing
    if not existing:
        return new
    appended: List[str] = []
    for chunk in _body_chunks(new):
        if chunk not in existing and chunk not in appended:
            appended.append(chunk)
    if not appended:
        return existing
    return existing + "\n\n" + "\n\n".join(appended)


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def add(
    root: Any,
    slug: str,
    title: str,
    body: str = "",
    summary: str = "",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """登记或合并一篇经验；已有同 slug 时合并正文并保留计数。"""
    root_p = Path(root).resolve()
    slug = _validate_slug(slug)
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    path = _doc_path(root_p, slug)
    title_s = _single_line(title)
    summary_s = _single_line(summary)
    body_s = (body or "").strip()

    if path.is_file():
        entry, existing_body = _read_doc_file(path)
        entry["slug"] = slug
        if title_s:
            entry["title"] = title_s
        if summary_s:
            entry["summary"] = summary_s
        if not entry.get("title"):
            entry["title"] = slug
        merged_body = _merge_body(existing_body, body_s)
        entry["weight"] = _compute_weight(entry, now_dt, thresholds["experience_decay"])
        _write_doc(root_p, entry, merged_body)
        entries = _load_all(root_p, now_dt, thresholds)
        if entry.get("status") == "hot":
            bodies = {e["slug"]: b for e, b in _load_all_docs(root_p)}
            _rewrite_rules_for_hot(root_p, entries, thresholds, bodies)
        _write_index(root_p, entries)
        for item in entries:
            if item["slug"] == slug:
                return _public(item)
        return _public(entry)

    entry = {
        "slug": slug,
        "title": title_s or slug,
        "summary": summary_s,
        "lookups": 0,
        "hits": 0,
        "resolved": 0,
        "last_lookup": "",
        "last_hit": "",
        "weight": 0.0,
        "status": "cold",
        "promoted_rule_chars": 0,
        "created": _iso(now_dt),
    }
    _write_doc(root_p, entry, body_s)
    entries = _load_all(root_p, now_dt, thresholds)
    _write_index(root_p, entries)
    return _public(entry)


def lookup(
    root: Any,
    slug: str,
    resolved: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """查阅计数 +1（可记 resolved），更新 last_lookup、重算权重并重写索引。"""
    root_p = Path(root).resolve()
    slug = _validate_slug(slug)
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    entry, body = _load_doc(root_p, slug)
    entry["lookups"] = _safe_int(entry.get("lookups"), 0) + 1
    if resolved:
        entry["resolved"] = _safe_int(entry.get("resolved"), 0) + 1
    entry["last_lookup"] = _iso(now_dt)
    entry["weight"] = _compute_weight(entry, now_dt, thresholds["experience_decay"])
    _write_doc(root_p, entry, body)
    entries = _load_all(root_p, now_dt, thresholds)
    _write_index(root_p, entries)
    return _public(entry)


def hit(root: Any, slug: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """解决问题计数 +1（hits），更新 last_hit 并重算权重。"""
    root_p = Path(root).resolve()
    slug = _validate_slug(slug)
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    entry, body = _load_doc(root_p, slug)
    entry["hits"] = _safe_int(entry.get("hits"), 0) + 1
    entry["last_hit"] = _iso(now_dt)
    entry["weight"] = _compute_weight(entry, now_dt, thresholds["experience_decay"])
    _write_doc(root_p, entry, body)
    entries = _load_all(root_p, now_dt, thresholds)
    _write_index(root_p, entries)
    return _public(entry)


def list(root: Any, sort: str = "weight", now: Optional[datetime] = None) -> List[Dict[str, Any]]:  # noqa: A001
    """列出全部经验（读取时按 now 重算权重，不落盘），默认按 weight 降序。"""
    root_p = Path(root).resolve()
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    entries = _load_all(root_p, now_dt, thresholds)
    if sort == "lookups":
        entries.sort(key=lambda e: (-int(e.get("lookups", 0)), -float(e.get("weight", 0.0)), e["slug"]))
    elif sort == "hits":
        entries.sort(key=lambda e: (-int(e.get("hits", 0)), e["slug"]))
    elif sort == "slug":
        entries.sort(key=lambda e: e["slug"])
    elif sort == "title":
        entries.sort(key=lambda e: (e.get("title") or e["slug"], e["slug"]))
    else:
        entries.sort(key=lambda e: (-float(e.get("weight", 0.0)), e["slug"]))
    out: List[Dict[str, Any]] = []
    for entry in entries:
        item = _public(entry)
        item["path"] = _doc_rel(entry["slug"])
        out.append(item)
    return out


def promote(root: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """把达阈经验升为常驻规则；受条数/字符上限约束，幂等。"""
    root_p = Path(root).resolve()
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    docs = _load_all_docs(root_p)
    entries: List[Dict[str, Any]] = []
    bodies: Dict[str, str] = {}
    for entry, body in docs:
        weighted = dict(entry)
        weighted["weight"] = _compute_weight(
            weighted, now_dt, thresholds["experience_decay"]
        )
        entries.append(weighted)
        bodies[weighted["slug"]] = body

    if not entries:
        return {"promoted": [], "capped": []}

    promote_th = thresholds["experience_promote"]
    eligible = [
        e
        for e in entries
        if float(e.get("weight", 0.0)) >= promote_th and e.get("status") != "hot"
    ]
    hot_existing = [e for e in entries if e.get("status") == "hot"]
    pool = sorted(
        hot_existing + eligible,
        key=lambda e: (-float(e.get("weight", 0.0)), e["slug"]),
    )
    selected, overflow = _select_lines(
        pool, thresholds["experience_cap"], thresholds["experience_rule_chars_cap"]
    )
    eligible_slugs = {e["slug"] for e in eligible}

    newly: List[str] = []
    for entry, line in selected:
        was_hot = entry.get("status") == "hot"
        entry["status"] = "hot"
        entry["promoted_rule_chars"] = len(line)
        if not was_hot:
            newly.append(entry["slug"])
        _write_doc(root_p, entry, bodies[entry["slug"]])

    for entry in overflow:
        if entry.get("status") == "hot":
            # 已 hot 但被更高权重挤出上限：仍保持 hot 状态，但不再计入常驻成本
            if int(entry.get("promoted_rule_chars", 0)) != 0:
                entry["promoted_rule_chars"] = 0
                _write_doc(root_p, entry, bodies[entry["slug"]])
        elif entry["slug"] in eligible_slugs:
            if int(entry.get("promoted_rule_chars", 0)) != 0:
                entry["promoted_rule_chars"] = 0
                _write_doc(root_p, entry, bodies[entry["slug"]])

    lines = [line for _, line in selected]
    if selected or (root_p / RULES_REL).is_file():
        _write_rules(root_p, lines)
    _write_index(root_p, entries)

    newly_set = set(newly)
    promoted_slugs = [e["slug"] for e, _ in selected if e["slug"] in newly_set]
    capped_slugs = [e["slug"] for e in overflow]
    return {"promoted": promoted_slugs, "capped": capped_slugs}


def demote(root: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """低权/超期的 hot 经验移出常驻规则，状态置 cold/archived，保留索引与文档。"""
    root_p = Path(root).resolve()
    now_dt = _norm_now(now)
    thresholds = _load_thresholds(root_p)
    docs = _load_all_docs(root_p)
    entries: List[Dict[str, Any]] = []
    bodies: Dict[str, str] = {}
    for entry, body in docs:
        weighted = dict(entry)
        weighted["weight"] = _compute_weight(
            weighted, now_dt, thresholds["experience_decay"]
        )
        entries.append(weighted)
        bodies[weighted["slug"]] = body

    low = thresholds["experience_promote"] / 3.0
    cold_days = thresholds["experience_cold_days"]
    demoted: List[Dict[str, Any]] = []
    had_hot = False
    candidates = sorted(
        (e for e in entries if e.get("status") == "hot"),
        key=lambda e: (-float(e.get("weight", 0.0)), e["slug"]),
    )
    for entry in candidates:
        had_hot = True
        reasons: List[str] = []
        weight = float(entry.get("weight", 0.0))
        days = _days_since(entry, now_dt)
        if weight < low:
            reasons.append("weight {:.3f} < {:.3f}".format(weight, low))
        if days > cold_days:
            reasons.append("超期未查阅 {:.1f} 天 > {:.1f} 天".format(days, cold_days))
        if not reasons:
            continue
        new_status = (
            "archived"
            if (weight < 0.5 or _safe_int(entry.get("lookups"), 0) == 0)
            else "cold"
        )
        entry["status"] = new_status
        entry["promoted_rule_chars"] = 0
        _write_doc(root_p, entry, bodies[entry["slug"]])
        demoted.append(
            {"slug": entry["slug"], "status": new_status, "reason": "; ".join(reasons)}
        )

    if had_hot or (root_p / RULES_REL).is_file():
        _rewrite_rules_for_hot(root_p, entries, thresholds, bodies)
    _write_index(root_p, entries)
    return {"demoted": demoted}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _emit_entry(entry: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(entry, ensure_ascii=False, indent=2))
        return
    print(
        "{}: weight={:.3f} lookups={} hits={} resolved={} status={}".format(
            entry.get("slug"),
            float(entry.get("weight", 0.0)),
            entry.get("lookups", 0),
            entry.get("hits", 0),
            entry.get("resolved", 0),
            entry.get("status", "cold"),
        )
    )


def _read_body_file(root_p: Path, raw: str) -> str:
    candidate = Path(raw)
    if not candidate.is_absolute():
        cwd_candidate = Path.cwd() / candidate
        root_candidate = root_p / candidate
        if cwd_candidate.is_file():
            candidate = cwd_candidate
        elif root_candidate.is_file():
            candidate = root_candidate
    return candidate.read_text(encoding="utf-8", errors="replace")


USAGE = (
    "ahac experience add --slug <slug> --title <标题> [--summary <摘要>] [--body <正文> | --body-file <文件>] [--json]\n"
    "ahac experience lookup <slug> [--resolved|--unresolved] [--json]\n"
    "ahac experience hit <slug> [--json]\n"
    "ahac experience promote [--json]\n"
    "ahac experience demote [--json]\n"
    "ahac experience list [--sort weight|lookups|hits|slug|title] [--json]"
)


def run(args: Any) -> int:
    """``ahac experience <add|lookup|hit|promote|demote|list>`` 处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    root_p = Path(root).resolve()
    action = getattr(args, "action", None)
    as_json = bool(getattr(args, "json", False))

    if action is None:
        print(USAGE)
        return 0

    target = getattr(args, "target", None) or getattr(args, "add_slug", None)

    if action == "add":
        if not target:
            print("ahac experience add: 缺少 --slug", file=sys.stderr)
            return 2
        body = getattr(args, "body", None)
        body_file = getattr(args, "body_file", None)
        if body_file:
            try:
                body = _read_body_file(root_p, body_file)
            except OSError as exc:
                print(
                    "ahac experience add: 读取正文文件失败: {}".format(exc),
                    file=sys.stderr,
                )
                return 2
        title = getattr(args, "title", None) or target
        summary = getattr(args, "summary", None) or ""
        try:
            entry = add(root_p, target, title, body or "", summary)
        except (ValueError, FileNotFoundError) as exc:
            print("ahac experience: {}".format(exc), file=sys.stderr)
            return 1
        _emit_entry(entry, as_json)
        return 0

    if action in ("lookup", "hit"):
        if not target:
            print(
                "ahac experience {}: 缺少 slug".format(action), file=sys.stderr
            )
            return 2
        try:
            if action == "lookup":
                resolved = bool(getattr(args, "resolved", False))
                entry = lookup(root_p, target, resolved=resolved)
            else:
                entry = hit(root_p, target)
        except (ValueError, FileNotFoundError) as exc:
            print("ahac experience: {}".format(exc), file=sys.stderr)
            return 1
        _emit_entry(entry, as_json)
        return 0

    if action == "promote":
        result = promote(root_p)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if not result["promoted"] and not result["capped"]:
                print("promote: 无变化")
            for slug in result["promoted"]:
                print("已提权为常驻规则: {}".format(slug))
            for slug in result["capped"]:
                print("超出上限未提权: {}".format(slug))
        return 0

    if action == "demote":
        result = demote(root_p)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if not result["demoted"]:
                print("demote: 无变化")
            for item in result["demoted"]:
                print(
                    "已降级: {} -> {}（{}）".format(
                        item["slug"], item["status"], item["reason"]
                    )
                )
        return 0

    if action == "list":
        sort = getattr(args, "sort", None) or "weight"
        entries = list(root_p, sort=sort)
        if as_json:
            print(json.dumps(entries, ensure_ascii=False, indent=2))
        else:
            if not entries:
                print("经验库为空")
            for entry in entries:
                _emit_entry(entry, False)
        return 0

    print(
        "ahac experience: 未知动作 {}（支持 add/lookup/hit/promote/demote/list）".format(
            action
        ),
        file=sys.stderr,
    )
    return 2
