"""改进应用 / 验证 / 回滚（设计 §5.5、§5.11）。

- ``apply(root, candidate, now=None) -> dict``：校验候选必填字段与路径安全，先计算指标
  ``baseline``、在改动前快照受影响文件到 ``.harness/ledger/snapshots/<id>/``（含
  ``manifest.json``），按 ``edits`` 落文本改动并生成 ``patches/<id>.patch``（difflib
  统一 diff），最后追加 ``improvements.jsonl``（``status: applied``）。不执行 git commit。
- ``verify(root, imp_id, now=None) -> dict``：用 ``value.score_improvement`` 按绑定指标
  对比 baseline 与当前度量，追加新记录（same id + 价值字段 + ``verified_at``）并把
  ``status`` 置为价值结论（verified-effective / provisional / verified-ineffective /
  no-data）。
- ``revert(root, imp_id, force=False, now=None) -> dict``：读快照 manifest，逐文件比对
  ``after_sha256`` 检测漂移；有漂移且未 ``force`` 时不改任何文件、返回拒绝结果与
  diff 摘要；否则恢复快照原内容（apply 新建的文件则删除）并追加 ``status: reverted``
  记录。
- ``revert_all(root, now=None) -> list``：供 ``uninstall --revert-all`` 回滚全部未回滚
  且带快照的改进。
- CLI：``ahac apply --candidate <path|-> [--json]``、``ahac verify <imp_id> [--json]``、
  ``ahac revert <imp_id> [--force] [--json]``。

只读降级：不联网、不改 git；校验失败抛 ``ValueError``（中文提示）且不落盘。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Dict, List, Optional, Tuple

from . import ledger, metrics, value

IMPROVEMENTS_REL = ".harness/ledger/improvements.jsonl"
SNAPSHOTS_REL = ".harness/ledger/snapshots"
PATCHES_REL = ".harness/ledger/patches"

REQUIRED_TEXT_FIELDS = ("goal_ref", "metric", "title")
DIRECTIONS = ("lower", "higher")
RISKS = ("low", "high")
SEVERITIES = ("P0", "P1", "P2")
MAX_SNIPPET_CHARS = 200
MAX_SNIPPET_LINES = 8
ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*$")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_bytes(path: Path) -> Optional[bytes]:
    """读取普通文件字节；不存在/非普通文件/不可读返回 None（仅用于快照读取）。"""
    path = Path(path)
    if not os.path.lexists(str(path)):
        return None
    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _read_target_bytes(root_p: Path, rel: str) -> Optional[bytes]:
    """读取 apply 目标原内容：不存在返回 None；存在但非普通/不可读文件抛 ValueError。"""
    target = root_p / rel
    if not os.path.lexists(str(target)):
        return None
    if not target.is_file():
        raise ValueError("目标路径不是普通文件：{}".format(rel))
    try:
        return target.read_bytes()
    except OSError as exc:
        raise ValueError("目标文件不可读：{}（{}）".format(rel, exc))


def _now_datetime(now: Any) -> datetime:
    if isinstance(now, datetime):
        return now
    epoch = metrics._parse_ts_epoch(now)  # noqa: SLF001 - 复用统一时间解析
    if epoch is not None:
        try:
            return datetime.fromtimestamp(epoch)
        except (OSError, OverflowError, ValueError):
            pass
    return datetime.now()


def _now_iso(now: Any) -> str:
    return _now_datetime(now).replace(microsecond=0).isoformat()


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _validate_evidence(value: Any) -> Any:
    if isinstance(value, str):
        if not value.strip():
            raise ValueError("候选缺少必填字段 evidence（须为非空字符串或列表）")
        return value.strip()
    if isinstance(value, list):
        if not value:
            raise ValueError("候选字段 evidence 不能为空列表")
        has_item = False
        for item in value:
            if isinstance(item, str) and item.strip():
                has_item = True
            elif isinstance(item, dict) and item:
                has_item = True
            elif item is not None and not isinstance(item, (str, dict)):
                has_item = True
        if not has_item:
            raise ValueError("候选字段 evidence 列表不能全是空项")
        return value
    raise ValueError("候选缺少必填字段 evidence（须为非空字符串或列表）")


def _validate_id(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("改进 id 必须是非空字符串")
    imp_id = raw.strip()
    if not ID_RE.match(imp_id):
        raise ValueError("改进 id 只能包含字母数字与 ._-,且不能以符号开头：{}".format(raw))
    return imp_id


def _normalize_rel_path(root: Path, raw: Any) -> str:
    """校验并规范化项目内相对路径；越界/绝对路径/.. 一律 ValueError。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("文件路径必须是非空字符串")
    text = raw.strip().replace("\\", "/")
    if text.startswith("/") or PurePosixPath(text).is_absolute():
        raise ValueError("文件路径必须为项目内相对路径：{}".format(raw))
    win = PureWindowsPath(text)
    if win.is_absolute() or win.drive or win.root:
        raise ValueError("文件路径必须为项目内相对路径：{}".format(raw))
    parts: List[str] = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError("文件路径不允许包含 ..：{}".format(raw))
        parts.append(part)
    if not parts:
        raise ValueError("文件路径不能指向项目根目录：{}".format(raw))
    rel = "/".join(parts)
    root_res = Path(root).resolve()
    target = (root_res / rel).resolve()
    try:
        target.relative_to(root_res)
    except ValueError:
        raise ValueError("文件路径越出项目根目录：{}".format(raw))
    if target == root_res:
        raise ValueError("文件路径不能指向项目根目录：{}".format(raw))
    return rel


