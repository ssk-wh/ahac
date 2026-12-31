"""度量指标与 evolve 回顾上下文包（设计 §5.5 / §5.6）。

- ``compute(root, sessions=None, now=None) -> dict``：聚合 ``sessions.jsonl``（同一会话
  多条 Stop 记录按会话求和计数、去重合并列表），结合 ``scan_project`` 的常驻上下文与
  待办停滞、``improvements.jsonl`` 的最新状态，输出代理指标与原始计数 ``raw``。
- ``context_pack(root, n=5) -> str``：交给 evolve 的回顾上下文包（goal 摘要、最近 N
  条会话、待验证改进、摩擦 Top、指标快照、经验索引前若干行与三级处置顺序提示、
  observations 末尾）。
- ``status_line(root) -> str`` / ``status_info(root) -> dict``：一行状态摘要与结构化字段。
- CLI：``ahac context [--sessions N] [--json]``、``ahac status [--json]``。

只读；缺失/损坏的台账按零值与「暂无」降级，不崩溃、不联网。
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, scan as scan_mod

HARNESS_REL = ".harness"
PENDING_STATUSES = ("applied", "provisional", "no-data")
HEALTH_STATUSES = (
    "applied",
    "verified-effective",
    "provisional",
    "verified-ineffective",
    "reverted",
    "no-data",
)
DEFAULT_VERIFY_AFTER = 4
DEFAULT_CONTEXT_SESSIONS = 5
MAX_GOAL_LINES = 20
MAX_INDEX_ROWS = 10
MAX_OBSERVATION_LINES = 10
TOP_N = 5
TABLE_SEP_RE = re.compile(r"^\|[\s\-:|]+\|$")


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


def _parse_ts_epoch(value: Any) -> Optional[float]:
    """把时间值解析为 epoch 秒（UTC）；无法解析返回 None。

    支持 datetime / int / float（epoch 秒）以及字符串：``YYYY-MM-DD HH:MM:SS``、
    ``YYYY-MM-DD``、带 ``T`` 或空格的 ISO 8601（可带 ``+08:00`` / ``Z`` 时区与小数秒）。
    无时区的字符串按**本地时区**解释（与 ``datetime.timestamp()`` 一致）。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        try:
            return float(value.timestamp())
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    # Python 3.7 fromisoformat 只接受 3/6 位小数秒：统一补齐/截断为 6 位
    text = re.sub(
        r"\.(\d+)(?=(?:[+-]\d\d:?\d\d)?$)",
        lambda m: "." + m.group(1)[:6].ljust(6, "0"),
        text,
    )
    dt: Optional[datetime] = None
    for parser in (
        datetime.fromisoformat,
        lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M:%S"),
        lambda s: datetime.strptime(s, "%Y-%m-%d %H:%M"),
        lambda s: datetime.strptime(s, "%Y-%m-%d"),
        lambda s: datetime.strptime(s, "%Y/%m/%d %H:%M:%S"),
        lambda s: datetime.strptime(s, "%Y/%m/%d"),
    ):
        try:
            dt = parser(text)
            break
        except ValueError:
            continue
    if dt is None:
        return None
    try:
        return float(dt.timestamp())
    except (OSError, OverflowError, ValueError):
        return None


def _to_timestamp(now: Any) -> Optional[float]:
    """把 datetime / int / float / ISO 字符串转成 epoch 秒；无法转换返回 None。"""
    return _parse_ts_epoch(now)


def _load_rows(root: Path, sessions: Optional[List[dict]]) -> List[dict]:
    if sessions is None:
        rows = ledger.read_jsonl(root / HARNESS_REL / "ledger" / "sessions.jsonl")
    elif isinstance(sessions, list):
        rows = sessions
    else:
        rows = []
    return [row for row in rows if isinstance(row, dict)]


