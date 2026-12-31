"""真实证据落盘（设计 §5.9）。

``add_evidence(root, cmd, tag, runner=None, timeout=60)`` 真实执行命令，把 exit code、
stdout/stderr 截断摘要（≤2000 字符）与全量 sha256 写入
``.harness/ledger/evidence/<id>/record.json``，返回记录字典。

- 证据 id 形如 ``<YYYYMMDDHHMMSS>-<safe_tag>``，同名冲突追加 ``-2``、``-3``；
- 绝不伪造 exit code：超时/异常时 ``exit_code`` 为 ``None``，并在可选 ``error`` 字段说明原因；
- CLI：``ahac evidence add --cmd <str> --tag <str> [--json]``。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import ledger

EVIDENCE_REL = ".harness/ledger/evidence"
HEAD_CHARS = 2000
DEFAULT_TIMEOUT = 60
SAFE_TAG_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _safe_tag(tag: Any) -> str:
    safe = SAFE_TAG_RE.sub("-", _as_text(tag)).strip("-")
    return safe or "cmd"


def _unique_id(evidence_root: Path, base_id: str) -> str:
    evidence_id = base_id
    suffix = 2
    while (evidence_root / evidence_id).exists():
        evidence_id = "{}-{}".format(base_id, suffix)
        suffix += 1
    return evidence_id


def _default_run(cmd: str, cwd: str, timeout: int) -> Any:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        cmd,
        shell=True,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _run_command(
    cmd: str,
    cwd: str,
    timeout: int,
    runner: Optional[Callable[..., Any]],
) -> Any:
    if runner is None or runner is subprocess.run:
        return _default_run(cmd, cwd, timeout)
    # 自定义 runner 一律按 (cmd, cwd, timeout) 三参调用；其内部异常原样上抛，
    # 由 add_evidence 统一记录为 exit_code=None + error，绝不重试执行命令。
    return runner(cmd, cwd, timeout)


def add_evidence(
    root: Any,
    cmd: str,
    tag: str,
    runner: Optional[Callable[..., Any]] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    """真实执行 ``cmd`` 并把结果写入 ``.harness/ledger/evidence/<id>/record.json``。"""
    root_path = Path(root).resolve()
    cwd = str(root_path)
    exit_code: Optional[int] = None
    stdout = ""
    stderr = ""
    error: Optional[str] = None

    try:
        proc = _run_command(str(cmd), cwd, timeout, runner)
        raw_code = getattr(proc, "returncode", None)
        exit_code = raw_code if isinstance(raw_code, int) else None
        stdout = _as_text(getattr(proc, "stdout", ""))
        stderr = _as_text(getattr(proc, "stderr", ""))
    except subprocess.TimeoutExpired as exc:
        error = "timeout after {}s".format(timeout)
        stdout = _as_text(getattr(exc, "stdout", ""))
        stderr = _as_text(getattr(exc, "stderr", ""))
        stderr = (stderr + "\n" if stderr else "") + "[ahac] " + error
    except Exception as exc:  # noqa: BLE001 - 证据必须落盘，异常转为 error 字段
        error = "{}: {}".format(exc.__class__.__name__, exc)
        stderr = "[ahac] exception: " + error

    now = datetime.now().astimezone()
    safe_tag = _safe_tag(tag)
    evidence_root = root_path / EVIDENCE_REL
    base_id = "{}-{}".format(now.strftime("%Y%m%d%H%M%S"), safe_tag)
    evidence_id = _unique_id(evidence_root, base_id)

    record: Dict[str, Any] = {
        "id": evidence_id,
        "ts": now.isoformat(timespec="seconds"),
        "cmd": str(cmd),
        "cwd": cwd,
        "exit_code": exit_code,
        "stdout_head": stdout[:HEAD_CHARS],
        "stderr_head": stderr[:HEAD_CHARS],
        "stdout_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr.encode("utf-8")).hexdigest(),
    }
    if error:
        record["error"] = error
    ledger.write_json_atomic(evidence_root / evidence_id / "record.json", record)
    return record


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def format_record(record: Dict[str, Any], root: Path) -> str:
    evidence_path = root / EVIDENCE_REL / str(record.get("id") or "") / "record.json"
    lines = [
        "证据 id: {}".format(record.get("id")),
        "exit_code: {}".format(record.get("exit_code")),
        "命令: {}".format(record.get("cmd")),
        "工作目录: {}".format(record.get("cwd")),
        "记录文件: {}".format(evidence_path),
    ]
    if record.get("error"):
        lines.append("异常: {}".format(record["error"]))
    return "\n".join(lines)


def run(args: Any) -> int:
    """``ahac evidence add --cmd ... --tag ... [--json]`` 处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    root_path = Path(root).resolve()
    action = getattr(args, "action", None)
    if action is None:
        print("ahac evidence add --cmd <命令> [--tag <标签>] [--json]")
        print("  真实执行命令并把 exit_code、输出摘要与 sha256 落盘到 {}<id>/record.json".format(EVIDENCE_REL))
        return 0
    if action != "add":
        print("ahac evidence: 未知动作 {}（仅支持 add）".format(action), file=sys.stderr)
        return 2
    cmd = getattr(args, "cmd", None)
    if not isinstance(cmd, str) or not cmd.strip():
        print("ahac evidence add: 缺少 --cmd <命令>", file=sys.stderr)
        return 2
    tag = getattr(args, "tag", None) or "cmd"
    record = add_evidence(root_path, cmd, tag, timeout=getattr(args, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
    if getattr(args, "json", False):
        print(json.dumps(record, ensure_ascii=False, indent=2))
    else:
        print(format_record(record, root_path))
    return 0