def _parse_candidate_paths(
    root: Path, candidate: dict
) -> Tuple[List[str], Dict[str, str]]:
    """解析 files 与 edits，返回 (排序后的并集路径, edits {rel: content})。

    所有校验在任何落盘之前完成。
    """
    files_field = candidate.get("files")
    files: List[str] = []
    if files_field is not None:
        if not isinstance(files_field, list):
            raise ValueError("候选字段 files 必须是相对路径列表")
        for item in files_field:
            files.append(_normalize_rel_path(root, item))

    edits_field = candidate.get("edits")
    edits: Dict[str, str] = {}
    if edits_field is not None:
        if not isinstance(edits_field, list):
            raise ValueError("候选字段 edits 必须是 [{path, content}] 列表")
        for idx, item in enumerate(edits_field):
            if not isinstance(item, dict):
                raise ValueError("edits[{}] 必须是 {{path, content}} 对象".format(idx))
            if "path" not in item or "content" not in item:
                raise ValueError("edits[{}] 缺少 path 或 content".format(idx))
            content = item.get("content")
            if not isinstance(content, str):
                raise ValueError("edits[{}].content 必须是字符串".format(idx))
            rel = _normalize_rel_path(root, item.get("path"))
            if rel in edits:
                raise ValueError("edits 中路径重复：{}".format(rel))
            edits[rel] = content

    union = sorted(set(files) | set(edits.keys()))
    root_res = Path(root).resolve()
    union_set = set(union)
    for rel in union:
        target = root_res / rel
        if os.path.lexists(str(target)) and not target.is_file():
            raise ValueError("目标路径不是普通文件：{}".format(rel))
        # 逐级校验父链：已存在祖先必须是目录；也不能与本次 union 中的文件路径冲突
        parts = rel.split("/")
        for depth in range(1, len(parts)):
            anc = "/".join(parts[:depth])
            if anc in union_set:
                raise ValueError(
                    "路径冲突：{} 既是文件又是 {} 的父目录".format(anc, rel)
                )
            anc_path = root_res / anc
            if os.path.lexists(str(anc_path)) and not anc_path.is_dir():
                raise ValueError(
                    "父路径不是目录：{}（无法写入 {}）".format(anc, rel)
                )
    return union, edits


def _load_records(root: Path) -> List[dict]:
    return ledger.read_jsonl(Path(root) / IMPROVEMENTS_REL)


def _find_latest_record(root: Path, imp_id: str) -> Optional[dict]:
    found: Optional[dict] = None
    for row in _load_records(root):
        raw_id = row.get("id")
        if isinstance(raw_id, str) and raw_id.strip() == imp_id:
            found = row
    return found


def _existing_ids(root: Path) -> set:
    ids = set()
    for row in _load_records(root):
        raw_id = row.get("id")
        if isinstance(raw_id, str) and raw_id.strip():
            ids.add(raw_id.strip())
    return ids


