"""能力 skill 自动识别、复用、生成与实测证据（设计 §5.8）。

- ``detect_capabilities(root, profile)``：识别 build/run/debug/test 候选命令
  （kind、command、source、confidence）。优先级：项目脚本（根/build/scripts/tools 下
  build.sh/build.bat 等）→ README 命令 → 项目清单推断（package.json/Makefile/...）→
  CMake 兜底。只给有线索的能力，不臆造命令：例如无入口脚本的库项目不给 run，无调试线索的不给 debug。
- ``reconcile(root, profile, verify=False, home=None)``：写 ``.harness/capability-manifest.json``。
  复用优先：扫描项目 ``.claude/skills/*/SKILL.md`` 与全局 ``~/.claude/skills/*/SKILL.md``
  （可用 ``home`` 参数或 ``AHAC_HOME`` 环境变量注入）。仅当 skill 名称（或显式 frontmatter
  kind/tags）归属该能力类型，且其文本提到本项目识别到的技术栈关键词（如 node/npm、python、
  cmake、rust/cargo、go、dotnet/c#、java/maven/gradle）时才标 ``reused`` 且不生成；描述中的
  泛化关键词不算；缺失项生成 ``.claude/skills/<kind>-<slug>/SKILL.md``（带
  ``<!-- ahac:generated -->`` 标记）。幂等：重跑不重复生成、不覆盖复用 skill；命令未变时
  保留已验证状态。
- ``verify_manifest(root, runner=None)``：真实执行各候选命令（cwd=项目根、超时 60s），
  证据写 ``.harness/ledger/evidence/<id>/record.json``；exit 0 标 ``verified`` 并附证据 id，
  失败/异常/超时标 ``inferred`` 并记录失败原因。优先调用 Task 6 的
  ``evidence.add_evidence``，未实现时落同形状的最小记录。
- CLI：``ahac capabilities [--verify] [--json]``，中文表格列出类型/名称/状态/验证/证据/命令。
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
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import evidence, ledger, scan

AHAC_ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = AHAC_ROOT / "templates"

HARNESS_REL = ".harness"
MANIFEST_REL = ".harness/capability-manifest.json"
SKILLS_REL = ".claude/skills"
EVIDENCE_REL = ".harness/ledger/evidence"
GENERATED_MARKER = "<!-- ahac:generated -->"
TEMPLATE_NAME = "capability-skill.md"

KINDS = ("build", "run", "debug", "test")
KIND_LABELS = {"build": "构建", "run": "运行", "debug": "调试", "test": "测试"}
# 名称/显式 kind/tags 中识别能力类型：更具体的类型优先（如 run-tests 归 test 而非 run）
KIND_PRIORITY = ("test", "debug", "build", "run")
KIND_NAME_TOKENS = {
    "build": ("build", "compile"),
    "run": ("run", "start", "serve", "dev"),
    "debug": ("debug",),
    "test": ("test", "pytest", "jest"),
}
KIND_NAME_CJK = {
    "build": ("构建", "编译"),
    "run": ("运行", "启动"),
    "debug": ("调试",),
    "test": ("测试",),
}
# 复用相关性：skill 文本必须提到本项目的技术栈关键词，避免无关全局 skill 劫持
STACK_ORDER = ("node", "python", "cmake", "rust", "go", "dotnet", "java", "make")
STACK_MANIFEST_FILES = {
    "node": ("package.json",),
    "python": (
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "Pipfile",
        "tox.ini",
        "pytest.ini",
        "conftest.py",
    ),
    "cmake": ("CMakeLists.txt",),
    "rust": ("Cargo.toml",),
    "go": ("go.mod",),
    "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
    "make": ("Makefile", "makefile", "GNUmakefile"),
}
STACK_RELEVANCE_KEYWORDS = {
    "node": ("npm", "node", "javascript", "typescript"),
    "python": ("python", "pytest", "pyproject"),
    "cmake": ("cmake",),
    "rust": ("cargo", "rust"),
    "go": ("golang", "go"),
    "dotnet": ("dotnet", "c#"),
    "java": ("maven", "gradle", "java"),
    "make": ("make", "makefile"),
}
# CMakePresets 名称来自不受信的 JSON：只允许安全字符，否则回退到无 preset 命令
SAFE_PRESET_NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
SAFE_CMAKE_DIR_RE = re.compile(r"^[A-Za-z0-9_./-]+$")
VERIFIED_STATES = ("verified", "inferred", "unknown", "partial")
CROSS_PLATFORM_WARNING = (
    "跨平台：仅实测当前主机，另一端必须在对应平台实机/CI 验证并留证据；未实测端不得把待办标 completed"
)
# 脚本文件名主干平台标记（token 级）：用于识别跨平台脚本对（如 build_win.bat + build_linux.sh）
PLATFORM_TOKEN_MAP = {
    "windows": ("win", "windows", "win32", "msvc", "vs"),
    "linux": ("linux", "ubuntu", "uos", "kylin"),
    "macos": ("mac", "macos", "osx", "darwin"),
}
PLATFORM_ORDER = ("windows", "linux", "macos")

# 项目脚本识别（优先级最高：项目自带构建/运行/测试/调试脚本比清单推断更可靠）
PROJECT_SCRIPT_EXTS = (".sh", ".bat", ".cmd", ".ps1", ".py")
PROJECT_SCRIPT_SKIP_DIRS = {
    "node_modules",
    "venv",
    ".venv",
    "__pycache__",
    "site-packages",
    ".git",
    ".hg",
    ".svn",
}
PROJECT_SCRIPT_DIR_NAMES = ("build", "scripts", "tools")
PROJECT_SCRIPT_MAX_DEPTH = 2
SCRIPT_KIND_TOKENS = {
    "build": ("build", "compile", "构建", "编译"),
    "run": ("run", "start", "serve", "启动", "运行"),
    "debug": ("debug", "调试"),
    "test": ("test", "tests", "pytest", "unittest", "测试"),
}
SCRIPT_KIND_PRIORITY = ("test", "debug", "build", "run")

# README 命令识别（优先级次于项目脚本、高于清单推断）
README_MAX_BYTES = 102400
README_PREFERRED_NAMES = ("readme.md", "readme.rst", "readme", "readme.txt")
CD_PREFIX_RE = re.compile(r"^cd\s+\S+\s*(?:&&|;)\s*")
README_SCRIPT_PREFIX = (
    r"(?:\./|\.\\|bash\s+|sh\s+|python3?\s+|cmd\s+/c\s+|"
    r"powershell(?:\.exe)?\s+(?:-ExecutionPolicy\s+\S+\s+)?(?:-File\s+)?)"
)


def _readme_script_re(stems: Tuple[str, ...]) -> str:
    """README 里的脚本命令：.sh/.py/.ps1 需带显式解释器或 ./ 前缀，.bat/.cmd 可裸写。"""
    stem_alt = "|".join(re.escape(s) for s in stems)
    return (
        r"^(?:"
        + README_SCRIPT_PREFIX
        + r"(?:\S*[/\\])?(?:"
        + stem_alt
        + r")\.(?:sh|py|ps1)"
        + r"|(?:"
        + README_SCRIPT_PREFIX
        + r")?(?:\S*[/\\])?(?:"
        + stem_alt
        + r")\.(?:bat|cmd))(?:\s|$)"
    )


README_CMD_PATTERNS: Dict[str, Tuple[re.Pattern, ...]] = {
    "test": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"^(?:pytest|py\.test)\b",
            r"^python3?\s+-m\s+(?:pytest|unittest)\b",
            r"^python3?\s+pytest\b",
            r"^npm\s+(?:test|run\s+test)\b",
            r"^yarn\s+(?:run\s+)?test\b",
            r"^pnpm\s+(?:run\s+)?test\b",
            r"^cargo\s+test\b",
            r"^go\s+test\b",
            r"^ctest\b",
            r"^make\s+test\b",
            r"^dotnet\s+test\b",
            r"^mvn\b.*\btest\b",
            r"^(?:\./)?gradlew?\s+test\b",
            r"^(?:tox|jest|vitest)\b",
            r"^npx\s+(?:jest|vitest)\b",
            _readme_script_re(("test",)),
        )
    ),
    "debug": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"^npm\s+run\s+debug\b",
            r"^yarn\s+(?:run\s+)?debug\b",
            r"^pnpm\s+(?:run\s+)?debug\b",
            r"^make\s+debug\b",
            r"^(?:gdb|lldb)\b",
            r"^python3?\s+-m\s+pdb\b",
            _readme_script_re(("debug",)),
        )
    ),
    "run": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"^npm\s+(?:start\b|run\s+(?:start|dev|serve)\b)",
            r"^yarn\s+(?:start|dev|serve)\b",
            r"^pnpm\s+(?:start|dev|serve|run\s+(?:start|dev|serve))\b",
            r"^dotnet\s+run\b",
            r"^cargo\s+run\b",
            r"^go\s+run\b",
            r"^java\s+-jar\b",
            r"^python3?\s+(?:main|app|run|server)\.py(?:\s|$)",
            r"^flask\s+run\b",
            r"^uvicorn\b",
            r"^make\s+(?:run|start|dev|serve)\b",
            r"^(?:npx\s+)?electron\s+\.(?:\s|$)",
            _readme_script_re(("run", "start", "serve")),
        )
    ),
    "build": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"^cmake\s+(?:-S\b|--build\b|-B\b|-G\b|\.{1,2}(?:\s|$))",
            r"^ninja\b",
            r"^meson\s+compile\b",
            r"^npm\s+run\s+(?:build|compile)\b",
            r"^yarn\s+(?:run\s+)?(?:build|compile)\b",
            r"^pnpm\s+(?:run\s+)?(?:build|compile)\b",
            r"^cargo\s+build\b",
            r"^go\s+build\b",
            r"^dotnet\s+build\b",
            r"^mvn\b.*\b(?:package|install|compile)\b",
            r"^(?:\./)?gradlew?\s+build\b",
            r"^make\b",
            _readme_script_re(("build",)),
        )
    ),
}

TIMEOUT_S = 60
EVIDENCE_HEAD_CHARS = 2000
MAX_SKILL_HEAD_BYTES = 8192

MAKEFILE_TARGET_RE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:(?!=)")
ADD_EXECUTABLE_RE = re.compile(r"\badd_executable\s*\(\s*([A-Za-z0-9_.-]+)", re.IGNORECASE)
GO_MAIN_RE = re.compile(r"(?m)^\s*package\s+main\b")
CS_OUTPUT_EXE_RE = re.compile(
    r"<OutputType>\s*(Exe|WinExe)\s*</OutputType>", re.IGNORECASE
)
CS_TEST_RE = re.compile(r"xunit|nunit|mstest|microsoft\.net\.test\.sdk|<IsTestProject>\s*true", re.IGNORECASE)

KIND_SCENARIOS = {
    "build": "项目需要编译/打包/生成构建产物时使用；例如改动源码后重新构建可执行文件、库或前端产物。",
    "run": "本地启动或运行项目入口时使用；例如手动验证功能、配合调试或收集运行日志。",
    "debug": "需要调试会话（断点/单步）定位问题时使用；仅给出识别到的调试入口，具体断点操作按项目工具链习惯。",
    "test": "运行自动化测试做回归验证时使用；验证改动是否通过既有测试。",
}
KIND_PREREQUISITES = {
    "build": "项目声明的工具链与依赖已安装（参见清单/README）；在项目根目录执行。",
    "run": "已完成构建（如需要产物）；运行所需依赖、端口与环境变量就绪。",
    "debug": "调试器或调试脚本可用（gdb / python -m pdb / npm 调试脚本等）；需要时使用调试构建。",
    "test": "测试框架与依赖已安装；测试数据/环境就绪。",
}
KIND_ARTIFACTS = {
    "build": "构建产物通常在项目构建输出目录（如 build/、dist/、target/、bin/）；命令输出与退出码记录在证据 `.harness/ledger/evidence/<证据 id>/record.json`。",
    "run": "前台运行时日志输出到终端 stdout/stderr；常驻服务请手动启动/停止；实测记录（含超时/失败原因）见 `.harness/ledger/evidence/<证据 id>/record.json`。",
    "debug": "调试会话日志与断点信息由调试器输出到终端；实测证据见 `.harness/ledger/evidence/<证据 id>/record.json`。",
    "test": "测试结果输出到 stdout/stderr（含失败用例）；覆盖率/报告等产物视测试配置而定；实测证据见 `.harness/ledger/evidence/<证据 id>/record.json`。",
}
KIND_COMMON_ERRORS = {
    "build": "命令不存在 → 安装对应工具链；依赖缺失 → 按清单安装依赖；路径含空格 → 给路径加引号；权限不足 → 检查目录权限。",
    "run": "端口被占用 → 更换端口或停止占用进程；缺少构建产物 → 先执行 build；环境变量未设置 → 按 README 配置。",
    "debug": "调试器未安装 → 安装 gdb/pdb 等对应工具；缺少调试符号 → 使用 Debug 构建；命令挂起 → 手动结束调试进程。",
    "test": "测试框架未安装 → 安装测试依赖；未发现测试 → 检查测试目录/命名约定；用例失败 → 查看失败输出并修复。",
}
VERIFY_HINT = (
    "在项目根目录运行 `python .harness/scripts/ahac.py capabilities --verify` 可重新实测并更新证据："
    "实测通过标 verified 并附证据 id，失败/未跑通保持 inferred 并记录失败原因。"
)

DEFAULT_SKILL_TEMPLATE = """---
name: {{name}}
description: {{description}}
---

