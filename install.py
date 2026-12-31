#!/usr/bin/env python3
"""ahac skill 安装脚本：把 skill 包复制到 Claude Code skills 目录或卸载。

用法：
    python install.py [--target PATH] [--dry-run]
    python install.py [--target PATH] --uninstall [--dry-run]

- ``--target`` 默认 ``~/.claude/skills/ahac``（expanduser）。
- 安装拷贝（来自 ``skills/ahac/`` 的 ``SKILL.md``/``references/``/``scripts/``/``templates/`` 以及仓库根 ``README.md``/``LICENSE``）；
  排除 ``__pycache__``、``*.pyc``/``*.pyo``、``tests/`` 与 ``install.py`` 本身。
- 仅当目标目录不存在、为空或通过 ahac 身份校验（``SKILL.md`` frontmatter ``name: ahac``
  且存在 ``scripts/ahac.py``）时才替换；否则报错中止，不删除或修改无关目录。
- ``--uninstall`` 同样先做 ahac 身份校验再删除；目标不存在时幂等返回 0。
- 替换采用原子流程：先把旧目录重命名为同级临时备份，新目录移入成功后才删除备份；
  失败时恢复备份。符号链接目标只移除/替换链接本身，不递归删除链接指向内容。
- ``--dry-run`` 只打印计划动作，不写盘。
- 不修改 ``~/.claude`` 下除目标 skill 目录外的任何文件；不联网。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import List, Optional, Tuple

PACKAGE_ROOT = Path(__file__).resolve().parent
SKILL_ROOT = PACKAGE_ROOT / "skills" / "ahac"
DEFAULT_TARGET = "~/.claude/skills/ahac"
COPY_ENTRIES = ("SKILL.md", "references", "scripts", "templates")
COPY_ROOT_FILES = ("README.md", "LICENSE")
IGNORE_PATTERNS = ("__pycache__", "*.pyc", "*.pyo")


def _setup_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def _resolve_target(raw: Optional[str]) -> Path:
    text = (raw or "").strip() or DEFAULT_TARGET
    return Path(text).expanduser()


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _collect_source_files(root: Path = SKILL_ROOT) -> List[Tuple[Path, str]]:
    """收集需拷贝的源文件列表 [(源绝对路径, 目标相对路径)]，跳过缓存文件。"""
    files: List[Tuple[Path, str]] = []
    for name in COPY_ENTRIES:
        entry = root / name
        if not entry.exists():
            continue
        if entry.is_file():
            files.append((entry, name))
            continue
        for path in sorted(entry.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            parts = rel.parts
            if any(part == "__pycache__" for part in parts):
                continue
            if path.suffix in (".pyc", ".pyo"):
                continue
            if "tests" in parts or "fixtures" in parts:
                continue
            files.append((path, rel.as_posix()))
    for name in COPY_ROOT_FILES:
        entry = PACKAGE_ROOT / name
        if entry.is_file():
            files.append((entry, name))
    return files


def _skill_frontmatter_name(skill_md: Path) -> Optional[str]:
    """读取 SKILL.md YAML frontmatter 的 name 字段；缺失/非法返回 None。"""
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if ":" in line:
            key, value = line.split(":", 1)
            if key.strip() == "name":
                return value.strip().strip('"').strip("'")
    return None


def _is_ahac_skill(target: Path) -> bool:
    """身份校验：SKILL.md frontmatter ``name: ahac`` 且存在 ``scripts/ahac.py``。"""
    if not (target / "SKILL.md").is_file():
        return False
    if _skill_frontmatter_name(target / "SKILL.md") != "ahac":
        return False
    return (target / "scripts" / "ahac.py").is_file()


def _existing_target_state(target: Path) -> Tuple[str, str]:
    """返回 (状态, 错误信息)：state ∈ {"missing", "empty", "skill", "blocked", "notdir"}。

    只有通过 ahac 身份校验（name: ahac + scripts/ahac.py）的目录才标记为 ``skill``；
    其它含 SKILL.md 的目录（如别的 skill）一律 ``blocked``，拒绝覆盖或删除。
    """
    if not target.exists() and not target.is_symlink():
        return "missing", ""
    if not target.is_dir():
        return "notdir", "目标路径已存在且不是目录：{}".format(target)
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        return "blocked", "无法读取目标目录：{}（{}）".format(target, exc)
    if not entries:
        return "empty", ""
    if not (target / "SKILL.md").is_file():
        return "blocked", (
            "目标目录已存在且不是 ahac skill（缺少 SKILL.md），拒绝覆盖：{}".format(target)
        )
    if not _is_ahac_skill(target):
        return "blocked", (
            "目标目录不是 ahac skill（需 SKILL.md 的 name: ahac 且含 scripts/ahac.py），"
            "拒绝覆盖或删除：{}".format(target)
        )
    return "skill", ""


def install(
    target: Path, source: Path = SKILL_ROOT, dry_run: bool = False
) -> Tuple[bool, str]:
    if not (source / "SKILL.md").is_file():
        return False, "skill 源目录缺少 SKILL.md：{}".format(source)
    if _is_within(target, source) or _is_within(source, target):
        return False, "目标目录与 skill 源目录重叠，拒绝操作：{}".format(target)

    state, error = _existing_target_state(target)
    if state in ("notdir", "blocked"):
        return False, error

    files = _collect_source_files(source)
    lines: List[str] = []
    prefix = "[dry-run] " if dry_run else ""
    if state == "skill":
        lines.append("{}目标已存在，将先替换现有 ahac skill：{}".format(prefix, target))
    elif state == "empty":
        lines.append("{}目标目录为空：{}".format(prefix, target))
    else:
        lines.append("{}将安装 ahac skill 到：{}".format(prefix, target))
    lines.append("{}将拷贝文件 {} 个：".format(prefix, len(files)))
    for _src, rel in files:
        lines.append("  - {}".format(rel))
    if dry_run:
        lines.append("[dry-run] 未写入任何文件。")
        return True, "\n".join(lines)

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(
        tempfile.mkdtemp(prefix=".ahac-install-", dir=str(target.parent))
    )
    backup_root: Optional[Path] = None
    moved_old = False
    try:
        for src, rel in files:
            dest = tmp_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(src), str(dest))
        # 原子替换：旧目标先移入同级临时备份目录，新树就位成功后再删除备份；
        # 失败时把备份移回原位。符号链接目标只移动链接本身，不递归其指向内容。
        if target.exists() or target.is_symlink():
            backup_root = Path(
                tempfile.mkdtemp(prefix=".ahac-backup-", dir=str(target.parent))
            )
            old_path = backup_root / "old"
            os.rename(str(target), str(old_path))
            moved_old = True
        try:
            os.rename(str(tmp_dir), str(target))
        except Exception:
            if moved_old and backup_root is not None:
                old_path = backup_root / "old"
                # 若目标位置出现残留（极少见），先移除再恢复
                if target.is_symlink() or target.is_file():
                    try:
                        target.unlink()
                    except OSError:
                        pass
                elif target.is_dir():
                    try:
                        shutil.rmtree(str(target))
                    except OSError:
                        pass
                os.rename(str(old_path), str(target))
                moved_old = False
            raise
        if backup_root is not None:
            shutil.rmtree(str(backup_root), ignore_errors=True)
            backup_root = None
    except Exception as exc:  # noqa: BLE001 - 安装失败清理临时目录/恢复备份并报告
        if backup_root is not None:
            if moved_old:
                old_path = backup_root / "old"
                try:
                    if target.exists() or target.is_symlink():
                        if target.is_symlink() or target.is_file():
                            target.unlink()
                        elif target.is_dir():
                            shutil.rmtree(str(target))
                    os.rename(str(old_path), str(target))
                except OSError:
                    pass
            shutil.rmtree(str(backup_root), ignore_errors=True)
        shutil.rmtree(str(tmp_dir), ignore_errors=True)
        return False, "安装失败：{}: {}".format(exc.__class__.__name__, exc)

    lines.append("{}已安装 ahac skill：{}（{} 个文件）".format(prefix, target, len(files)))
    return True, "\n".join(lines)


def uninstall(target: Path, dry_run: bool = False) -> Tuple[bool, str]:
    state, error = _existing_target_state(target)
    prefix = "[dry-run] " if dry_run else ""
    if state == "missing":
        return True, "{}未安装 ahac skill（目标不存在）：{}".format(prefix, target)
    if state == "empty":
        return True, "{}未安装 ahac skill（目标目录为空，未删除）：{}".format(prefix, target)
    if state in ("notdir", "blocked"):
        return False, error
    if dry_run:
        if target.is_symlink():
            return True, "{}将移除 ahac skill 符号链接（不删除链接目标）：{}".format(prefix, target)
        return True, "{}将删除 ahac skill 目录：{}".format(prefix, target)
    try:
        if target.is_symlink():
            # 只移除链接本身，避免递归删除链接指向的目录
            target.unlink()
        else:
            shutil.rmtree(str(target))
    except OSError as exc:
        return False, "卸载失败：{}（{}）".format(target, exc)
    return True, "{}已卸载 ahac skill：{}".format(prefix, target)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install.py",
        description="安装/卸载 ahac skill 到 Claude Code skills 目录",
    )
    parser.add_argument(
        "--target",
        default=None,
        help="skill 目标目录（默认 {})".format(DEFAULT_TARGET),
    )
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="删除目标目录中的 ahac skill",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印计划动作，不写盘",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    _setup_stdout()
    args = build_parser().parse_args(argv)
    target = _resolve_target(args.target)
    try:
        if args.uninstall:
            ok, message = uninstall(target, dry_run=bool(args.dry_run))
        else:
            ok, message = install(target, dry_run=bool(args.dry_run))
    except OSError as exc:
        ok, message = False, "操作失败：{}".format(exc)
    if message:
        print(message, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