def _next_auto_id(root: Path, now: Any) -> str:
    base = "imp-" + _now_datetime(now).strftime("%Y%m%d%H%M%S")
    existing = _existing_ids(root)
    if base not in existing:
        return base
    suffix = 2
    while "{}-{}".format(base, suffix) in existing:
        suffix += 1
    return "{}-{}".format(base, suffix)


def _validate_candidate(root: Path, candidate: dict) -> dict:
    """校验候选字段；返回规整后的字段副本（不写任何文件）。"""
    if not isinstance(candidate, dict):
        raise ValueError("候选改进必须是 JSON 对象")
    if "evidence" not in candidate:
        raise ValueError("候选缺少必填字段 evidence（须为非空字符串或列表）")
    evidence = _validate_evidence(candidate.get("evidence"))
    for field in REQUIRED_TEXT_FIELDS:
        if not _non_empty_str(candidate.get(field)):
            raise ValueError(
                "候选缺少必填字段 {}（须为非空字符串）".format(field)
            )
    goal_ref = candidate["goal_ref"].strip()
    metric = candidate["metric"].strip()
    title = candidate["title"].strip()

    direction = candidate.get("direction")
    if not isinstance(direction, str) or direction.strip().lower() not in DIRECTIONS:
        raise ValueError("候选字段 direction 必须是 lower 或 higher")
    direction = direction.strip().lower()

    risk = candidate.get("risk")
    if not isinstance(risk, str) or risk.strip().lower() not in RISKS:
        raise ValueError("候选字段 risk 必须是 low 或 high")
    risk = risk.strip().lower()

    severity = candidate.get("severity")
    if severity is not None:
        if not isinstance(severity, str) or severity.strip().upper() not in SEVERITIES:
            raise ValueError("候选字段 severity 必须是 P0、P1 或 P2")
        severity = severity.strip().upper()

    union, edits = _parse_candidate_paths(root, candidate)

    raw_id = candidate.get("id")
    if raw_id is not None:
        imp_id = _validate_id(raw_id)
        if imp_id in _existing_ids(root):
            raise ValueError("改进 id 已存在：{}".format(imp_id))
    else:
        imp_id = ""

    summary = candidate.get("summary")
    if summary is None:
        summary = ""
    elif not isinstance(summary, str):
        raise ValueError("候选字段 summary 必须是字符串")
    category = candidate.get("category")
    if category is None:
        category = ""
    elif not isinstance(category, str):
        raise ValueError("候选字段 category 必须是字符串")

    ctx_base = candidate.get("context_chars_baseline")
    if ctx_base is not None:
        if isinstance(ctx_base, bool):
            raise ValueError("候选字段 context_chars_baseline 必须是整数")
        try:
            ctx_base = int(float(ctx_base))
        except (TypeError, ValueError):
            raise ValueError("候选字段 context_chars_baseline 必须是整数")

    files_added = candidate.get("files_added")
    if files_added is not None:
        if isinstance(files_added, bool):
            raise ValueError("候选字段 files_added 必须是整数")
        try:
            files_added = int(float(files_added))
        except (TypeError, ValueError):
            raise ValueError("候选字段 files_added 必须是整数")
        if files_added < 0:
            raise ValueError("候选字段 files_added 不能为负")

    ctx_added = candidate.get("context_chars_added")
    if ctx_added is not None:
        if isinstance(ctx_added, bool):
            raise ValueError("候选字段 context_chars_added 必须是数值")
        try:
            ctx_added = int(float(ctx_added))
        except (TypeError, ValueError):
            raise ValueError("候选字段 context_chars_added 必须是数值")
        if ctx_added < 0:
            raise ValueError("候选字段 context_chars_added 不能为负")

    return {
        "id": imp_id,
        "title": title,
        "summary": summary,
        "category": category,
        "evidence": evidence,
        "goal_ref": goal_ref,
        "metric": metric,
        "direction": direction,
        "risk": risk,
        "severity": severity,
        "expected": candidate.get("expected"),
        "files": union,
        "edits": edits,
        "occ": candidate.get("occ"),
        "fingerprints": candidate.get("fingerprints"),
        "files_added": files_added,
        "context_chars_baseline": ctx_base,
        "context_chars_added": ctx_added,
    }


