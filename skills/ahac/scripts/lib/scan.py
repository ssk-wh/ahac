"""项目画像扫描：VCS、技术栈、命令线索、常驻上下文体积与 harness 资产。

所有读取均为只读；全局 `~/.claude` 仅做统计（rules 与项目 memory 索引），不修改任何文件。
文件遍历有深度/数量/大小上限，跳过二进制文件，任何读取失败均静默降级。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger

MAX_TEXT_BYTES = 1024 * 1024  # 单个文本文件最多读取 1 MiB
MAX_WALK_DEPTH = 4
MAX_WALK_FILES = 500
MAX_CONTEXT_FILES = 200
MAX_DIRTY_FILES = 100
MAX_GLOBAL_MATCHES = 20
MAX_SKILL_PURPOSE = 120
STALL_DAYS = 7  # in_progress 待办超过该天数视为停滞

STACK_ORDER = ["node", "python", "cmake", "rust", "go", "dotnet", "java", "make"]
ROOT_MANIFESTS = {
    "package.json": "node",
    "pyproject.toml": "python",
    "setup.py": "python",
    "requirements.txt": "python",
    "Pipfile": "python",
    "CMakeLists.txt": "cmake",
    "Cargo.toml": "rust",
    "go.mod": "go",
    "pom.xml": "java",
    "build.gradle": "java",
    "build.gradle.kts": "java",
    "Makefile": "make",
    "makefile": "make",
    "GNUmakefile": "make",
    "Dockerfile": None,
}
STACK_KEYWORDS = {
    "node": ("node", "npm", "javascript", "typescript", "jest"),
    "python": ("python", "pip", "pytest"),
    "cmake": ("cmake",),
    "rust": ("rust", "cargo"),
    "go": ("go", "golang"),
    "dotnet": ("dotnet", "csharp", ".net"),
    "java": ("java", "maven", "gradle"),
    "make": ("make", "makefile"),
}
STACK_COMMANDS = {
    "cmake": {"build": "cmake --build build", "test": "ctest --test-dir build"},
    "rust": {"build": "cargo build", "run": "cargo run", "test": "cargo test"},
    "go": {"build": "go build ./...", "run": "go run .", "test": "go test ./..."},
    "dotnet": {"build": "dotnet build", "run": "dotnet run", "test": "dotnet test"},
}
AHAC_BLOCK_RE = re.compile(r"<!--\s*ahac:begin.*?<!--\s*ahac:end\s*-->", re.DOTALL)
COMMAND_KEYS = ("build", "run", "test", "debug")
STATUS_MAP = {
    "in_progress": "in_progress",
    "进行中": "in_progress",
    "active": "in_progress",
    "completed": "completed",
    "done": "completed",  # 旧写法兼容
    "已完成": "completed",
    "完成": "completed",
    "archived": "archived",
    "已归档": "archived",
    "aborted": "aborted",
    "中止": "aborted",
}


# ---------------------------------------------------------------------------
# 通用读取工具
# ---------------------------------------------------------------------------


def _to_posix_rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def _read_text(path: Path) -> Optional[str]:
    """读取文本文件；缺失、过大、二进制或读取失败返回 None。"""
    path = Path(path)
    try:
        if not path.is_file():
            return None
        if path.stat().st_size > MAX_TEXT_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:2048]:
        return None
    return data.decode("utf-8", errors="replace")


def _read_head_text(path: Path, max_bytes: int = 8192) -> Optional[str]:
    """只读文件头部，用于 frontmatter / HEAD 等小信息。"""
    path = Path(path)
    try:
        if not path.is_file():
            return None
        with open(path, "rb") as fh:
            data = fh.read(max_bytes)
    except OSError:
        return None
    if b"\x00" in data[:2048]:
        return None
    return data.decode("utf-8", errors="replace")


def _iter_files(
    base: Path, suffix: str, max_depth: int = MAX_WALK_DEPTH, max_files: int = MAX_WALK_FILES
) -> List[Path]:
    """有界遍历 base 下以 suffix 结尾的文件（不跟随符号链接，按名称排序）。"""
    base = Path(base)
    if not base.is_dir():
        return []
    out: List[Path] = []
    base_depth = len(base.parts)
    try:
        for dirpath, dirnames, filenames in os.walk(str(base), followlinks=False):
            dp = Path(dirpath)
            depth = len(dp.parts) - base_depth
            if depth >= max_depth:
                dirnames[:] = []
            dirnames.sort()
            for name in sorted(filenames):
                if name.lower().endswith(suffix):
                    out.append(dp / name)
                    if len(out) >= max_files:
                        return out
    except OSError:
        return out
    return out


def project_slug(root: Path) -> str:
    """按 Claude Code 规则由项目路径生成 projects 目录名（非字母数字逐字符替换为 -）。"""
    return re.sub(r"[^A-Za-z0-9]", "-", str(Path(root).resolve()))


# ---------------------------------------------------------------------------
# VCS
# ---------------------------------------------------------------------------


def _git_common_dir(gitdir: Path) -> Path:
    """worktree 的 gitdir 下 commondir 指向共享仓库目录（refs/packed-refs 所在处）。"""
    commondir_file = gitdir / "commondir"
    if commondir_file.is_file():
        text = (_read_head_text(commondir_file, 512) or "").strip()
        if text:
            target = Path(text)
            return target if target.is_absolute() else (gitdir / target).resolve()
    return gitdir


def _resolve_git_ref(gitdir: Path, ref: str, common_dir: Optional[Path] = None) -> Optional[str]:
    """依次在 worktree gitdir 与 common dir 中查找 ref（松散引用优先，其次 packed-refs）。"""
    dirs: List[Path] = [gitdir]
    if common_dir is not None and common_dir != gitdir:
        dirs.append(common_dir)
    for base in dirs:
        ref_file = base / ref
        if ref_file.is_file():
            text = _read_head_text(ref_file, 128) or ""
            sha = text.strip()
            if sha:
                return sha
        packed = _read_text(base / "packed-refs")
        if packed:
            for line in packed.splitlines():
                line = line.strip()
                if not line or line.startswith("#") or line.startswith("^"):
                    continue
                parts = line.split(" ", 1)
                if len(parts) == 2 and parts[1].strip() == ref:
                    return parts[0].strip()
    return None


def _git_dir(root: Path) -> Optional[Path]:
    git = root / ".git"
    if git.is_dir():
        return git
    if git.is_file():
        text = _read_head_text(git, 512) or ""
        for line in text.splitlines():
            if line.startswith("gitdir:"):
                target = line.split(":", 1)[1].strip()
                target_path = Path(target)
                return target_path if target_path.is_absolute() else (root / target_path)
    return None


def _git_dirty_files(root: Path) -> List[str]:
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "core.quotepath=false",
                "status",
                "--porcelain",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    files: List[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 3:
            continue
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path:
            files.append(path)
        if len(files) >= MAX_DIRTY_FILES:
            break
    return files


def _scan_vcs(root: Path) -> Dict[str, Any]:
    result: Dict[str, Any] = {"kind": None, "branch": None, "head": None, "dirty_files": []}
    gitdir = _git_dir(root)
    if gitdir is None:
        return result
    result["kind"] = "git"
    head_file = gitdir / "HEAD"
    if not head_file.is_file():
        return result
    text = (_read_head_text(head_file, 512) or "").strip()
    if text.startswith("ref:"):
        ref = text[4:].strip()
        result["branch"] = ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref
        result["head"] = _resolve_git_ref(gitdir, ref, _git_common_dir(gitdir))
    elif text:
        result["head"] = text
    result["dirty_files"] = _git_dirty_files(root)
    return result


# ---------------------------------------------------------------------------
# 技术栈与命令线索
# ---------------------------------------------------------------------------


def _scan_manifests(root: Path) -> Tuple[List[str], List[str]]:
    manifests: List[str] = []
    stacks: List[str] = []
    try:
        entries = sorted(os.listdir(str(root)))
    except OSError:
        return manifests, stacks
    entry_set = set(entries)
    for name in ROOT_MANIFESTS:
        if name in entry_set and (root / name).is_file():
            manifests.append(name)
            stack = ROOT_MANIFESTS[name]
            if stack and stack not in stacks:
                stacks.append(stack)
    for name in entries:
        lower = name.lower()
        if (lower.endswith(".csproj") or lower.endswith(".sln")) and (root / name).is_file():
            manifests.append(name)
            if "dotnet" not in stacks:
                stacks.append("dotnet")
    return sorted(set(manifests)), stacks


def _empty_commands() -> Dict[str, Optional[str]]:
    return {key: None for key in COMMAND_KEYS}


def _set_if_none(commands: Dict[str, Optional[str]], key: str, value: str) -> None:
    if value and commands.get(key) is None:
        commands[key] = value


def _node_commands(root: Path, commands: Dict[str, Optional[str]]) -> None:
    data = ledger.read_json(root / "package.json", default=None)
    if not isinstance(data, dict):
        return
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return
    if "build" in scripts:
        _set_if_none(commands, "build", "npm run build")
    if "run" in scripts:
        _set_if_none(commands, "run", "npm run run")
    elif "start" in scripts:
        _set_if_none(commands, "run", "npm start")
    elif "dev" in scripts:
        _set_if_none(commands, "run", "npm run dev")
    if "test" in scripts:
        _set_if_none(commands, "test", "npm test")
    if "debug" in scripts:
        _set_if_none(commands, "debug", "npm run debug")


def _makefile_commands(root: Path, commands: Dict[str, Optional[str]]) -> None:
    text = _read_text(root / "Makefile")
    if not text:
        return
    targets = set()
    for line in text.splitlines():
        match = re.match(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:(?!=)", line)
        if match:
            targets.add(match.group(1))
    for key in COMMAND_KEYS:
        if key in targets:
            _set_if_none(commands, key, "make " + key)


def _python_commands(
    root: Path, manifests: List[str], commands: Dict[str, Optional[str]]
) -> None:
    python_manifests = ("pyproject.toml", "setup.py", "requirements.txt", "Pipfile")
    if not any(name in manifests for name in python_manifests):
        return
    if "pyproject.toml" in manifests:
        _set_if_none(commands, "build", "python -m build")
    for name in ("pyproject.toml", "requirements.txt", "setup.cfg", "tox.ini"):
        text = _read_text(root / name) or ""
        if "pytest" in text.lower():
            _set_if_none(commands, "test", "python -m pytest")
            break


def _java_commands(
    root: Path, manifests: List[str], commands: Dict[str, Optional[str]]
) -> None:
    if "pom.xml" in manifests:
        _set_if_none(commands, "build", "mvn package")
        _set_if_none(commands, "test", "mvn test")
    elif "build.gradle" in manifests or "build.gradle.kts" in manifests:
        gradle = "./gradlew" if (root / "gradlew").is_file() else "gradle"
        _set_if_none(commands, "build", gradle + " build")
        _set_if_none(commands, "test", gradle + " test")


def _infer_commands(
    root: Path, manifests: List[str], stacks: List[str]
) -> Dict[str, Optional[str]]:
    """按确定性顺序由清单推断命令线索（先到先得，每项取首个非空线索）。"""
    commands = _empty_commands()
    _node_commands(root, commands)
    _makefile_commands(root, commands)
    _python_commands(root, manifests, commands)
    for stack in ("cmake", "rust", "go", "dotnet"):
        if stack in stacks:
            for key, value in STACK_COMMANDS[stack].items():
                _set_if_none(commands, key, value)
    _java_commands(root, manifests, commands)
    return commands


# ---------------------------------------------------------------------------
# 指令文件与常驻上下文
# ---------------------------------------------------------------------------


def _scan_instructions(root: Path) -> Dict[str, Any]:
    files: List[Dict[str, Any]] = []
    block_chars = 0
    candidates: List[Path] = []
    for name in ("CLAUDE.md", "AGENTS.md"):
        candidate = root / name
        if candidate.is_file():
            candidates.append(candidate)
    candidates.extend(
        _iter_files(root / ".claude" / "rules", ".md", max_depth=3, max_files=MAX_CONTEXT_FILES)
    )
    for path in candidates:
        text = _read_text(path)
        if text is None:
            continue
        files.append({"path": _to_posix_rel(root, path), "chars": len(text)})
        for match in AHAC_BLOCK_RE.finditer(text):
            block_chars += len(match.group(0))
    return {"files": files, "block_chars": block_chars}


def _scan_global_context(root: Path, home: Path) -> List[Dict[str, Any]]:
    """只读统计全局常驻上下文：~/.claude/rules/**/*.md 与项目 memory 索引。"""
    items: List[Dict[str, Any]] = []
    for path in _iter_files(home / ".claude" / "rules", ".md"):
        text = _read_text(path)
        if text is None:
            continue
        items.append({"path": str(path), "chars": len(text)})
    mem = home / ".claude" / "projects" / project_slug(root) / "memory" / "MEMORY.md"
    text = _read_text(mem) if mem.is_file() else None
    if text is not None:
        items.append({"path": str(mem), "chars": len(text)})
    return items


# ---------------------------------------------------------------------------
# skills / hooks / plans / harness
# ---------------------------------------------------------------------------


def _parse_frontmatter(text: str) -> Dict[str, str]:
    lines = text.splitlines()
    meta: Dict[str, str] = {}
    if not lines or lines[0].strip() != "---":
        return meta
    for line in lines[1:80]:
        if line.strip() == "---":
            break
        if not line or line[0].isspace() or ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta


def _skill_purpose(text: str, meta: Dict[str, str]) -> str:
    desc = meta.get("description", "").strip()
    if not desc:
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("---") or stripped.startswith("#"):
                continue
            if ":" in stripped[:20]:
                continue
            desc = stripped
            break
    return desc[:MAX_SKILL_PURPOSE]


def _project_skills(root: Path) -> List[str]:
    skills_dir = root / ".claude" / "skills"
    if not skills_dir.is_dir():
        return []
    try:
        entries = sorted(os.listdir(str(skills_dir)))
    except OSError:
        return []
    names: List[str] = []
    for name in entries:
        if (skills_dir / name / "SKILL.md").is_file():
            names.append(name)
    return names


def _keywords(root: Path, stacks: List[str]) -> List[str]:
    words: List[str] = []
    root_name = root.name.lower()
    if root_name:
        words.append(root_name)
    for stack in stacks:
        for kw in STACK_KEYWORDS.get(stack, (stack,)):
            if kw not in words:
                words.append(kw)
    return words


def _match_text(haystack: str, words: List[str]) -> bool:
    for kw in words:
        if re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", haystack):
            return True
    return False


def _global_skill_matches(home: Path, words: List[str]) -> List[Dict[str, str]]:
    skills_dir = home / ".claude" / "skills"
    if not skills_dir.is_dir() or not words:
        return []
    try:
        entries = sorted(os.listdir(str(skills_dir)))
    except OSError:
        return []
    matches: List[Dict[str, str]] = []
    for entry in entries:
        skill_md = skills_dir / entry / "SKILL.md"
        if not skill_md.is_file():
            continue
        text = _read_head_text(skill_md, 8192) or ""
        meta = _parse_frontmatter(text)
        name = meta.get("name") or entry
        purpose = _skill_purpose(text, meta)
        haystack = (name + " " + purpose).lower()
        if _match_text(haystack, words):
            matches.append({"name": name, "path": str(skill_md), "purpose": purpose})
            if len(matches) >= MAX_GLOBAL_MATCHES:
                break
    return matches


def _has_hook_entry(data: Any, event: str) -> bool:
    if not isinstance(data, dict):
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    entries = hooks.get(event)
    return isinstance(entries, list) and len(entries) > 0


def _scan_hooks(root: Path) -> Dict[str, Any]:
    primary = root / ".claude" / "settings.json"
    local = root / ".claude" / "settings.local.json"
    settings_path: Optional[str] = None
    if primary.is_file():
        settings_path = ".claude/settings.json"
    elif local.is_file():
        settings_path = ".claude/settings.local.json"
    has_stop = False
    has_session_end = False
    for path in (primary, local):
        if not path.is_file():
            continue
        data = ledger.read_json(path, default={})
        has_stop = has_stop or _has_hook_entry(data, "Stop")
        has_session_end = has_session_end or _has_hook_entry(data, "SessionEnd")
    return {
        "settings_path": settings_path,
        "has_stop": has_stop,
        "has_session_end": has_session_end,
    }


def _parse_plan_status(text: str) -> Optional[str]:
    lines = text.splitlines()
    raw: Optional[str] = None
    if lines and lines[0].strip() == "---":
        for line in lines[1:60]:
            if line.strip() == "---":
                break
            if ":" in line and not line[0].isspace():
                key, value = line.split(":", 1)
                if key.strip().lower() == "status":
                    raw = value.strip()
                    break
    if raw is None:
        for line in lines[:60]:
            match = re.match(
                r"^\s*(?:[-*]\s*)?(?:status|状态)\s*[:：]\s*(.+)$", line, re.IGNORECASE
            )
            if match:
                raw = match.group(1).strip()
                break
    if not raw:
        return None
    value = raw.strip().strip('"').strip("'").strip().lower()
    return STATUS_MAP.get(value, value)


def _scan_plans(root: Path, now: float) -> Dict[str, Any]:
    plans_dir = root / "plans"
    if not plans_dir.is_dir():
        return {"present": False, "count": 0, "stalled": []}
    try:
        entries = sorted(os.listdir(str(plans_dir)))
    except OSError:
        return {"present": True, "count": 0, "stalled": []}
    files: List[Path] = []
    for name in entries:
        if name.lower().endswith(".md") and (plans_dir / name).is_file():
            files.append(plans_dir / name)
    stalled: List[Dict[str, Any]] = []
    for path in files:
        head = _read_head_text(path, 4096) or ""
        if _parse_plan_status(head) != "in_progress":
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        days = int(max(0.0, now - mtime) // 86400)
        if days >= STALL_DAYS:
            stalled.append({"path": _to_posix_rel(root, path), "days": days})
    stalled.sort(key=lambda item: (-item["days"], item["path"]))
    return {"present": True, "count": len(files), "stalled": stalled}


# ---------------------------------------------------------------------------
# 入口：scan_project 与 CLI
# ---------------------------------------------------------------------------


def scan_project(root: Path, home: Optional[Path] = None) -> Dict[str, Any]:
    """扫描项目生成画像字典；home 默认 Path.home()，全局上下文只读统计。"""
    root_path = Path(root).resolve()
    home_path = Path(home).resolve() if home is not None else Path.home().resolve()
    now = time.time()
    manifests, detected = _scan_manifests(root_path)
    stacks = [stack for stack in STACK_ORDER if stack in detected] or ["unknown"]
    commands = _infer_commands(root_path, manifests, detected)
    instructions = _scan_instructions(root_path)
    always_context_chars = sum(item["chars"] for item in instructions["files"])
    return {
        "root": str(root_path),
        "vcs": _scan_vcs(root_path),
        "stacks": stacks,
        "commands": commands,
        "manifests": manifests,
        "instructions": instructions,
        "global_context": _scan_global_context(root_path, home_path),
        "always_context_chars": always_context_chars,
        "skills": {
            "project": _project_skills(root_path),
            "global_matches": _global_skill_matches(
                home_path, _keywords(root_path, stacks)
            ),
        },
        "hooks": _scan_hooks(root_path),
        "plans": _scan_plans(root_path, now),
        "harness": {"initialized": (root_path / ".harness").is_dir()},
    }


def _short_sha(head: Optional[str]) -> str:
    return head[:8] if head else "-"


def _format_context(profile: Dict[str, Any]) -> List[str]:
    instructions = profile.get("instructions") or {}
    files = instructions.get("files") or []
    lines = [
        "常驻上下文: {} 字符（指令文件 {} 个，ahac 区块 {} 字符）".format(
            profile.get("always_context_chars", 0), len(files), instructions.get("block_chars", 0)
        )
    ]
    for item in files:
        lines.append("  - {} ({} 字符)".format(item["path"], item["chars"]))
    return lines


def _format_global(profile: Dict[str, Any]) -> List[str]:
    items = profile.get("global_context") or []
    lines = ["全局上下文（只读，{} 项）:".format(len(items))]
    if not items:
        lines.append("  - 无")
    for item in items:
        lines.append("  - {} ({} 字符)".format(item["path"], item["chars"]))
    return lines


def _format_skills(profile: Dict[str, Any]) -> List[str]:
    skills = profile.get("skills") or {}
    matches = skills.get("global_matches") or []
    lines = ["项目 skills: " + (", ".join(skills.get("project") or []) or "无")]
    lines.append("全局 skills 匹配（{} 项）:".format(len(matches)))
    if not matches:
        lines.append("  - 无")
    for match in matches:
        lines.append("  - {}: {}".format(match["name"], match["purpose"]))
    return lines


def _format_plans(profile: Dict[str, Any]) -> List[str]:
    plans = profile.get("plans") or {}
    stalled = plans.get("stalled") or []
    lines = [
        "plans: 存在={} 数量={} 停滞={}".format(
            "是" if plans.get("present") else "否", plans.get("count", 0), len(stalled)
        )
    ]
    for item in stalled:
        lines.append("  - {} 停滞 {} 天".format(item["path"], item["days"]))
    return lines


def format_report(profile: Dict[str, Any]) -> str:
    """中文人类可读输出。"""
    lines: List[str] = ["项目画像: " + str(profile.get("root", ""))]
    vcs = profile.get("vcs") or {}
    dirty = vcs.get("dirty_files") or []
    lines.append(
        "VCS: {} 分支 {} HEAD {} 未提交文件 {}".format(
            vcs.get("kind") or "无",
            vcs.get("branch") or "-",
            _short_sha(vcs.get("head")),
            len(dirty),
        )
    )
    lines.append("技术栈: " + ", ".join(profile.get("stacks") or ["unknown"]))
    lines.append("清单: " + (", ".join(profile.get("manifests") or []) or "无"))
    commands = profile.get("commands") or {}
    lines.append(
        "命令线索: "
        + " ".join("{}={}".format(key, commands.get(key) or "-") for key in COMMAND_KEYS)
    )
    lines.extend(_format_context(profile))
    lines.extend(_format_global(profile))
    lines.extend(_format_skills(profile))
    hooks = profile.get("hooks") or {}
    lines.append(
        "hooks: {} Stop={} SessionEnd={}".format(
            hooks.get("settings_path") or "未配置",
            "是" if hooks.get("has_stop") else "否",
            "是" if hooks.get("has_session_end") else "否",
        )
    )
    lines.extend(_format_plans(profile))
    harness = profile.get("harness") or {}
    lines.append("harness: " + ("已初始化" if harness.get("initialized") else "未初始化"))
    return "\n".join(lines)


def run(args: Any) -> int:
    """ahac scan 子命令处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    profile = scan_project(Path(root))
    if getattr(args, "json", False):
        print(json.dumps(profile, ensure_ascii=False, indent=2))
    else:
        print(format_report(profile))
    return 0
