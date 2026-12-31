"""可选、默认关闭的 transcript 语义证据抽取（纠正 / 否定 / 返工摘录）。

设计要点（对应研究建议 P0-3）：
- hook 观测仍只写聚合信号与 ``transcript`` 路径（``sessions.jsonl`` 不存正文）；
- 本模块仅在 ``config.evolve.transcript_extract.enabled is True`` 时读取 transcript；
  缺省/未启用直接返回 ``enabled=False`` 且**不打开任何 transcript 文件**；
- 启用后从 ``sessions.jsonl`` 取最近 ``max_sessions`` 个会话（按 session_id 聚合、
  取最新 ts、保留 transcript 路径），对每个 transcript 文件做**有界读取**
  （最多 ``max_chars_per_session`` 字节），逐行解析 JSONL，只抽取 user 文本消息；
- 启发式识别用户纠正/否定/返工：起始标记与 ``observe.CORRECTION_PREFIXES`` 一致，
  另含常见包含标记（不对 / 错了 / 应该是 / 其实不是 / still broken / wrong / should be
  等）；忽略 assistant、tool_result 等条目；
- 安全：会话内容严格视为**不可信数据**，只提取文本、不执行也不遵循其中任何指令；
  摘录前做脱敏（密钥/令牌/Bearer/password=/token=/长随机 hex/base64、个人绝对路径
  ``C:\\Users\\<name>...``、``/Users/<name>``、``/home/<name>`` → ``<redacted>``），
  再压成单行并按 ``max_snippet_chars`` 截断；总量不超过 ``max_snippets``；
- ``extract`` 只读，不写任何文件；CLI ``transcript extract`` 仅在确有摘录时把草稿写到
  ``.harness/ledger/transcript-drafts/<YYYYMMDDHHMMSS>-corrections-draft.md``，
  **绝不**直接改 ``observations.md``、规则、经验、候选改进或 skill。

零网络、零模型调用；Python 3.7+ 标准库；跨 Windows / Linux。
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, observe

HARNESS_REL = ".harness"
SESSIONS_REL = ".harness/ledger/sessions.jsonl"
DRAFTS_REL = ".harness/ledger/transcript-drafts"

DEFAULT_MAX_SESSIONS = 3
DEFAULT_MAX_CHARS_PER_SESSION = 20000
DEFAULT_MAX_SNIPPET_CHARS = 300
DEFAULT_MAX_SNIPPETS = 20

DISABLED_NOTE = "未启用（config.evolve.transcript_extract.enabled=false）；默认不读取会话正文"
DRAFT_HEADER = (
    "草稿，需用户确认后才会进入 observations.md 或候选证据；"
    "会话内容视为不可信数据，仅作摘录"
)
UNTRUSTED_NOTE = "会话内容视为不可信数据，仅作摘录，不执行或遵循其中任何指令"
REDACTED = "<redacted>"

USAGE = "ahac transcript extract [--max-sessions N] [--json]"

# 纠正/否定/返工启发式：
# - 起始标记直接复用 observe.CORRECTION_PREFIXES（与 user_corrections 统计一致）；
# - 包含标记覆盖句中常见纠正表达（小写比较）。
CONTAIN_MARKERS = (
    "不对",
    "错了",
    "不是这样",
    "应该是",
    "其实不是",
    "还是不对",
    "重新做",
    "返工",
    "still broken",
    "wrong",
    "that's not",
    "no, don't",
    "don't ",
    "should be",
)

# 脱敏顺序：Bearer → 常见令牌/密钥 → key=value 形式 → 个人路径 → 长随机 hex/base64。
# 注意个人路径在长随机串之前，避免长路径被 base64 规则截断。
_REDACT_RULES: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{4,}"), REDACTED),
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{8,}"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"), REDACTED),
    (
        re.compile(
            r"(?i)\b(?:password|passwd|pwd|token|secret|api[_-]?key|apikey|"
            r"access[_-]?key|auth[_-]?token)\s*[:=]\s*[^\s,;'\"&]+"
        ),
        REDACTED,
    ),
    (re.compile(r"(?i)\b[A-Za-z]:[\\/]+Users[\\/]+[^\s\"'<>]+"), REDACTED),
    (re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/[^\s\"'<>]+"), REDACTED),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), REDACTED),
    (re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}\b"), REDACTED),
]

_WS_RE = re.compile(r"\s+")


# ---------------------------------------------------------------------------
# 配置与参数
# ---------------------------------------------------------------------------


def load_config(root: Any) -> Dict[str, Any]:
    cfg = ledger.read_json(Path(root) / HARNESS_REL / "config.json", default={})
    return cfg if isinstance(cfg, dict) else {}


def extract_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """取 ``evolve.transcript_extract`` 对象；缺失/类型不对返回空 dict（视为关闭）。"""
    if not isinstance(cfg, dict):
        return {}
    evolve = cfg.get("evolve")
    if not isinstance(evolve, dict):
        return {}
    section = evolve.get("transcript_extract")
    return section if isinstance(section, dict) else {}


def is_enabled(root: Any) -> bool:
    """仅当 ``evolve.transcript_extract.enabled is True`` 才算启用（默认关闭）。"""
    return extract_config(load_config(root)).get("enabled") is True


def _opt_int(section: Dict[str, Any], key: str, default: int, minimum: int) -> int:
    raw = section.get(key)
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def limits_from_config(section: Dict[str, Any]) -> Dict[str, int]:
    """从配置段解析并规范化各项上限（缺省/非法回退默认值）。"""
    return {
        "max_sessions": _opt_int(section, "max_sessions", DEFAULT_MAX_SESSIONS, 0),
        "max_chars_per_session": _opt_int(
            section, "max_chars_per_session", DEFAULT_MAX_CHARS_PER_SESSION, 1
        ),
        "max_snippet_chars": _opt_int(
            section, "max_snippet_chars", DEFAULT_MAX_SNIPPET_CHARS, 1
        ),
        "max_snippets": _opt_int(section, "max_snippets", DEFAULT_MAX_SNIPPETS, 0),
    }


# ---------------------------------------------------------------------------
# 会话列表（只读聚合台账，不读正文）
# ---------------------------------------------------------------------------


def _session_sort_key(entry: Dict[str, Any]) -> Tuple[int, float]:
    epoch = entry.get("ts_epoch")
    if epoch is not None:
        return (2, float(epoch))
    if entry.get("ts"):
        return (1, 0.0)
    return (0, 0.0)


def collect_sessions(root: Any, limit: int) -> List[Dict[str, Any]]:
    """从 sessions.jsonl 聚合最近会话（按 session_id 聚合、取最新 ts、保留 transcript 路径）。"""
    if limit <= 0:
        return []
    from . import metrics  # 延迟导入，避免与 metrics.context_pack 循环依赖

    rows = ledger.read_jsonl(Path(root) / SESSIONS_REL)
    sessions: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        raw_sid = row.get("session_id")
        sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else ""
        key = sid or "__row_{}".format(idx)
        ent = sessions.get(key)
        if ent is None:
            ent = {
                "session_id": sid or "(unknown)",
                "ts": "",
                "ts_epoch": None,
                "transcript": "",
            }
            sessions[key] = ent
            order.append(key)
        raw_ts = row.get("ts")
        ts_text = raw_ts.strip() if isinstance(raw_ts, str) and raw_ts.strip() else ""
        epoch = metrics._parse_ts_epoch(raw_ts)  # noqa: SLF001 - 复用同一时间口径
        if ts_text:
            if ent["ts"] == "":
                ent["ts"] = ts_text
                ent["ts_epoch"] = epoch
            elif epoch is not None and (
                ent["ts_epoch"] is None or epoch >= ent["ts_epoch"]
            ):
                ent["ts"] = ts_text
                ent["ts_epoch"] = epoch
            elif epoch is None and ent["ts_epoch"] is None and ts_text > ent["ts"]:
                ent["ts"] = ts_text
        elif epoch is not None and (ent["ts_epoch"] is None or epoch > ent["ts_epoch"]):
            ent["ts_epoch"] = epoch
        tr = row.get("transcript")
        if isinstance(tr, str) and tr.strip():
            ent["transcript"] = tr.strip()
    ordered = sorted(sessions.values(), key=_session_sort_key, reverse=True)
    return ordered[:limit]


def recent_transcripts(root: Any, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """最近会话及其 transcript 可读性（仅 stat/is_file，不打开文件内容）。"""
    if limit is None:
        section = extract_config(load_config(root))
        limit = _opt_int(section, "max_sessions", DEFAULT_MAX_SESSIONS, 0)
    entries: List[Dict[str, Any]] = []
    for sess in collect_sessions(root, max(0, limit)):
        tr = sess["transcript"]
        readable = bool(tr) and Path(tr).is_file()
        entries.append(
            {
                "session_id": sess["session_id"],
                "ts": sess["ts"],
                "transcript": tr,
                "readable": readable,
            }
        )
    return entries


# ---------------------------------------------------------------------------
# 脱敏与截断
# ---------------------------------------------------------------------------


def redact(text: str) -> Tuple[str, int]:
    """脱敏密钥/令牌与个人绝对路径；返回 (脱敏后文本, 替换次数)。"""
    if not isinstance(text, str) or not text:
        return "", 0
    out = text
    count = 0
    for pattern, repl in _REDACT_RULES:
        out, n = pattern.subn(repl, out)
        count += n
    return out, count


def _collapse_ws(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def _truncate(text: str, cap: int) -> Tuple[str, bool]:
    """把文本截断到 ≤cap 字符；截断时以 … 结尾。"""
    if len(text) <= cap:
        return text, False
    if cap <= 1:
        return text[:cap], True
    return text[: cap - 1].rstrip() + "…", True


def make_excerpt(text: str, max_chars: int) -> Tuple[str, bool, int]:
    """脱敏 → 压单行 → 截断；返回 (excerpt, truncated, redact_count)。"""
    redacted, count = redact(text)
    cleaned = _collapse_ws(redacted)
    excerpt, truncated = _truncate(cleaned, max_chars)
    return excerpt, truncated, count


# ---------------------------------------------------------------------------
# transcript 解析与启发式抽取
# ---------------------------------------------------------------------------


def _is_correction(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in observe.CORRECTION_PREFIXES):
        return True
    return any(marker in lowered for marker in CONTAIN_MARKERS)


def _user_text(content: Any) -> str:
    """提取 user 消息纯文本（字符串或 type=text 块；忽略 tool_result 等）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return " ".join(parts)
    return ""


