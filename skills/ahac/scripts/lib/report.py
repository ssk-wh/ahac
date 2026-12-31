"""迭代报告（设计 §5.6 / §5.11）：只读生成中文 Markdown 报告。

- ``build(root, now=None, label_fixture=False) -> str``：聚合指标（基线 vs 最新）、
  改进价值分表（含 provisional/stale 与复检建议）、经验净价值 Top（仅 INDEX 摘要，
  不含详情正文）、常驻上下文体积与预算、摩擦 Top / 待办停滞 / 迭代健康度、
  harness ROI（只报事实、不编造工时节省）、下一步建议与健康检查（ahac lint，
  只读复用确定性体检结果、展示汇总与 Top 问题）。
- ``write(root, path) -> Path``：把报告写入 Markdown 文件。
- CLI：``ahac report [--out FILE] [--json]``。

只读：不追加任何台账记录（周期复检建议以 ``value.recheck(dry_run=True)`` 计算）；
缺失/损坏数据按零值或「暂无」降级，不崩溃、不联网。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, lint as lint_mod, metrics, value as value_mod

HARNESS_REL = ".harness"
STATE_REL = ".harness/state.json"
CONFIG_REL = ".harness/config.json"
SESSIONS_REL = ".harness/ledger/sessions.jsonl"
IMPROVEMENTS_REL = ".harness/ledger/improvements.jsonl"
INDEX_REL = ".harness/experience/INDEX.md"

DEFAULT_CONTEXT_BUDGET = 8000
DEFAULT_PROMOTE = 3.0
TOP_N = 5
MAX_EXPERIENCE_ROWS = 10
MAX_LINT_ISSUES = 10

INTEGER_METRICS = frozenset(
    {"always_context_chars", "repeat_error_sessions", "manual_step_repeat"}
)
RATE_METRICS = frozenset(
    {"error_rate", "retry_rate", "user_correction_rate", "rework_files_per_task"}
)
METRIC_ROWS = (
    "always_context_chars",
    "error_rate",
    "retry_rate",
    "repeat_error_sessions",
    "user_correction_rate",
    "rework_files_per_task",
    "manual_step_repeat",
    "plan_stall_days",
    "evolve_health",
)
ROI_METRICS = (
    "repeat_error_sessions",
    "error_rate",
    "retry_rate",
    "user_correction_rate",
    "manual_step_repeat",
    "always_context_chars",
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


def _safe_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        return float(value)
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


def _cell(value: Any) -> str:
    text = " ".join(str(value if value is not None else "").split())
    return text.replace("|", "\\|")


def _status(row: dict) -> str:
    return str(row.get("status") or "").strip().lower()


def _imp_id(row: dict) -> str:
    raw = row.get("id")
    if raw is None or isinstance(raw, bool):
        return ""
    return str(raw).strip()


def _id_label(row: dict) -> str:
    return _imp_id(row) or "(无 id)"


def _is_no_data(row: dict) -> bool:
    if _status(row) == "no-data":
        return True
    return str(row.get("verdict") or "").strip().lower() == "no-data"


def _has_score_fields(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    for key in ("benefit", "cost", "value", "confidence", "verdict"):
        if key in row and row.get(key) is not None:
            return True
    return False


def _score_value(source: Any, key: str) -> Optional[float]:
    if not isinstance(source, dict) or key not in source:
        return None
    raw = source.get(key)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _first_text(sources: List[Any], keys: Tuple[str, ...]) -> str:
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in keys:
            raw = source.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    return ""


def _improvement_history(root: Path) -> Dict[str, List[Dict[str, Any]]]:
    """按 id 收集 improvements.jsonl 全部历史记录（用于回滚等精简记录的前溯）。"""
    history: Dict[str, List[Dict[str, Any]]] = {}
    for row in ledger.read_jsonl(root / IMPROVEMENTS_REL):
        imp_id = _imp_id(row)
        if imp_id:
            history.setdefault(imp_id, []).append(row)
    return history


def _lookback_score(
    history: Dict[str, List[Dict[str, Any]]], imp_id: str
) -> Optional[Dict[str, Any]]:
    if not imp_id:
        return None
    for rec in reversed(history.get(imp_id) or []):
        if _has_score_fields(rec):
            return rec
    return None


def _lookback_text(
    history: Dict[str, List[Dict[str, Any]]], imp_id: str, keys: Tuple[str, ...]
) -> str:
    if not imp_id:
        return ""
    for rec in reversed(history.get(imp_id) or []):
        for key in keys:
            raw = rec.get(key)
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    return ""


def _build_value_rows(
    root: Path, latest: List[dict], vals: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """以最新改进记录为全集，合并价值分（覆盖 no-data / reverted 等全部状态）。"""
    score_by_id: Dict[str, Dict[str, Any]] = {}
    no_id_scores: List[Dict[str, Any]] = []
    for item in vals.get("improvements") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("id") or "").strip()
        if key:
            score_by_id[key] = item
        else:
            no_id_scores.append(item)

    history = _improvement_history(root)
    no_id_idx = 0
    rows: List[Dict[str, Any]] = []
    for row in latest:
        imp_id = _imp_id(row)
        score_source: Optional[Dict[str, Any]] = None
        # no-data/reverted 记录在 value.list_values 中也会被重算（含全状态列表），
        # 但报告口径保持：优先用记录自带/回滚前溯的验证分数，不用当前重算覆盖。
        if imp_id:
            if _status(row) not in ("no-data", "reverted"):
                score_source = score_by_id.get(imp_id)
        elif no_id_idx < len(no_id_scores):
            # 仅无 id 记录才按顺序消费 no_id_scores；有 id 的 no-data/reverted
            # 走下方自带分数 / 回滚前溯逻辑，避免错配无关分数。
            score_source = no_id_scores[no_id_idx]
            no_id_idx += 1
        lookback_score = _lookback_score(history, imp_id)
        if score_source is None:
            # 非 LIST_STATUSES 记录（no-data 自带 verify 写入分数；reverted 等前溯）
            score_source = row if _has_score_fields(row) else lookback_score

        title = _first_text([row, score_source, lookback_score], ("title", "summary"))
        if not title:
            title = _lookback_text(history, imp_id, ("title", "summary"))
        metric = _first_text([row, score_source, lookback_score], ("metric",))
        if not metric:
            metric = _lookback_text(history, imp_id, ("metric",))
        confidence = _first_text([row, score_source, lookback_score], ("confidence",))
        verdict = _first_text([row, score_source, lookback_score], ("verdict",))
        rows.append(
            {
                "id": imp_id or "(无 id)",
                "title": title or "-",
                "status": _status(row) or "-",
                "metric": metric or "-",
                "benefit": _score_value(score_source, "benefit"),
                "cost": _score_value(score_source, "cost"),
                "value": _score_value(score_source, "value"),
                "confidence": confidence or "—",
                "verdict": verdict or "—",
            }
        )

    rows.sort(
        key=lambda item: (
            1 if item["value"] is None else 0,
            -(item["value"] or 0.0),
            item["id"],
        )
    )
    return rows


def _norm_now(now: Any) -> datetime:
    """把 now（datetime / epoch / ISO 字符串 / None）规整为 naive 本地 datetime。"""
    if isinstance(now, datetime):
        dt = now
    else:
        epoch = metrics._parse_ts_epoch(now)  # noqa: SLF001 - 复用统一时间解析
        if epoch is not None:
            try:
                dt = datetime.fromtimestamp(epoch)
            except (OSError, OverflowError, ValueError):
                dt = datetime.now()
        else:
            dt = datetime.now()
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.replace(microsecond=0)


def _load_state(root: Path) -> Dict[str, Any]:
    state = ledger.read_json(root / STATE_REL, default={})
    return state if isinstance(state, dict) else {}


def _baseline(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for key in ("baseline_metrics", "baseline"):
        raw = state.get(key)
        if isinstance(raw, dict) and raw:
            return raw
    return None


def _iteration(state: Dict[str, Any]) -> int:
    for key in ("iteration", "generation", "evolve_count"):
        raw = state.get(key)
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
    return 0


def _context_limit(root: Path) -> int:
    cfg = ledger.read_json(root / CONFIG_REL, default={})
    cfg = cfg if isinstance(cfg, dict) else {}
    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    value_cfg = thresholds.get("value") if isinstance(thresholds.get("value"), dict) else {}
    budgets: Dict[str, Any] = {}
    if isinstance(value_cfg.get("budgets"), dict):
        budgets = value_cfg["budgets"]
    elif isinstance(cfg.get("budgets"), dict):
        budgets = cfg["budgets"]
    limit = _safe_int(budgets.get("context_chars"), DEFAULT_CONTEXT_BUDGET)
    return limit if limit > 0 else DEFAULT_CONTEXT_BUDGET


def _promote_threshold(root: Path) -> float:
    cfg = ledger.read_json(root / CONFIG_REL, default={})
    cfg = cfg if isinstance(cfg, dict) else {}
    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    promote = _safe_float(thresholds.get("experience_promote"), DEFAULT_PROMOTE)
    return promote if promote > 0 else DEFAULT_PROMOTE


def _dir_stats(path: Path) -> Tuple[int, int]:
    """递归统计目录下普通文件总字节数与文件数；缺失返回 (0, 0)。"""
    total = 0
    files = 0
    path = Path(path)
    if not path.is_dir():
        return (0, 0)
    try:
        candidates = list(path.rglob("*"))
    except OSError:
        return (0, 0)
    for item in candidates:
        try:
            if item.is_file():
                total += item.stat().st_size
                files += 1
        except OSError:
            continue
    return (total, files)


def _index_summaries(root: Path) -> Dict[str, Dict[str, str]]:
    """解析 experience/INDEX.md，仅取每行 slug 与 ≤1 行摘要（不读单篇详情）。"""
    text = _read_text(root / INDEX_REL) or ""
    out: Dict[str, Dict[str, str]] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or metrics.TABLE_SEP_RE.match(stripped):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 6:
            continue
        slug = cells[0]
        if not slug or slug.lower() == "slug":
            continue
        out[slug] = {"title": cells[1], "summary": cells[5]}
    return out


def _command_friction(root: Path) -> Tuple[List[Tuple[str, int]], List[Tuple[str, int]]]:
    rows = ledger.read_jsonl(root / SESSIONS_REL)
    aggs = metrics.aggregate_sessions(rows)
    fp_sessions: Dict[str, int] = {}
    totals: Dict[str, int] = {}
    for agg in aggs:
        for name, count in agg["command_counts"].items():
            fp_sessions[name] = fp_sessions.get(name, 0) + 1
            totals[name] = totals.get(name, 0) + count
    repeat = sorted(
        ((name, count) for name, count in fp_sessions.items() if count >= 2),
        key=lambda kv: (-kv[1], kv[0]),
    )[:TOP_N]
    top = sorted(totals.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_N]
    return repeat, top


# ---------------------------------------------------------------------------
# 指标格式化
# ---------------------------------------------------------------------------


def _fmt_health(health: Any) -> str:
    if not isinstance(health, dict):
        return "—"
    return (
        "effective_rate={:.4f} (applied={}, verified-effective={}, provisional={}, "
        "verified-ineffective={}, reverted={}, no-data={})".format(
            _safe_float(health.get("effective_rate"), 0.0),
            _safe_int(health.get("applied")),
            _safe_int(health.get("verified-effective")),
            _safe_int(health.get("provisional")),
            _safe_int(health.get("verified-ineffective")),
            _safe_int(health.get("reverted")),
            _safe_int(health.get("no-data")),
        )
    )


def _fmt_rate_health(health: Any) -> str:
    if not isinstance(health, dict) or "effective_rate" not in health:
        return "—"
    return "{:.4f}".format(_safe_float(health.get("effective_rate")))


def _fmt_metric_value(name: str, raw: Any) -> str:
    if raw is None:
        return "—"
    if name == "evolve_health" and isinstance(raw, dict):
        return _fmt_health(raw)
    if name == "plan_stall_days" and isinstance(raw, dict):
        if "p50" in raw:
            return "p50={}, max={}".format(raw.get("p50"), raw.get("max"))
        return "—"
    if name in INTEGER_METRICS:
        return str(_safe_int(raw))
    if name in RATE_METRICS:
        return "{:.4f}".format(_safe_float(raw))
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return str(raw)
    return str(raw)


def _scalar(name: str, raw: Any) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    if name == "evolve_health":
        if isinstance(raw, dict):
            if "effective_rate" not in raw:
                return None
            return _safe_float(raw.get("effective_rate"))
        return None
    if name == "plan_stall_days" and isinstance(raw, dict):
        if "p50" not in raw:
            return None
        raw = raw.get("p50")
    if isinstance(raw, (int, float)):
        return float(raw)
    return None


def _fmt_delta(name: str, delta: float) -> str:
    if name in INTEGER_METRICS:
        return "{:+d}".format(int(round(delta)))
    if name in RATE_METRICS or name == "evolve_health":
        return "{:+.4f}".format(delta)
    if float(delta).is_integer():
        return "{:+d}".format(int(round(delta)))
    return "{:+.4f}".format(delta)


def _fmt_change(name: str, base_raw: Any, cur_raw: Any) -> str:
    base = _scalar(name, base_raw)
    cur = _scalar(name, cur_raw)
    if base is None or cur is None:
        return "—"
    return _fmt_delta(name, cur - base)


def _raw_text(name: str, comp: Dict[str, Any]) -> str:
    raw = comp.get("raw") if isinstance(comp.get("raw"), dict) else {}
    n_sessions = _safe_int(comp.get("n_sessions"))
    if name == "always_context_chars":
        return "指令文件字符数合计（确定性）"
    if name == "error_rate":
        return "errors_total={} / tool_calls_total={}（n={} 会话）".format(
            _safe_int(raw.get("errors_total")),
            _safe_int(raw.get("tool_calls_total")),
            n_sessions,
        )
    if name == "retry_rate":
        return "retry_extra={} / commands_total={}".format(
            _safe_int(raw.get("retry_extra")), _safe_int(raw.get("commands_total"))
        )
    if name == "repeat_error_sessions":
        fp = raw.get("error_fingerprint_sessions")
        repeated = (
            sum(1 for count in fp.values() if _safe_int(count) >= 2)
            if isinstance(fp, dict)
            else 0
        )
        return "≥2 会话的错误指纹 {} 个 / 会话总数 n={}".format(repeated, n_sessions)
    if name == "user_correction_rate":
        return "user_corrections_total={} / assistant_turns_total={}（启发式）".format(
            _safe_int(raw.get("user_corrections_total")),
            _safe_int(raw.get("assistant_turns_total")),
        )
    if name == "rework_files_per_task":
        return "edited_files_total={} / n_sessions={}".format(
            _safe_int(raw.get("edited_files_total")), n_sessions
        )
    if name == "manual_step_repeat":
        return "跨 ≥2 会话的命令指纹 {} 个（n={}）".format(
            _safe_int(comp.get("manual_step_repeat")), n_sessions
        )
    if name == "plan_stall_days":
        stalled = raw.get("plan_stalled")
        if not isinstance(stalled, list) or not stalled:
            return "停滞待办 0 个（无 plans/ 或无停滞）"
        detail = ", ".join(
            "{} {}天".format(item.get("path"), _safe_int(item.get("days")))
            for item in stalled[:TOP_N]
            if isinstance(item, dict)
        )
        return "停滞待办 {} 个（{}）".format(len(stalled), detail)
    if name == "evolve_health":
        return _fmt_health(comp.get("evolve_health"))
    return "—"


# ---------------------------------------------------------------------------
# 各章节
# ---------------------------------------------------------------------------


def _overview_section(
    state: Dict[str, Any],
    comp: Dict[str, Any],
    latest: List[dict],
    experiences: List[dict],
    limit: int,
    promote: float,
    now_dt: datetime,
) -> List[str]:
    chars = _safe_int(comp.get("always_context_chars"))
    pct = (chars / float(limit) * 100.0) if limit > 0 else 0.0
    pending = [row for row in latest if _status(row) in metrics.PENDING_STATUSES]
    hot = _hot_count(experiences, promote)
    last = state.get("last_evolve")
    last_text = last.strip() if isinstance(last, str) and last.strip() else "从未"
    return [
        "## 1. 概览",
        "",
        "- 生成时间：{}".format(now_dt.isoformat()),
        "- 迭代代数：{}（state.json；上次 evolve：{}）".format(
            _iteration(state), last_text
        ),
        "- 观测会话数：{}".format(_safe_int(comp.get("n_sessions"))),
        "- 常驻上下文：{} / {} 字符（{:.1f}%）".format(chars, limit, pct),
        "- 改进记录：{} 条（待验证 {} 条）".format(len(latest), len(pending)),
        "- 经验条数：{}（高权重 {} 条）".format(len(experiences), hot),
    ]


def _metrics_section(
    comp: Dict[str, Any], baseline: Optional[Dict[str, Any]]
) -> List[str]:
    lines = [
        "## 2. 指标：基线 vs 最新",
        "",
        "| 指标 | 基线 | 最新 | 变化 | 原始计数 / n |",
        "|------|------|------|------|--------------|",
    ]
    for name in METRIC_ROWS:
        base_raw = baseline.get(name) if isinstance(baseline, dict) else None
        cur_raw = comp.get(name)
        if name == "evolve_health":
            base_text = (
                _fmt_rate_health(base_raw) if baseline else "—（无基线）"
            )
            latest_text = _fmt_rate_health(cur_raw)
        else:
            base_text = _fmt_metric_value(name, base_raw) if baseline else "—（无基线）"
            latest_text = _fmt_metric_value(name, cur_raw)
        lines.append(
            "| {} | {} | {} | {} | {} |".format(
                name,
                base_text,
                latest_text,
                _fmt_change(name, base_raw, cur_raw),
                _raw_text(name, comp),
            )
        )
    return lines


def _fmt_score(value: Optional[float]) -> str:
    return "—" if value is None else "{:.4f}".format(value)


def _value_section(
    root: Path,
    latest: List[dict],
    vals: Dict[str, Any],
    recheck_result: Dict[str, Any],
) -> List[str]:
    lines = [
        "## 3. 改进价值分表",
        "",
    ]
    rows = _build_value_rows(root, latest, vals)
    if rows:
        lines.append(
            "| id | 标题 | 状态 | metric | benefit | cost | value | confidence | verdict |"
        )
        lines.append(
            "|------|------|------|--------|---------|------|-------|------------|---------|"
        )
        for item in rows:
            lines.append(
                "| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                    _cell(item["id"]),
                    _cell(item["title"]),
                    _cell(item["status"]),
                    _cell(item["metric"]),
                    _fmt_score(item["benefit"]),
                    _fmt_score(item["cost"]),
                    _fmt_score(item["value"]),
                    _cell(item["confidence"]),
                    _cell(item["verdict"]),
                )
            )
    else:
        lines.append("- （暂无改进记录）")

    lines.extend(
        [
            "",
            "周期复检建议（只读计算，未写入台账；运行 `ahac value recheck` 才会追加 stale 记录）：",
        ]
    )
    stale = recheck_result.get("stale") or []
    if stale:
        lines.append("- stale 候选（{} 个）：".format(len(stale)))
        for item in stale:
            lines.append(
                "  - {} [{}→stale] value={:.4f} | {}（{}）".format(
                    item.get("id") or "(无 id)",
                    item.get("prev_status") or "-",
                    _safe_float(item.get("value")),
                    item.get("title") or "-",
                    item.get("reason") or "",
                )
            )
    else:
        lines.append("- stale 候选：无")

    revert = recheck_result.get("revert_suggestions") or []
    if revert:
        lines.append("- 回滚建议顺序（价值升序）：{}".format(", ".join(revert)))
    else:
        lines.append("- 回滚建议顺序：无")

    exp_suggestions = recheck_result.get("exp_suggestions") or []
    if exp_suggestions:
        lines.append("- 经验降级建议：")
        for item in exp_suggestions:
            lines.append(
                "  - {} exp_value={:.4f} | {}".format(
                    item.get("slug") or "-",
                    _safe_float(item.get("exp_value")),
                    item.get("reason") or "",
                )
            )
    else:
        lines.append("- 经验降级建议：无")

    trim = recheck_result.get("trim_suggestions") or []
    if trim:
        lines.append("- 裁剪建议（按低价值优先）：")
        for item in trim:
            if item.get("kind") == "experience-demote":
                lines.append(
                    "  - 降级经验 {} exp_value={:.4f} | {}".format(
                        item.get("slug") or "-",
                        _safe_float(item.get("exp_value")),
                        item.get("reason") or "",
                    )
                )
            else:
                lines.append(
                    "  - 回滚改进 {} value={:.4f} | {}".format(
                        item.get("id") or "-",
                        _safe_float(item.get("value")),
                        item.get("reason") or "",
                    )
                )
    else:
        lines.append("- 裁剪建议：无")
    return lines


def _experience_section(vals: Dict[str, Any], root: Path) -> List[str]:
    experiences = vals.get("experiences") or []
    lines = [
        "## 4. 经验净价值 Top（仅 INDEX 摘要，不展开详情正文）",
        "",
    ]
    if not experiences:
        lines.append("- （暂无经验记录）")
        return lines
    index = _index_summaries(root)
    lines.append("| slug | 权重 | resolved_rate | exp_value | 状态 | 摘要 |")
    lines.append("|------|------|---------------|-----------|------|------|")
    for item in experiences[:MAX_EXPERIENCE_ROWS]:
        slug = str(item.get("slug") or "")
        summary = (index.get(slug) or {}).get("summary") or "-"
        lines.append(
            "| {} | {:.3f} | {:.3f} | {:.4f} | {} | {} |".format(
                _cell(slug) or "-",
                _safe_float(item.get("weight")),
                _safe_float(item.get("resolved_rate")),
                _safe_float(item.get("exp_value")),
                _cell(item.get("status") or "cold"),
                _cell(summary),
            )
        )
    if len(experiences) > MAX_EXPERIENCE_ROWS:
        lines.append("")
        lines.append(
            "（仅列出 exp_value 前 {} 条，共 {} 条）".format(
                MAX_EXPERIENCE_ROWS, len(experiences)
            )
        )
    return lines


def _context_section(
    comp: Dict[str, Any], limit: int, baseline: Optional[Dict[str, Any]]
) -> List[str]:
    chars = _safe_int(comp.get("always_context_chars"))
    pct = (chars / float(limit) * 100.0) if limit > 0 else 0.0
    over = max(0, chars - limit)
    remaining = max(0, limit - chars)
    budget_state = (
        "超出预算 {} 字符".format(over)
        if over > 0
        else "剩余 {} 字符".format(remaining)
    )
    lines = [
        "## 5. 常驻上下文体积与预算",
        "",
        "- 当前常驻上下文：{} 字符".format(chars),
        "- 预算上限：{} 字符；当前占用 {:.1f}%；{}".format(limit, pct, budget_state),
    ]
    base_chars = None
    if isinstance(baseline, dict):
        base_chars = _scalar("always_context_chars", baseline.get("always_context_chars"))
    if base_chars is None:
        lines.append("- 相对基线变化：无基线（state.json 未记录 baseline_metrics）")
    else:
        base_int = int(round(base_chars))
        lines.append(
            "- 相对基线变化：{} → {} 字符（{:+d}）".format(
                base_int, chars, chars - base_int
            )
        )
    return lines


def _friction_section(comp: Dict[str, Any], root: Path) -> List[str]:
    raw = comp.get("raw") if isinstance(comp.get("raw"), dict) else {}
    err_counts = raw.get("error_fingerprint_sessions")
    err_counts = err_counts if isinstance(err_counts, dict) else {}
    top_err = sorted(
        ((str(fp), _safe_int(count)) for fp, count in err_counts.items()),
        key=lambda kv: (-kv[1], kv[0]),
    )[:TOP_N]
    repeat_cmds, top_cmds = _command_friction(root)

    lines = ["## 6. 摩擦 Top、待办停滞与迭代健康度", "", "### 6.1 错误指纹 Top5（按跨会话数）"]
    if top_err:
        for fp, count in top_err:
            lines.append("- {}（{} 个会话）".format(fp, count))
    else:
        lines.append("- （暂无错误指纹）")

    lines.extend(["", "### 6.2 重复命令指纹 Top5（≥2 个会话，自动化机会）"])
    if repeat_cmds:
        for name, count in repeat_cmds:
            lines.append("- {}（{} 个会话）".format(name, count))
    else:
        lines.append("- （暂无跨会话重复命令）")

    lines.extend(["", "### 6.3 高频命令 Top5（按总出现次数）"])
    if top_cmds:
        for name, count in top_cmds:
            lines.append("- {}（{} 次）".format(name, count))
    else:
        lines.append("- （暂无命令记录）")

    lines.extend(["", "### 6.4 待办停滞（plan_stall_days）"])
    stall = comp.get("plan_stall_days")
    stalled = raw.get("plan_stalled") if isinstance(raw.get("plan_stalled"), list) else []
    if isinstance(stall, dict):
        lines.append(
            "- plan_stall_days：p50={}, max={}（停滞待办 {} 个）".format(
                stall.get("p50"), stall.get("max"), len(stalled)
            )
        )
        for item in stalled[:TOP_N]:
            if isinstance(item, dict):
                lines.append(
                    "  - {}（停滞 {} 天）".format(
                        item.get("path") or "-", _safe_int(item.get("days"))
                    )
                )
    else:
        lines.append("- plan_stall_days：null（无停滞待办或未检测到 plans/）")

    lines.extend(["", "### 6.5 迭代健康度（evolve_health）"])
    lines.append("- {}".format(_fmt_health(comp.get("evolve_health"))))
    return lines


def _usage_text(state: Dict[str, Any], latest: List[dict]) -> str:
    for key in ("evolve_count", "generation", "iteration"):
        raw = state.get(key)
        if isinstance(raw, int) and not isinstance(raw, bool):
            return "{} 次（state.json {}）".format(raw, key)
    return "{} 次（估算：改进记录数；state.json 未记录 evolve_count/generation）".format(
        len(latest)
    )


def _hot_count(experiences: List[dict], promote: float) -> int:
    count = 0
    for item in experiences:
        if (
            str(item.get("status") or "").strip().lower() == "hot"
            or _safe_float(item.get("weight")) >= promote
        ):
            count += 1
    return count


def _fmt_roi_row(name: str, base_raw: Any, cur_raw: Any) -> str:
    base = _scalar(name, base_raw)
    cur = _scalar(name, cur_raw)
    if base is None:
        if base_raw is None:
            return "最新 {}（无基线）".format(_fmt_metric_value(name, cur_raw))
        return "最新 {}（基线缺该指标）".format(_fmt_metric_value(name, cur_raw))
    if cur is None:
        return "{} → —（变化 —）".format(_fmt_metric_value(name, base_raw))
    return "{} → {}（变化 {}）".format(
        _fmt_metric_value(name, base_raw),
        _fmt_metric_value(name, cur_raw),
        _fmt_delta(name, cur - base),
    )


def _roi_section(
    root: Path,
    state: Dict[str, Any],
    comp: Dict[str, Any],
    latest: List[dict],
    experiences: List[dict],
    limit: int,
    baseline: Optional[Dict[str, Any]],
    promote: float,
) -> List[str]:
    chars = _safe_int(comp.get("always_context_chars"))
    pct = (chars / float(limit) * 100.0) if limit > 0 else 0.0
    total_bytes, total_files = _dir_stats(root / HARNESS_REL)
    health = comp.get("evolve_health") if isinstance(comp.get("evolve_health"), dict) else {}
    lines = [
        "## 7. harness ROI（只报事实，不编造工时节省）",
        "",
        "- 机制成本：",
        "  - 常驻上下文：{} / {} 字符（{:.1f}%）".format(chars, limit, pct),
        "  - `.harness/` 台账体积：{:.1f} KB（{} 字节，{} 个文件）".format(
            total_bytes / 1024.0, total_bytes, total_files
        ),
        "  - 观测覆盖会话数：{}".format(_safe_int(comp.get("n_sessions"))),
        "  - `/ahac` 使用次数：{}".format(_usage_text(state, latest)),
        "- 机制收益（关键指标 vs 基线）：",
    ]
    for name in ROI_METRICS:
        base_raw = baseline.get(name) if isinstance(baseline, dict) else None
        lines.append(
            "  - {}：{}".format(name, _fmt_roi_row(name, base_raw, comp.get(name)))
        )
    lines.append(
        "- 改进结论：有效改进 {} 条 / 回滚 {} 条 / 失效改进 {} 条；"
        "高权重经验 {} 条（weight≥{:.1f} 或 status=hot）".format(
            _safe_int(health.get("verified-effective")),
            _safe_int(health.get("reverted")),
            _safe_int(health.get("verified-ineffective")),
            _hot_count(experiences, promote),
            promote,
        )
    )
    return lines


def _next_steps_section(
    comp: Dict[str, Any],
    latest: List[dict],
    vals: Dict[str, Any],
    recheck_result: Dict[str, Any],
    limit: int,
    baseline: Optional[Dict[str, Any]],
) -> List[str]:
    lines = ["## 8. 下一步建议", ""]
    items: List[str] = []

    pending = [row for row in latest if _status(row) in metrics.PENDING_STATUSES]
    if pending:
        ids = [
            str(row.get("id")) if row.get("id") is not None else "(无 id)"
            for row in pending
        ]
        items.append(
            "- 待验证改进 {} 条（{}）；到 verify_after_sessions 条会话后运行 `ahac verify <id>`。".format(
                len(pending), ", ".join(ids)
            )
        )
    else:
        items.append("- 待验证改进：0 条。")

    stale_ids = recheck_result.get("revert_suggestions") or []
    trim = recheck_result.get("trim_suggestions") or []
    exp_suggestions = recheck_result.get("exp_suggestions") or []
    if stale_ids or trim or exp_suggestions:
        items.append(
            "- 周期复检：stale 候选 {} 个，回滚建议顺序 [{}]，裁剪建议 {} 条，经验降级建议 {} 条；"
            "确认后运行 `ahac value recheck` 落账再 `ahac revert <id>`。".format(
                len(recheck_result.get("stale") or []),
                ", ".join(stale_ids) if stale_ids else "无",
                len(trim),
                len(exp_suggestions),
            )
        )
    else:
        items.append("- 周期复检：无 stale / 回滚 / 裁剪 / 经验降级建议。")

    chars = _safe_int(comp.get("always_context_chars"))
    over = max(0, chars - limit)
    if over > 0:
        items.append(
            "- 常驻上下文超预算：{} / {} 字符（超出 {}），请按价值从低到高裁剪"
            "（先降级经验，再回滚低价值改进）。".format(chars, limit, over)
        )

    no_data = [_id_label(row) for row in latest if _is_no_data(row)]
    if no_data:
        items.append(
            "- 价值 no-data 改进 {} 条（样本或基线不足）：{}。".format(
                len(no_data), ", ".join(no_data)
            )
        )

    if _safe_int(comp.get("n_sessions")) == 0:
        items.append(
            "- 暂无观测会话（n_sessions=0），指标为零值；先正常运行会话让 Stop hook 积累 sessions.jsonl。"
        )
    if not latest:
        items.append("- 暂无改进记录（improvements.jsonl 为空），运行 `/ahac evolve` 产出候选改进。")
    if not (vals.get("experiences") or []):
        items.append("- 暂无经验记录（.harness/experience/ 为空）。")
    if baseline is None:
        items.append("- 未记录 baseline_metrics，无法做基线对比（仅显示最新指标与原始计数）。")

    if not items:
        items.append("- 无需处理项（数据健康）。")
    lines.extend(items)
    return lines


def _lint_section(lint_result: Dict[str, Any]) -> List[str]:
    """「健康检查（ahac lint）」章节：只读复用 lint 结果，展示汇总与 Top 问题。"""
    summary = lint_result.get("summary") if isinstance(lint_result.get("summary"), dict) else {}
    errors = _safe_int(summary.get("errors"))
    warnings = _safe_int(summary.get("warnings"))
    checked = _safe_int(summary.get("checked"))
    issues = lint_result.get("issues") if isinstance(lint_result.get("issues"), list) else []
    lines = ["## 9. 健康检查（ahac lint）", ""]
    if not issues:
        lines.append(
            "- 体检结果：未发现问题（错误 0 / 警告 0，检查文件 {} 个；只读、零 token）".format(
                checked
            )
        )
    else:
        lines.append(
            "- 体检结果：错误 {} 条 / 警告 {} 条（检查文件 {} 个；只读、零 token）".format(
                errors, warnings, checked
            )
        )
        shown = issues[:MAX_LINT_ISSUES]
        lines.append(
            "- 问题 Top（最多 {} 条，共 {} 条；完整列表运行 `ahac lint`）：".format(
                MAX_LINT_ISSUES, len(issues)
            )
        )
        for item in shown:
            if not isinstance(item, dict):
                continue
            lines.append(
                "  - [{}] {} {}：{}".format(
                    _cell(item.get("severity") or "-"),
                    _cell(item.get("code") or "-"),
                    _cell(item.get("path") or "-"),
                    _cell(item.get("message") or "-"),
                )
            )
    lines.append(
        "- 提示：运行 `ahac lint` 查看完整体检与修复建议（`--json` 结构化输出，`--strict` 警告也返回非 0）。"
    )
    return lines


# ---------------------------------------------------------------------------
# 公开 API
# ---------------------------------------------------------------------------


def build(
    root: Any, now: Any = None, label_fixture: bool = False
) -> str:
    """只读生成 Markdown 迭代报告；``now`` 可注入用于确定性输出。"""
    root_p = Path(root).resolve()
    now_dt = _norm_now(now)
    state = _load_state(root_p)
    baseline = _baseline(state)
    limit = _context_limit(root_p)
    promote = _promote_threshold(root_p)

    comp = metrics.compute(root_p, now=now_dt)
    lint_result = lint_mod.lint(root_p, now=now_dt)
    vals = value_mod.list_values(root_p, now=now_dt)
    recheck_result = value_mod.recheck(root_p, now=now_dt, dry_run=True)
    latest = metrics.latest_improvements(root_p)
    experiences = vals.get("experiences") or []

    lines: List[str] = ["# ahac 迭代报告", ""]
    if label_fixture:
        lines.append("> [fixture] 本报告由测试夹具（fixture）数据生成。")
        lines.append("")
    lines.append("> 说明：本报告只读生成（不修改台账）；只报事实，不编造工时节省。")
    lines.append("")

    sections: List[List[str]] = [
        _overview_section(state, comp, latest, experiences, limit, promote, now_dt),
        _metrics_section(comp, baseline),
        _value_section(root_p, latest, vals, recheck_result),
        _experience_section(vals, root_p),
        _context_section(comp, limit, baseline),
        _friction_section(comp, root_p),
        _roi_section(
            root_p, state, comp, latest, experiences, limit, baseline, promote
        ),
        _next_steps_section(comp, latest, vals, recheck_result, limit, baseline),
        _lint_section(lint_result),
    ]
    for section in sections:
        lines.extend(section)
        lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n"


def write(
    root: Any, path: Any, now: Any = None, label_fixture: bool = False
) -> Path:
    """生成报告并写入 Markdown 文件（UTF-8，LF）；返回写入路径。"""
    root_p = Path(root).resolve()
    target = Path(path)
    markdown = build(root_p, now=now, label_fixture=label_fixture)
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(str(target), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(markdown)
    return target


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def run(args: Any) -> int:
    """``ahac report [--out FILE] [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    out_arg = getattr(args, "out", None)
    as_json = bool(getattr(args, "json", False))
    if out_arg:
        written = write(root_p, out_arg)
        markdown = written.read_text(encoding="utf-8")
    else:
        written = None
        markdown = build(root_p)
    if as_json:
        payload = {
            "root": str(root_p),
            "path": str(written) if written is not None else None,
            "markdown": markdown,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(markdown, end="" if markdown.endswith("\n") else "\n")
    if written is not None:
        print("")
        print("报告已写入：{}".format(written))
    return 0
