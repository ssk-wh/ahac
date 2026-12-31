"""观测 hook：增量解析 Claude Code transcript、脱敏指纹、失败静默。

设计要点（对应设计 §5.4）：
- 输入为 Claude Code hook stdin JSON：``session_id``、``transcript_path``、``cwd``、
  ``hook_event_name``；只对已初始化 ``.harness/`` 的项目根生效，其余静默返回 None。
- 增量：``state.json`` 的 ``sessions[session_id].offset`` 记录已读字节偏移（仅按字节
  统计，未以换行结尾的尾部暂不前进，避免读到半行）；单次最多读 ``MAX_READ_BYTES``。
- 脱敏：只落盘聚合计数、命令指纹（前两个 token，值/路径类 token 替换为 ``<arg>``）、
  错误指纹（首行脱敏后截断 60 字符）与相对路径；绝不写工具输出正文、命令参数值、
  ``input`` 内容或环境变量。
- 失败静默：``process_event`` 整体 ``try/except Exception`` 返回 None，不打印、不抛异常。

transcript JSONL 形状假设（Claude Code 实测）：
- 每行 JSON：``type``（user/assistant/system…）、``timestamp``（ISO）、``message``
  （``role`` + ``content``）。
- assistant 的 ``content`` 为块数组，工具调用块 ``{"type":"tool_use","name","input"}``。
- 工具结果在 user 条目的 ``content`` 数组中：
  ``{"type":"tool_result","is_error":bool,"content":[...或字符串...]}``。

``user_corrections`` 启发式：统计「至少出现过一次 assistant 轮次之后」的 user 文本
消息中，去除首部空白后以纠正类词开头（不区分大小写）的条数：
``不对 / 不是 / 错了 / 别 / 停 / 还是 / still broken / no, don't / wrong``。
这是粗粒度信号（不是语义理解），仅用于回顾时提示返工/纠正频次。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, paths, scan

HARNESS_REL = ".harness"

MAX_READ_BYTES = 2 * 1024 * 1024  # 单次最多读取 2 MiB
MAX_COMMANDS = 50  # 每条 ledger 记录保留的命令指纹上限（去重后）
MAX_EDITED_FILES = 50  # 每条 ledger 记录保留的编辑文件上限（去重后）
MAX_ERROR_FINGERPRINTS = 20  # 每条 ledger 记录保留的错误指纹上限（去重后）
MAX_FINGERPRINT_CHARS = 60  # 错误指纹最大长度
MAX_HEAD_CHARS = 64  # head 安全上限（正常为 40 位 sha）

# 命令指纹：仅保留「小写字母开头」的安全词或常见 flag，其余一律替换为 <arg>，
# 从而避免参数值、路径、密钥（常含大写/数字/下划线/斜杠）进入 ledger。
_SAFE_FIRST_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_SAFE_SECOND_WORD_RE = re.compile(r"^[a-z][a-z-]*$")
_SAFE_SECOND_FLAG_RE = re.compile(r"^-[a-zA-Z0-9][a-zA-Z0-9-]*$")
_TOKEN_MAX = 24

# 错误指纹脱敏正则：先引号内容 → URL → Windows 绝对路径 → POSIX 绝对路径 → 数字
_QUOTED_RE = re.compile(r'"[^"]*"|\'[^\']*\'')
_URL_RE = re.compile(r"https?://\S+")
_WIN_PATH_RE = re.compile(r"\b[A-Za-z]:[\\/][^\s]+")
_POSIX_PATH_RE = re.compile(r"(?<![A-Za-z0-9_:])/[^\s]+")
_NUM_RE = re.compile(r"\d+")
_WS_RE = re.compile(r"\s+")

# user_corrections 启发式前缀（小写比较）
CORRECTION_PREFIXES = (
    "不对",
    "不是",
    "错了",
    "别",
    "停",
    "还是",
    "still broken",
    "no, don't",
    "wrong",
)


# ---------------------------------------------------------------------------
# 时间与根目录
# ---------------------------------------------------------------------------


def _parse_iso_ts(value: Any) -> Optional[datetime]:
    """解析 ISO 时间串为 UTC aware datetime；失败返回 None。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    # Python 3.7 的 fromisoformat 仅接受 3 或 6 位小数秒：统一规范为 6 位（多余截断）
    text = re.sub(
        r"\.(\d+)(?=(?:[+-]\d\d:?\d\d)?$)",
        lambda m: "." + m.group(1)[:6].ljust(6, "0"),
        text,
    )
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _now_iso(now: Any) -> str:
    """把 now 参数规范为本地时区 ISO 字符串（默认当前时间）。"""
    if now is None:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    if isinstance(now, datetime):
        dt = now if now.tzinfo is not None else now.astimezone()
        return dt.isoformat(timespec="seconds")
    if isinstance(now, str):
        return now
    if isinstance(now, (int, float)) and not isinstance(now, bool):
        return datetime.fromtimestamp(float(now)).astimezone().isoformat(timespec="seconds")
    raise TypeError("unsupported now type")