def _text_for_diff(data: Optional[bytes]) -> Optional[str]:
    """把文件字节解码为文本；二进制或非 UTF-8 返回 None（跳过 diff）。"""
    if data is None:
        return ""
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _unified_diff(rel: str, before: Optional[str], after: Optional[str]) -> str:
    if before is None or after is None or before == after:
        return ""
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="a/" + rel,
        tofile="b/" + rel,
    )
    text = "".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def _write_new_content(target: Path, content: str) -> bytes:
    data = content.encode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(str(target), "wb") as fh:
        fh.write(data)
    return data


def _rollback_written(
    root_p: Path,
    written: List[str],
    before: Dict[str, Optional[bytes]],
) -> None:
    """把已落盘的 edits 回滚到改动前状态（原有文件写回原字节，新建文件删除）。"""
    for rel in reversed(written):
        target = root_p / rel
        orig = before.get(rel)
        try:
            if orig is None:
                if os.path.lexists(str(target)) and (
                    target.is_file() or target.is_symlink()
                ):
                    target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(str(target), "wb") as fh:
                    fh.write(orig)
        except OSError:
            pass


def _snapshot(
    snapshot_dir: Path,
    imp_id: str,
    ts: str,
    files: List[str],
    before: Dict[str, Optional[bytes]],
) -> None:
    if snapshot_dir.exists():
        shutil.rmtree(snapshot_dir)
    snap_files = snapshot_dir / "files"
    snap_files.mkdir(parents=True, exist_ok=True)
    entries: List[Dict[str, Any]] = []
    for rel in files:
        data = before[rel]
        if data is not None:
            dest = snap_files / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(str(dest), "wb") as fh:
                fh.write(data)
        entries.append(
            {
                "path": rel,
                "existed": data is not None,
                "before_sha256": _sha256_bytes(data) if data is not None else None,
            }
        )
    manifest = {
        "id": imp_id,
        "ts": ts,
        "files": entries,
        "after_sha256": {},
    }
    ledger.write_json_atomic(snapshot_dir / "manifest.json", manifest)


# ---------------------------------------------------------------------------
# 公开 API：apply
# ---------------------------------------------------------------------------


def apply(root: Any, candidate: dict, now: Any = None) -> dict:
    """登记并应用候选改进（快照 + 可选 edits + patch + 追加 applied 记录）。"""
    root_p = Path(root).resolve()
    fields = _validate_candidate(root_p, candidate)
    imp_id = fields["id"] or _next_auto_id(root_p, now)
    ts = _now_iso(now)

    union: List[str] = fields["files"]
    edits: Dict[str, str] = fields["edits"]

    # baseline 必须在写入 edits 之前计算（常驻上下文字符差成本依赖改动前基线）
    baseline = metrics.compute(root_p, now=now)

    # 读取原文件字节（快照与 diff 共用）；存在但非普通/不可读文件直接中止不落盘
    before: Dict[str, Optional[bytes]] = {}
    for rel in union:
        before[rel] = _read_target_bytes(root_p, rel)

    snapshot_dir = root_p / SNAPSHOTS_REL / imp_id
    patch_path = root_p / PATCHES_REL / (imp_id + ".patch")
    written: List[str] = []
    try:
        # 1) 快照原标题文件
        _snapshot(snapshot_dir, imp_id, ts, union, before)

        # 2) 按 edits 落内容
        after: Dict[str, Optional[bytes]] = {
            rel: before[rel] for rel in union
        }
        for rel, content in edits.items():
            written.append(rel)
            after[rel] = _write_new_content(root_p / rel, content)

        # 3) 更新 manifest 的 after_sha256
        manifest_path = snapshot_dir / "manifest.json"
        manifest = ledger.read_json(manifest_path, default={})
        if not isinstance(manifest, dict):
            manifest = {"id": imp_id, "ts": ts, "files": [], "after_sha256": {}}
        manifest["after_sha256"] = {
            rel: (_sha256_bytes(after[rel]) if after[rel] is not None else None)
            for rel in union
        }
        ledger.write_json_atomic(manifest_path, manifest)

        # 4) 文本改动 unified diff → patches/<id>.patch
        chunks: List[str] = []
        for rel in sorted(edits.keys()):
            before_text = _text_for_diff(before[rel])
            after_text = _text_for_diff(after[rel])
            diff = _unified_diff(rel, before_text, after_text)
            if diff:
                chunks.append(diff)
        patch_path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(patch_path), "w", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(chunks))

        # 5) 追加台账记录
        ctx_base = fields["context_chars_baseline"]
        if ctx_base is None:
            ctx_base = _safe_int(baseline.get("always_context_chars"), 0)
        record: Dict[str, Any] = {
            "id": imp_id,
            "title": fields["title"],
            "summary": fields["summary"],
            "category": fields["category"],
            "evidence": fields["evidence"],
            "goal_ref": fields["goal_ref"],
            "metric": fields["metric"],
            "direction": fields["direction"],
            "risk": fields["risk"],
            "files": union,
            "status": "applied",
            "baseline": baseline,
            "applied_at": ts,
            "context_chars_baseline": ctx_base,
            "edits_applied": bool(edits),
            "expected": fields["expected"],
            "ts": ts,
        }
        if fields["severity"] is not None:
            record["severity"] = fields["severity"]
        if fields["occ"] is not None:
            record["occ"] = fields["occ"]
        if fields["fingerprints"] is not None:
            record["fingerprints"] = fields["fingerprints"]
        if fields["files_added"] is not None:
            record["files_added"] = fields["files_added"]
        if fields["context_chars_added"] is not None:
            record["context_chars_added"] = fields["context_chars_added"]

        ledger.append_jsonl(root_p / IMPROVEMENTS_REL, record)
    except BaseException:
        # 写阶段失败：回滚已写文件并清理本次快照/补丁，避免污染用户文件与残留孤儿
        _rollback_written(root_p, written, before)
        try:
            if snapshot_dir.exists():
                shutil.rmtree(snapshot_dir, ignore_errors=True)
            if patch_path.exists():
                patch_path.unlink()
        except OSError:
            pass
        raise
    return record