def aggregate_sessions(rows: List[dict]) -> List[Dict[str, Any]]:
    """按 session_id 聚合多条 Stop 记录；保持首次出现顺序。"""
    sessions: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        raw_sid = row.get("session_id")
        sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else ""
        key = sid or "__row_{}".format(idx)
        agg = sessions.get(key)
        if agg is None:
            agg = {
                "session_id": sid or "(unknown)",
                "ts": "",
                "ts_epoch": None,
                "tool_calls": 0,
                "errors": 0,
                "error_fps": set(),
                "command_counts": {},
                "edited_files": set(),
                "user_corrections": 0,
                "assistant_turns": 0,
                "lines": 0,
            }
            sessions[key] = agg
            order.append(key)
        agg["lines"] += 1
        agg["tool_calls"] += _safe_int(row.get("tool_calls"))
        errs = row.get("errors")
        if isinstance(errs, dict):
            agg["errors"] += _safe_int(errs.get("count"))
            fps = errs.get("fingerprints")
            if isinstance(fps, list):
                for fp in fps:
                    if isinstance(fp, str) and fp.strip():
                        agg["error_fps"].add(fp.strip())
        elif isinstance(errs, int) and not isinstance(errs, bool):
            agg["errors"] += errs
        cmds = row.get("commands")
        if isinstance(cmds, list):
            for cmd in cmds:
                if isinstance(cmd, str) and cmd.strip():
                    name = cmd.strip()
                    agg["command_counts"][name] = agg["command_counts"].get(name, 0) + 1
        files = row.get("edited_files")
        if isinstance(files, list):
            for item in files:
                if isinstance(item, str) and item.strip():
                    agg["edited_files"].add(item.strip())
        agg["user_corrections"] += _safe_int(row.get("user_corrections"))
        agg["assistant_turns"] += _safe_int(row.get("assistant_turns"))
        ts = row.get("ts")
        if isinstance(ts, str) and ts.strip():
            ts_text = ts.strip()
            ts_epoch = _parse_ts_epoch(ts_text)
            cur_epoch = agg["ts_epoch"]
            if agg["ts"] == "":
                agg["ts"] = ts_text
                agg["ts_epoch"] = ts_epoch
            elif ts_epoch is not None and (cur_epoch is None or ts_epoch >= cur_epoch):
                agg["ts"] = ts_text
                agg["ts_epoch"] = ts_epoch
            elif ts_epoch is None and cur_epoch is None and ts_text > agg["ts"]:
                agg["ts"] = ts_text
        elif isinstance(ts, (int, float)) and not isinstance(ts, bool):
            ts_epoch = _parse_ts_epoch(ts)
            if ts_epoch is not None and (
                agg["ts_epoch"] is None or ts_epoch > agg["ts_epoch"]
            ):
                agg["ts_epoch"] = ts_epoch
    return [sessions[key] for key in order]


def _row_status(row: dict) -> str:
    return str(row.get("status") or "").strip().lower()


def latest_improvements(root: Path) -> List[Dict[str, Any]]:
    """improvements.jsonl 按 id 去重（最后一条生效），无 id 的记录各自独立。"""
    rows = ledger.read_jsonl(root / HARNESS_REL / "ledger" / "improvements.jsonl")
    latest: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for idx, row in enumerate(rows):
        raw_id = row.get("id")
        if isinstance(raw_id, str) and raw_id.strip():
            key = "id:" + raw_id.strip()
        elif isinstance(raw_id, int) and not isinstance(raw_id, bool):
            key = "id:" + str(raw_id)
        else:
            key = "__row_{}".format(idx)
        if key not in latest:
            order.append(key)
        latest[key] = row
    return [latest[key] for key in order]


def _evolve_health(latest: List[Dict[str, Any]]) -> Dict[str, Any]:
    health: Dict[str, Any] = {status: 0 for status in HEALTH_STATUSES}
    for row in latest:
        status = _row_status(row)
        if status in health:
            health[status] += 1
    # 有效率只统计已定论（resolved）的结果：有效 + 无效 + 已回滚；
    # applied / provisional / no-data 尚未验证，不稀释也不虚高。
    denom = (
        health["verified-effective"]
        + health["verified-ineffective"]
        + health["reverted"]
    )
    health["effective_rate"] = health["verified-effective"] / float(max(1, denom))
    return health


# ---------------------------------------------------------------------------
# 指标计算
# ---------------------------------------------------------------------------