def _resolve_root(payload: dict, root: Optional[Any]) -> Optional[Path]:
    """确定项目根；无 cwd 或路径异常返回 None。"""
    if root is not None:
        return Path(root).resolve()
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if not isinstance(cwd, str) or not cwd.strip():
        return None
    try:
        return paths.find_project_root(Path(cwd)).resolve()
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# 脱敏指纹
# ---------------------------------------------------------------------------


def command_fingerprint(command: Any) -> str:
    """Bash 命令指纹：前两个 token，值/路径类 token 替换为 ``<arg>``。

    - 第 1 个 token 仅保留 ``[a-z][a-z0-9_-]*``（如 git/pytest/python3），否则 ``<arg>``；
    - 第 2 个 token 仅保留小写子命令（不含数字/下划线，如 status/run）或常见 flag
      （如 ``-q``、``-H``），其余（路径、参数值、含大写/数字/下划线的疑似密钥）为 ``<arg>``；
    - 其余 token 全部丢弃，因此原始参数值不会进入 ledger。
    """
    if not isinstance(command, str):
        return ""
    cmd = command.strip()
    if not cmd:
        return ""
    try:
        tokens = shlex.split(cmd, posix=True)
    except ValueError:
        tokens = cmd.split()
    tokens = [t for t in tokens if t][:2]
    if not tokens:
        return ""
    parts: List[str] = []
    first = tokens[0]
    if _SAFE_FIRST_RE.match(first) and len(first) <= _TOKEN_MAX:
        parts.append(first)
    else:
        parts.append("<arg>")
    if len(tokens) > 1:
        second = tokens[1]
        safe_word = len(second) <= _TOKEN_MAX and bool(_SAFE_SECOND_WORD_RE.match(second))
        safe_flag = len(second) <= _TOKEN_MAX and bool(_SAFE_SECOND_FLAG_RE.match(second))
        parts.append(second if (safe_word or safe_flag) else "<arg>")
    return " ".join(parts)


def error_fingerprint(text: Any) -> str:
    """错误指纹：取首个非空行，去掉引号内容/URL/绝对路径/数字后截断 60 字符。"""
    raw = text if isinstance(text, str) else ""
    first = ""
    for line in raw.splitlines():
        line = line.strip()
        if line:
            first = line
            break
    if not first:
        return "<tool_error>"
    s = _QUOTED_RE.sub("<q>", first)
    s = _URL_RE.sub("<url>", s)
    s = _WIN_PATH_RE.sub("<path>", s)
    s = _POSIX_PATH_RE.sub("<path>", s)
    s = _NUM_RE.sub("<n>", s)
    s = _WS_RE.sub(" ", s).strip()
    s = s[:MAX_FINGERPRINT_CHARS].strip()
    return s or "<tool_error>"


def _rel_file(root: Path, raw: Any) -> str:
    """把文件路径相对项目根并转 posix；相对路径按 root 解析。"""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    text = raw.strip()
    try:
        p = Path(text)
        if not p.is_absolute():
            p = root / p
        resolved = p.resolve()
        try:
            rel = os.path.relpath(str(resolved), str(root.resolve()))
        except ValueError:
            return resolved.as_posix()
        if rel == os.pardir or rel.startswith(os.pardir + os.sep):
            # 项目根之外：保留绝对路径（不做静默丢弃，便于回顾时发现越界编辑）
            return resolved.as_posix()
        return Path(rel).as_posix()
    except (OSError, ValueError):
        return text.replace("\\", "/")