# ---------------------------------------------------------------------------
# 公开 API：verify
# ---------------------------------------------------------------------------


def verify(root: Any, imp_id: str, now: Any = None) -> dict:
    """计算价值分并追加验证记录（status 取价值结论）。"""
    root_p = Path(root).resolve()
    if not _non_empty_str(imp_id):
        raise ValueError("缺少改进 id")
    imp_id = imp_id.strip()
    rec = _find_latest_record(root_p, imp_id)
    if rec is None:
        raise ValueError("未找到改进 {} 的记录".format(imp_id))
    status = str(rec.get("status") or "").strip().lower()
    if status == "reverted":
        raise ValueError("改进 {} 已回滚（reverted），无法验证".format(imp_id))

    score = value.score_improvement(root_p, rec, now=now)
    verdict = str(score.get("verdict") or "no-data")
    ts = _now_iso(now)

    new_rec: Dict[str, Any] = dict(rec)
    new_rec.update(score)
    new_rec["id"] = imp_id
    new_rec["status"] = verdict
    new_rec["verdict"] = verdict
    new_rec["verified_at"] = ts

    ledger.append_jsonl(root_p / IMPROVEMENTS_REL, new_rec)
    return new_rec


# ---------------------------------------------------------------------------
# 公开 API：revert
# ---------------------------------------------------------------------------


def _cap_snippet(text: str) -> str:
    lines = text.splitlines()
    truncated = False
    if len(lines) > MAX_SNIPPET_LINES:
        lines = lines[:MAX_SNIPPET_LINES]
        truncated = True
    out = "\n".join(lines)
    if len(out) > MAX_SNIPPET_CHARS - (1 if truncated else 0):
        keep = MAX_SNIPPET_CHARS - (1 if truncated else 0)
        out = out[:keep]
        truncated = True
    if truncated:
        out = out.rstrip("\n") + "…"
        if len(out) > MAX_SNIPPET_CHARS:
            out = out[: MAX_SNIPPET_CHARS - 1] + "…"
    return out


