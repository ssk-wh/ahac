"""路径与终端编码工具。"""

from __future__ import annotations

import sys
from pathlib import Path

HARNESS_DIR = ".harness"
GIT_DIR = ".git"


def setup_stdout() -> None:
    """尽力把 stdout/stderr 切到 UTF-8，避免 Windows 控制台中文乱码。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def find_project_root(start: Path) -> Path:
    """从 start 向上查找含 .harness/ 或 .git/ 的目录；找不到返回原 start。"""
    origin = Path(start)
    cur = origin.resolve()
    while True:
        if (cur / HARNESS_DIR).exists() or (cur / GIT_DIR).exists():
            return cur
        parent = cur.parent
        if parent == cur:
            return origin
        cur = parent