def _blocks_text(content: Any) -> str:
    """从 tool_result.content（str / 文本块数组 / 嵌套 dict）提取纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        text = content.get("text")
        if isinstance(text, str):
            return text
        nested = content.get("content")
        if isinstance(nested, (str, list, dict)):
            return _blocks_text(nested)
        return ""
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                t = item.get("text")
                if isinstance(t, str):
                    parts.append(t)
                else:
                    nested = item.get("content")
                    if isinstance(nested, (str, list, dict)):
                        parts.append(_blocks_text(nested))
        return "\n".join(p for p in parts if p)
    return ""


def _user_message_text(content: Any) -> str:
    """提取 user 消息的纯文本（字符串或 type=text 的块）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text")
                if isinstance(t, str):
                    parts.append(t)
        return " ".join(parts)
    return ""


def _is_correction(text: str) -> bool:
    stripped = (text or "").strip()
    if not stripped:
        return False
    lowered = stripped.lower()
    return any(lowered.startswith(prefix) for prefix in CORRECTION_PREFIXES)


# ---------------------------------------------------------------------------
# 增量读取与条目统计
# ---------------------------------------------------------------------------


def _new_ctx(assistant_seen: bool) -> Dict[str, Any]:
    return {
        "tools": {},
        "tool_calls": 0,
        "error_count": 0,
        "error_fps": [],
        "commands": [],
        "edited_files": [],
        "user_corrections": 0,
        "assistant_turns": 0,
        "assistant_seen": assistant_seen,
        "newest_ts": None,
    }


def _process_entry(entry: dict, ctx: Dict[str, Any], root: Path) -> None:
    """处理单条 transcript 条目，只累计脱敏后的结构化信号。"""
    ts = _parse_iso_ts(entry.get("timestamp"))
    if ts is not None:
        newest = ctx["newest_ts"]
        if newest is None or ts > newest:
            ctx["newest_ts"] = ts

    msg = entry.get("message")
    etype = entry.get("type")
    if not isinstance(etype, str) and isinstance(msg, dict):
        etype = msg.get("role")
    if not isinstance(etype, str):
        etype = ""
    content = msg.get("content") if isinstance(msg, dict) else entry.get("content")

    if etype == "assistant":
        ctx["assistant_turns"] += 1
        ctx["assistant_seen"] = True
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") != "tool_use":
                continue
            name = block.get("name")
            if not isinstance(name, str) or not name:
                name = "unknown"
            ctx["tool_calls"] += 1
            tools = ctx["tools"]
            tools[name] = tools.get(name, 0) + 1
            inp = block.get("input")
            if not isinstance(inp, dict):
                continue
            if name == "Bash":
                fp = command_fingerprint(inp.get("command"))
                if fp and fp not in ctx["commands"] and len(ctx["commands"]) < MAX_COMMANDS:
                    ctx["commands"].append(fp)
            elif name in ("Edit", "Write"):
                rel = _rel_file(root, inp.get("file_path"))
                if (
                    rel
                    and rel not in ctx["edited_files"]
                    and len(ctx["edited_files"]) < MAX_EDITED_FILES
                ):
                    ctx["edited_files"].append(rel)
        return

    if etype == "user":
        text_parts: List[str] = []
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "tool_result":
                    if block.get("is_error") is True:
                        ctx["error_count"] += 1
                        fp = error_fingerprint(_blocks_text(block.get("content")))
                        if (
                            fp not in ctx["error_fps"]
                            and len(ctx["error_fps"]) < MAX_ERROR_FINGERPRINTS
                        ):
                            ctx["error_fps"].append(fp)
                elif btype == "text":
                    t = block.get("text")
                    if isinstance(t, str):
                        text_parts.append(t)
            user_text = " ".join(text_parts)
        elif isinstance(content, str):
            user_text = content
        else:
            user_text = ""
        # 仅在已出现过 assistant 轮次后统计纠正（首条用户指令不算纠正）
        if user_text and ctx["assistant_seen"] and _is_correction(user_text):
            ctx["user_corrections"] += 1