def _diff_snippet(
    rel: str, before: Optional[bytes], current: Optional[bytes]
) -> str:
    if before is None and current is None:
        return ""
    before_bytes = before if before is not None else b""
    current_bytes = current if current is not None else b""
    before_text = _text_for_diff(before_bytes)
    current_text = _text_for_diff(current_bytes)
    if before_text is None or current_text is None:
        return "（二进制文件，省略 diff）"
    diff = difflib.unified_diff(
        before_text.splitlines(keepends=True),
        current_text.splitlines(keepends=True),
        fromfile="snapshot/" + rel,
        tofile="current/" + rel,
    )
    return _cap_snippet("".join(diff))


def _load_manifest(root_p: Path, snapshot_dir: Path, imp_id: str) -> Tuple[dict, List[dict]]:
    manifest = ledger.read_json(snapshot_dir / "manifest.json", default=None)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        raise ValueError("未找到改进 {} 的快照 manifest".format(imp_id))
    raw_entries = manifest["files"]
    entries: List[dict] = []
    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict) or "path" not in entry:
            raise ValueError("改进 {} 的快照 manifest 损坏（files[{}]）".format(imp_id, idx))
        rel = _normalize_rel_path(root_p, entry.get("path"))
        entries.append(
            {
                "path": rel,
                "existed": bool(entry.get("existed")),
                "before_sha256": entry.get("before_sha256"),
            }
        )
    return manifest, entries


def _expected_after(manifest: dict, entry: dict) -> Optional[str]:
    after_map = manifest.get("after_sha256")
    if isinstance(after_map, dict) and entry["path"] in after_map:
        return after_map.get(entry["path"])
    return entry.get("before_sha256") if entry["existed"] else None


def _compute_drift(
    root_p: Path, snapshot_dir: Path, manifest: dict, entries: List[dict]
) -> List[Dict[str, Any]]:
    drift: List[Dict[str, Any]] = []
    snap_files = snapshot_dir / "files"
    for entry in entries:
        rel = entry["path"]
        expected = _expected_after(manifest, entry)
        target = root_p / rel
        current: Optional[str] = None
        current_bytes: Optional[bytes] = None
        reason: Optional[str] = None
        if not os.path.lexists(str(target)):
            current = None
        elif not target.is_file():
            reason = "当前路径不是普通文件（目录或特殊文件）：{}".format(rel)
        else:
            try:
                current_bytes = target.read_bytes()
            except OSError as exc:
                reason = "当前文件不可读：{}（{}）".format(rel, exc)
            else:
                current = _sha256_bytes(current_bytes)
        if reason is None and current == expected:
            continue
        before_bytes: Optional[bytes] = None
        if entry["existed"]:
            before_bytes = _read_bytes(snap_files / rel)
        item: Dict[str, Any] = {
            "path": rel,
            "expected": expected,
            "current": current,
            "diff": (
                "（{}）".format(reason)
                if reason is not None
                else _diff_snippet(rel, before_bytes, current_bytes)
            ),
        }
        if reason is not None:
            item["reason"] = reason
        drift.append(item)
    return drift


def _format_diff_summary(drift: List[Dict[str, Any]]) -> str:
    parts: List[str] = []
    for item in drift:
        header = "--- {} (expected={} current={})".format(
            item["path"],
            item["expected"] if item["expected"] is not None else "null",
            item["current"] if item["current"] is not None else "null",
        )
        snippet = item.get("diff") or ""
        parts.append(header + ("\n" + snippet if snippet else ""))
    return "\n".join(parts)


