"""价值评估（设计 §5.11）：净价值、置信度、周期复检与预算裁剪建议。

- ``score_improvement(root, imp, now=None)``：按改进的 baseline/metric 与当前度量计算
  ``benefit``/``cost``/``value``/``confidence``/``verdict``；启发式指标与缺证据降级。
- ``score_experience(root, exp, now=None)``：经验净价值
  ``exp_value = weight × resolved_rate − promoted_rule_chars / 500``。
- ``list_values(root, now=None)``：按净价值排序的改进/经验价值表。
- ``recheck(root, now=None, dry_run=False)``：对已应用/临时有效的改进重算价值，净价值 ≤0
  标 ``stale``（追加到 ``improvements.jsonl``，只追加不改原记录），输出回滚/降级建议与
  常驻预算裁剪建议；``dry_run=True`` 时只计算并返回建议、不追加 stale 记录（供 report
  只读使用）；只读除 ``improvements.jsonl`` 追加外不删除任何内容。
- CLI：``ahac value list [--json]``、``ahac value recheck [--json]``。

只读降级：缺失/损坏台账按零值处理，不崩溃、不联网。
"""

from __future__ import annotations

import json
import math
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import experience, ledger, metrics

IMPROVEMENTS_REL = ".harness/ledger/improvements.jsonl"
SESSIONS_REL = ".harness/ledger/sessions.jsonl"
CONFIG_REL = ".harness/config.json"

DEFAULT_VERIFY_AFTER = 4
DEFAULT_CHARS_COST_UNIT = 500.0
DEFAULT_FILE_COST = 0.25
DEFAULT_HIGH_RISK_PENALTY = 0.5
DEFAULT_CONTEXT_BUDGET = 8000
DEFAULT_PROMOTE = 3.0
DEFAULT_CAP = 12
EXPERIENCE_COST_UNIT = 500.0
HEURISTIC_METRICS = frozenset({"user_correction_rate"})
DEFAULT_SEVERITY_WEIGHTS: Dict[str, float] = {
    "P0": 3.0,
    "P1": 2.0,
    "P2": 1.0,
    "default": 1.0,
}

LIST_STATUSES = (
    "applied",
    "provisional",
    "verified-effective",
    "verified-ineffective",
    "stale",
    "no-data",
    "reverted",
)
RECHECK_STATUSES = ("applied", "provisional", "verified-effective")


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


def _status(row: dict) -> str:
    return str(row.get("status") or "").strip().lower()


def _item_id(row: dict) -> str:
    raw = row.get("id")
    if raw is None or isinstance(raw, bool):
        return ""
    return str(raw).strip()


def _now_iso(now: Any) -> str:
    if isinstance(now, datetime):
        return now.replace(microsecond=0).isoformat()
    epoch = metrics._parse_ts_epoch(now)  # noqa: SLF001 - 复用统一时间解析
    if epoch is not None:
        try:
            return datetime.fromtimestamp(epoch).replace(microsecond=0).isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    return datetime.now().replace(microsecond=0).isoformat()