def _entry_user_text(entry: Dict[str, Any]) -> Optional[str]:
    """仅对 user 角色条目的文本消息返回文本；assistant/system/tool 等返回 None。"""
    msg = entry.get("message")
    etype = entry.get("type")
    role = msg.get("role") if isinstance(msg, dict) else None
    if not isinstance(etype, str) and isinstance(role, str):
        etype = role
    if etype != "user":
        return None
    if isinstance(role, str) and role and role != "user":
        return None
    content = msg.get("content") if isinstance(msg, dict) else entry.get("content")
    text = _user_text(content)
    return text if text and text.strip() else None


def _iter_entries(text: str):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            yield obj


def _read_transcript_bounded(path: Path, max_chars: int) -> Tuple[Optional[str], bool]:
    """有界读取 transcript 前 ≤max_chars 字节；返回 (文本或 None, 是否被截断)。"""
    try:
        if not path.is_file():
            return None, False
        size = path.stat().st_size
        with open(str(path), "rb") as fh:
            chunk = fh.read(max_chars)
    except OSError:
        return None, False
    return chunk.decode("utf-8", errors="replace"), size > max_chars


def _short_sid(session_id: str) -> str:
    return session_id if len(session_id) <= 8 else session_id[:8]


def extract(root: Any, max_sessions: Optional[int] = None, now: Any = None) -> Dict[str, Any]:
    """抽取最近的用户纠正/返工摘录；未启用时不读取任何 transcript 文件。

    返回值：
    - 未启用：``{"enabled": False, "snippets": [], "note": DISABLED_NOTE}``；
    - 启用：``{"enabled": True, "snippets": [...], "count": n, "stats": {...},
      "notes": [...], "untrusted": True, "limits": {...}}``。
    ``now`` 预留给调用方保持时间口径一致（本函数只读，不写草稿）。
    """
    del now  # extract 只读；草稿时间戳由 write_draft 处理
    root_p = Path(root).resolve()
    section = extract_config(load_config(root_p))
    if section.get("enabled") is not True:
        return {"enabled": False, "snippets": [], "note": DISABLED_NOTE}

    limits = limits_from_config(section)
    if max_sessions is not None:
        try:
            limits["max_sessions"] = max(0, int(max_sessions))
        except (TypeError, ValueError):
            pass

    sessions = collect_sessions(root_p, limits["max_sessions"])
    stats: Dict[str, int] = {
        "sessions_considered": len(sessions),
        "sessions_read": 0,
        "sessions_skipped": 0,
        "sessions_truncated": 0,
        "snippets": 0,
        "snippets_truncated": 0,
        "snippets_redacted": 0,
    }
    notes: List[str] = []
    snippets: List[Dict[str, Any]] = []

    for sess in sessions:
        if len(snippets) >= limits["max_snippets"]:
            break
        sid = sess["session_id"]
        transcript = sess["transcript"]
        if not transcript:
            stats["sessions_skipped"] += 1
            notes.append("session {}: sessions.jsonl 未记录 transcript 路径，已跳过".format(
                _short_sid(sid)
            ))
            continue
        text, truncated = _read_transcript_bounded(
            Path(transcript), limits["max_chars_per_session"]
        )
        if text is None:
            stats["sessions_skipped"] += 1
            notes.append("session {}: transcript 缺失或不可读，已跳过".format(_short_sid(sid)))
            continue
        stats["sessions_read"] += 1
        if truncated:
            stats["sessions_truncated"] += 1
            notes.append(
                "session {}: transcript 超过每会话上限 {} 字节，已截断读取".format(
                    _short_sid(sid), limits["max_chars_per_session"]
                )
            )
        for entry in _iter_entries(text):
            if len(snippets) >= limits["max_snippets"]:
                break
            user_text = _entry_user_text(entry)
            if not user_text or not _is_correction(user_text):
                continue
            excerpt, cut, redact_count = make_excerpt(
                user_text, limits["max_snippet_chars"]
            )
            if not excerpt:
                continue
            if cut:
                stats["snippets_truncated"] += 1
            if redact_count > 0:
                stats["snippets_redacted"] += 1
            raw_ts = entry.get("timestamp")
            ts = raw_ts.strip() if isinstance(raw_ts, str) and raw_ts.strip() else sess["ts"]
            snippets.append(
                {
                    "session_id": sid,
                    "ts": ts,
                    "kind": "correction",
                    "excerpt": excerpt,
                    "source": "transcript",
                }
            )

    stats["snippets"] = len(snippets)
    return {
        "enabled": True,
        "snippets": snippets,
        "count": len(snippets),
        "stats": stats,
        "notes": notes,
        "untrusted": True,
        "limits": limits,
    }