def revert(
    root: Any, imp_id: str, force: bool = False, now: Any = None
) -> dict:
    """按快照回滚改进；文件漂移时默认拒绝（force=True 才覆盖）。"""
    root_p = Path(root).resolve()
    if not _non_empty_str(imp_id):
        raise ValueError("缺少改进 id")
    imp_id = imp_id.strip()
    rec = _find_latest_record(root_p, imp_id)
    if rec is None:
        raise ValueError("未找到改进 {} 的记录".format(imp_id))
    status = str(rec.get("status") or "").strip().lower()
    if status == "reverted":
        return {
            "id": imp_id,
            "reverted": False,
            "refused": False,
            "already_reverted": True,
            "status": "reverted",
            "files": [],
            "drift": [],
        }

    snapshot_dir = root_p / SNAPSHOTS_REL / imp_id
    manifest, entries = _load_manifest(root_p, snapshot_dir, imp_id)

    # 预校验快照原文件完整性（避免回滚到一半才发现快照缺失/损坏）
    snap_files = snapshot_dir / "files"
    restore_plan: List[Tuple[str, Optional[bytes]]] = []
    for entry in entries:
        rel = entry["path"]
        if entry["existed"]:
            data = _read_bytes(snap_files / rel)
            if data is None:
                raise ValueError("快照文件缺失：{}".format(rel))
            before_sha = entry.get("before_sha256")
            if isinstance(before_sha, str) and before_sha and _sha256_bytes(data) != before_sha:
                raise ValueError("快照文件内容校验失败：{}".format(rel))
            restore_plan.append((rel, data))
        else:
            restore_plan.append((rel, None))

    drift = _compute_drift(root_p, snapshot_dir, manifest, entries)
    diff_summary = _format_diff_summary(drift) if drift else ""
    if drift and not force:
        return {
            "id": imp_id,
            "reverted": False,
            "refused": True,
            "drift": drift,
            "diff_summary": diff_summary,
            "files": [],
        }

    # 恢复前再校验：目标若是目录等非普通路径，--force 也不能安全覆盖，直接拒绝
    for rel, _data in restore_plan:
        target = root_p / rel
        if (
            os.path.lexists(str(target))
            and not target.is_file()
            and not target.is_symlink()
        ):
            raise ValueError("回滚目标不是普通文件，无法覆盖：{}".format(rel))

    restored: List[str] = []
    for rel, data in restore_plan:
        target = root_p / rel
        if data is None:
            # apply 前不存在（由 apply 或后续新建）：删除
            if os.path.lexists(str(target)):
                target.unlink()
            restored.append(rel)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                target.unlink()
            with open(str(target), "wb") as fh:
                fh.write(data)
            restored.append(rel)

    ts = _now_iso(now)
    ledger.append_jsonl(
        root_p / IMPROVEMENTS_REL,
        {
            "id": imp_id,
            "status": "reverted",
            "prev_status": status,
            "ts": ts,
            "force": bool(force),
            "reason": "user/revert",
        },
    )
    return {
        "id": imp_id,
        "reverted": True,
        "refused": False,
        "files": sorted(restored),
        "drift": drift,
        "diff_summary": diff_summary,
    }


ACTIVE_STATUSES = (
    "applied",
    "provisional",
    "verified-effective",
    "verified-ineffective",
    "no-data",
    "stale",
)


def revert_all(root: Any, now: Any = None) -> List[str]:
    """回滚全部未回滚且带快照的活跃改进；返回成功回滚的 id 列表。"""
    root_p = Path(root).resolve()
    reverted: List[str] = []
    for rec in metrics.latest_improvements(root_p):
        raw_id = rec.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        imp_id = raw_id.strip()
        status = str(rec.get("status") or "").strip().lower()
        if status not in ACTIVE_STATUSES:
            continue
        try:
            res = revert(root_p, imp_id, force=False, now=now)
        except (ValueError, OSError):
            continue
        if res.get("reverted"):
            reverted.append(imp_id)
    return reverted


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

APPLY_USAGE = "用法：ahac apply --candidate <候选JSON路径|-> [--json]"
VERIFY_USAGE = "用法：ahac verify <imp_id> [--json]"
REVERT_USAGE = "用法：ahac revert <imp_id> [--force] [--json]"


def _resolve_root_arg(args: Any) -> Path:
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    return Path(root).resolve()


def _as_json(args: Any) -> bool:
    return bool(getattr(args, "json", False))


def _fmt_float(value: Any) -> str:
    try:
        return "{:.4f}".format(float(value))
    except (TypeError, ValueError):
        return "-"