<!-- ahac:generated -->
# {{title}}

## 适用场景
{{scenario}}

## 前置条件
{{prerequisites}}

## 命令
```bash
{{command}}
```

- 项目根目录：`{{root}}`
- 识别来源：{{source}}

## 产物与日志位置
{{artifacts}}

## 常见错误
{{common_errors}}

## 验证方式
{{verify_hint}}

## 来源与状态
- 来源：{{source}}
- 状态：{{status_line}}
- 证据：{{evidence_line}}
"""


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _add(
    out: Dict[str, Dict[str, Any]],
    kind: str,
    command: str,
    source: str,
    confidence: str,
    platforms: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """每个能力类型只保留首个（优先级最高的）候选；``platforms`` 仅跨平台脚本候选携带。"""
    if kind in out:
        return
    entry: Dict[str, Any] = {
        "kind": kind,
        "command": command,
        "source": source,
        "confidence": confidence if confidence in ("high", "low") else "low",
    }
    if platforms is not None:
        entry["platforms"] = platforms
    out[kind] = entry


def _is_windows() -> bool:
    """当前主机是否为 Windows（CMake 的 gdb 调试候选仅 POSIX 适用）。"""
    return os.name == "nt" or sys.platform.startswith("win")


def _variant(
    platform: str,
    command: str,
    source: str,
    confidence: str = "high",
) -> Dict[str, Any]:
    return {
        "platform": platform,
        "command": command,
        "source": source,
        "confidence": confidence if confidence in ("high", "low") else "low",
        "status": "untested",
        "evidence": None,
        "notes": "",
    }


def _has_script(scripts: Dict[str, Any], name: str) -> bool:
    value = scripts.get(name)
    return isinstance(value, str) and bool(value.strip())


def _read_text(path: Path) -> str:
    return scan._read_text(path) or ""


# ---------------------------------------------------------------------------
# 能力识别
# ---------------------------------------------------------------------------


def _camel_split_tokenize(stem: str) -> set:
    """按分隔符与驼峰边界切分文件名主干，用于脚本分类（token 级匹配）。"""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", stem)
    return {seg.lower() for seg in re.split(r"[^A-Za-z0-9]+", spaced) if seg}


def _script_kind(stem: str) -> str:
    """按文件名主干关键词归类脚本能力类型；无线索返回空串。"""
    tokens = _camel_split_tokenize(stem)
    lower = stem.lower()
    found = set()
    for kind, keywords in SCRIPT_KIND_TOKENS.items():
        for kw in keywords:
            if kw.isascii():
                if kw in tokens:
                    found.add(kind)
                    break
            elif kw in lower:
                found.add(kind)
                break
    for kind in SCRIPT_KIND_PRIORITY:
        if kind in found:
            return kind
    return ""


def _script_platform(stem: str) -> str:
    """按文件名主干 token 识别脚本所属平台；无平台标记返回 ``any``。"""
    tokens = _camel_split_tokenize(stem)
    for platform in PLATFORM_ORDER:
        for token in PLATFORM_TOKEN_MAP[platform]:
            if token in tokens:
                return platform
    return "any"


def _quote_path(path: str) -> str:
    return '"' + path + '"' if any(ch.isspace() for ch in path) else path


def _script_command(rel_posix: str, ext: str) -> str:
    """把脚本相对路径转成跨平台可执行命令（cwd=项目根，shell=True）。"""
    if ext == ".sh":
        return "bash " + _quote_path(rel_posix)
    if ext == ".py":
        return "python " + _quote_path(rel_posix)
    if ext == ".ps1":
        return "powershell -ExecutionPolicy Bypass -File " + _quote_path(rel_posix)
    # .bat/.cmd：必须带 .\ 前缀（NoDefaultCurrentDirectoryInExePath=1 时裸名找不到），
    # 且 Windows cmd 不把 / 当路径分隔符，嵌套路径用反斜杠
    return _quote_path(".\\" + rel_posix.replace("/", "\\"))


def _script_ext_rank(ext: str) -> int:
    """同目录多个同名不同后缀脚本时，优先当前平台原生可执行格式。"""
    if os.name == "nt":
        order = (".bat", ".cmd", ".ps1", ".py", ".sh")
    else:
        order = (".sh", ".py", ".bat", ".cmd", ".ps1")
    return order.index(ext) if ext in order else len(order)


def _is_script_candidate(path: Path) -> bool:
    if not path.is_file() or path.name.startswith("."):
        return False
    return path.suffix.lower() in PROJECT_SCRIPT_EXTS


def _collect_script_candidates(root: Path) -> List[Path]:
    """按优先级收集候选脚本：项目根 → build/（及 build_*/）→ scripts/ → tools/。"""
    collected: List[Path] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if _is_script_candidate(entry):
            collected.append(entry)

    try:
        build_like = sorted(
            (
                p
                for p in root.iterdir()
                if p.is_dir()
                and not p.name.startswith(".")
                and re.match(r"^build[_-]", p.name.lower())
            ),
            key=lambda p: p.name.lower(),
        )
    except OSError:
        build_like = []
    # build/ 排最前，随后 build_* 变体，再 scripts/、tools/
    ordered: List[Path] = []
    for name in PROJECT_SCRIPT_DIR_NAMES:
        if name == "scripts":
            ordered.extend(build_like)
        candidate = root / name
        if candidate.is_dir() and candidate not in ordered:
            ordered.append(candidate)

    for base_dir in ordered:
        try:
            walker = os.walk(str(base_dir))
            for dirpath, dirnames, filenames in walker:
                current = Path(dirpath)
                rel_dir = current.relative_to(base_dir)
                depth = len(rel_dir.parts) + 1  # 文件相对候选目录的深度
                if depth > PROJECT_SCRIPT_MAX_DEPTH:
                    dirnames[:] = []
                    continue
                dirnames[:] = sorted(
                    d
                    for d in dirnames
                    if not d.startswith(".") and d.lower() not in PROJECT_SCRIPT_SKIP_DIRS
                )
                for name in sorted(filenames):
                    if name.startswith("."):
                        continue
                    path = current / name
                    if _is_script_candidate(path):
                        collected.append(path)
        except OSError:
            continue
    return collected


def _detect_project_scripts(root: Path, out: Dict[str, Dict[str, Any]]) -> None:
    """识别项目自带脚本（build.sh/build.bat/run.py 等），优先于清单推断。

    同一能力类型若存在多个平台标记脚本（如 build_win.bat + build_linux.sh），
    生成带 ``platforms`` 变体列表的跨平台候选；顶层 ``command`` 取当前主机变体（或首个）。
    """
    grouped: Dict[Path, List[Path]] = {}
    root_paths: List[Path] = []
    for path in _collect_script_candidates(root):
        parent = path.parent
        if parent == root:
            root_paths.append(path)
        else:
            # 同属一个候选目录组：相对成组的顶层目录（如 build/、build_linux/）
            top = path.relative_to(root).parts[0]
            grouped.setdefault(root / top, []).append(path)

    ordered: List[Tuple[Path, List[Path]]] = [(root, root_paths)]
    def _group_key(p: Path) -> Tuple[int, str]:
        name = p.name.lower()
        if name == "build":
            return (0, name)
        if name.startswith("build_") or name.startswith("build-"):
            return (1, name)
        if name == "scripts":
            return (2, name)
        if name == "tools":
            return (3, name)
        return (4, name)
    for dir_path in sorted(grouped, key=_group_key):
        ordered.append((dir_path, grouped[dir_path]))

    # 每个类型按平台收集变体（同一平台保留首个命中的脚本，保持原有优先级）
    variants_by_kind: Dict[str, Dict[str, Dict[str, Any]]] = {}
    kind_order: List[str] = []
    for base_dir, paths in ordered:
        ranked = sorted(
            paths,
            key=lambda p: (
                len(p.relative_to(base_dir).parts),
                _script_ext_rank(p.suffix.lower()),
                p.relative_to(base_dir).as_posix().lower(),
            ),
        )
        for path in ranked:
            kind = _script_kind(path.stem)
            if not kind:
                continue
            platform = _script_platform(path.stem)
            per_kind = variants_by_kind.setdefault(kind, {})
            if platform in per_kind:
                continue
            rel_posix = path.relative_to(root).as_posix()
            per_kind[platform] = _variant(
                platform,
                _script_command(rel_posix, path.suffix.lower()),
                "project script " + rel_posix,
                "high",
            )
            if kind not in kind_order:
                kind_order.append(kind)

    host = evidence.current_platform()
    for kind in kind_order:
        per_kind = variants_by_kind[kind]
        tagged = [per_kind[p] for p in PLATFORM_ORDER if p in per_kind]
        # 存在平台标记脚本时以各平台脚本为准；否则为单一平台无关（any）脚本
        chosen = tagged if tagged else [per_kind["any"]]
        primary = next((v for v in chosen if v["platform"] == host), None)
        if primary is None:
            primary = next((v for v in chosen if v["platform"] == "any"), chosen[0])
        if len(chosen) == 1:
            source = chosen[0]["source"]
        else:
            rels = [str(v["source"]).replace("project script ", "", 1) for v in chosen]
            source = "project script " + ", ".join(rels)
        _add(out, kind, primary["command"], source, "high", platforms=chosen)


def _find_readme(root: Path) -> Optional[Path]:
    try:
        files = [p for p in root.iterdir() if p.is_file()]
    except OSError:
        return None
    names: List[Tuple[int, str, Path]] = []
    for path in files:
        lower = path.name.lower()
        if lower in README_PREFERRED_NAMES:
            names.append((README_PREFERRED_NAMES.index(lower), lower, path))
        elif lower.startswith("readme."):
            names.append((len(README_PREFERRED_NAMES), lower, path))
    if not names:
        return None
    names.sort(key=lambda item: (item[0], item[1]))
    return names[0][2]


def _read_head_bytes(path: Path, max_bytes: int) -> str:
    try:
        with open(str(path), "rb") as fh:
            data = fh.read(max_bytes)
    except OSError:
        return ""
    if b"\x00" in data[:2048]:
        return ""
    return data.decode("utf-8", errors="replace").lstrip("\ufeff")


def _readme_command_lines(text: str) -> List[str]:
    """从 README 提取候选命令：围栏代码块内逐行、`$ ` 提示行、行内反引号内容。"""
    candidates: List[str] = []
    fence_char = ""
    fence_len = 0
    for raw in text.splitlines():
        stripped = raw.strip()
        fence = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            marker = fence.group(1)
            if not fence_char:
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                fence_char = ""
                fence_len = 0
            continue
        if fence_char:
            candidates.append(stripped)
            continue
        if stripped.startswith("$ "):
            candidates.append(stripped[2:].strip())
            continue
        for match in re.finditer(r"`([^`\n]+)`", raw):
            candidates.append(match.group(1).strip())
    return candidates


def _clean_readme_command(line: str) -> str:
    cmd = line.strip()
    if cmd.startswith("$ "):
        cmd = cmd[2:].strip()
    if not cmd or cmd == "$":
        return ""
    if cmd.startswith(("#", "//", "<!--", ">")):
        return ""
    return cmd


def _strip_cd_prefix(cmd: str) -> str:
    rest = cmd
    while True:
        match = CD_PREFIX_RE.match(rest)
        if not match:
            return rest
        rest = rest[match.end():]


def _classify_readme_command(cmd: str) -> str:
    probe = _strip_cd_prefix(cmd.strip())
    if not probe:
        return ""
    for kind in ("test", "debug", "run", "build"):
        for pattern in README_CMD_PATTERNS[kind]:
            if pattern.match(probe):
                return kind
    return ""


def _detect_readme(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    """从 README 代码块/提示行/inline code 识别 build/run/test/debug 命令。"""
    readme = _find_readme(root)
    if readme is None:
        return
    text = _read_head_bytes(readme, README_MAX_BYTES)
    if not text:
        return
    for raw in _readme_command_lines(text):
        cmd = _clean_readme_command(raw)
        if not cmd:
            continue
        kind = _classify_readme_command(cmd)
        if kind:
            _add(out, kind, cmd, readme.name, "high")


def _detect_node(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    data = ledger.read_json(root / "package.json", default=None)
    if not isinstance(data, dict):
        return
    scripts = data.get("scripts")
    if not isinstance(scripts, dict):
        return
    if _has_script(scripts, "build"):
        _add(out, "build", "npm run build", "package.json scripts.build", "high")
    elif _has_script(scripts, "compile"):
        _add(out, "build", "npm run compile", "package.json scripts.compile", "high")

    run_source = ""
    if _has_script(scripts, "start"):
        _add(out, "run", "npm start", "package.json scripts.start", "high")
        run_source = "start"
    elif _has_script(scripts, "run"):
        _add(out, "run", "npm run run", "package.json scripts.run", "high")
        run_source = "run"
    elif _has_script(scripts, "dev"):
        _add(out, "run", "npm run dev", "package.json scripts.dev", "high")
        run_source = "dev"
    elif _has_script(scripts, "serve"):
        _add(out, "run", "npm run serve", "package.json scripts.serve", "high")
        run_source = "serve"

    if _has_script(scripts, "debug"):
        _add(out, "debug", "npm run debug", "package.json scripts.debug", "high")
    elif _has_script(scripts, "dev") and run_source != "dev":
        # 已有 start/run/serve 时，dev 脚本通常用于本地调试/开发模式
        _add(out, "debug", "npm run dev", "package.json scripts.dev", "low")

    if _has_script(scripts, "test"):
        _add(out, "test", "npm test", "package.json scripts.test", "high")


def _makefile_targets(root: Path) -> List[str]:
    text = _read_text(root / "Makefile")
    if not text:
        return []
    targets: List[str] = []
    for line in text.splitlines():
        match = MAKEFILE_TARGET_RE.match(line)
        if match and match.group(1) not in targets:
            targets.append(match.group(1))
    return targets


def _detect_makefile(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    targets = _makefile_targets(root)
    if not targets:
        return
    wanted = {
        "build": ("build", "compile"),
        "run": ("run", "start", "dev", "serve"),
        "debug": ("debug",),
        "test": ("test",),
    }
    for kind in KINDS:
        for name in wanted[kind]:
            if name in targets:
                _add(out, kind, "make " + name, "Makefile target " + name, "high")
                break


def _has_python_tests(root: Path) -> bool:
    for base, max_files in ((root, 300), (root / "tests", 200), (root / "test", 200)):
        if not base.is_dir():
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(str(base)):
                rel_depth = len(Path(dirpath).parts) - len(base.parts)
                if rel_depth >= 2:
                    dirnames[:] = []
                for name in filenames:
                    if name.lower().startswith("test_") and name.endswith(".py"):
                        return True
                    if name.lower().endswith("_test.py"):
                        return True
                if base != root:
                    break
        except OSError:
            continue
    return False


def _python_entry(root: Path) -> Optional[Dict[str, str]]:
    """识别 python 入口：main.py/app.py 或 *／src/* 包下的 __main__.py。"""
    for name in ("main.py", "app.py"):
        if (root / name).is_file():
            return {
                "run": "python " + name,
                "debug": "python -m pdb " + name,
                "source": name,
            }
    candidates: List[Tuple[str, str]] = []
    for base, prefix in ((root, ""), (root / "src", "src/")):
        if not base.is_dir():
            continue
        try:
            entries = sorted(os.listdir(str(base)))
        except OSError:
            continue
        for top in entries:
            if top.startswith(".") or top in ("__pycache__", "tests", "test", "src"):
                continue
            pkg = base / top
            if pkg.is_dir() and (pkg / "__main__.py").is_file():
                candidates.append(("python -m " + top, prefix + top + "/__main__.py"))
    if candidates:
        run_cmd, source = candidates[0]
        return {"run": run_cmd, "debug": "", "source": source}
    return None


def _detect_python(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    markers = (
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "Pipfile",
        "tox.ini",
        "pytest.ini",
        "conftest.py",
    )
    if not any((root / name).is_file() for name in markers):
        return

    if (root / "pyproject.toml").is_file():
        _add(out, "build", "python -m build", "pyproject.toml", "high")
    elif (root / "setup.py").is_file():
        _add(out, "build", "python setup.py build", "setup.py", "low")

    # 测试：显式 pytest 线索标 high，仅发现测试文件标 low
    test_source = ""
    for name in ("pyproject.toml", "tox.ini", "setup.cfg", "pytest.ini", "requirements.txt", "Pipfile"):
        text = _read_text(root / name).lower()
        if text and "pytest" in text:
            test_source = name
            break
    if not test_source and (root / "conftest.py").is_file():
        test_source = "conftest.py"
    if test_source:
        _add(out, "test", "python -m pytest", test_source, "high")
    elif _has_python_tests(root):
        _add(out, "test", "python -m pytest", "tests/ (test_*.py)", "low")

    entry = _python_entry(root)
    if entry is not None:
        _add(out, "run", entry["run"], entry["source"], "low")
        if entry.get("debug"):
            _add(out, "debug", entry["debug"], entry["source"] + " (pdb)", "low")


def _valid_preset_name(value: Any) -> str:
    """仅接受安全字符的 preset 名；含空格/分号/分隔符等注入风险的一律拒绝。"""
    if not isinstance(value, str):
        return ""
    name = value.strip()
    if not name or not SAFE_PRESET_NAME_RE.match(name):
        return ""
    return name


def _first_preset_item(presets: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(presets, list):
        return None
    for item in presets:
        if not isinstance(item, dict) or item.get("hidden") is True:
            continue
        if _valid_preset_name(item.get("name")):
            return item
    return None


def _first_preset_name(presets: Any) -> str:
    item = _first_preset_item(presets)
    if item is None:
        return ""
    return _valid_preset_name(item.get("name"))


def _safe_build_dir(raw: Any) -> str:
    """把 preset binaryDir 规范为安全的相对构建目录；不安全/绝对/含 .. 时回退 build。"""
    if not isinstance(raw, str):
        return "build"
    value = raw.strip().replace("\\", "/")
    prefix = "${sourceDir}/"
    if value.startswith(prefix):
        value = value[len(prefix):]
    elif value == "${sourceDir}":
        value = ""
    value = value.rstrip("/")
    if not value or value == ".":
        return "build"
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return "build"
    if ".." in value.split("/"):
        return "build"
    if not SAFE_CMAKE_DIR_RE.match(value):
        return "build"
    return value


def _configure_binary_dir(
    presets_data: Any,
    build_preset_name: str = "",
    configure_preset_name: str = "",
) -> str:
    """取 buildPreset 对应（或首个）configurePreset 的 binaryDir，回退 build。"""
    if not isinstance(presets_data, dict):
        return "build"
    if not configure_preset_name and build_preset_name:
        build_presets = presets_data.get("buildPresets")
        if isinstance(build_presets, list):
            for item in build_presets:
                if (
                    isinstance(item, dict)
                    and _valid_preset_name(item.get("name")) == build_preset_name
                ):
                    configure_preset_name = _valid_preset_name(item.get("configurePreset"))
                    if configure_preset_name:
                        break
    configure_presets = presets_data.get("configurePresets")
    chosen: Optional[Dict[str, Any]] = None
    if configure_preset_name and isinstance(configure_presets, list):
        for item in configure_presets:
            if (
                isinstance(item, dict)
                and _valid_preset_name(item.get("name")) == configure_preset_name
            ):
                chosen = item
                break
    if chosen is None:
        chosen = _first_preset_item(configure_presets)
    if chosen is None:
        return "build"
    return _safe_build_dir(chosen.get("binaryDir"))


def _detect_cmake(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    cmake_lists = root / "CMakeLists.txt"
    if not cmake_lists.is_file():
        return
    text = _read_text(cmake_lists)

    presets_data = ledger.read_json(root / "CMakePresets.json", default=None)
    if not isinstance(presets_data, dict):
        presets_data = None
    build_preset = ""
    configure_preset = ""
    if presets_data is not None:
        build_preset = _first_preset_name(presets_data.get("buildPresets"))
        configure_preset = _first_preset_name(presets_data.get("configurePresets"))
    build_dir = "build"
    if build_preset:
        build_dir = _configure_binary_dir(presets_data, build_preset_name=build_preset)
        _add(
            out,
            "build",
            "cmake --build --preset " + build_preset,
            "CMakePresets.json buildPresets",
            "high",
        )
    elif configure_preset:
        build_dir = _configure_binary_dir(
            presets_data, configure_preset_name=configure_preset
        )
        _add(
            out,
            "build",
            "cmake --preset {} && cmake --build {}".format(configure_preset, build_dir),
            "CMakePresets.json configurePresets",
            "high",
        )
    if "build" not in out:
        _add(
            out,
            "build",
            "cmake -S . -B build && cmake --build build",
            "CMakeLists.txt",
            "high",
        )

    strong_test = bool(
        re.search(r"\benable_testing\s*\(", text, re.IGNORECASE)
        or re.search(r"\badd_test\s*\(", text, re.IGNORECASE)
        or re.search(r"\binclude\s*\(\s*ctest\b", text, re.IGNORECASE)
    )
    # 只有强测试线索（enable_testing/add_test/include(CTest)）才给 test 候选
    if strong_test:
        _add(
            out,
            "test",
            "ctest --test-dir " + build_dir,
            "CMakeLists.txt test 声明",
            "high",
        )

    # gdb 调试命令仅 POSIX 适用；Windows/VS2019 无 gdb，不生成该 debug 候选
    match = ADD_EXECUTABLE_RE.search(text)
    if match and "${" not in match.group(1) and not _is_windows():
        target = match.group(1)
        _add(
            out,
            "debug",
            "gdb {}/{}".format(build_dir, target),
            "CMakeLists.txt add_executable " + target,
            "low",
        )


def _detect_rust(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    cargo_toml = root / "Cargo.toml"
    if not cargo_toml.is_file():
        return
    text = _read_text(cargo_toml)
    _add(out, "build", "cargo build", "Cargo.toml", "high")
    _add(out, "test", "cargo test", "Cargo.toml", "high")
    if (root / "src" / "main.rs").is_file():
        _add(out, "run", "cargo run", "src/main.rs", "high")
    elif re.search(r"\[\[\s*bin\s*\]\]", text):
        _add(out, "run", "cargo run", "Cargo.toml [[bin]]", "high")
    elif (root / "src" / "bin").is_dir():
        _add(out, "run", "cargo run", "src/bin/", "high")


def _detect_go(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    if not (root / "go.mod").is_file():
        return
    _add(out, "build", "go build ./...", "go.mod", "high")
    _add(out, "test", "go test ./...", "go.mod", "high")
    try:
        go_files = sorted(
            p for p in root.iterdir() if p.is_file() and p.name.endswith(".go")
        )
    except OSError:
        go_files = []
    for path in go_files:
        if GO_MAIN_RE.search(_read_text(path)):
            _add(out, "run", "go run .", "go.mod + package main", "high")
            break


def _detect_dotnet(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    try:
        entries = sorted(p for p in root.iterdir() if p.is_file())
    except OSError:
        return
    projects = [p for p in entries if p.suffix.lower() in (".csproj", ".sln")]
    if not projects:
        return
    blob = "\n".join(_read_text(p) for p in projects)
    names = " ".join(p.name.lower() for p in projects)
    _add(out, "build", "dotnet build", projects[0].name, "high")
    if CS_OUTPUT_EXE_RE.search(blob):
        _add(out, "run", "dotnet run", projects[0].name + " OutputType Exe", "high")
    if CS_TEST_RE.search(blob) or "test" in names:
        _add(out, "test", "dotnet test", projects[0].name, "high")


def _detect_java(root: Path, out: Dict[str, Dict[str, str]]) -> None:
    if (root / "pom.xml").is_file():
        _add(out, "build", "mvn package", "pom.xml", "high")
        _add(out, "test", "mvn test", "pom.xml", "high")
        return
    gradle_file = None
    for name in ("build.gradle", "build.gradle.kts"):
        if (root / name).is_file():
            gradle_file = name
            break
    if gradle_file is None:
        return
    gradle = "./gradlew" if (root / "gradlew").is_file() else "gradle"
    _add(out, "build", gradle + " build", gradle_file, "high")
    _add(out, "test", gradle + " test", gradle_file, "high")


def detect_capabilities(root: Path, profile: Optional[dict] = None) -> List[Dict[str, Any]]:
    """按项目清单识别能力候选；每个能力类型最多一条，无线索的类型跳过。

    ``profile`` 为 ``scan.scan_project`` 结果（可为 None）；识别直接读取清单文件，
    保留参数以符合统一接口并便于后续与图像信息对齐。
    """
    root_path = Path(root).resolve()
    out: Dict[str, Dict[str, Any]] = {}
    # 优先级：项目脚本 → README 命令 → 清单/manifest 推断（CMake 仅作兜底）
    _detect_project_scripts(root_path, out)
    _detect_readme(root_path, out)
    _detect_node(root_path, out)
    _detect_makefile(root_path, out)
    _detect_python(root_path, out)
    _detect_cmake(root_path, out)
    _detect_rust(root_path, out)
    _detect_go(root_path, out)
    _detect_dotnet(root_path, out)
    _detect_java(root_path, out)
    return [out[kind] for kind in KINDS if kind in out]


# ---------------------------------------------------------------------------
# 复用匹配
# ---------------------------------------------------------------------------


def _resolve_home(home: Optional[Any]) -> Path:
    """全局 skills 目录的 home：显式参数 > AHAC_HOME 环境变量 > Path.home()。"""
    if home is not None:
        return Path(home).resolve()
    env_home = os.environ.get("AHAC_HOME")
    if env_home:
        return Path(env_home).resolve()
    return Path.home().resolve()


def _display_path(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (ValueError, OSError):
        return path.resolve().as_posix()


def _detect_project_stacks(root: Path) -> List[str]:
    """按项目根清单文件识别技术栈（用于复用相关性校验）。"""
    stacks: List[str] = []
    for stack in STACK_ORDER:
        for name in STACK_MANIFEST_FILES.get(stack, ()):
            if (root / name).is_file():
                stacks.append(stack)
                break
    try:
        entries = os.listdir(str(root))
    except OSError:
        entries = []
    for entry in entries:
        if (
            entry.lower().endswith((".csproj", ".sln"))
            and (root / entry).is_file()
            and "dotnet" not in stacks
        ):
            stacks.append("dotnet")
    return stacks


def _kinds_from_text(text: str) -> List[str]:
    """从名称/tags 文本中提取显式类型 token（按 KIND_PRIORITY 顺序）；描述性长句不参与。"""
    lower = text.lower()
    segments = set(seg for seg in re.split(r"[^a-z0-9]+", lower) if seg)
    found: List[str] = []
    for kind in KIND_PRIORITY:
        hit = False
        for kw in KIND_NAME_TOKENS[kind]:
            if kw in segments or (kw + "s") in segments:
                hit = True
                break
        if not hit:
            for cjk in KIND_NAME_CJK[kind]:
                if cjk in lower:
                    hit = True
                    break
        if hit:
            found.append(kind)
    return found


def _explicit_skill_kinds(meta: Dict[str, str]) -> List[str]:
    kinds: List[str] = []
    kind_value = (meta.get("kind") or "").strip().lower()
    if kind_value in KINDS:
        kinds.append(kind_value)
    for key in ("tags", "tag"):
        raw = (meta.get(key) or "").strip()
        if raw:
            for kind in _kinds_from_text(raw):
                if kind not in kinds:
                    kinds.append(kind)
    return kinds


def _primary_kind(kinds: List[str]) -> str:
    for kind in KIND_PRIORITY:
        if kind in kinds:
            return kind
    return ""


def _skill_kind(name: str, meta: Dict[str, str]) -> str:
    """skill 归属的能力类型：显式 frontmatter kind/tags 优先，其次名称中的显式 token。

    仅描述里出现关键词（如“测试”“构建”）不算，避免无关 skill 被复用。
    """
    explicit = _explicit_skill_kinds(meta)
    if explicit:
        return _primary_kind(explicit)
    return _primary_kind(_kinds_from_text(name))


def _keyword_in_text(kw: str, haystack: str) -> bool:
    if kw.isascii():
        return bool(
            re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", haystack)
        )
    return kw in haystack


def _stack_matches(skill: Dict[str, Any], stacks: List[str]) -> bool:
    haystack = skill.get("haystack") or ""
    for stack in stacks:
        for kw in STACK_RELEVANCE_KEYWORDS.get(stack, ()):
            if _keyword_in_text(kw, haystack):
                return True
    return False


def _existing_skills(root: Path, home: Path) -> List[Dict[str, Any]]:
    """列出项目与全局已有 skill；跳过 ahac 生成的 skill（带 marker）。项目优先。"""
    skills: List[Dict[str, Any]] = []
    for base in (root / SKILLS_REL, home / ".claude" / "skills"):
        if not base.is_dir():
            continue
        try:
            entries = sorted(os.listdir(str(base)))
        except OSError:
            continue
        for entry in entries:
            skill_md = base / entry / "SKILL.md"
            if not skill_md.is_file():
                continue
            head = scan._read_head_text(skill_md, MAX_SKILL_HEAD_BYTES) or ""
            if GENERATED_MARKER in head:
                continue  # ahac 自生成（可能属于其它项目）：不当作可复用 skill
            meta = scan._parse_frontmatter(head)
            name = meta.get("name") or entry
            description = meta.get("description") or ""
            skills.append(
                {
                    "name": name,
                    "description": description,
                    "path": _display_path(root, skill_md),
                    "kind": _skill_kind(name, meta),
                    "haystack": (name + " " + description + "\n" + head).lower(),
                }
            )
    return skills


def _kind_matches(kind: str, skill: Dict[str, Any], stacks: List[str]) -> bool:
    """同时满足：skill 归属该类型（名称/显式 kind 命中）且文本提到本项目技术栈。"""
    if skill.get("kind") != kind:
        return False
    return _stack_matches(skill, stacks)


def _find_reusable(
    kind: str,
    existing: List[Dict[str, Any]],
    stacks: List[str],
    used: set,
) -> Optional[Dict[str, Any]]:
    for skill in existing:
        if (skill["name"], skill["path"]) in used:
            continue
        if _kind_matches(kind, skill, stacks):
            return skill
    return None


# ---------------------------------------------------------------------------
# 生成 SKILL.md
# ---------------------------------------------------------------------------


def _project_slug(root: Path) -> str:
    raw = Path(root).resolve().name
    slug = re.sub(r"[^A-Za-z0-9]+", "-", raw).strip("-").lower()
    slug = re.sub(r"-{2,}", "-", slug)[:40].strip("-")
    return slug or "proj"


def _load_template() -> str:
    try:
        return (TEMPLATES_DIR / TEMPLATE_NAME).read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_SKILL_TEMPLATE


def _status_line(entry: Dict[str, Any]) -> str:
    verified = entry.get("verified") or "inferred"
    notes = str(entry.get("notes") or "").strip()
    if verified == "verified":
        return "verified（已实测通过）"
    if verified == "partial":
        return "partial（{}）".format(notes or "跨平台部分实测：未实测端需在对应平台/CI 验证")
    if verified == "unknown":
        return "unknown（未实测）"
    return "inferred（{}）".format(notes or "未实测")


def _evidence_line(entry: Dict[str, Any]) -> str:
    evidence = entry.get("evidence")
    if isinstance(evidence, str) and evidence:
        return "证据 id: {}（{}/{}/record.json）".format(evidence, EVIDENCE_REL, evidence)
    return "无（未实测）"


def _render_skill(root: Path, entry: Dict[str, Any]) -> str:
    kind = str(entry.get("kind") or "build")
    label = KIND_LABELS.get(kind, kind)
    name = str(entry.get("name") or "")
    source = str(entry.get("source") or "")
    command = str(entry.get("command") or "")
    description = "Use when 需要本项目{}能力（{}）时使用：由 ahac 根据 {} 自动识别生成。".format(
        label, kind, source or "项目清单"
    )
    values = {
        "name": name,
        "description": description,
        "title": "{}能力 {}".format(label, name),
        "scenario": KIND_SCENARIOS.get(kind, ""),
        "prerequisites": KIND_PREREQUISITES.get(kind, ""),
        "command": command,
        "root": str(root.resolve()),
        "source": source or "项目清单",
        "artifacts": KIND_ARTIFACTS.get(kind, ""),
        "common_errors": KIND_COMMON_ERRORS.get(kind, ""),
        "verify_hint": VERIFY_HINT,
        "status_line": _status_line(entry),
        "evidence_line": _evidence_line(entry),
    }
    text = _load_template()
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def _write_generated_skill(root: Path, entry: Dict[str, Any]) -> None:
    """仅写 ahac 生成的 skill；已有非 ahac 文件不覆盖（防误改用户文件）。"""
    rel_path = entry.get("path")
    if not isinstance(rel_path, str) or not rel_path:
        return
    target = root / rel_path
    rendered = _render_skill(root, entry)
    if target.is_file():
        try:
            existing = target.read_text(encoding="utf-8")
        except OSError:
            return
        if existing == rendered:
            return
        if GENERATED_MARKER not in existing:
            return  # 同名用户 skill：不覆盖
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(str(target), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(rendered)


# ---------------------------------------------------------------------------
# manifest 读写与 reconcile
# ---------------------------------------------------------------------------


def _load_manifest(root: Path) -> Optional[Dict[str, Any]]:
    data = ledger.read_json(root / MANIFEST_REL, default=None)
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        return None
    return data


def _manifest_path(root: Path) -> Path:
    return root / MANIFEST_REL


def _candidate_variants(cand: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把候选转换为 manifest 的 ``platforms`` 变体列表（未实测初始态）。"""
    raw = cand.get("platforms")
    variants: List[Dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            platform = str(item.get("platform") or "any")
            confidence = item.get("confidence")
            variants.append(
                {
                    "platform": platform,
                    "command": str(item.get("command") or ""),
                    "source": str(item.get("source") or cand.get("source") or ""),
                    "confidence": confidence
                    if confidence in ("high", "low")
                    else (cand.get("confidence") if cand.get("confidence") in ("high", "low") else "low"),
                    "status": "untested",
                    "evidence": None,
                    "notes": "",
                }
            )
    if not variants:
        confidence = cand.get("confidence")
        variants.append(
            {
                "platform": "any",
                "command": str(cand.get("command") or ""),
                "source": str(cand.get("source") or ""),
                "confidence": confidence if confidence in ("high", "low") else "low",
                "status": "untested",
                "evidence": None,
                "notes": "",
            }
        )
    return variants


def _cross_platform_hint(variants: List[Dict[str, Any]]) -> str:
    platforms = [str(v.get("platform") or "any") for v in variants]
    if len(platforms) < 2:
        return ""
    return "；跨平台：{} 需各端实机/CI 分别实测并留证据".format("、".join(platforms))


def _collect_cross_platform_scripts(root_path: Path) -> List[str]:
    """扫描项目脚本，返回存在多平台变体的能力类型说明（如 `build: windows=..., linux=...`）。"""
    out: Dict[str, Dict[str, Any]] = {}
    try:
        _detect_project_scripts(root_path, out)
    except Exception:
        return []
    notes: List[str] = []
    for kind in KINDS:
        cand = out.get(kind)
        if not isinstance(cand, dict):
            continue
        variants = cand.get("platforms")
        if not isinstance(variants, list):
            continue
        specific = [
            v
            for v in variants
            if isinstance(v, dict)
            and str(v.get("platform") or "any") not in ("", "any")
        ]
        plats: List[str] = []
        for v in specific:
            p = str(v.get("platform"))
            if p not in plats:
                plats.append(p)
        if len(plats) < 2:
            continue
        parts: List[str] = []
        for p in PLATFORM_ORDER:
            if p not in plats:
                continue
            for v in specific:
                if str(v.get("platform")) == p:
                    rel = str(v.get("source") or "").replace("project script ", "", 1)
                    parts.append("{}={}".format(p, rel))
                    break
        notes.append("{}: {}".format(kind, ", ".join(parts)))
    return notes


def detect_cross_platform_scripts(root: Any) -> List[str]:
    """检测项目是否存在跨平台脚本对（供 setup 提示跨平台实测约束）。"""
    return _collect_cross_platform_scripts(Path(root).resolve())


def reconcile(
    root: Path,
    profile: Optional[dict] = None,
    verify: bool = False,
    home: Optional[Any] = None,
) -> Dict[str, Any]:
    """复用已有能力 skill、为缺失项生成 SKILL.md 并写 capability-manifest.json。"""
    root_path = Path(root).resolve()
    home_path = _resolve_home(home)
    if profile is None:
        profile = scan.scan_project(root_path, home=home_path)
    candidates = detect_capabilities(root_path, profile)

    prev = _load_manifest(root_path)
    prev_by_kind: Dict[str, Dict[str, Any]] = {}
    if prev is not None:
        for item in prev["skills"]:
            if isinstance(item, dict) and item.get("kind") in KINDS:
                prev_by_kind[item["kind"]] = item

    existing = _existing_skills(root_path, home_path)
    stacks = _detect_project_stacks(root_path)
    slug = _project_slug(root_path)
    used = set()
    entries: List[Dict[str, Any]] = []

    for cand in candidates:
        kind = cand["kind"]
        variants = _candidate_variants(cand)
        hint = _cross_platform_hint(variants)
        matched = _find_reusable(kind, existing, stacks, used)
        if matched is not None:
            used.add((matched["name"], matched["path"]))
            entry: Dict[str, Any] = {
                "kind": kind,
                "name": matched["name"],
                "path": matched["path"],
                "status": "reused",
                "command": cand["command"],
                "verified": "unknown",
                "evidence": None,
                "source": cand["source"],
                "verified_at": None,
                "notes": "复用已有 skill: {}（未实测）{}".format(matched["path"], hint),
                "platforms": variants,
            }
        else:
            name = "{}-{}".format(kind, slug)
            entry = {
                "kind": kind,
                "name": name,
                "path": "{}/{}/SKILL.md".format(SKILLS_REL, name),
                "status": "generated",
                "command": cand["command"],
                "verified": "inferred",
                "evidence": None,
                "source": cand["source"],
                "verified_at": None,
                "notes": "未实测（仅推断）" + hint,
                "platforms": variants,
            }

        prev_entry = prev_by_kind.get(kind)
        if (
            isinstance(prev_entry, dict)
            and prev_entry.get("status") == entry["status"]
            and prev_entry.get("path") == entry["path"]
            and prev_entry.get("name") == entry["name"]
            and prev_entry.get("command") == entry["command"]
            and prev_entry.get("verified") in VERIFIED_STATES
        ):
            for key in ("verified", "evidence", "verified_at", "notes"):
                if key in prev_entry:
                    entry[key] = prev_entry[key]
            prev_variants = prev_entry.get("platforms")
            if isinstance(prev_variants, list):
                prev_by_plat = {
                    str(v.get("platform")): v
                    for v in prev_variants
                    if isinstance(v, dict)
                }
                for variant in entry["platforms"]:
                    pv = prev_by_plat.get(variant["platform"])
                    if pv and pv.get("command") == variant["command"]:
                        for key in ("status", "evidence", "notes"):
                            if key in pv:
                                variant[key] = pv[key]
            # 旧条目无 platforms：把既有 verified/evidence 回填到 any 变体
            if (
                entry.get("verified") in ("verified", "inferred")
                and entry.get("evidence")
            ):
                for variant in entry["platforms"]:
                    if variant["platform"] == "any" and variant.get("status") == "untested":
                        variant["status"] = entry["verified"]
                        variant["evidence"] = entry["evidence"]
                        variant["notes"] = entry.get("notes") or ""
        entries.append(entry)

    manifest: Dict[str, Any] = {"v": 1, "skills": entries}
    for entry in entries:
        if entry["status"] == "generated":
            _write_generated_skill(root_path, entry)
    ledger.write_json_atomic(_manifest_path(root_path), manifest)

    if verify:
        return verify_manifest(root_path)
    return manifest


# ---------------------------------------------------------------------------
# 实测验证与证据
# ---------------------------------------------------------------------------


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _max_process_runner(cmd: str, cwd: Path) -> Any:
    # 与 evidence 共用健壮执行器：stdin=DEVNULL 防交互挂起、超时杀进程树
    return evidence.run_process(cmd, cwd, TIMEOUT_S)


def _write_evidence_record(
    root: Path,
    cmd: str,
    tag: str,
    exit_code: Optional[int],
    stdout: str,
    stderr: str,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """最小版证据记录（Task 6 实现 evidence.add_evidence 后优先走它）。"""
    now = datetime.now().astimezone()
    safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "-", str(tag)).strip("-") or "cmd"
    base_id = "{}-{}".format(now.strftime("%Y%m%d%H%M%S"), safe_tag)
    evidence_root = root / EVIDENCE_REL
    evidence_id = base_id
    suffix = 2
    while (evidence_root / evidence_id).exists():
        evidence_id = "{}-{}".format(base_id, suffix)
        suffix += 1
    stdout_text = stdout or ""
    stderr_text = stderr or ""
    record: Dict[str, Any] = {
        "id": evidence_id,
        "ts": now.isoformat(timespec="seconds"),
        "cmd": cmd,
        "cwd": str(root),
        "platform": evidence.current_platform(),
        "platform_raw": sys.platform,
        "exit_code": exit_code,
        "stdout_head": stdout_text[:EVIDENCE_HEAD_CHARS],
        "stderr_head": stderr_text[:EVIDENCE_HEAD_CHARS],
        "stdout_sha256": hashlib.sha256(stdout_text.encode("utf-8")).hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr_text.encode("utf-8")).hexdigest(),
        "artifacts": [],
        "artifact_found": False,
    }
    if error:
        record["error"] = error
    ledger.write_json_atomic(evidence_root / evidence_id / "record.json", record)
    return record


def _get_add_evidence() -> Optional[Callable[..., Any]]:
    """延迟探测 Task 6 的 evidence.add_evidence；未实现返回 None。"""
    try:
        from . import evidence as evidence_mod  # type: ignore
    except Exception:
        return None
    fn = getattr(evidence_mod, "add_evidence", None)
    return fn if callable(fn) else None


def _execute_and_record(
    root: Path,
    cmd: str,
    tag: str,
    runner: Optional[Callable[[str, str, int], Any]] = None,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """执行命令并落证据；返回 (record, error_or_None)。"""
    if runner is None:
        add_fn = _get_add_evidence()
        if add_fn is not None:
            try:
                record = add_fn(root, cmd, tag, timeout=TIMEOUT_S)
                if (
                    isinstance(record, dict)
                    and record.get("id")
                    and "exit_code" in record
                ):
                    # 不吞掉证据记录里的超时/异常原因（error 字段）
                    return record, (record.get("error") or None)
            except Exception:
                pass  # 证据模块异常时退回内置最小实现，避免误判 verified

    error: Optional[str] = None
    exit_code: Optional[int] = None
    stdout = ""
    stderr = ""
    try:
        if runner is None:
            proc = _max_process_runner(cmd, root)
        else:
            proc = runner(cmd, str(root), TIMEOUT_S)
        exit_code = getattr(proc, "returncode", None)
        stdout = _as_text(getattr(proc, "stdout", ""))
        stderr = _as_text(getattr(proc, "stderr", ""))
    except subprocess.TimeoutExpired as exc:
        error = "timeout after {}s".format(TIMEOUT_S)
        stdout = _as_text(getattr(exc, "stdout", ""))
        stderr = _as_text(getattr(exc, "stderr", ""))
        stderr = (stderr + "\n" if stderr else "") + "[ahac] " + error
    except Exception as exc:
        error = "{}: {}".format(exc.__class__.__name__, exc)
        stderr = "[ahac] exception: " + error

    record = _write_evidence_record(
        root, cmd, tag, exit_code, stdout, stderr, error=error
    )
    return record, error


def _failure_summary(record: Dict[str, Any], error: Optional[str]) -> str:
    parts: List[str] = []
    reason = error or _as_text(record.get("error"))
    if reason:
        parts.append("异常: " + reason)
    exit_code = record.get("exit_code")
    if exit_code is not None:
        parts.append("exit={}".format(exit_code))
    detail = _as_text(record.get("stderr_head")) or _as_text(record.get("stdout_head"))
    first_line = ""
    for line in detail.splitlines():
        if line.strip():
            first_line = line.strip()
            break
    if first_line:
        parts.append(first_line[:200])
    return "; ".join(parts) or "命令执行失败"


def _entry_variants(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    """读取条目 platforms；旧条目（无 platforms）按单条 ``any`` 变体兼容处理。"""
    raw = entry.get("platforms")
    if isinstance(raw, list):
        variants = [item for item in raw if isinstance(item, dict)]
        if variants:
            for variant in variants:
                variant.setdefault("platform", "any")
                variant.setdefault("status", "untested")
                variant.setdefault("evidence", None)
                variant.setdefault("notes", "")
                if not isinstance(variant.get("command"), str):
                    variant["command"] = str(variant.get("command") or "")
            return variants
    return [
        {
            "platform": "any",
            "command": entry.get("command") if isinstance(entry.get("command"), str) else "",
            "source": str(entry.get("source") or ""),
            "confidence": entry.get("confidence")
            if entry.get("confidence") in ("high", "low")
            else "low",
            "status": "untested",
            "evidence": None,
            "notes": "",
        }
    ]


def verify_manifest(
    root: Path,
    runner: Optional[Callable[[str, str, int], Any]] = None,
) -> Dict[str, Any]:
    """实际执行 manifest 中候选命令并更新 verified/evidence；绝不假报 verified。

    - 跨平台变体：只执行 ``platform`` 为 ``any`` 或当前主机的变体；其它平台保持
      ``untested`` 并注明 "需在 <platform> 实机/CI 实测"，绝不标 verified；
    - 当前主机实测通过但仍有其它平台未实测 → 条目 ``verified: partial``；
    - 全部变体实测通过 → ``verified``；当前主机失败/异常/超时 → ``inferred`` 并保留原因；
    - ``runner(cmd, cwd, timeout)`` 可注入替代执行器（测试用），需返回带
      ``returncode``/``stdout``/``stderr`` 属性的对象；默认用健壮执行器（stdin DEVNULL、杀进程树）。
    """
    root_path = Path(root).resolve()
    manifest = _load_manifest(root_path)
    if manifest is None:
        manifest = reconcile(root_path, None, verify=False)
    skills = manifest.get("skills")
    if not isinstance(skills, list):
        skills = []
        manifest["skills"] = skills

    host = evidence.current_platform()
    for entry in skills:
        if not isinstance(entry, dict):
            continue
        variants = _entry_variants(entry)
        entry["platforms"] = variants
        runnable: List[Dict[str, Any]] = []
        other_platforms: List[str] = []
        for variant in variants:
            plat = str(variant.get("platform") or "any")
            if plat not in ("any", host):
                variant["status"] = "untested"
                variant["evidence"] = None
                variant["notes"] = "需在 {} 实机/CI 实测".format(plat)
                if plat not in other_platforms:
                    other_platforms.append(plat)
            else:
                runnable.append(variant)

        usable = [
            v
            for v in runnable
            if isinstance(v.get("command"), str) and v["command"].strip()
        ]
        if not usable:
            entry["verified"] = "unknown"
            entry["notes"] = "无命令可实测"
            entry["evidence"] = None
            for variant in runnable:
                variant["status"] = "untested"
                variant["evidence"] = None
                variant["notes"] = "无命令可实测"
            if entry.get("status") == "generated":
                _write_generated_skill(root_path, entry)
            continue

        kind = str(entry.get("kind") or "cap")
        tag_base = "cap-" + kind
        for variant in usable:
            cmd = variant["command"]
            tag = (
                tag_base
                if len(usable) == 1
                else "{}-{}".format(tag_base, variant.get("platform") or "any")
            )
            record, error = _execute_and_record(root_path, cmd, tag, runner)
            ok = error is None and record.get("exit_code") == 0
            variant["status"] = "verified" if ok else "inferred"
            variant["evidence"] = record.get("id")
            if ok:
                variant["notes"] = "实测通过"
            else:
                variant["notes"] = "实测失败: " + _failure_summary(record, error)

        host_ok = all(v["status"] == "verified" for v in usable)
        failed_note = next(
            (v["notes"] for v in usable if v["status"] != "verified"), ""
        )
        primary = next(
            (v for v in usable if v.get("platform") == host), usable[0]
        )
        entry["command"] = primary["command"]
        entry["evidence"] = primary.get("evidence")
        entry["verified_at"] = _now_iso()
        if host_ok and not other_platforms:
            entry["verified"] = "verified"
            entry["notes"] = "实测通过"
        elif host_ok and other_platforms:
            entry["verified"] = "partial"
            entry["notes"] = (
                "当前主机 {} 已实测；{} 端未实测，需在对应平台/CI 构建并各自留证据".format(
                    host, "、".join(other_platforms)
                )
            )
        else:
            entry["verified"] = "inferred"
            notes = failed_note or "实测失败"
            if other_platforms:
                notes += "；{} 端未实测，需在对应平台/CI 构建并各自留证据".format(
                    "、".join(other_platforms)
                )
            entry["notes"] = notes
        if entry.get("status") == "generated":
            _write_generated_skill(root_path, entry)

    ledger.write_json_atomic(_manifest_path(root_path), manifest)
    return manifest


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _variant_report(variant: Dict[str, Any]) -> str:
    platform = str(variant.get("platform") or "any")
    status = str(variant.get("status") or "untested")
    if status == "verified":
        evidence_id = variant.get("evidence")
        if evidence_id:
            return "{}=verified({})".format(platform, evidence_id)
        return "{}=verified".format(platform)
    if status == "inferred":
        return "{}=inferred".format(platform)
    if platform == "any":
        return "any=untested"
    return "{}=untested(需实机/CI)".format(platform)


def _entry_platforms_text(entry: Dict[str, Any]) -> Tuple[str, bool]:
    variants = entry.get("platforms")
    if isinstance(variants, list) and variants:
        items = [v for v in variants if isinstance(v, dict)]
        if items:
            text = ", ".join(_variant_report(v) for v in items)
            return "platforms: " + text, len(items) > 1
    verified = entry.get("verified")
    status = verified if verified in ("verified", "inferred") else "untested"
    variant = {
        "platform": "any",
        "status": status,
        "evidence": entry.get("evidence"),
    }
    return "platforms: " + _variant_report(variant), False


def format_report(manifest: Dict[str, Any], root: Path) -> str:
    """中文可读表格：类型/名称/状态/验证/证据/平台/命令；跨平台条目附警告。"""
    skills = manifest.get("skills") or []
    lines = [
        "能力 skill 清单（项目根: {}，清单: {}）".format(Path(root).resolve(), MANIFEST_REL)
    ]
    if not skills:
        lines.append("未识别到能力候选（无清单文件或无可推断命令）。")
        return "\n".join(lines)
    lines.append("类型 | 名称 | 状态 | 验证 | 证据 | 平台 | 命令")
    lines.append("--- | --- | --- | --- | --- | --- | ---")
    has_cross_platform = False
    for entry in skills:
        if not isinstance(entry, dict):
            continue
        platforms_text, multi = _entry_platforms_text(entry)
        if multi or entry.get("verified") == "partial":
            has_cross_platform = True
        lines.append(
            "{} | {} | {} | {} | {} | {} | {}".format(
                entry.get("kind") or "-",
                entry.get("name") or "-",
                entry.get("status") or "-",
                entry.get("verified") or "-",
                entry.get("evidence") or "-",
                platforms_text,
                entry.get("command") or "-",
            )
        )
    if has_cross_platform:
        lines.append(CROSS_PLATFORM_WARNING)
    return "\n".join(lines)


def run(args: Any) -> int:
    """ahac capabilities 子命令处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    root_path = Path(root).resolve()
    manifest = reconcile(root_path, None, verify=bool(getattr(args, "verify", False)))
    if getattr(args, "json", False):
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
    else:
        print(format_report(manifest, root_path))
    return 0