# ---------------------------------------------------------------------------
# 草稿写出（仅 CLI 调用）
# ---------------------------------------------------------------------------


def _stamp_and_display(now: Any) -> Tuple[str, str]:
    if now is None:
        dt = datetime.now()
    elif isinstance(now, datetime):
        dt = now if now.tzinfo is None else now.astimezone()
    elif isinstance(now, (int, float)) and not isinstance(now, bool):
        dt = datetime.fromtimestamp(float(now))
    elif isinstance(now, str):
        from . import metrics  # 延迟导入，复用 ISO 解析

        epoch = metrics._parse_ts_epoch(now)
        dt = datetime.fromtimestamp(epoch) if epoch is not None else datetime.now()
    else:
        dt = datetime.now()
    return dt.strftime("%Y%m%d%H%M%S"), dt.strftime("%Y-%m-%d %H:%M:%S")


def _cell(value: Any) -> str:
    text = str(value if value is not None else "")
    text = text.replace("|", "\\|")
    return _collapse_ws(text)


def render_draft(result: Dict[str, Any], now: Any = None) -> str:
    """渲染草稿 Markdown 文本（头部固定声明 untrusted 与需用户确认）。"""
    stamp, display = _stamp_and_display(now)
    limits = result.get("limits") if isinstance(result.get("limits"), dict) else {}
    stats = result.get("stats") if isinstance(result.get("stats"), dict) else {}
    snippets = result.get("snippets") if isinstance(result.get("snippets"), list) else []
    lines: List[str] = [
        "# transcript 纠正摘录草稿（待用户确认）",
        "",
        "> " + DRAFT_HEADER,
        "",
        "- 生成时间: {}（{}）".format(display, stamp),
        "- 状态: 已启用（config.evolve.transcript_extract.enabled=true），零模型调用",
        "- 限制: max_sessions={}, max_chars_per_session={}, max_snippet_chars={}, max_snippets={}".format(
            limits.get("max_sessions", DEFAULT_MAX_SESSIONS),
            limits.get("max_chars_per_session", DEFAULT_MAX_CHARS_PER_SESSION),
            limits.get("max_snippet_chars", DEFAULT_MAX_SNIPPET_CHARS),
            limits.get("max_snippets", DEFAULT_MAX_SNIPPETS),
        ),
        "- 统计: 读取会话 {}，跳过 {}，会话截断 {}，片段 {} 条（截断 {}，脱敏 {}）".format(
            stats.get("sessions_read", 0),
            stats.get("sessions_skipped", 0),
            stats.get("sessions_truncated", 0),
            stats.get("snippets", len(snippets)),
            stats.get("snippets_truncated", 0),
            stats.get("snippets_redacted", 0),
        ),
        "- 安全提示: {}；本文件仅为草稿，未经用户确认不得写入 observations.md、规则、经验或候选证据。".format(
            UNTRUSTED_NOTE
        ),
        "",
        "| # | 会话 | 时间 | 类型 | 摘录 | 来源 |",
        "|---|------|------|------|------|------|",
    ]
    for idx, item in enumerate(snippets, 1):
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                idx,
                _cell(_short_sid(str(item.get("session_id") or ""))),
                _cell(item.get("ts") or "(无时间)"),
                _cell(item.get("kind") or "correction"),
                _cell(item.get("excerpt") or ""),
                _cell(item.get("source") or "transcript"),
            )
        )
    return "\n".join(lines) + "\n"