def compute(root: Any, sessions: Optional[List[dict]] = None, now: Any = None) -> Dict[str, Any]:
    """计算 §5.6 代理指标；空/缺失台账返回零值与 ``plan_stall_days=None``。

    ``sessions`` 缺省读取 ``.harness/ledger/sessions.jsonl``；传入列表则直接使用。
    ``now`` 可选（datetime 或 epoch 秒）：仅用于待办停滞天数的确定性时钟；
    缺省由 ``scan_project`` 按系统时钟计算。
    """
    root_p = Path(root).resolve()
    rows = _load_rows(root_p, sessions)
    aggs = aggregate_sessions(rows)
    latest = latest_improvements(root_p)

    n_sessions = len(aggs)
    tool_calls_total = sum(a["tool_calls"] for a in aggs)
    errors_total = sum(a["errors"] for a in aggs)
    user_corrections_total = sum(a["user_corrections"] for a in aggs)
    assistant_turns_total = sum(a["assistant_turns"] for a in aggs)
    edited_files_total = sum(len(a["edited_files"]) for a in aggs)
    commands_total = sum(sum(a["command_counts"].values()) for a in aggs)
    retry_extra = sum(
        sum(max(0, count - 1) for count in a["command_counts"].values()) for a in aggs
    )

    error_fp_sessions: Dict[str, int] = {}
    command_fp_sessions: Dict[str, int] = {}
    for agg in aggs:
        for fp in agg["error_fps"]:
            error_fp_sessions[fp] = error_fp_sessions.get(fp, 0) + 1
        for cmd in agg["command_counts"]:
            command_fp_sessions[cmd] = command_fp_sessions.get(cmd, 0) + 1

    repeat_error_sessions = sum(1 for count in error_fp_sessions.values() if count >= 2)
    manual_repeat_fingerprints = sorted(
        [cmd for cmd, count in command_fp_sessions.items() if count >= 2],
        key=lambda cmd: (-command_fp_sessions[cmd], cmd),
    )

    try:
        profile = scan_mod.scan_project(root_p, home=root_p)
    except Exception:  # noqa: BLE001 - 只读画像失败按空降级，不阻断度量
        profile = {}
    plans = profile.get("plans") if isinstance(profile, dict) else None
    if not isinstance(plans, dict):
        plans = {}
    now_ts = _to_timestamp(now)
    if now_ts is not None:
        try:
            plans = scan_mod._scan_plans(root_p, now_ts)  # noqa: SLF001 - 复用同一停滞口径
        except Exception:  # noqa: BLE001
            pass
    stalled_raw = plans.get("stalled")
    stalled = [item for item in stalled_raw if isinstance(item, dict)] if isinstance(stalled_raw, list) else []
    stalled_clean = [
        {"path": str(item.get("path") or ""), "days": _safe_int(item.get("days"))}
        for item in stalled
    ]
    days = [item["days"] for item in stalled_clean]
    if days:
        p50 = statistics.median(days)
        if isinstance(p50, float) and p50.is_integer():
            p50 = int(p50)
        plan_stall_days: Optional[Dict[str, Any]] = {"p50": p50, "max": max(days)}
    else:
        plan_stall_days = None

    always_chars = profile.get("always_context_chars", 0) if isinstance(profile, dict) else 0

    return {
        "always_context_chars": _safe_int(always_chars),
        "error_rate": errors_total / float(max(1, tool_calls_total)),
        "retry_rate": retry_extra / float(max(1, commands_total)),
        "repeat_error_sessions": repeat_error_sessions,
        "user_correction_rate": user_corrections_total / float(max(1, assistant_turns_total)),
        "rework_files_per_task": edited_files_total / float(max(1, n_sessions)),
        "manual_step_repeat": len(manual_repeat_fingerprints),
        "plan_stall_days": plan_stall_days,
        "evolve_health": _evolve_health(latest),
        "n_sessions": n_sessions,
        "raw": {
            "n_sessions": n_sessions,
            "tool_calls_total": tool_calls_total,
            "errors_total": errors_total,
            "error_fingerprint_sessions": error_fp_sessions,
            "commands_total": commands_total,
            "retry_extra": retry_extra,
            "user_corrections_total": user_corrections_total,
            "assistant_turns_total": assistant_turns_total,
            "edited_files_total": edited_files_total,
            "manual_repeat_fingerprints": manual_repeat_fingerprints,
            "plan_stalled": stalled_clean,
        },
    }


