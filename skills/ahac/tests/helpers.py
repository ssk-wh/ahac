"""测试公共辅助：临时项目根与 CLI 调用。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

AHAC_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = AHAC_ROOT / "scripts"
AHAC_PY = SCRIPTS_DIR / "ahac.py"


def make_project(tmp: Path) -> Path:
    """创建临时项目根（.git/ 目录即视为 git 仓库）。"""
    root = Path(tmp)
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir(exist_ok=True)
    return root


def run_cli(argv: list[str], cwd: Path, env: dict | None = None) -> tuple[int, str, str]:
    """以 subprocess 调用 scripts/ahac.py，返回 (returncode, stdout, stderr)。"""
    proc = subprocess.run(
        [sys.executable, str(AHAC_PY), *argv],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    return proc.returncode, proc.stdout, proc.stderr