def _read_new_entries(path: Path, offset: int) -> Tuple[List[dict], int, int]:
    """从 offset 起读取（至多 MAX_READ_BYTES），返回 (条目, 新 offset, 读到的字节数)。

    仅处理以 ``\\n`` 结尾的完整行；未换行的尾部（可能写到一半）不推进 offset，
    留给下一次 hook 调用。坏 JSON 行/非对象行跳过但仍推进 offset。
    若从 offset 起整块 MAX_READ_BYTES 内都没有换行（单行超过上限），直接跳过该块
    （推进 offset 到块尾），避免每次 hook 反复重读同一 2MB 而永远卡住；后续块起点
    落在该超大行中间，按坏 JSON 行跳过直到遇到下一个 ``\n`` 后自愈。
    """
    with open(path, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read(MAX_READ_BYTES)
    new_bytes = len(chunk)
    if not chunk:
        return [], offset, 0
    entries: List[dict] = []
    consumed = 0
    start = 0
    while True:
        idx = chunk.find(b"\n", start)
        if idx == -1:
            break
        line = chunk[start:idx].rstrip(b"\r")
        consumed = idx + 1
        start = idx + 1
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode("utf-8", errors="replace"))
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            entries.append(obj)
    if consumed == 0 and new_bytes == MAX_READ_BYTES:
        # 超大单行（块内无换行）：跳过整块，避免 offset 永远不前进
        return entries, offset + new_bytes, new_bytes
    return entries, offset + consumed, new_bytes


def _vcs_info(root: Path) -> Tuple[str, str]:
    """轻量读取当前分支与 HEAD（只读 .git 文件，不启动 git 子进程；失败返回空串）。"""
    try:
        gitdir = scan._git_dir(root)
        if gitdir is None:
            return "", ""
        head_file = gitdir / "HEAD"
        text = (scan._read_head_text(head_file, 512) or "").strip()
        if not text:
            return "", ""
        if text.startswith("ref:"):
            ref = text[4:].strip()
            branch = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
            sha = scan._resolve_git_ref(gitdir, ref, scan._git_common_dir(gitdir)) or ""
            return branch, sha[:MAX_HEAD_CHARS]
        return "", text[:MAX_HEAD_CHARS]
    except Exception:
        return "", ""


def _event_name(payload: dict) -> str:
    raw = payload.get("hook_event_name")
    if not isinstance(raw, str) or not raw.strip():
        raw = payload.get("event")
    name = raw.strip().lower() if isinstance(raw, str) else ""
    if "sessionend" in name or name in ("session_end", "session-end"):
        return "session_end"
    return "stop"


# ---------------------------------------------------------------------------
# 对外接口
# ---------------------------------------------------------------------------


def process_event(
    payload: dict,
    root: Optional[Any] = None,
    now: Any = None,
    config: Optional[dict] = None,
) -> Optional[dict]:
    """处理一次 Stop/SessionEnd hook 事件；任何异常静默返回 None。

    成功时追加一条记录到 ``.harness/ledger/sessions.jsonl``、原子更新
    ``.harness/state.json`` 的 offset/last_ts/turn，并返回该记录 dict。
    """
    try:
        return _process_event(payload, root, now, config)
    except Exception:
        # 失败静默：hook 入口不允许任何异常/输出影响宿主会话
        return None