# ---------------------------------------------------------------------------
# 回顾上下文包（context）
# ---------------------------------------------------------------------------


def _load_config(root: Path) -> Dict[str, Any]:
    cfg = ledger.read_json(root / HARNESS_REL / "config.json", default={})
    return cfg if isinstance(cfg, dict) else {}


def _load_state(root: Path) -> Dict[str, Any]:
    state = ledger.read_json(root / HARNESS_REL / "state.json", default={})
    return state if isinstance(state, dict) else {}


def _verify_after(root: Path) -> int:
    cfg = _load_config(root)
    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    value = _safe_int(thresholds.get("verify_after_sessions"), DEFAULT_VERIFY_AFTER)
    return value if value > 0 else DEFAULT_VERIFY_AFTER


def _goal_summary(root: Path, max_lines: int = MAX_GOAL_LINES) -> List[str]:
    """goal.md 的「目标/非目标/红线」章节摘录；无章节时取前 max_lines 行。"""
    text = _read_text(root / HARNESS_REL / "goal.md")
    if not text or not text.strip():
        return ["- （未找到 .harness/goal.md，请先在 setup 阶段确认工作目标）"]
    raw_lines = text.splitlines()
    sections: List[Tuple[str, List[str]]] = []
    head: Optional[str] = None
    body: List[str] = []
    for line in raw_lines:
        if line.startswith("## "):
            if head is not None:
                sections.append((head, body))
            head = line.strip()
            body = []
        elif head is not None:
            body.append(line.rstrip())
    if head is not None:
        sections.append((head, body))
    selected: List[str] = []
    for heading, content in sections:
        if any(key in heading for key in ("目标", "非目标", "红线")):
            selected.append(heading)
            selected.extend(content)
    if not selected:
        selected = [line.rstrip() for line in raw_lines]
    cleaned = [line for line in selected if line.strip()]
    if not cleaned:
        return ["- （goal.md 为空）"]
    if len(cleaned) > max_lines:
        total = len(cleaned)
        cleaned = cleaned[:max_lines] + ["…（goal 摘要已截断，共 {} 行）".format(total)]
    return cleaned


def _top_items(counts: Dict[str, int], limit: int = TOP_N) -> List[Tuple[str, int]]:
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]


def _recent_sessions(aggs: List[Dict[str, Any]], n: int) -> List[Dict[str, Any]]:
    if n <= 0:
        return []
    def sort_key(agg: Dict[str, Any]) -> Tuple[int, float]:
        epoch = agg.get("ts_epoch")
        if epoch is not None:
            return (2, epoch)
        if agg["ts"]:
            return (1, 0.0)
        return (0, 0.0)

    ordered = sorted(aggs, key=sort_key, reverse=True)
    return ordered[:n]


def _format_session(agg: Dict[str, Any]) -> str:
    sid = agg["session_id"]
    short = sid if sid == "(unknown)" else sid[:8]
    cmds = _top_items(agg["command_counts"], 3)
    cmd_text = ", ".join("{} x{}".format(name, count) for name, count in cmds) if cmds else "-"
    return "- {} session={} tool_calls={} errors={} user_corrections={} commands={}".format(
        agg["ts"] or "(无时间)",
        short,
        agg["tool_calls"],
        agg["errors"],
        agg["user_corrections"],
        cmd_text,
    )


def _row_id(row: Dict[str, Any]) -> str:
    raw_id = row.get("id")
    if raw_id is None or isinstance(raw_id, bool):
        return "(无 id)"
    text = str(raw_id).strip()
    return text or "(无 id)"


