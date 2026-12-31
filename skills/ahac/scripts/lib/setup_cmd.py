"""setup / uninstall：幂等、非破坏接入 ahac 自我迭代 harness。

设计要点：
- 生成物按设计 §5.2 落盘；已有 `.harness` 文件默认不覆盖（`--force` 才备份覆盖）。
- `.claude/settings.json` 只做合并追加（保留其他 hook 与配置）；改前一次性备份为
  `settings.json.ahac-bak`（已有备份不覆盖）；JSON 解析失败则整体中止、不写任何文件。
- hook 条目带 `"ahac": true` 标识，重复 setup 去重；uninstall 按标识精确移除，
  若去除 ahac hook 后与备份内容一致则整文件恢复备份。
- `CLAUDE.md` 用 `<!-- ahac:begin/end -->` 区块追加/替换；uninstall 移除区块并还原尾部换行。
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import ledger

AHAC_ROOT = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = AHAC_ROOT / "templates"
SCRIPTS_SRC = AHAC_ROOT / "scripts"
PATTERNS_SRC = AHAC_ROOT / "references" / "patterns.md"
PATTERNS_REL = ".harness/patterns.md"

HARNESS_REL = ".harness"
CONFIG_REL = ".harness/config.json"
SETTINGS_REL = ".claude/settings.json"
BACKUP_REL = ".claude/settings.json.ahac-bak"
COMMAND_REL = ".claude/commands/ahac.md"
CLAUDE_MD = "CLAUDE.md"
HOOK_EVENTS = ("Stop", "SessionEnd")
REMINDER_HOOK_EVENTS = ("SessionStart",)
ALL_HOOK_EVENTS = HOOK_EVENTS + REMINDER_HOOK_EVENTS


def _active_hook_events(reminders: bool) -> Tuple[str, ...]:
    """默认只注册 Stop/SessionEnd；``--reminders`` 时追加 SessionStart。"""
    return ALL_HOOK_EVENTS if reminders else HOOK_EVENTS

BLOCK_BEGIN = "<!-- ahac:begin -->"
BLOCK_END = "<!-- ahac:end -->"
BLOCK_RE = re.compile(
    r"\n*<!--\s*ahac:begin.*?<!--\s*ahac:end\s*-->\n*", re.DOTALL
)

DEFAULT_GOAL = "（待用户补充：本项目的核心工作目标、非目标与完成标准）"

OBSERVATIONS_HEADER = (
    "# 摩擦观察（ahac observations）\n\n"
    "- 格式：`- YYYY-MM-DD HH:MM:SS <观察内容>（来源：agent/用户）`\n"
)

GENERALIZATIONS_HEADER = (
    "# 跨项目经验候选（待回写 skill patterns.md）\n\n"
    "- 格式：`- YYYY-MM-DD HH:MM:SS <模式>（evidence: <路径/id>）`\n"
)

EXPERIENCE_INDEX_HEADER = (
    "# 经验索引\n\n"
    "| slug | 主题 | 权重 | lookups/hits | 状态 | 摘要 | 链接 |\n"
    "|------|------|------|--------------|------|------|------|\n"
)


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


def _read_template(name: str) -> str:
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


def _json_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def _rel(root: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _script_source_files() -> List[Tuple[Path, str]]:
    """需复制到目标项目 `.harness/scripts/` 的源脚本文件（跳过字节码缓存）。"""
    items: List[Tuple[Path, str]] = []
    for path in sorted(SCRIPTS_SRC.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(SCRIPTS_SRC)
        if "__pycache__" in rel.parts:
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        items.append((path, rel.as_posix()))
    return items


def _template_source_files() -> List[Tuple[Path, str]]:
    """需复制到目标项目 `.harness/templates/` 的模板文件（供复制后的 CLI 离线运行）。"""
    items: List[Tuple[Path, str]] = []
    if not TEMPLATES_DIR.is_dir():
        return items
    for path in sorted(TEMPLATES_DIR.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(TEMPLATES_DIR)
        if "__pycache__" in rel.parts:
            continue
        if path.suffix in (".pyc", ".pyo"):
            continue
        items.append((path, rel.as_posix()))
    return items


def _patterns_source_files() -> List[Tuple[Path, str]]:
    """skill 模式库 `references/patterns.md` → 目标 `.harness/patterns.md`。

    仅当从 skill 源码/安装目录运行时才复制；目标项目内复制后的 CLI
    （`.harness/scripts/`）没有 skill `references/` 目录，返回空列表、跳过复制。
    """
    if not PATTERNS_SRC.is_file():
        return []
    return [(PATTERNS_SRC, PATTERNS_REL)]


def _hook_command(root: Path) -> str:
    hook_path = (root / HARNESS_REL / "scripts" / "observe_hook.py").as_posix()
    return 'python "{}"'.format(hook_path)


def _hook_entry(root: Path) -> Dict[str, Any]:
    return {
        "ahac": True,
        "hooks": [
            {
                "type": "command",
                "command": _hook_command(root),
                "ahac": True,
            }
        ],
    }


def _is_ahac_entry(entry: Any) -> bool:
    """识别 ahac 注入的 hook 条目（按标识或命令路径）。"""
    if not isinstance(entry, dict):
        return False
    if entry.get("ahac") is True:
        return True
    inner = entry.get("hooks")
    if isinstance(inner, list):
        for hook in inner:
            if not isinstance(hook, dict):
                continue
            if hook.get("ahac") is True:
                return True
            command = hook.get("command")
            if isinstance(command, str) and "observe_hook.py" in command:
                return True
    return False


def _default_config(goal_set: bool, reminders: bool = False) -> Dict[str, Any]:
    cfg = json.loads(_read_template("config.json"))
    if isinstance(cfg, dict) and isinstance(cfg.get("setup"), dict):
        cfg["setup"]["goal_set"] = bool(goal_set)
    if isinstance(cfg, dict):
        rem = cfg.get("reminders")
        if not isinstance(rem, dict):
            rem = {}
            cfg["reminders"] = rem
        rem["enabled"] = bool(reminders)
    return cfg


def _sync_existing_config(
    root_path: Path, reminders: bool, dry_run: bool
) -> Tuple[bool, Optional[str]]:
    """同步已有 ``.harness/config.json`` 的 ``reminders.enabled``（不改 ``--force`` 语义）。

    - 仅更新 ``reminders.enabled = bool(reminders)``，保留其余所有键（阈值/预算/自定义）。
    - 已是目标值时不写盘（幂等）。
    - 文件不是普通文件 / JSON 解析失败 / 顶层非对象：保持原样，返回说明。
    - ``dry_run=True`` 只计算 ``changed``，不写盘。

    返回 ``(changed, note)``；``note`` 为需要提示用户的说明（无问题时为 None）。
    """
    path = root_path / CONFIG_REL
    if not path.exists():
        return False, None
    if not path.is_file():
        return False, "已有 .harness/config.json 不是普通文件，未更新 reminders.enabled"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, "已有 .harness/config.json 解析失败，保持原样未更新 reminders.enabled: {}".format(
            exc
        )
    if not isinstance(data, dict):
        return False, "已有 .harness/config.json 顶层不是 JSON 对象，保持原样未更新 reminders.enabled"
    target = bool(reminders)
    rem = data.get("reminders")
    changed = not isinstance(rem, dict) or rem.get("enabled") is not target
    if not changed:
        return False, None
    updated = copy.deepcopy(data)
    rem_new = updated.get("reminders")
    if not isinstance(rem_new, dict):
        rem_new = {}
        updated["reminders"] = rem_new
    rem_new["enabled"] = target
    if dry_run:
        return True, None
    try:
        ledger.write_json_atomic(path, updated)
    except OSError as exc:
        return False, "更新 .harness/config.json 失败，保持原样: {}".format(exc)
    return True, None


def _default_state(setup_info: Dict[str, Any]) -> Dict[str, Any]:
    state: Dict[str, Any] = {
        "v": 1,
        "iteration": 0,
        "last_evolve": None,
        "sessions_since_evolve": 0,
        "sessions": {},
        "baseline": None,
        "setup": {},
    }
    state["setup"].update(
        {
            "claude_md_created": False,
            "claude_md_existed": False,
            "claude_md_trailing_newline": True,
            "settings_backup": BACKUP_REL,
        }
    )
    state["setup"].update(setup_info)
    return state


def _goal_text(root: Path, goal_text: Optional[str]) -> str:
    goal = (goal_text or "").strip() or DEFAULT_GOAL
    template = _read_template("goal.md")
    return template.replace("{{project}}", root.name).replace("{{goal}}", goal)


def _claude_block() -> str:
    return _read_template("claude-block.md").strip("\n")


def _sub_block(old_text: str, block: str) -> str:
    """移除旧区块（如有）后在末尾写入新块；区块外内容保留。"""
    base = BLOCK_RE.sub("", old_text).rstrip("\n")
    if base:
        return base + "\n\n" + block + "\n"
    return block + "\n"


# ---------------------------------------------------------------------------
# settings.json 解析与合并
# ---------------------------------------------------------------------------


def _load_settings(settings_path: Path) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """读取并校验 settings.json；返回 (ok, data, error)。"""
    if not settings_path.exists():
        return True, {}, ""
    if not settings_path.is_file():
        return False, None, "settings.json 不是普通文件"
    try:
        raw = settings_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        return False, None, "settings.json 解析失败: {}".format(exc)
    if not isinstance(data, dict):
        return False, None, "settings.json 顶层不是 JSON 对象"
    hooks = data.get("hooks")
    if hooks is not None and not isinstance(hooks, dict):
        return False, None, "settings.json 的 hooks 字段不是对象"
    if isinstance(hooks, dict):
        for event in sorted(str(key) for key in hooks.keys()):
            entries = hooks.get(event)
            if entries is not None and not isinstance(entries, list):
                return False, None, "settings.json 的 hooks.{} 不是数组".format(event)
    return True, data, ""


def _merge_hooks(
    data: Dict[str, Any], entry: Dict[str, Any], events: Tuple[str, ...] = HOOK_EVENTS
) -> Tuple[Dict[str, Any], List[str]]:
    """返回 (合并后数据, 新增/更新的 hook 事件列表)；按 ahac 标识去重。

    ``events`` 内的已知事件确保存在 ahac 条目；未列入的已知事件（如默认关闭时的
    SessionStart）若残留 ahac 条目则精确移除，避免重跑 setup 留下孤儿提醒 hook。
    """
    merged = copy.deepcopy(data)
    hooks = merged.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        merged["hooks"] = hooks
    changed_events: List[str] = []
    for event in ALL_HOOK_EVENTS:
        old = hooks.get(event)
        old_list = old if isinstance(old, list) else []
        filtered = [e for e in old_list if not _is_ahac_entry(e)]
        if event in events:
            new_list = filtered + [copy.deepcopy(entry)]
            if event not in hooks or new_list != old_list:
                changed_events.append(event)
            hooks[event] = new_list
        elif event in hooks and len(filtered) != len(old_list):
            if filtered:
                hooks[event] = filtered
            else:
                hooks.pop(event, None)
            changed_events.append(event)
    if not hooks:
        merged.pop("hooks", None)
    return merged, changed_events


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------


def _layout_plan(
    root: Path,
    goal_text: Optional[str],
    setup_info: Dict[str, Any],
    reminders: bool = False,
) -> List[Tuple[str, str, Any]]:
    """构建生成物计划：[(rel, kind, payload)]，kind ∈ {"text", "copy"}。"""
    plan: List[Tuple[str, str, Any]] = []
    plan.append(
        (
            ".harness/goal.md",
            "text",
            _goal_text(root, goal_text),
        )
    )
    goal_set = bool((goal_text or "").strip())
    plan.append(
        (
            ".harness/config.json",
            "text",
            _json_text(_default_config(goal_set, reminders=reminders)),
        )
    )
    plan.append(
        (".harness/state.json", "text", _json_text(_default_state(setup_info)))
    )
    plan.append((".harness/ledger/sessions.jsonl", "text", ""))
    plan.append((".harness/ledger/improvements.jsonl", "text", ""))
    plan.append((".harness/ledger/observations.md", "text", OBSERVATIONS_HEADER))
    plan.append((".harness/ledger/generalizations.md", "text", GENERALIZATIONS_HEADER))
    plan.append((".harness/ledger/evidence/.gitkeep", "text", ""))
    plan.append((".harness/ledger/snapshots/.gitkeep", "text", ""))
    plan.append((".harness/ledger/patches/.gitkeep", "text", ""))
    plan.append(
        (".harness/experience/INDEX.md", "text", EXPERIENCE_INDEX_HEADER)
    )
    manifest = {"v": 1, "project": root.name, "skills": []}
    plan.append(
        (".harness/capability-manifest.json", "text", _json_text(manifest))
    )
    for src, rel in _script_source_files():
        plan.append((".harness/scripts/" + rel, "copy", src))
    for src, rel in _template_source_files():
        plan.append((".harness/templates/" + rel, "copy", src))
    for src, rel in _patterns_source_files():
        plan.append((rel, "copy", src))
    plan.append((".claude/commands/ahac.md", "text", _read_template("ahac-command.md")))
    return plan


def run_setup(
    root: Path,
    goal_text: Optional[str] = None,
    force: bool = False,
    dry_run: bool = False,
    reminders: bool = False,
) -> Dict[str, Any]:
    """幂等接入：生成 `.harness/` 布局、指令区块与 Stop/SessionEnd hook。

    ``reminders`` 决定可选 ``SessionStart`` 提醒的开关：注册/移除 ``SessionStart``
    hook，并同步 ``config.reminders.enabled``（新配置按该值生成；已有配置仅更新该键，
    保留其余自定义设置）；默认关闭（零打扰）。
    """
    root_path = Path(root).resolve()
    result: Dict[str, Any] = {
        "root": str(root_path),
        "written": [],
        "skipped": [],
        "backup": None,
        "hooks_added": [],
        "reminders": bool(reminders),
        "settings_ok": True,
        "dry_run": bool(dry_run),
        "config_changed": False,
        "notes": [],
        "error": "",
    }

    # 1) 先校验 settings.json：解析失败则整体中止，不写任何文件
    settings_path = root_path / SETTINGS_REL
    backup_path = root_path / BACKUP_REL
    ok, settings_data, error = _load_settings(settings_path)
    if not ok:
        result["settings_ok"] = False
        result["error"] = error
        return result
    assert settings_data is not None

    entry = _hook_entry(root_path)
    merged_data, changed_events = _merge_hooks(
        settings_data, entry, _active_hook_events(bool(reminders))
    )
    settings_changed = merged_data != settings_data
    hooks_added = changed_events if settings_changed else []

    # 2) CLAUDE.md 状态（是否由 ahac 新建 / 原尾部换行）
    claude_path = root_path / CLAUDE_MD
    claude_existed = claude_path.is_file()
    old_claude = ""
    if claude_existed:
        try:
            old_claude = claude_path.read_text(encoding="utf-8")
        except OSError:
            old_claude = ""
    trailing_newline = True if not old_claude else old_claude.endswith("\n")
    setup_info = {
        "claude_md_created": not claude_existed,
        "claude_md_existed": claude_existed,
        "claude_md_trailing_newline": trailing_newline,
        "settings_backup": BACKUP_REL,
    }

    # 3) 生成物计划
    plan = _layout_plan(root_path, goal_text, setup_info, reminders=bool(reminders))
    planned_written = [rel for rel, _kind, _payload in plan] + [CLAUDE_MD]

    if dry_run:
        config_changed, note = _sync_existing_config(
            root_path, bool(reminders), dry_run=True
        )
        if note:
            result["notes"].append(note)
        result["config_changed"] = bool(config_changed)
        result["written"] = sorted(planned_written)
        result["hooks_added"] = sorted(hooks_added)
        result["settings_changed"] = bool(settings_changed)
        result["settings_would_change"] = bool(settings_changed)
        result["backup"] = BACKUP_REL if backup_path.is_file() else None
        result["hook_command"] = _hook_command(root_path)
        return result

    # 4) 写 settings（先备份一次）与 .claude 目录
    if settings_changed:
        if settings_path.is_file() and not backup_path.is_file():
            backup_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(settings_path), str(backup_path))
        ledger.write_json_atomic(settings_path, merged_data)

    # 5) 写布局文件：已有文件默认不覆盖，force 时先备份再覆盖
    ensured: List[str] = []
    skipped: List[str] = []
    for rel, kind, payload in plan:
        target = root_path / rel
        if kind == "copy":
            try:
                same = Path(payload).resolve() == target.resolve()
            except OSError:
                same = False
            if same:
                # 复制后的 CLI 在目标项目内重跑 setup：源与目标同一文件，跳过避免 SameFileError
                skipped.append(rel)
                ensured.append(rel)
                continue
        if target.exists():
            if not force:
                skipped.append(rel)
                ensured.append(rel)
                continue
            backup = target.with_name(target.name + ".ahac-bak")
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(target), str(backup))
        if kind == "copy":
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(str(payload), str(target))
        else:
            _write_text(target, payload)
        ensured.append(rel)

    # 5.1) 已有 config.json：仅同步 reminders.enabled（不用 --force 语义，保留自定义键）
    config_changed, config_note = _sync_existing_config(
        root_path, bool(reminders), dry_run=False
    )
    result["config_changed"] = bool(config_changed)
    if config_note:
        result["notes"].append(config_note)
    if config_changed and CONFIG_REL in skipped:
        skipped.remove(CONFIG_REL)

    # 需要时创建基础目录
    for rel_dir in ("plans", "plans/已归档", "docs"):
        (root_path / rel_dir).mkdir(parents=True, exist_ok=True)

    # 6) CLAUDE.md 指令区块（替换不重复）
    block = _claude_block()
    if claude_existed:
        new_claude_text = _sub_block(old_claude, block)
        _write_text(claude_path, new_claude_text)
    else:
        _write_text(claude_path, block + "\n")

    ensured.append(CLAUDE_MD)

    result["written"] = sorted(ensured)
    result["skipped"] = sorted(skipped)
    result["hooks_added"] = sorted(hooks_added)
    result["backup"] = BACKUP_REL if backup_path.is_file() else None
    result["hook_command"] = _hook_command(root_path)
    return result


# ---------------------------------------------------------------------------
# uninstall
# ---------------------------------------------------------------------------


def _run_revert_all(root_path: Path, result: Dict[str, Any]) -> None:
    """--revert-all：可选调用 improve.revert_all（Task 9 实现）。"""
    improve_mod = None
    try:
        from . import improve as improve_mod  # type: ignore
    except Exception:
        improve_mod = None
    revert_all = getattr(improve_mod, "revert_all", None) if improve_mod else None
    if not callable(revert_all):
        result["notes"].append("improve.revert_all 尚未实现，跳过 --revert-all 回滚")
        return
    try:
        reverted = revert_all(root_path)
        if isinstance(reverted, list):
            result["reverted"] = reverted
        elif reverted:
            result["reverted"] = reverted
    except Exception as exc:  # 卸载不因回滚异常中断
        result["notes"].append("improve.revert_all 执行异常: {}".format(exc))


def _normalize_settings(data: Any) -> Any:
    """比较用：忽略空的 hooks 对象（接入前后无 hook 时应视为等价）。"""
    if not isinstance(data, dict):
        return data
    norm = copy.deepcopy(data)
    hooks = norm.get("hooks")
    if isinstance(hooks, dict) and not hooks:
        norm.pop("hooks", None)
    return norm


def _uninstall_settings(root_path: Path, result: Dict[str, Any]) -> None:
    settings_path = root_path / SETTINGS_REL
    backup_path = root_path / BACKUP_REL
    backup_existed = backup_path.is_file()
    if backup_existed:
        result["backup"] = BACKUP_REL
    if not settings_path.is_file():
        return
    try:
        raw = settings_path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        result["settings_ok"] = False
        result["notes"].append("settings.json 解析失败，未改写: {}".format(exc))
        return
    if not isinstance(data, dict):
        result["settings_ok"] = False
        result["notes"].append("settings.json 顶层不是对象，未改写")
        return

    removed_events: List[str] = []
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        # 扫描全部事件（不止 Stop/SessionEnd），确保可选 SessionStart 等 ahac hook 一并移除
        for event in list(hooks.keys()):
            entries = hooks.get(event)
            if not isinstance(entries, list):
                continue
            filtered = [e for e in entries if not _is_ahac_entry(e)]
            if len(filtered) != len(entries):
                removed_events.append(event)
                if filtered:
                    hooks[event] = filtered
                else:
                    hooks.pop(event, None)
        if not hooks:
            data.pop("hooks", None)
    result["hooks_removed"] = removed_events

    backup_data: Any = None
    if backup_existed:
        backup_data = ledger.read_json(backup_path, default=None)

    # 去除 ahac hook 后与备份一致 → 整文件恢复（保留原格式）
    if (
        backup_existed
        and isinstance(backup_data, dict)
        and _normalize_settings(data) == _normalize_settings(backup_data)
    ):
        shutil.copyfile(str(backup_path), str(settings_path))
        backup_path.unlink()
        result["settings_restored"] = True
        result["backup_removed"] = True
        return

    if removed_events:
        if data == {} and not backup_existed:
            # setup 从无到有创建且无其他内容：移除后删除文件
            try:
                settings_path.unlink()
                result["settings_removed"] = True
            except OSError:
                ledger.write_json_atomic(settings_path, data)
        else:
            ledger.write_json_atomic(settings_path, data)


def _uninstall_claude_md(root_path: Path, setup_info: Dict[str, Any], result: Dict[str, Any]) -> None:
    claude_path = root_path / CLAUDE_MD
    if not claude_path.is_file():
        return
    try:
        text = claude_path.read_text(encoding="utf-8")
    except OSError:
        return
    if not BLOCK_RE.search(text):
        return
    result["block_removed"] = True
    new_text = BLOCK_RE.sub("", text)
    if new_text.strip():
        # 还原区块外的原文（含尾部换行）
        stripped = new_text.rstrip("\n")
        if setup_info.get("claude_md_trailing_newline", True):
            new_text = stripped + "\n"
        else:
            new_text = stripped
        _write_text(claude_path, new_text)
        return
    # 移除区块后只剩空白：由 ahac 创建或无原始内容则删除
    if setup_info.get("claude_md_created") or not setup_info.get("claude_md_existed"):
        try:
            claude_path.unlink()
            result["claude_md_removed"] = True
        except OSError:
            pass
    else:
        _write_text(claude_path, "")


def run_uninstall(
    root: Path,
    revert_all: bool = False,
    purge: bool = False,
) -> Dict[str, Any]:
    """卸载 ahac 注入：移除 hook 与指令区块；默认保留 `.harness/` 与改进记录。"""
    root_path = Path(root).resolve()
    result: Dict[str, Any] = {
        "root": str(root_path),
        "settings_ok": True,
        "settings_restored": False,
        "settings_removed": False,
        "hooks_removed": [],
        "backup": None,
        "backup_removed": False,
        "block_removed": False,
        "claude_md_removed": False,
        "command_removed": False,
        "harness_removed": False,
        "reverted": [],
        "notes": [],
    }

    state = ledger.read_json(root_path / HARNESS_REL / "state.json", default={})
    setup_info: Dict[str, Any] = {}
    if isinstance(state, dict) and isinstance(state.get("setup"), dict):
        setup_info = state["setup"]

    if revert_all:
        _run_revert_all(root_path, result)

    _uninstall_settings(root_path, result)
    _uninstall_claude_md(root_path, setup_info, result)

    cmd_path = root_path / COMMAND_REL
    if cmd_path.is_file():
        try:
            cmd_path.unlink()
            result["command_removed"] = True
        except OSError as exc:
            result["notes"].append("移除 /ahac 命令文件失败: {}".format(exc))

    if purge:
        harness = root_path / HARNESS_REL
        if harness.is_dir():
            try:
                shutil.rmtree(str(harness))
                result["harness_removed"] = True
            except OSError as exc:
                result["notes"].append("删除 .harness/ 失败: {}".format(exc))

    return result


# ---------------------------------------------------------------------------
# CLI 入口
# ---------------------------------------------------------------------------


def _resolve_goal_text(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        candidate = Path(value)
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    except OSError:
        pass
    return value


def _format_setup_summary(result: Dict[str, Any]) -> str:
    if not result.get("settings_ok"):
        return "ahac setup 已中止：{}\n未写入任何文件。".format(result.get("error") or "settings.json 解析失败")
    lines: List[str] = []
    prefix = "（dry-run，未写入磁盘）" if result.get("dry_run") else ""
    lines.append("ahac setup 完成{}".format(prefix))
    lines.append("项目根: {}".format(result.get("root", "")))
    written = result.get("written") or []
    lines.append("文件 {}{} 个:".format("将写入/确保" if result.get("dry_run") else "已确保", len(written)))
    for rel in written:
        lines.append("  - {}".format(rel))
    skipped = result.get("skipped") or []
    if skipped:
        lines.append("保留未覆盖 {} 个（可用 --force 备份后覆盖）".format(len(skipped)))
    hooks_added = result.get("hooks_added") or []
    if hooks_added:
        lines.append("新增/更新 hook: {}".format(", ".join(hooks_added)))
    else:
        lines.append("hook 已是最新，无重复")
    if result.get("backup"):
        lines.append("settings 备份: {}".format(result["backup"]))
    lines.append("hook 命令: {}".format(result.get("hook_command", "")))
    if result.get("reminders"):
        lines.append("可选 SessionStart 提醒: 已启用（--reminders，config.reminders.enabled=true）")
    else:
        lines.append("可选 SessionStart 提醒: 默认关闭（需要时用 setup --reminders 开启）")
    if result.get("config_changed"):
        lines.append(
            "已更新已有 .harness/config.json: reminders.enabled={}".format(
                "true" if result.get("reminders") else "false"
            )
        )
    for note in result.get("notes") or []:
        lines.append("说明: {}".format(note))
    lines.append("下一步: 查看 .harness/goal.md，按需修改；用户触发 /ahac evolve 开始使用。")
    return "\n".join(lines)


def _format_uninstall_summary(result: Dict[str, Any]) -> str:
    lines: List[str] = ["ahac uninstall 完成"]
    if not result.get("settings_ok"):
        lines.append("警告: settings.json 未能处理，请检查 notes。")
    hooks_removed = result.get("hooks_removed") or []
    if hooks_removed:
        lines.append("移除 hook: {}".format(", ".join(hooks_removed)))
    else:
        lines.append("未发现 ahac hook")
    if result.get("settings_restored"):
        lines.append("settings.json 已整文件恢复为接入前备份")
    if result.get("settings_removed"):
        lines.append("settings.json 由 ahac 创建且已为空，已移除")
    if result.get("block_removed"):
        lines.append("已移除 CLAUDE.md 中的 ahac 指令区块")
    if result.get("claude_md_removed"):
        lines.append("CLAUDE.md 仅含 ahac 区块，已移除文件")
    if result.get("command_removed"):
        lines.append("已移除 .claude/commands/ahac.md")
    if result.get("harness_removed"):
        lines.append("已删除 .harness/（审计与回滚数据已清除）")
    elif not result.get("harness_removed"):
        lines.append("默认保留 .harness/ 与已应用改进（--purge 可删除）")
    reverted = result.get("reverted") or []
    if reverted:
        lines.append("已回滚改进: {}".format(len(reverted)))
    for note in result.get("notes") or []:
        lines.append("说明: {}".format(note))
    return "\n".join(lines)


def run(args: Any) -> int:
    """ahac setup 子命令处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    goal_text = _resolve_goal_text(getattr(args, "goal", None))
    dry_run = bool(getattr(args, "dry_run", False)) or bool(getattr(args, "print", False))
    result = run_setup(
        Path(root),
        goal_text=goal_text,
        force=bool(getattr(args, "force", False)),
        dry_run=dry_run,
        reminders=bool(getattr(args, "reminders", False)),
    )
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_setup_summary(result))
    return 0 if result.get("settings_ok") else 1


def run_uninstall_cli(args: Any) -> int:
    """ahac uninstall 子命令处理函数。"""
    root = getattr(args, "root_path", None)
    if root is None:
        root = getattr(args, "root", None) or "."
    result = run_uninstall(
        Path(root),
        revert_all=bool(getattr(args, "revert_all", False)),
        purge=bool(getattr(args, "purge", False)),
    )
    if getattr(args, "json", False):
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_uninstall_summary(result))
    return 0 if result.get("settings_ok") else 1