def _process_event(
    payload: Any, root: Optional[Any], now: Any, config: Optional[dict]
) -> Optional[dict]:
    if not isinstance(payload, dict):
        return None
    root_path = _resolve_root(payload, root)
    if root_path is None:
        return None
    harness = root_path / HARNESS_REL
    if not harness.is_dir():
        return None  # 非 ahac 接入项目：静默

    if config is None:
        config = ledger.read_json(harness / "config.json", default={})
    if not isinstance(config, dict):
        config = {}
    observe_cfg = config.get("observe")
    if isinstance(observe_cfg, dict) and observe_cfg.get("enabled") is False:
        return None

    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id.strip():
        session_id = "unknown"
    transcript_raw = payload.get("transcript_path")
    if not isinstance(transcript_raw, str) or not transcript_raw.strip():
        return None
    transcript = Path(transcript_raw)
    if not transcript.is_file():
        return None

    now_iso = _now_iso(now)

    state_path = harness / "state.json"
    state = ledger.read_json(state_path, default={})
    if not isinstance(state, dict):
        state = {}
    sessions = state.get("sessions")
    if not isinstance(sessions, dict):
        sessions = {}
        state["sessions"] = sessions
    prev = sessions.get(session_id)
    if not isinstance(prev, dict):
        prev = {}

    try:
        offset = int(prev.get("offset") or 0)
    except (TypeError, ValueError):
        offset = 0
    if offset < 0:
        offset = 0
    try:
        file_size = transcript.stat().st_size
    except OSError:
        return None
    if offset > file_size:
        offset = 0  # 转录被截断或替换：从头重新解析

    entries, new_offset, new_bytes = _read_new_entries(transcript, offset)

    assistant_seen_prev = bool(prev.get("assistant_seen"))
    ctx = _new_ctx(assistant_seen_prev)
    for entry in entries:
        _process_entry(entry, ctx, root_path)

    prev_last_raw = prev.get("last_ts")
    prev_last_dt = _parse_iso_ts(prev_last_raw)
    newest_dt = ctx["newest_ts"]
    duration_s = 0
    if new_bytes > 0 and prev_last_dt is not None and newest_dt is not None:
        delta = int((newest_dt - prev_last_dt).total_seconds())
        duration_s = delta if delta > 0 else 0
    if newest_dt is not None:
        last_ts = newest_dt.isoformat()
    elif isinstance(prev_last_raw, str) and prev_last_raw:
        last_ts = prev_last_raw
    else:
        last_ts = now_iso

    try:
        prev_turn = int(prev.get("turn") or 0)
    except (TypeError, ValueError):
        prev_turn = 0
    turn = prev_turn + 1

    branch, head = _vcs_info(root_path)
    record: Dict[str, Any] = {
        "v": 1,
        "ts": now_iso,
        "event": _event_name(payload),
        "session_id": session_id,
        "turn": turn,
        "duration_s": duration_s,
        "tools": ctx["tools"],
        "tool_calls": ctx["tool_calls"],
        "errors": {"count": ctx["error_count"], "fingerprints": ctx["error_fps"]},
        "commands": ctx["commands"],
        "edited_files": ctx["edited_files"],
        "user_corrections": ctx["user_corrections"],
        "assistant_turns": ctx["assistant_turns"],
        "branch": branch,
        "head": head,
        "transcript": str(transcript),
    }

    ledger.append_jsonl(harness / "ledger" / "sessions.jsonl", record)
    sessions[session_id] = {
        "offset": new_offset,
        "last_ts": last_ts,
        "turn": turn,
        "assistant_seen": bool(ctx["assistant_seen"]),
    }
    ledger.write_json_atomic(state_path, state)
    return record


def _aggregated_sessions(harness: Path) -> List[Dict[str, Any]]:
    """按会话聚合 ``sessions.jsonl``（复用 metrics 口径；延迟导入避免循环依赖）。"""
    from . import metrics  # noqa: WPS433

    rows = ledger.read_jsonl(harness / "ledger" / "sessions.jsonl")
    return metrics.aggregate_sessions(rows)


def _sessions_since_evolve(
    harness: Path, state: Dict[str, Any], aggs: List[Dict[str, Any]]
) -> int:
    """以台账为准计算上次 evolve 之后的会话数（不依赖手改 state 计数器）。

    - ``state.last_evolve`` 可解析为时间：统计聚合时间严格晚于该时间的会话；
    - ``last_evolve`` 缺失/不可解析（从未 evolve）：全部聚合会话计入首次 evolve。
    """
    from . import metrics  # noqa: WPS433

    last_epoch = metrics._parse_ts_epoch(state.get("last_evolve"))
    if last_epoch is None:
        return len(aggs)
    return sum(
        1
        for agg in aggs
        if agg.get("ts_epoch") is not None and agg["ts_epoch"] > last_epoch
    )