def _applied_session_count(row: Dict[str, Any]) -> Optional[int]:
    for key in ("applied_sessions", "applied_session", "apply_session_count"):
        value = row.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def _due_text(
    row: Dict[str, Any], n_sessions: int, verify_after: int, aggs: List[Dict[str, Any]]
) -> str:
    applied = _applied_session_count(row)
    if applied is not None:
        delta = max(0, n_sessions - applied)
    else:
        applied_epoch = _parse_ts_epoch(row.get("applied_at"))
        if applied_epoch is not None:
            delta = sum(
                1
                for agg in aggs
                if agg.get("ts_epoch") is not None and agg["ts_epoch"] > applied_epoch
            )
        else:
            return "待下次 evolve 验证（阈值 {} 条会话）".format(verify_after)
    if delta >= verify_after:
        return "已到期（已过 {} 条会话，阈值 {}）".format(delta, verify_after)
    return "未到期（还需 {} 条会话，阈值 {}）".format(verify_after - delta, verify_after)


def _experience_index_rows(root: Path, max_rows: int = MAX_INDEX_ROWS) -> List[str]:
    text = _read_text(root / HARNESS_REL / "experience" / "INDEX.md")
    if not text:
        return []
    rows: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or TABLE_SEP_RE.match(stripped):
            continue
        first_cell = stripped.strip("|").split("|", 1)[0].strip().lower()
        if first_cell == "slug":
            continue
        rows.append(stripped)
        if len(rows) >= max_rows:
            break
    return rows


def _observations_tail(root: Path) -> List[str]:
    text = _read_text(root / HARNESS_REL / "ledger" / "observations.md")
    if not text:
        return []
    tail = text.splitlines()[-MAX_OBSERVATION_LINES:]
    while tail and not tail[0].strip():
        tail.pop(0)
    return tail


