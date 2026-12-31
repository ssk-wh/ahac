"""真实证据落盘（设计 §5.9）。

``add_evidence(root, cmd, tag, artifacts=None, runner=None, timeout=60)`` 真实执行命令，把
exit code、stdout/stderr 截断摘要（≤2000 字符）与全量 sha256 写入
``.harness/ledger/evidence/<id>/record.json``，返回记录字典。

- ``artifacts``：构建/验证产物路径（str 或路径列表，可空）。相对路径相对项目根解析；
  仅项目根（含子目录）内的路径才检测，根外路径记为 ``exists: false`` 并写 ``note``。
  每条产物记录 ``{path, exists, kind(file|dir|null), size, sha256}``（目录 size/sha256 为 null，
  存在即算检测到，0 字节文件也算存在）；顶层 ``artifact_found`` 为任一产物存在。
  未传 ``artifacts`` 时写 ``artifacts: []``、``artifact_found: false``。

- 证据 id 形如 ``<YYYYMMDDHHMMSS>-<safe_tag>``，同名冲突追加 ``-2``、``-3``；
- 记录带 ``platform``（归一化平台：windows/linux/macos/其它原值）与 ``platform_raw``（``sys.platform``），
  用于跨平台需求校验（需各端各自留证据）；
- 绝不伪造 exit code：超时/异常时 ``exit_code`` 为 ``None``，并在可选 ``error`` 字段说明原因；
- 默认执行器 ``run_process`` 关闭 stdin（``DEVNULL``）防止交互式命令（如 gdb）挂起，超时杀整棵进程树；
- CLI：``ahac evidence add --cmd <str> --tag <str> [--json]``。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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


def normalize_platform(raw: Optional[str] = None) -> str:
    """把 ``sys.platform`` 归一化为 windows / linux / macos；其它原样返回。"""
    value = (sys.platform if raw is None else str(raw)).strip().lower()
    if value.startswith(("win", "cygwin", "msys")):
        return "windows"
    if value.startswith("linux"):
        return "linux"
    if value.startswith(("darwin", "macos", "osx")):
        return "macos"
    return value


def current_platform() -> str:
    return normalize_platform()


def _child_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    merged = os.environ.copy() if env is None else dict(env)
    merged["PYTHONIOENCODING"] = "utf-8"
    merged["PYTHONUTF8"] = "1"
    return merged


def _kill_process_tree(proc: Any) -> None:
    """杀掉整棵进程树：POSIX 杀进程组，Windows 用 taskkill /T 后兜底 kill。"""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
        except Exception:
            pass
        try:
            proc.kill()
        except Exception:
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_process(
    cmd: str,
    cwd: Any,
    timeout: int,
    env: Optional[Dict[str, str]] = None,
) -> "subprocess.CompletedProcess":
    """健壮执行命令：stdin=DEVNULL、超时杀进程树、统一返回 CompletedProcess。

    超时抛出 ``subprocess.TimeoutExpired``（带已捕获的部分 stdout/stderr），由调用方记录
    ``exit_code=None`` + ``error='timeout after Ns'``；绝不等待交互式输入（如 gdb）。
    """
    kwargs: Dict[str, Any] = {
        "shell": True,
        "cwd": str(cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": _child_env(env),
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired as exc:
        _kill_process_tree(proc)
        out: Any = None
        err: Any = None
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:
            out, err = None, None
        partial_out = out if out else getattr(exc, "output", "")
        partial_err = err if err else getattr(exc, "stderr", "")
        raise subprocess.TimeoutExpired(
            cmd, timeout, output=_as_text(partial_out), stderr=_as_text(partial_err)
        )


def _default_run(cmd: str, cwd: str, timeout: int) -> Any:
    return run_process(cmd, cwd, timeout)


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


def _normalize_artifacts(artifacts: Any) -> List[str]:
    """把 artifacts（None / str / Path / 可迭代）归一化为路径字符串列表。"""
    if artifacts is None:
        return []
    if isinstance(artifacts, (str, os.PathLike)):
        items = [artifacts]
    else:
        try:
            items = list(artifacts)
        except TypeError:
            items = [artifacts]
    normalized: List[str] = []
    for item in items:
        text = _as_text(item)
        if text.strip():
            normalized.append(text)
    return normalized


def _inspect_artifact(root_path: Path, raw: str) -> Dict[str, Any]:
    """检测单个产物（仅项目根内的路径视为有效；根外路径 exists=false + note）。"""
    info: Dict[str, Any] = {
        "path": raw,
        "exists": False,
        "kind": None,
        "size": None,
        "sha256": None,
    }
    candidate = Path(raw)
    target = candidate if candidate.is_absolute() else (root_path / candidate)
    try:
        resolved = target.resolve()
    except OSError as exc:
        info["note"] = "路径解析失败: {}: {}".format(exc.__class__.__name__, exc)
        return info
    try:
        resolved.relative_to(root_path)
    except ValueError:
        info["note"] = "路径位于项目根之外，不视为构建产物"
        return info
    try:
        if resolved.is_file():
            st = resolved.stat()
            hasher = hashlib.sha256()
            with open(str(resolved), "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    hasher.update(chunk)
            info["exists"] = True
            info["kind"] = "file"
            info["size"] = int(st.st_size)
            info["sha256"] = hasher.hexdigest()
        elif resolved.is_dir():
            info["exists"] = True
            info["kind"] = "dir"
    except OSError as exc:
        info["exists"] = False
        info["kind"] = None
        info["size"] = None
        info["sha256"] = None
        info["note"] = "检测失败: {}: {}".format(exc.__class__.__name__, exc)
    return info


def add_evidence(
    root: Any,
    cmd: str,
    tag: str,
    artifacts: Any = None,
    runner: Optional[Callable[..., Any]] = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> Dict[str, Any]:
    """真实执行 ``cmd`` 并把结果与产物检测写入 ``.harness/ledger/evidence/<id>/record.json``。"""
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

    artifact_records = [
        _inspect_artifact(root_path, raw)
        for raw in _normalize_artifacts(artifacts)
    ]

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
        "platform": current_platform(),
        "platform_raw": sys.platform,
        "exit_code": exit_code,
        "stdout_head": stdout[:HEAD_CHARS],
        "stderr_head": stderr[:HEAD_CHARS],
        "stdout_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr.encode("utf-8")).hexdigest(),
        "artifacts": artifact_records,
        "artifact_found": any(item["exists"] for item in artifact_records),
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
        "平台: {}{}".format(
            record.get("platform", "unknown"),
            " ({})".format(record["platform_raw"]) if record.get("platform_raw") else "",
        ),
        "记录文件: {}".format(evidence_path),
    ]
    artifacts = record.get("artifacts") or []
    if artifacts:
        lines.append("产物（检测到产物: {}）:".format(bool(record.get("artifact_found"))))
        for item in artifacts:
            if not isinstance(item, dict):
                continue
            detail = "存在" if item.get("exists") else "缺失"
            if item.get("note"):
                detail += "（{}）".format(item["note"])
            extra = ""
            if item.get("kind"):
                extra += " {}".format(item["kind"])
            if item.get("size") is not None:
                extra += " {}字节".format(item["size"])
            if item.get("sha256"):
                extra += " sha256={}".format(item["sha256"])
            lines.append("  - {}: {}{}".format(item.get("path"), detail, extra))
    else:
        lines.append("产物: 无（artifact_found=false）")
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
        print("ahac evidence add --cmd <命令> [--tag <标签>] [--artifact <产物路径> ...] [--json]")
        print("  真实执行命令并把 exit_code、输出摘要、sha256 与产物检测（exists/kind/size/sha256）落盘到 {}<id>/record.json".format(EVIDENCE_REL))
        return 0
    if action != "add":
        print("ahac evidence: 未知动作 {}（仅支持 add）".format(action), file=sys.stderr)
        return 2
    cmd = getattr(args, "cmd", None)
    if not isinstance(cmd, str) or not cmd.strip():
        print("ahac evidence add: 缺少 --cmd <命令>", file=sys.stderr)
        return 2
    tag = getattr(args, "tag", None) or "cmd"
    record = add_evidence(
        root_path,
        cmd,
        tag,
        artifacts=getattr(args, "artifacts", None),
        timeout=getattr(args, "timeout", DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT,
    )
    if getattr(args, "json", False):
        print(json.dumps(record, ensure_ascii=False, indent=2))
    else:
        print(format_record(record, root_path))
    return 0