def session_start(
    root: Optional[Any] = None,
    payload: Optional[dict] = None,
    now: Any = None,
) -> str:
    """SessionStart 可选提醒（默认关闭）：返回 ≤1 行中文提示或空串。

    仅当 ``config.reminders.enabled is True`` 且满足以下任一条件时输出：
    - 距上次 evolve 的会话数（由 ``sessions.jsonl`` 聚合、按 ``state.last_evolve``
      截断计算，不依赖手动维护的 ``state.sessions_since_evolve``）达到
      ``thresholds.evolve_every_sessions``（默认 8）；
    - 存在已应用未验证的改进（``improvements.jsonl`` 中 status 为 applied/provisional，
      按 ``applied_sessions``/``applied_session`` 旧计数或 ``applied_at`` 之后聚合会话数
      达到 ``verify_after_sessions``）或 ``state.verify_due`` 为真。
    其余情况（包括默认配置 reminders 缺失/关闭）一律返回空串。
    """
    try:
        root_path = _resolve_root(payload if isinstance(payload, dict) else {}, root)
        if root_path is None:
            return ""
        harness = root_path / HARNESS_REL
        if not harness.is_dir():
            return ""
        cfg = ledger.read_json(harness / "config.json", default={})
        if not isinstance(cfg, dict):
            return ""
        reminders = cfg.get("reminders")
        if not isinstance(reminders, dict) or reminders.get("enabled") is not True:
            return ""
        thresholds = cfg.get("thresholds")
        if not isinstance(thresholds, dict):
            thresholds = {}
        state = ledger.read_json(harness / "state.json", default={})
        if not isinstance(state, dict):
            state = {}
        aggs = _aggregated_sessions(harness)
        sessions_since = _sessions_since_evolve(harness, state, aggs)
        try:
            every = int(thresholds.get("evolve_every_sessions") or 8)
        except (TypeError, ValueError):
            every = 8
        if every <= 0:
            every = 8
        if sessions_since >= every:
            return "ahac: 距上次 evolve 已有 {} 条会话，可运行 /ahac evolve".format(
                sessions_since
            )

        try:
            verify_after = int(thresholds.get("verify_after_sessions") or 4)
        except (TypeError, ValueError):
            verify_after = 4
        if verify_after <= 0:
            verify_after = 4
        if state.get("verify_due"):
            return "ahac: 有到期待验证的改进，可运行 /ahac evolve"
        from . import metrics  # noqa: WPS433

        for row in ledger.read_jsonl(harness / "ledger" / "improvements.jsonl"):
            if not isinstance(row, dict):
                continue
            status = str(row.get("status") or "")
            if status not in ("applied", "provisional"):
                continue
            applied_at = row.get("applied_sessions")
            if not isinstance(applied_at, int) or isinstance(applied_at, bool):
                applied_at = row.get("applied_session")
            if isinstance(applied_at, int) and not isinstance(applied_at, bool):
                if sessions_since - applied_at >= verify_after:
                    return "ahac: 有到期待验证的改进，可运行 /ahac evolve"
                continue
            # 新版 apply 不写 applied_sessions/applied_session，只有 applied_at：
            # 统计 applied_at 之后聚合的会话数是否达到阈值。
            applied_epoch = metrics._parse_ts_epoch(row.get("applied_at"))
            if applied_epoch is None:
                continue
            after = sum(
                1
                for agg in aggs
                if agg.get("ts_epoch") is not None and agg["ts_epoch"] > applied_epoch
            )
            if after >= verify_after:
                return "ahac: 有到期待验证的改进，可运行 /ahac evolve"
        return ""
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# CLI: ahac hook stop|session-end|session-start
# ---------------------------------------------------------------------------


def _load_payload(event_file: Optional[str]) -> dict:
    """从 --event-file 或 stdin 读取 JSON payload；任何失败返回空 dict。"""
    try:
        if event_file:
            text = Path(event_file).read_text(encoding="utf-8")
        else:
            stream = sys.stdin
            if stream is None or stream.isatty():
                return {}
            # 二进制读取后按 UTF-8 解码，避免 Windows 管道文本模式默认本地代码页
            # （如 cp936）导致 UTF-8 JSON（含中文 cwd/transcript_path）解码失败或乱码。
            buf = getattr(stream, "buffer", None)
            if buf is not None:
                raw_bytes = buf.read()
            else:
                raw = stream.read()
                raw_bytes = raw if isinstance(raw, bytes) else raw.encode("utf-8", errors="replace")
            text = (
                raw_bytes.decode("utf-8", errors="replace")
                if isinstance(raw_bytes, bytes)
                else raw_bytes
            )
        if not text or not text.strip():
            return {}
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def run_hook_cli(args: Any) -> int:
    """CLI 入口 ``ahac hook <stop|session-end|session-start>``。"""
    event = getattr(args, "event", None) or "stop"
    event_file = getattr(args, "event_file", None)
    want_json = bool(getattr(args, "json", False))
    try:
        payload = _load_payload(event_file)
    except Exception:
        payload = {}
    root = getattr(args, "root_path", None)
    if root is None:
        try:
            root = paths.find_project_root(Path.cwd())
        except Exception:
            root = None

    if event == "session-start":
        text = session_start(root, payload)
        if want_json:
            print(json.dumps({"text": text}, ensure_ascii=False))
        elif text:
            print(text)
        return 0

    data = dict(payload)
    if not data.get("hook_event_name"):
        data["hook_event_name"] = "SessionEnd" if event == "session-end" else "Stop"
    if root is not None and not data.get("cwd"):
        data["cwd"] = str(root)
    record = process_event(data, root=root)
    if want_json and record is not None:
        print(json.dumps(record, ensure_ascii=False))
    return 0