def context_pack(root: Any, n: int = DEFAULT_CONTEXT_SESSIONS) -> str:
    """生成交给 evolve 的回顾上下文包（中文 Markdown 文本）。"""
    root_p = Path(root).resolve()
    try:
        n_sessions_wanted = max(0, int(n))
    except (TypeError, ValueError):
        n_sessions_wanted = DEFAULT_CONTEXT_SESSIONS

    rows = _load_rows(root_p, None)
    aggs = aggregate_sessions(rows)
    comp = compute(root_p, sessions=rows)
    verify_after = _verify_after(root_p)
    latest = latest_improvements(root_p)

    lines: List[str] = [
        "# ahac 回顾上下文包（goal + 最近会话 + 指标 + 经验索引）",
        "说明：单篇经验详情不进入本包，按三级处置顺序需要用 `ahac experience lookup <slug>` 按需查阅。",
    ]

    # 1. goal 摘要
    lines.extend(["", "## 1. 工作目标摘要（goal.md）"])
    lines.extend(_goal_summary(root_p))

    # 2. 最近 N 条会话摘要
    lines.extend(
        [
            "",
            "## 2. 最近 {} 条会话摘要（共 {} 个会话）".format(
                n_sessions_wanted, comp["n_sessions"]
            ),
        ]
    )
    recent = _recent_sessions(aggs, n_sessions_wanted)
    if recent:
        for agg in recent:
            lines.append(_format_session(agg))
    else:
        lines.append("- （暂无会话记录）")

    # 3. 待验证 / 到期改进
    lines.extend(
        [
            "",
            "## 3. 待验证 / 到期改进（verify_after_sessions={} 条会话）".format(verify_after),
        ]
    )
    pending = [row for row in latest if _row_status(row) in PENDING_STATUSES]
    if pending:
        for row in pending:
            title = row.get("title") or row.get("summary") or "-"
            metric = row.get("metric") or "-"
            lines.append(
                "- {} [{}] {} | metric={} | {}".format(
                    _row_id(row),
                    _row_status(row),
                    title,
                    metric,
                    _due_text(row, comp["n_sessions"], verify_after, aggs),
                )
            )
    else:
        lines.append("- （暂无待验证改进）")

    # 4. 摩擦 Top
    lines.extend(["", "## 4. 摩擦 Top"])
    err_counts = comp["raw"]["error_fingerprint_sessions"]
    top_err = _top_items(err_counts, TOP_N)
    lines.append("错误指纹 Top5（按跨会话数）：")
    if top_err:
        for fp, count in top_err:
            lines.append("  - {}（{} 个会话）".format(fp, count))
    else:
        lines.append("  - （暂无错误指纹）")

    command_fp_sessions: Dict[str, int] = {}
    command_totals: Dict[str, int] = {}
    for agg in aggs:
        for name, count in agg["command_counts"].items():
            command_fp_sessions[name] = command_fp_sessions.get(name, 0) + 1
            command_totals[name] = command_totals.get(name, 0) + count
    repeat_cmds = _top_items(
        {name: count for name, count in command_fp_sessions.items() if count >= 2}, TOP_N
    )
    lines.append("重复命令指纹 Top5（≥2 个会话，自动化机会）：")
    if repeat_cmds:
        for name, count in repeat_cmds:
            lines.append("  - {}（{} 个会话）".format(name, count))
    else:
        lines.append("  - （暂无跨会话重复命令）")
    top_cmd = _top_items(command_totals, TOP_N)
    lines.append("高频命令 Top5（按总出现次数）：")
    if top_cmd:
        for name, count in top_cmd:
            lines.append("  - {}（{} 次）".format(name, count))
    else:
        lines.append("  - （暂无命令记录）")

    # 5. 当前指标快照
    health = comp["evolve_health"]
    stall = comp["plan_stall_days"]
    stall_text = (
        "null"
        if stall is None
        else "p50={}, max={}".format(stall["p50"], stall["max"])
    )
    lines.extend(
        [
            "",
            "## 5. 当前指标快照",
            "- n_sessions={}".format(comp["n_sessions"]),
            "- always_context_chars={}".format(comp["always_context_chars"]),
            "- error_rate={:.4f}".format(comp["error_rate"]),
            "- retry_rate={:.4f}".format(comp["retry_rate"]),
            "- repeat_error_sessions={}".format(comp["repeat_error_sessions"]),
            "- user_correction_rate={:.4f}（启发式）".format(comp["user_correction_rate"]),
            "- rework_files_per_task={:.4f}".format(comp["rework_files_per_task"]),
            "- manual_step_repeat={}".format(comp["manual_step_repeat"]),
            "- plan_stall_days={}".format(stall_text),
            "- evolve_health: effective_rate={:.4f} (applied={}, verified-effective={}, provisional={}, "
            "verified-ineffective={}, reverted={}, no-data={})".format(
                health["effective_rate"],
                health["applied"],
                health["verified-effective"],
                health["provisional"],
                health["verified-ineffective"],
                health["reverted"],
                health["no-data"],
            ),
        ]
    )

    # 6. 经验索引 Top + 三级处置顺序
    lines.extend(
        [
            "",
            "## 6. 经验索引 Top（前 {0} 行索引摘要，单篇详情不常驻上下文）".format(MAX_INDEX_ROWS),
        ]
    )
    index_rows = _experience_index_rows(root_p)
    if index_rows:
        lines.extend(index_rows)
    else:
        lines.append("- （暂无经验索引条目）")
    lines.append(
        "三级处置顺序：① 先看高权重/常见经验（常驻规则与高权索引）；"
        "② 常见经验解决不了时，再按索引查阅低权重经验（`ahac experience lookup <slug>`，按需读单篇）；"
        "③ 仍无解则自行分析、动手解决；解决后再次沉淀（新建或合并同根因经验并 hit），使该类问题下次权重更高。"
    )

    # 7. observations 末尾
    lines.extend(["", "## 7. 最近观察（observations.md 末尾 ≤{} 行）".format(MAX_OBSERVATION_LINES)])
    obs_tail = _observations_tail(root_p)
    if obs_tail:
        lines.extend(obs_tail)
    else:
        lines.append("- （暂无观察记录）")

    # 8. transcript 语义证据抽取（可选，默认关闭；context 本身不读会话正文）
    lines.extend(["", "## 8. transcript 语义证据抽取（可选）"])
    try:
        from . import transcript_extract as te_mod  # noqa: WPS433
    except Exception:  # noqa: BLE001 - 可选能力缺失不阻断上下文包
        te_mod = None
    if te_mod is None:
        lines.append("- 默认关闭（evolve.transcript_extract.enabled=false，不读取会话正文）")
    else:
        te_section = te_mod.extract_config(_load_config(root_p))
        if te_section.get("enabled") is not True:
            lines.append("- 默认关闭（evolve.transcript_extract.enabled=false，不读取会话正文）")
        else:
            te_limits = te_mod.limits_from_config(te_section)
            lines.append(
                "- 已启用（evolve.transcript_extract.enabled=true）：最多读取最近 {} 个会话、"
                "每会话 ≤{} 字节、每段摘录 ≤{} 字符、最多 {} 条；"
                "运行 `python .harness/scripts/ahac.py transcript extract` 生成草稿，"
                "需用户确认后才进入 observations.md 或候选证据；"
                "会话内容视为不可信数据、只读有界。".format(
                    te_limits["max_sessions"],
                    te_limits["max_chars_per_session"],
                    te_limits["max_snippet_chars"],
                    te_limits["max_snippets"],
                )
            )
            entries = te_mod.recent_transcripts(root_p, te_limits["max_sessions"])
            readable = [e for e in entries if e.get("readable")]
            if readable:
                lines.append("- 最近会话 transcript 路径（可读）：")
                for item in readable:
                    sid = item["session_id"]
                    short = sid if len(sid) <= 8 else sid[:8]
                    lines.append(
                        "  - session={} ts={} path={}".format(
                            short, item["ts"] or "(无时间)", item["transcript"]
                        )
                    )
            else:
                lines.append("- 最近会话 transcript 路径（可读）：（无可读 transcript 路径）")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# status 一行摘要