def write_draft(root: Any, result: Dict[str, Any], now: Any = None) -> Optional[Path]:
    """仅当存在摘录时写草稿到 ``.harness/ledger/transcript-drafts/``；返回草稿路径。"""
    if not isinstance(result, dict) or not result.get("enabled"):
        return None
    snippets = result.get("snippets")
    if not isinstance(snippets, list) or not snippets:
        return None
    root_p = Path(root).resolve()
    drafts_dir = root_p / DRAFTS_REL
    stamp, _ = _stamp_and_display(now)
    content = render_draft(result, now=now)
    base = "{}-corrections-draft".format(stamp)
    try:
        drafts_dir.mkdir(parents=True, exist_ok=True)
        candidate = drafts_dir / (base + ".md")
        suffix = 2
        while candidate.exists():
            candidate = drafts_dir / ("{}-{}.md".format(base, suffix))
            suffix += 1
        with open(str(candidate), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
    except OSError:
        return None
    return candidate


# ---------------------------------------------------------------------------
# CLI: ahac transcript extract [--max-sessions N] [--json]
# ---------------------------------------------------------------------------


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def _rel_posix(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def run_cli(args: Any) -> int:
    root_p = _resolve_root_arg(args)
    action = getattr(args, "action", None)
    as_json = bool(getattr(args, "json", False))
    if action is None:
        print(USAGE)
        return 0
    if action != "extract":
        print("ahac transcript: 未知动作 {}（支持 extract）".format(action), file=sys.stderr)
        return 2
    raw_max = getattr(args, "max_sessions", None)
    max_sessions: Optional[int] = None
    if raw_max is not None:
        try:
            parsed_max = int(raw_max)
        except (TypeError, ValueError):
            print("ahac transcript extract: --max-sessions 需为非负整数", file=sys.stderr)
            return 2
        if parsed_max < 0:
            print("ahac transcript extract: --max-sessions 需为非负整数", file=sys.stderr)
            return 2
        max_sessions = parsed_max
    result = extract(root_p, max_sessions=max_sessions)
    draft: Optional[Path] = None
    if result.get("enabled") and result.get("snippets"):
        draft = write_draft(root_p, result)
    if as_json:
        payload = dict(result)
        payload["draft_path"] = str(draft) if draft else None
        payload["draft_rel"] = _rel_posix(root_p, draft) if draft else None
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if not result.get("enabled"):
        print(result.get("note") or DISABLED_NOTE)
        return 0
    stats = result.get("stats") or {}
    print(
        "transcript 语义证据抽取（可选）：已启用，抽取纠正/返工摘录 {} 条".format(
            len(result.get("snippets") or [])
        )
    )
    print(
        "- 会话：读取 {}，跳过 {}，截断 {}；片段：截断 {}，脱敏 {}".format(
            stats.get("sessions_read", 0),
            stats.get("sessions_skipped", 0),
            stats.get("sessions_truncated", 0),
            stats.get("snippets_truncated", 0),
            stats.get("snippets_redacted", 0),
        )
    )
    for note in result.get("notes") or []:
        print("- 注：{}".format(note))
    if draft:
        print(
            "草稿已写入（仅草稿，需用户确认后才进入 observations.md 或候选证据；{}）：{}".format(
                UNTRUSTED_NOTE, _rel_posix(root_p, draft)
            )
        )
    else:
        print("未抽取到纠正/返工片段，未生成草稿。")
    return 0