def _load_candidate(path_arg: str) -> dict:
    if path_arg == "-":
        # Windows 管道 stdin 默认编码可能是本地代码页，先切 UTF-8 避免中文乱码/代理字符
        reconfigure = getattr(sys.stdin, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
        raw = sys.stdin.read()
    else:
        candidate_path = Path(path_arg)
        if not candidate_path.is_file():
            raise ValueError("候选文件不存在：{}".format(path_arg))
        raw = candidate_path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("候选 JSON 解析失败：{}".format(exc))
    if not isinstance(data, dict):
        raise ValueError("候选改进必须是 JSON 对象")
    return data


def _print_apply(rec: dict) -> None:
    imp_id = rec["id"]
    print(
        "已应用改进 {}：{}（metric={} direction={} risk={}）".format(
            imp_id,
            rec.get("title") or "-",
            rec.get("metric") or "-",
            rec.get("direction") or "-",
            rec.get("risk") or "-",
        )
    )
    print(
        "- 受影响文件 {} 个：{}".format(
            len(rec.get("files") or []),
            ", ".join(rec.get("files") or []) or "（无）",
        )
    )
    print("- edits_applied={}".format(bool(rec.get("edits_applied"))))
    print("- 快照：.harness/ledger/snapshots/{}/manifest.json".format(imp_id))
    print("- 补丁：.harness/ledger/patches/{}.patch".format(imp_id))


def _print_verify(rec: dict) -> None:
    print(
        "改进验证 {}：{} [{}]".format(
            rec.get("id"), rec.get("status"), rec.get("title") or "-"
        )
    )
    print(
        "- metric={} direction={} n_sessions={} improvement_ratio={}".format(
            rec.get("metric") or "-",
            rec.get("direction") or "-",
            rec.get("n_sessions"),
            _fmt_float(rec.get("improvement_ratio")),
        )
    )
    print(
        "- 价值：value={} benefit={} cost={} confidence={} verdict={}".format(
            _fmt_float(rec.get("value")),
            _fmt_float(rec.get("benefit")),
            _fmt_float(rec.get("cost")),
            rec.get("confidence") or "-",
            rec.get("verdict") or "-",
        )
    )
    print("- 验证时间：{}".format(rec.get("verified_at") or "-"))


def _print_revert(res: dict) -> None:
    imp_id = res.get("id")
    if res.get("already_reverted"):
        print("改进 {} 已回滚（reverted），无需重复操作".format(imp_id))
        return
    if res.get("refused"):
        print(
            "回滚被拒绝：改进 {} 检测到 {} 个文件漂移（如确认覆盖请加 --force）".format(
                imp_id, len(res.get("drift") or [])
            )
        )
        print(res.get("diff_summary") or "")
        return
    if res.get("reverted"):
        print(
            "已回滚改进 {}：恢复/删除文件 {} 个（{}）".format(
                imp_id,
                len(res.get("files") or []),
                ", ".join(res.get("files") or []) or "无",
            )
        )
        if res.get("drift"):
            print("- 提示：以 --force 覆盖了 {} 个漂移文件".format(len(res["drift"])))
        return
    print("改进 {} 未回滚".format(imp_id))


def run_apply(args: Any) -> int:
    """``ahac apply --candidate <path|-> [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    candidate_arg = getattr(args, "candidate", None)
    if not candidate_arg:
        print(APPLY_USAGE)
        return 0
    try:
        candidate = _load_candidate(candidate_arg)
        rec = apply(root_p, candidate)
    except (ValueError, OSError) as exc:
        print("ahac apply: {}".format(exc), file=sys.stderr)
        return 1
    if _as_json(args):
        print(json.dumps(rec, ensure_ascii=False, indent=2))
    else:
        _print_apply(rec)
    return 0


def run_verify(args: Any) -> int:
    """``ahac verify <imp_id> [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    imp_id = getattr(args, "imp_id", None)
    if not imp_id:
        print(VERIFY_USAGE)
        return 0
    try:
        rec = verify(root_p, imp_id)
    except ValueError as exc:
        print("ahac verify: {}".format(exc), file=sys.stderr)
        return 1
    if _as_json(args):
        print(json.dumps(rec, ensure_ascii=False, indent=2))
    else:
        _print_verify(rec)
    return 0


def run_revert(args: Any) -> int:
    """``ahac revert <imp_id> [--force] [--json]`` 处理函数。"""
    root_p = _resolve_root_arg(args)
    imp_id = getattr(args, "imp_id", None)
    if not imp_id:
        print(REVERT_USAGE)
        return 0
    try:
        res = revert(
            root_p, imp_id, force=bool(getattr(args, "force", False))
        )
    except (ValueError, OSError) as exc:
        print("ahac revert: {}".format(exc), file=sys.stderr)
        return 1
    if _as_json(args):
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_revert(res)
    if res.get("refused"):
        return 1
    return 0