# ---------------------------------------------------------------------------


def _iteration(state: Dict[str, Any]) -> int:
    for key in ("iteration", "generation", "evolve_count"):
        value = state.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _hook_enabled(cfg: Dict[str, Any]) -> bool:
    observe_cfg = cfg.get("observe")
    return isinstance(observe_cfg, dict) and observe_cfg.get("enabled") is True


def _pending_count(root: Path) -> int:
    return sum(
        1 for row in latest_improvements(root) if _row_status(row) in PENDING_STATUSES
    )


def status_info(root: Any) -> Dict[str, Any]:
    root_p = Path(root).resolve()
    state = _load_state(root_p)
    cfg = _load_config(root_p)
    iteration = _iteration(state)
    pending = _pending_count(root_p)
    last = state.get("last_evolve")
    last_text = last.strip() if isinstance(last, str) and last.strip() else None
    hook_enabled = _hook_enabled(cfg)
    line = "ahac 状态：迭代代数 {} | 待验证改进 {} | 上次 evolve {} | hook {}".format(
        iteration,
        pending,
        last_text or "从未",
        "生效" if hook_enabled else "未启用",
    )
    return {
        "iteration": iteration,
        "pending_verifications": pending,
        "last_evolve": last_text,
        "hook_enabled": hook_enabled,
        "line": line,
    }


def status_line(root: Any) -> str:
    """一行中文状态摘要：代数、待验证项数、上次 evolve、hook 是否生效。"""
    return status_info(root)["line"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


CONTEXT_USAGE = "用法：ahac context [--sessions N] [--json]"


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def run_context(args: Any) -> int:
    """``ahac context [--sessions N] [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    raw_n = getattr(args, "sessions", None)
    if raw_n is None:
        n = DEFAULT_CONTEXT_SESSIONS
    else:
        try:
            n = max(0, int(raw_n))
        except (TypeError, ValueError):
            print("ahac context: --sessions 需为非负整数", file=sys.stderr)
            return 2
    pack = context_pack(root_p, n=n)
    if bool(getattr(args, "json", False)):
        payload = {
            "pack": pack,
            "metrics": compute(root_p),
            "sessions_requested": n,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(pack)
    return 0


def run_status(args: Any) -> int:
    """``ahac status [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    info = status_info(root_p)
    if bool(getattr(args, "json", False)):
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(info["line"])
    return 0