def _metric_value(value: Any) -> Optional[float]:
    """把指标值规整为数字；plan_stall_days 等 dict 取 p50/max；不可用返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dict):
        for key in ("p50", "max", "value"):
            if key in value:
                return _metric_value(value.get(key))
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(out) or math.isinf(out):
        return None
    return out


def _load_config(root: Path) -> Dict[str, Any]:
    cfg = ledger.read_json(root / CONFIG_REL, default={})
    return cfg if isinstance(cfg, dict) else {}


def _load_value_config(root: Path) -> Dict[str, Any]:
    """合并 config.thresholds.value 与内置默认值。"""
    cfg = _load_config(root)
    thresholds = (
        cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    )
    raw = (
        thresholds.get("value")
        if isinstance(thresholds.get("value"), dict)
        else {}
    )

    severity_weights = dict(DEFAULT_SEVERITY_WEIGHTS)
    raw_weights = raw.get("severity_weights")
    if isinstance(raw_weights, dict):
        for key, val in raw_weights.items():
            num = _safe_float(val, float("nan"))
            if not math.isnan(num):
                severity_weights[str(key)] = num

    budgets_raw: Dict[str, Any] = {}
    if isinstance(raw.get("budgets"), dict):
        budgets_raw = raw["budgets"]
    elif isinstance(cfg.get("budgets"), dict):
        budgets_raw = cfg["budgets"]
    context_budget = _safe_int(
        budgets_raw.get("context_chars"), DEFAULT_CONTEXT_BUDGET
    )
    if context_budget <= 0:
        context_budget = DEFAULT_CONTEXT_BUDGET

    chars_unit = _safe_float(raw.get("chars_cost_unit"), DEFAULT_CHARS_COST_UNIT)
    if chars_unit <= 0:
        chars_unit = DEFAULT_CHARS_COST_UNIT
    file_cost = _safe_float(raw.get("file_cost"), DEFAULT_FILE_COST)
    if file_cost < 0:
        file_cost = DEFAULT_FILE_COST
    risk_penalty = _safe_float(
        raw.get("high_risk_penalty"), DEFAULT_HIGH_RISK_PENALTY
    )
    if risk_penalty < 0:
        risk_penalty = DEFAULT_HIGH_RISK_PENALTY

    verify_after = _safe_int(
        thresholds.get("verify_after_sessions"), DEFAULT_VERIFY_AFTER
    )
    if verify_after <= 0:
        verify_after = DEFAULT_VERIFY_AFTER
    promote = _safe_float(thresholds.get("experience_promote"), DEFAULT_PROMOTE)
    if promote <= 0:
        promote = DEFAULT_PROMOTE
    cap = _safe_int(thresholds.get("experience_cap"), DEFAULT_CAP)
    if cap < 1:
        cap = DEFAULT_CAP

    return {
        "chars_cost_unit": chars_unit,
        "file_cost": file_cost,
        "high_risk_penalty": risk_penalty,
        "severity_weights": severity_weights,
        "budgets": {"context_chars": context_budget},
        "verify_after_sessions": verify_after,
        "experience_promote": promote,
        "experience_cap": cap,
    }


def _severity_weight(severity: Any, weights: Dict[str, float]) -> float:
    if severity is not None:
        key = str(severity).strip()
        if key in weights:
            return float(weights[key])
        upper = key.upper()
        if upper in weights:
            return float(weights[upper])
    if "default" in weights:
        return float(weights["default"])
    return 1.0


def _session_stats(root: Path) -> List[Dict[str, Any]]:
    """按会话聚合 sessions.jsonl（复用 metrics 的会话聚合口径）。"""
    rows = ledger.read_jsonl(root / SESSIONS_REL)
    return metrics.aggregate_sessions(rows)


def _sessions_after(
    stats: List[Dict[str, Any]], applied_epoch: Optional[float]
) -> int:
    if applied_epoch is None:
        return len(stats)
    return sum(
        1
        for s in stats
        if s.get("ts_epoch") is not None and s["ts_epoch"] > applied_epoch
    )


def _occ_from_fingerprints(
    stats: List[Dict[str, Any]],
    fingerprints: Any,
    applied_epoch: Optional[float],
) -> int:
    if not isinstance(fingerprints, list):
        return 1
    fps = {
        fp.strip()
        for fp in fingerprints
        if isinstance(fp, str) and fp.strip()
    }
    if not fps:
        return 1
    count = 0
    for s in stats:
        if applied_epoch is not None:
            if s.get("ts_epoch") is None or s["ts_epoch"] > applied_epoch:
                continue
        count += len(fps & s["error_fps"])
    return max(1, count)


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _improvement_ratio(
    base: float, cur: float, higher_is_better: bool
) -> float:
    if base != 0:
        if higher_is_better:
            ratio = (cur - base) / abs(base)
        else:
            ratio = (base - cur) / abs(base)
    elif higher_is_better:
        if cur > 0:
            ratio = 1.0
        elif cur == 0:
            ratio = 0.0
        else:
            ratio = -1.0
    else:
        # lower-is-better 且基线为 0：0→0 视为改善，0→正数视为恶化
        if cur <= 0:
            ratio = 1.0
        else:
            ratio = -1.0
    return _clamp(ratio)


# ---------------------------------------------------------------------------
# 公开 API：单项价值
# ---------------------------------------------------------------------------


def score_improvement(
    root: Any, imp: dict, now: Any = None
) -> Dict[str, Any]:
    """按设计 §5.11 计算单项改进的净价值与结论状态。"""
    root_p = Path(root).resolve()
    imp = imp if isinstance(imp, dict) else {}
    cfg = _load_value_config(root_p)
    current = metrics.compute(root_p, now=now)

    metric = imp.get("metric")
    baseline = imp.get("baseline") if isinstance(imp.get("baseline"), dict) else {}
    base = _metric_value(baseline.get(metric)) if metric is not None else None
    cur = _metric_value(current.get(metric)) if metric is not None else None

    applied_epoch = metrics._parse_ts_epoch(imp.get("applied_at"))  # noqa: SLF001
    if applied_epoch is not None:
        stats = _session_stats(root_p)
        n_sessions = _sessions_after(stats, applied_epoch)
    else:
        stats = None
        n_sessions = _safe_int(
            imp.get("applied_sessions")
            if imp.get("applied_sessions") is not None
            else imp.get("apply_session_count"),
            0,
        )
        if n_sessions < 0:
            n_sessions = 0

    severity_weight = _severity_weight(
        imp.get("severity"), cfg["severity_weights"]
    )

    if imp.get("occ") is not None:
        occ = _safe_int(imp.get("occ"), 1)
    elif imp.get("fingerprints"):
        if stats is None:
            stats = _session_stats(root_p)
        occ = _occ_from_fingerprints(stats, imp.get("fingerprints"), applied_epoch)
    else:
        occ = 1

    # 成本
    if imp.get("context_chars_added") is not None:
        context_chars_added = max(0, _safe_int(imp.get("context_chars_added"), 0))
    elif imp.get("context_chars_baseline") is not None:
        ctx_base = _safe_int(imp.get("context_chars_baseline"), 0)
        context_chars_added = max(
            0, _safe_int(current.get("always_context_chars"), 0) - ctx_base
        )
    else:
        context_chars_added = 0

    if imp.get("files_added") is not None:
        files_added = max(0, _safe_int(imp.get("files_added"), 0))
    else:
        files = imp.get("files")
        files_added = len(files) if isinstance(files, list) else 0

    risk_penalty = (
        cfg["high_risk_penalty"]
        if str(imp.get("risk") or "").strip().lower() == "high"
        else 0.0
    )
    cost = (
        context_chars_added / cfg["chars_cost_unit"]
        + files_added * cfg["file_cost"]
        + risk_penalty
    )

    # 无数据（缺 baseline 或当前指标不可用）→ no-data，不计价值
    if base is None or cur is None:
        return {
            "benefit": 0.0,
            "cost": round(cost, 4),
            "value": 0.0,
            "confidence": "none",
            "verdict": "no-data",
            "occ": occ,
            "improvement_ratio": 0.0,
            "context_chars_added": context_chars_added,
            "files_added": files_added,
            "severity_weight": severity_weight,
            "n_sessions": n_sessions,
            "metric": metric,
            "baseline_value": base,
            "current_value": cur,
        }

    higher_is_better = str(imp.get("direction") or "").strip().lower() == "higher"
    ratio = _improvement_ratio(base, cur, higher_is_better)
    benefit = (
        severity_weight
        * (1.0 + min(3.0, math.log(1 + max(0, occ), 2)))
        * ratio
    )
    heuristic = metric in HEURISTIC_METRICS
    has_evidence = bool(imp.get("evidence"))
    verify_after = cfg["verify_after_sessions"]
    if n_sessions < 2:
        confidence = "none"
    elif n_sessions >= verify_after and has_evidence and not heuristic:
        confidence = "high"
    else:
        confidence = "low"

    if confidence == "none":
        # 样本不足 → no-data，不计价值
        return {
            "benefit": 0.0,
            "cost": round(cost, 4),
            "value": 0.0,
            "confidence": "none",
            "verdict": "no-data",
            "occ": occ,
            "improvement_ratio": round(ratio, 4),
            "context_chars_added": context_chars_added,
            "files_added": files_added,
            "severity_weight": severity_weight,
            "n_sessions": n_sessions,
            "metric": metric,
            "baseline_value": base,
            "current_value": cur,
        }

    value_score = round(benefit - cost, 4)
    if value_score <= 0:
        verdict = "verified-ineffective"
    elif confidence == "high":
        verdict = "verified-effective"
    else:
        verdict = "provisional"

    return {
        "benefit": round(benefit, 4),
        "cost": round(cost, 4),
        "value": value_score,
        "confidence": confidence,
        "verdict": verdict,
        "occ": occ,
        "improvement_ratio": round(ratio, 4),
        "context_chars_added": context_chars_added,
        "files_added": files_added,
        "severity_weight": severity_weight,
        "n_sessions": n_sessions,
        "metric": metric,
        "baseline_value": base,
        "current_value": cur,
    }


def score_experience(
    root: Any, exp: dict, now: Any = None
) -> Dict[str, Any]:
    """经验净价值：``weight × resolved_rate − promoted_rule_chars / 500``。

    ``exp`` 若缺 ``weight``（如仅给 slug），从经验库按 ``now`` 现算权重。
    """
    root_p = Path(root).resolve()
    data = dict(exp) if isinstance(exp, dict) else {}
    if data.get("weight") is None:
        slug = data.get("slug")
        found: Optional[Dict[str, Any]] = None
        if slug:
            try:
                for entry in experience.list(root_p, now=now):
                    if entry.get("slug") == slug:
                        found = entry
                        break
            except (TypeError, ValueError):
                found = None
        if found:
            merged = dict(found)
            for key, val in data.items():
                if val is not None:
                    merged[key] = val
            data = merged

    slug = str(data.get("slug") or "")
    weight = max(0.0, _safe_float(data.get("weight"), 0.0))
    lookups = max(0, _safe_int(data.get("lookups"), 0))
    resolved = max(0, _safe_int(data.get("resolved"), 0))
    promoted_chars = max(0, _safe_int(data.get("promoted_rule_chars"), 0))
    resolved_rate = resolved / float(max(1, lookups))
    exp_value = round(
        weight * resolved_rate - promoted_chars / EXPERIENCE_COST_UNIT, 4
    )
    return {
        "slug": slug,
        "weight": weight,
        "resolved_rate": resolved_rate,
        "exp_value": exp_value,
        "promoted_rule_chars": promoted_chars,
        "status": str(data.get("status") or ""),
    }


# ---------------------------------------------------------------------------
# 公开 API：价值表与周期复检
# ---------------------------------------------------------------------------


def list_values(root: Any, now: Any = None) -> Dict[str, Any]:
    """改进/经验价值表，各自按净价值降序。"""
    root_p = Path(root).resolve()
    improvements: List[Dict[str, Any]] = []
    for imp in metrics.latest_improvements(root_p):
        status = _status(imp)
        if status not in LIST_STATUSES:
            continue
        score = score_improvement(root_p, imp, now=now)
        item: Dict[str, Any] = {
            "id": _item_id(imp),
            "title": str(imp.get("title") or imp.get("summary") or ""),
            "status": status,
        }
        item.update(score)
        improvements.append(item)
    improvements.sort(key=lambda item: (-float(item["value"]), item["id"]))

    experiences: List[Dict[str, Any]] = []
    for entry in experience.list(root_p, now=now):
        experiences.append(score_experience(root_p, entry, now=now))
    experiences.sort(key=lambda item: (-float(item["exp_value"]), item["slug"]))

    return {"improvements": improvements, "experiences": experiences}


def recheck(root: Any, now: Any = None, dry_run: bool = False) -> Dict[str, Any]:
    """周期复检：标 stale、输出回滚/降级与预算裁剪建议（仅追加 stale 记录）。

    ``dry_run=True``：跳过 ``improvements.jsonl`` 追加，只读返回同样结构的建议结果。
    """
    root_p = Path(root).resolve()
    now_iso = _now_iso(now)
    cfg = _load_value_config(root_p)

    latest = metrics.latest_improvements(root_p)
    stale: List[Dict[str, Any]] = []
    improvement_scores: List[Dict[str, Any]] = []
    for imp in latest:
        status = _status(imp)
        if status in RECHECK_STATUSES:
            score = score_improvement(root_p, imp, now=now)
            item_id = _item_id(imp)
            if score["verdict"] != "no-data" and (
                score["verdict"] == "verified-ineffective"
                or score["value"] <= 0
            ):
                reason = "复检净价值 {} ≤ 0（verdict={}，confidence={}）".format(
                    score["value"], score["verdict"], score["confidence"]
                )
                record = dict(imp)
                record.update(
                    {
                        "status": "stale",
                        "prev_status": status,
                        "value": score["value"],
                        "benefit": score["benefit"],
                        "cost": score["cost"],
                        "confidence": score["confidence"],
                        "verdict": score["verdict"],
                        "ts": now_iso,
                        "reason": reason,
                    }
                )
                if not dry_run:
                    ledger.append_jsonl(root_p / IMPROVEMENTS_REL, record)
                stale.append(
                    {
                        "id": item_id,
                        "title": str(imp.get("title") or imp.get("summary") or ""),
                        "prev_status": status,
                        "value": score["value"],
                        "benefit": score["benefit"],
                        "cost": score["cost"],
                        "confidence": score["confidence"],
                        "verdict": score["verdict"],
                        "reason": reason,
                    }
                )
                improvement_scores.append(
                    {
                        "id": item_id,
                        "title": str(imp.get("title") or imp.get("summary") or ""),
                        "status": "stale",
                        "value": score["value"],
                    }
                )
            else:
                improvement_scores.append(
                    {
                        "id": item_id,
                        "title": str(imp.get("title") or imp.get("summary") or ""),
                        "status": status,
                        "value": score["value"],
                    }
                )
        elif status in LIST_STATUSES:
            score = score_improvement(root_p, imp, now=now)
            improvement_scores.append(
                {
                    "id": _item_id(imp),
                    "title": str(imp.get("title") or imp.get("summary") or ""),
                    "status": status,
                    "value": score["value"],
                }
            )

    stale_ordered = sorted(stale, key=lambda item: (item["value"], item["id"]))
    revert_suggestions = [item["id"] for item in stale_ordered]

    exp_entries = experience.list(root_p, now=now)
    exp_scores = [score_experience(root_p, entry, now=now) for entry in exp_entries]
    exp_scores.sort(key=lambda item: (item["exp_value"], item["slug"]))

    exp_suggestions: List[Dict[str, Any]] = []
    for item in exp_scores:
        is_candidate = (
            item["status"] == "hot"
            or float(item["weight"]) >= cfg["experience_promote"]
        )
        if is_candidate and item["exp_value"] <= 0:
            exp_suggestions.append(
                {
                    "kind": "experience",
                    "slug": item["slug"],
                    "exp_value": item["exp_value"],
                    "reason": "经验净价值 {} ≤ 0，建议降级/归档".format(
                        item["exp_value"]
                    ),
                }
            )

    current = metrics.compute(root_p, now=now)
    context_chars = _safe_int(current.get("always_context_chars"), 0)
    limit = cfg["budgets"]["context_chars"]
    over = max(0, context_chars - limit)

    hot_entries = [item for item in exp_scores if item["status"] == "hot"]
    trim_suggestions: List[Dict[str, Any]] = []
    picked_slugs = set()
    cap = cfg["experience_cap"]
    if len(hot_entries) > cap:
        excess = hot_entries[: len(hot_entries) - cap]
        for item in excess:
            trim_suggestions.append(
                {
                    "kind": "experience-demote",
                    "slug": item["slug"],
                    "exp_value": item["exp_value"],
                    "reason": "常驻经验条数 {} 超上限 {}，先降级最低价值经验".format(
                        len(hot_entries), cap
                    ),
                }
            )
            picked_slugs.add(item["slug"])

    if over > 0:
        for item in hot_entries:
            if item["slug"] in picked_slugs:
                continue
            trim_suggestions.append(
                {
                    "kind": "experience-demote",
                    "slug": item["slug"],
                    "exp_value": item["exp_value"],
                    "reason": "常驻上下文 {} 字符超出预算 {}（超 {}），降级低价值经验".format(
                        context_chars, limit, over
                    ),
                }
            )
            picked_slugs.add(item["slug"])
        for item in sorted(
            improvement_scores, key=lambda row: (row["value"], row["id"])
        ):
            trim_suggestions.append(
                {
                    "kind": "improvement-revert",
                    "id": item["id"],
                    "title": item["title"],
                    "value": item["value"],
                    "reason": "常驻上下文 {} 字符超出预算 {}（超 {}），回滚低价值改进".format(
                        context_chars, limit, over
                    ),
                }
            )

    return {
        "stale": stale_ordered,
        "revert_suggestions": revert_suggestions,
        "exp_suggestions": exp_suggestions,
        "budget": {
            "context_chars": context_chars,
            "limit": limit,
            "over": over,
        },
        "trim_suggestions": trim_suggestions,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


USAGE = (
    "ahac value list [--json]\n"
    "ahac value recheck [--json]"
)


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def _print_list(result: Dict[str, Any]) -> None:
    print("改进价值（按净价值降序）：")
    improvements = result["improvements"]
    if not improvements:
        print("- （暂无改进记录）")
    for item in improvements:
        print(
            "- {} [{}] {} | metric={} | value={:.4f} benefit={:.4f} cost={:.4f} "
            "confidence={} verdict={}".format(
                item["id"] or "(无 id)",
                item["status"],
                item["title"] or "-",
                item.get("metric") or "-",
                float(item["value"]),
                float(item["benefit"]),
                float(item["cost"]),
                item["confidence"],
                item["verdict"],
            )
        )
    print("经验净价值（按 exp_value 降序）：")
    experiences = result["experiences"]
    if not experiences:
        print("- （暂无经验）")
    for item in experiences:
        print(
            "- {} | exp_value={:.4f} weight={:.3f} resolved_rate={:.3f} "
            "promoted_rule_chars={} status={}".format(
                item["slug"],
                float(item["exp_value"]),
                float(item["weight"]),
                float(item["resolved_rate"]),
                item["promoted_rule_chars"],
                item["status"] or "cold",
            )
        )


def _print_recheck(result: Dict[str, Any]) -> None:
    print("周期复检结果：")
    stale = result["stale"]
    if stale:
        print("标记 stale 的改进（{}）：".format(len(stale)))
        for item in stale:
            print(
                "- {} [{} -> stale] value={:.4f} | {}".format(
                    item["id"] or "(无 id)", item["prev_status"], float(item["value"]), item["reason"]
                )
            )
    else:
        print("无新增 stale 改进。")
    if result["revert_suggestions"]:
        print("回滚建议顺序（价值升序）：{}".format(", ".join(result["revert_suggestions"])))
    if result["exp_suggestions"]:
        print("经验降级建议：")
        for item in result["exp_suggestions"]:
            print(
                "- {} exp_value={:.4f} | {}".format(
                    item["slug"], float(item["exp_value"]), item["reason"]
                )
            )
    else:
        print("无经验降级建议。")
    budget = result["budget"]
    print(
        "常驻上下文预算：{} / {} 字符{}".format(
            budget["context_chars"],
            budget["limit"],
            "（超出 {}）".format(budget["over"]) if budget["over"] > 0 else "（未超限）",
        )
    )
    trim = result["trim_suggestions"]
    if trim:
        print("裁剪建议（按低价值优先）：")
        for item in trim:
            if item["kind"] == "experience-demote":
                print(
                    "- 降级经验 {} exp_value={:.4f} | {}".format(
                        item["slug"], float(item["exp_value"]), item["reason"]
                    )
                )
            else:
                print(
                    "- 回滚改进 {} value={:.4f} | {}".format(
                        item["id"], float(item["value"]), item["reason"]
                    )
                )
    else:
        print("无需裁剪。")


def run(args: Any) -> int:
    """``ahac value <list|recheck> [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    action = getattr(args, "action", None)
    as_json = bool(getattr(args, "json", False))
    if action is None:
        print(USAGE)
        return 0
    if action == "list":
        result = list_values(root_p)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_list(result)
        return 0
    if action == "recheck":
        result = recheck(root_p)
        if as_json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _print_recheck(result)
        return 0
    print(
        "ahac value: 未知动作 {}（支持 list/recheck）".format(action),
        file=sys.stderr,
    )
    return 2
