"""Task 3 测试：setup / uninstall 幂等非破坏接入。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import observe, setup_cmd  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

EVENTS = ("Stop", "SessionEnd")

LAYOUT_FILES = [
    ".harness/goal.md",
    ".harness/config.json",
    ".harness/state.json",
    ".harness/ledger/sessions.jsonl",
    ".harness/ledger/improvements.jsonl",
    ".harness/ledger/observations.md",
    ".harness/ledger/generalizations.md",
    ".harness/ledger/evidence/.gitkeep",
    ".harness/ledger/snapshots/.gitkeep",
    ".harness/ledger/patches/.gitkeep",
    ".harness/experience/INDEX.md",
    ".harness/capability-manifest.json",
    ".harness/scripts/ahac.py",
    ".harness/scripts/observe_hook.py",
    ".harness/scripts/lib/__init__.py",
    ".harness/scripts/lib/paths.py",
    ".harness/scripts/lib/ledger.py",
    ".harness/scripts/lib/scan.py",
    ".harness/patterns.md",
    ".claude/commands/ahac.md",
]


SOURCE_TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
SOURCE_PATTERNS = Path(__file__).resolve().parent.parent / "references" / "patterns.md"
TEMPLATE_NAMES = [
    "goal.md",
    "config.json",
    "plans-todo.md",
    "agents-block.md",
    "ahac-command.md",
    "capability-skill.md",
]


def _run_copied_cli(root: Path, argv: list) -> tuple:
    """在目标项目内用复制过去的 `.harness/scripts/ahac.py` 运行 CLI。"""
    ahac_py = root / ".harness" / "scripts" / "ahac.py"
    proc = subprocess.run(
        [sys.executable, str(ahac_py), *argv],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def _settings_path(root: Path) -> Path:
    return root / ".claude" / "settings.json"


def _backup_path(root: Path) -> Path:
    return root / ".claude" / "settings.json.ahac-bak"


def _read_settings(root: Path) -> dict:
    return json.loads(_settings_path(root).read_text(encoding="utf-8"))


def _entries(root: Path, event: str) -> list:
    data = _read_settings(root)
    hooks = data.get("hooks") or {}
    return hooks.get(event) or []


def _ahac_entries(root: Path, event: str) -> list:
    return [e for e in _entries(root, event) if isinstance(e, dict) and e.get("ahac")]


def _entry_commands(entry: dict) -> list:
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    if not isinstance(hooks, list):
        return []
    return [h.get("command", "") for h in hooks if isinstance(h, dict)]


class SetupTest(unittest.TestCase):
    def test_setup_creates_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            result = setup_cmd.run_setup(root, goal_text="修复缺陷并沉淀经验")
            self.assertTrue(result["settings_ok"])
            self.assertIsNone(result["backup"])
            self.assertEqual(sorted(result["hooks_added"]), sorted(EVENTS))

            for rel in LAYOUT_FILES:
                path = root / rel
                self.assertTrue(path.is_file(), f"缺少生成物: {rel}")
                self.assertIn(rel, result["written"], f"written 缺少: {rel}")
            for rel_dir in ("plans", "plans/已归档", "docs"):
                self.assertTrue((root / rel_dir).is_dir(), f"缺少目录: {rel_dir}")

            # goal.md 包含用户目标
            goal_text = (root / ".harness" / "goal.md").read_text(encoding="utf-8")
            self.assertIn("修复缺陷并沉淀经验", goal_text)

            # config.json 默认值
            cfg = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(
                cfg,
                {
                    "v": 1,
                    "observe": {"enabled": True},
                    "reminders": {"enabled": False},
                    "evolve": {
                        "transcript_extract": {
                            "enabled": False,
                            "max_sessions": 3,
                            "max_chars_per_session": 20000,
                            "max_snippet_chars": 300,
                            "max_snippets": 20,
                        }
                    },
                    "thresholds": {
                        "evolve_every_sessions": 8,
                        "verify_after_sessions": 4,
                        "min_improve_pct": 10,
                        "experience_promote": 3,
                        "experience_cap": 12,
                        "experience_decay": 0.985,
                    },
                    "setup": {"goal_set": True},
                },
            )

            # state.json 合法且记录 setup 状态（指令文件已改为 AGENTS.md）
            state = json.loads((root / ".harness" / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["v"], 1)
            self.assertTrue(state["setup"]["agents_md_created"])
            self.assertTrue(state["setup"]["agents_md_existed"] is False)
            self.assertNotIn("claude_md_created", state["setup"])

            # AGENTS.md 指令区块（不再创建 CLAUDE.md）
            agents_md = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_md.count("<!-- ahac:begin -->"), 1)
            self.assertIn("<!-- ahac:end -->", agents_md)
            self.assertIn(".harness/goal.md", agents_md)
            self.assertIn("Codex", agents_md)
            self.assertFalse((root / "CLAUDE.md").exists())

            # 命令文件
            cmd_md = (root / ".claude" / "commands" / "ahac.md").read_text(encoding="utf-8")
            self.assertIn("ahac", cmd_md)

            # settings hook：Stop + SessionEnd 各一个，命令指向 .harness/scripts/observe_hook.py
            for event in EVENTS:
                entries = _entries(root, event)
                self.assertEqual(len(entries), 1, f"{event} 应有 1 个 ahac hook")
                self.assertTrue(entries[0].get("ahac"))
                self.assertIn("ahac", entries[0])
                cmds = _entry_commands(entries[0])
                self.assertEqual(len(cmds), 1)
                self.assertIn("python", cmds[0])
                self.assertIn(".harness/scripts/observe_hook.py", cmds[0])
                self.assertIn(root.resolve().as_posix(), cmds[0])

    def test_setup_default_has_no_session_start_hook_and_reminders_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])
            self.assertFalse(result["reminders"])
            data = _read_settings(root)
            hooks = data.get("hooks") or {}
            self.assertNotIn("SessionStart", hooks)
            self.assertEqual(sorted(result["hooks_added"]), sorted(EVENTS))
            cfg = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            self.assertFalse(cfg["reminders"]["enabled"])

    def test_setup_reminders_adds_session_start_hook_and_enables_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            _settings_path(root).write_text(
                '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo start"}]}]}}\n',
                encoding="utf-8",
            )
            result = setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["reminders"])
            self.assertIn("SessionStart", result["hooks_added"])
            entries = _entries(root, "SessionStart")
            self.assertEqual(len(entries), 2)
            self.assertEqual(_entry_commands(entries[0]), ["echo start"])
            ahac_entries = _ahac_entries(root, "SessionStart")
            self.assertEqual(len(ahac_entries), 1)
            cmds = _entry_commands(ahac_entries[0])
            self.assertIn(".harness/scripts/observe_hook.py", cmds[0])
            self.assertIn(root.resolve().as_posix(), cmds[0])
            cfg = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg["reminders"]["enabled"])

            # 幂等：重复 setup --reminders 不重复追加
            settings_before = _settings_path(root).read_text(encoding="utf-8")
            again = setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            self.assertEqual(again["hooks_added"], [])
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), settings_before)

            # 重跑不带 --reminders：移除残留的 ahac SessionStart hook，保留用户既有条目
            removed = setup_cmd.run_setup(root, goal_text="目标", reminders=False)
            self.assertTrue(removed["settings_ok"])
            self.assertIn("SessionStart", removed["hooks_added"])
            self.assertEqual(_ahac_entries(root, "SessionStart"), [])
            self.assertEqual(_entries(root, "SessionStart"), [
                {"hooks": [{"type": "command", "command": "echo start"}]}
            ])

    def test_setup_reminders_updates_existing_config_and_preserves_custom_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标")
            config_path = root / ".harness" / "config.json"
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertFalse(cfg["reminders"]["enabled"])
            # 用户自定义阈值/预算/额外字段
            cfg["thresholds"]["evolve_every_sessions"] = 3
            cfg["thresholds"]["verify_after_sessions"] = 9
            cfg["budgets"] = {"context_chars": 5000}
            cfg["custom"] = {"note": "keep-me"}
            config_path.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

            result = setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["config_changed"])
            self.assertIn("SessionStart", result["hooks_added"])
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)
            after = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertTrue(after["reminders"]["enabled"])
            self.assertEqual(after["thresholds"]["evolve_every_sessions"], 3)
            self.assertEqual(after["thresholds"]["verify_after_sessions"], 9)
            self.assertEqual(after["thresholds"]["min_improve_pct"], 10)
            self.assertEqual(after["thresholds"]["experience_promote"], 3)
            self.assertEqual(after["thresholds"]["experience_cap"], 12)
            self.assertEqual(after["thresholds"]["experience_decay"], 0.985)
            self.assertEqual(after["budgets"], {"context_chars": 5000})
            self.assertEqual(after["custom"], {"note": "keep-me"})
            self.assertTrue(after["observe"]["enabled"])

            # 达到提醒阈值时 SessionStart 实际上不再静默
            state_path = root / ".harness" / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["verify_due"] = True
            state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
            self.assertTrue(observe.session_start(root, {}).strip())

            # 幂等：再次 setup --reminders 不改写 config、不重复 hook
            config_before = config_path.read_text(encoding="utf-8")
            again = setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            self.assertFalse(again["config_changed"])
            self.assertEqual(again["hooks_added"], [])
            self.assertEqual(config_path.read_text(encoding="utf-8"), config_before)

    def test_setup_without_reminders_disables_existing_config_and_removes_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            config_path = root / ".harness" / "config.json"
            cfg = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertTrue(cfg["reminders"]["enabled"])
            cfg["thresholds"]["verify_after_sessions"] = 7
            cfg["custom"] = {"note": "keep-me"}
            config_path.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)

            result = setup_cmd.run_setup(root, goal_text="目标", reminders=False)
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["config_changed"])
            self.assertIn("SessionStart", result["hooks_added"])
            self.assertEqual(_ahac_entries(root, "SessionStart"), [])
            after = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertFalse(after["reminders"]["enabled"])
            self.assertEqual(after["thresholds"]["verify_after_sessions"], 7)
            self.assertEqual(after["custom"], {"note": "keep-me"})
            self.assertEqual(observe.session_start(root, {}), "")

    def test_setup_keeps_invalid_existing_config_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标")
            config_path = root / ".harness" / "config.json"
            bad_text = '{"reminders": {broken'
            config_path.write_text(bad_text, encoding="utf-8")

            result = setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            # 行为：setup 仍成功、不改写损坏的 config，仅记录说明并照常注册 hook
            self.assertTrue(result["settings_ok"])
            self.assertFalse(result["config_changed"])
            self.assertTrue(result["notes"])
            self.assertIn("config.json", result["notes"][0])
            self.assertEqual(config_path.read_text(encoding="utf-8"), bad_text)
            self.assertIn(".harness/config.json", result["skipped"])
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)

    def test_setup_cli_reminders_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rc, out, err = run_cli(["setup", "--goal", "目标", "--reminders", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["reminders"])
            self.assertIn("SessionStart", payload["hooks_added"])
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)
            cfg = json.loads((root / ".harness" / "config.json").read_text(encoding="utf-8"))
            self.assertTrue(cfg["reminders"]["enabled"])

    def test_setup_copies_templates_and_copied_cli_runs_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])

            source_names = sorted(
                p.name for p in SOURCE_TEMPLATES.iterdir() if p.is_file()
            )
            for name in TEMPLATE_NAMES:
                self.assertIn(name, source_names)
            for name in source_names:
                rel = ".harness/templates/" + name
                copied = root / rel
                self.assertTrue(copied.is_file(), f"缺少模板副本: {rel}")
                self.assertIn(rel, result["written"], f"written 缺少: {rel}")
                self.assertEqual(
                    copied.read_text(encoding="utf-8"),
                    (SOURCE_TEMPLATES / name).read_text(encoding="utf-8"),
                )

            # 复制后的 CLI 在目标项目内离线运行 setup --dry-run 不应因缺模板失败
            rc, out, err = _run_copied_cli(root, ["setup", "--dry-run", "--json"])
            self.assertEqual(rc, 0, out + err)
            self.assertNotIn("FileNotFoundError", err)
            payload = json.loads(out)
            self.assertIn(".harness/templates/goal.md", payload["written"])
            # 非 dry-run 的复制 CLI setup 也应成功（已存在文件全部跳过）
            goal_before = (root / ".harness" / "goal.md").read_text(encoding="utf-8")
            rc, out, err = _run_copied_cli(root, ["setup", "--json"])
            self.assertEqual(rc, 0, out + err)
            self.assertNotIn("FileNotFoundError", err)
            self.assertEqual(
                (root / ".harness" / "goal.md").read_text(encoding="utf-8"),
                goal_before,
            )

    def test_setup_copies_patterns_and_dry_run_lists_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            dry = setup_cmd.run_setup(root, goal_text="目标", dry_run=True)
            self.assertIn(".harness/patterns.md", dry["written"])
            self.assertFalse((root / ".harness").exists())

            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])
            target = root / ".harness" / "patterns.md"
            self.assertTrue(target.is_file())
            self.assertIn(".harness/patterns.md", result["written"])
            text = target.read_text(encoding="utf-8")
            self.assertEqual(text, SOURCE_PATTERNS.read_text(encoding="utf-8"))
            # 模式库必须来自真实 evolve，不是空占位
            self.assertIn("setup 必须把 templates", text)
            self.assertNotIn("当前初始为空", text)

    def test_setup_rerun_does_not_overwrite_patterns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标")
            target = root / ".harness" / "patterns.md"
            target.write_text(
                target.read_text(encoding="utf-8") + "\n- 项目内新增模式\n",
                encoding="utf-8",
            )
            r2 = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(r2["settings_ok"])
            self.assertIn(".harness/patterns.md", r2["skipped"])
            self.assertIn("项目内新增模式", target.read_text(encoding="utf-8"))

    def test_copied_cli_dry_run_without_skill_references_skips_patterns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标")
            target = root / ".harness" / "patterns.md"
            before = target.read_text(encoding="utf-8")
            # 复制后的 CLI 位于 .harness/scripts/，没有 skill references/ 目录
            self.assertFalse((root / ".harness" / "references").exists())

            rc, out, err = _run_copied_cli(root, ["setup", "--dry-run", "--json"])
            self.assertEqual(rc, 0, out + err)
            self.assertNotIn("FileNotFoundError", err)
            payload = json.loads(out)
            self.assertNotIn(".harness/patterns.md", payload["written"])
            self.assertEqual(target.read_text(encoding="utf-8"), before)

            rc, out, err = _run_copied_cli(root, ["setup", "--json"])
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(target.read_text(encoding="utf-8"), before)

    def test_setup_rerun_preserves_modified_goal_and_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            r1 = setup_cmd.run_setup(root, goal_text="目标一")
            goal_path = root / ".harness" / "goal.md"
            tmpl_path = root / ".harness" / "templates" / "goal.md"
            goal_path.write_text(
                goal_path.read_text(encoding="utf-8") + "\n用户修改 goal\n",
                encoding="utf-8",
            )
            tmpl_path.write_text("用户修改模板\n", encoding="utf-8")

            r2 = setup_cmd.run_setup(root, goal_text="目标二")
            self.assertTrue(r2["settings_ok"])
            self.assertEqual(set(r1["written"]), set(r2["written"]))
            self.assertIn(".harness/templates/goal.md", r2["skipped"])
            self.assertIn(".harness/goal.md", r2["skipped"])
            self.assertIn(
                "用户修改 goal", goal_path.read_text(encoding="utf-8")
            )
            self.assertEqual(
                tmpl_path.read_text(encoding="utf-8"), "用户修改模板\n"
            )
            # 模板目录下不产生重复文件
            names = sorted(
                p.name
                for p in (root / ".harness" / "templates").iterdir()
                if p.is_file()
            )
            self.assertEqual(names, sorted(TEMPLATE_NAMES))

    def test_setup_merges_existing_hooks_without_removing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            existing = {
                "permissions": {"allow": ["Bash(ls)"]},
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": "echo start"}]}
                    ]
                },
            }
            _settings_path(root).write_text(
                json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            result = setup_cmd.run_setup(root, goal_text=None)
            self.assertTrue(result["settings_ok"])
            data = _read_settings(root)
            # 既有 settings 保留
            self.assertEqual(data.get("permissions"), existing["permissions"])
            session_start = data["hooks"]["SessionStart"]
            self.assertEqual(len(session_start), 1)
            self.assertEqual(
                _entry_commands(session_start[0]),
                ["echo start"],
            )
            # Stop / SessionEnd 各追加一个 ahac hook
            for event in EVENTS:
                entries = data["hooks"][event]
                self.assertEqual(len(_ahac_entries(root, event)), 1, event)

    def test_setup_backs_up_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            original_text = '{\n  "permissions": {"allow": ["Bash(ls)"]}\n}\n'
            _settings_path(root).write_text(original_text, encoding="utf-8")
            result = setup_cmd.run_setup(root, goal_text=None)
            self.assertEqual(result["backup"], ".claude/settings.json.ahac-bak")
            backup = _backup_path(root)
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), original_text)

            # 二次 setup 不覆盖备份
            setup_cmd.run_setup(root, goal_text=None)
            self.assertEqual(backup.read_text(encoding="utf-8"), original_text)

    def test_setup_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            r1 = setup_cmd.run_setup(root, goal_text="目标一")
            # 用户改 goal.md
            goal_path = root / ".harness" / "goal.md"
            goal_path.write_text(
                goal_path.read_text(encoding="utf-8") + "\n用户补充内容\n", encoding="utf-8"
            )
            # 在已有区块内部插入脏内容，验证是替换而不是追加
            agents_path = root / "AGENTS.md"
            agents_path.write_text(
                agents_path.read_text(encoding="utf-8").replace(
                    "<!-- ahac:end -->", "OLD-EXTRA\n<!-- ahac:end -->"
                ),
                encoding="utf-8",
            )
            settings_before = _settings_path(root).read_text(encoding="utf-8")

            r2 = setup_cmd.run_setup(root, goal_text="目标二")
            self.assertTrue(r2["settings_ok"])
            self.assertEqual(set(r1["written"]), set(r2["written"]))
            self.assertEqual(r2["hooks_added"], [])
            for event in EVENTS:
                self.assertEqual(len(_entries(root, event)), 1, event)
                self.assertEqual(len(_ahac_entries(root, event)), 1, event)
            agents_text = agents_path.read_text(encoding="utf-8")
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertEqual(agents_text.count("<!-- ahac:end -->"), 1)
            # 旧区块里内容被整体替换
            self.assertNotIn("OLD-EXTRA", agents_text)
            self.assertIn("用户补充内容", goal_path.read_text(encoding="utf-8"))
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), settings_before)

    def test_setup_preserves_existing_agents_md_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            original = "# 既有 AGENTS 规范\n\n- 不提交密钥\n"
            (root / "AGENTS.md").write_text(original, encoding="utf-8")

            r1 = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(r1["settings_ok"])
            text1 = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(text1.startswith(original))
            self.assertEqual(text1.count("<!-- ahac:begin -->"), 1)
            self.assertEqual(text1.count("<!-- ahac:end -->"), 1)
            self.assertIn(".harness/goal.md", text1)
            state = json.loads((root / ".harness" / "state.json").read_text(encoding="utf-8"))
            self.assertFalse(state["setup"]["agents_md_created"])
            self.assertTrue(state["setup"]["agents_md_existed"])
            self.assertTrue(state["setup"]["agents_md_trailing_newline"])

            r2 = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(r2["settings_ok"])
            text2 = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(text2, text1, "重复 setup 应幂等替换区块、不重复追加")
            self.assertEqual(text2.count("<!-- ahac:begin -->"), 1)
            self.assertIn(original, text2)

            setup_cmd.run_uninstall(root)
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), original)
            self.assertFalse((root / "CLAUDE.md").exists())

    def _write_legacy_state(self, root: Path, setup: dict) -> None:
        harness = root / ".harness"
        harness.mkdir(parents=True, exist_ok=True)
        state = {
            "v": 1,
            "iteration": 0,
            "last_evolve": None,
            "sessions_since_evolve": 0,
            "sessions": {},
            "baseline": None,
            "setup": setup,
        }
        (harness / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def test_setup_migrates_legacy_claude_md_block_to_agents_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n- OLD-LEGACY\n<!-- ahac:end -->\n"
            )
            original = "# 项目说明\n\n旧版指令。\n"
            (root / "CLAUDE.md").write_text(
                original + "\n" + legacy_block, encoding="utf-8"
            )
            self._write_legacy_state(
                root,
                {
                    "claude_md_created": False,
                    "claude_md_existed": True,
                    "claude_md_trailing_newline": True,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            )

            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["migrated_from_claude_md"])
            self.assertTrue(result["state_migrated"])
            # CLAUDE.md 改为固定指针 `@ AGENTS.md`
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            self.assertNotIn("ahac:begin", (root / "CLAUDE.md").read_text(encoding="utf-8"))
            # AGENTS.md 保留原内容并获得新区块（旧 ahac 区块不迁移）
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertIn(".harness/goal.md", agents_text)
            self.assertIn(original.strip(), agents_text)
            self.assertNotIn("OLD-LEGACY", agents_text)
            # state 键迁移为 agents_md_*，保留其他字段
            state = json.loads(
                (root / ".harness" / "state.json").read_text(encoding="utf-8")
            )
            self.assertTrue(state["setup"]["agents_md_created"])
            self.assertFalse(state["setup"]["agents_md_existed"])
            self.assertEqual(
                state["setup"]["settings_backup"], ".claude/settings.json.ahac-bak"
            )
            for key in (
                "claude_md_created",
                "claude_md_existed",
                "claude_md_trailing_newline",
            ):
                self.assertNotIn(key, state["setup"])
            # 再次 setup：不覆盖原始 agents_md_created 记录
            r2 = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(r2["settings_ok"])
            self.assertFalse(r2["migrated_from_claude_md"])
            state2 = json.loads(
                (root / ".harness" / "state.json").read_text(encoding="utf-8")
            )
            self.assertTrue(state2["setup"]["agents_md_created"])
            self.assertIn(".harness/state.json", r2["skipped"])
            self.assertFalse(r2["state_migrated"])

    def test_setup_migrates_legacy_claude_md_without_trailing_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            original = "# 标题\n\n正文"
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            (root / "CLAUDE.md").write_text(
                original + "\n\n" + legacy_block, encoding="utf-8"
            )
            self._write_legacy_state(
                root,
                {
                    "claude_md_created": False,
                    "claude_md_existed": True,
                    "claude_md_trailing_newline": False,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            )
            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["migrated_from_claude_md"])
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            self.assertTrue((root / "AGENTS.md").is_file())
            self.assertIn(original, (root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_setup_migrates_legacy_ahac_only_claude_md_to_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            (root / "CLAUDE.md").write_text(legacy_block, encoding="utf-8")
            self._write_legacy_state(
                root,
                {
                    "claude_md_created": True,
                    "claude_md_existed": False,
                    "claude_md_trailing_newline": True,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            )
            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["migrated_from_claude_md"])
            # 旧版仅含 ahac 区块的 CLAUDE.md 也不再删除，改为 `@ AGENTS.md` 指针
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertNotIn("OLD-LEGACY", agents_text)
            self.assertTrue(
                any("指针" in note for note in result["notes"]), result["notes"]
            )

    def test_setup_dry_run_migration_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            original = "# 旧项目\n\n规则\n"
            legacy_claude = original + "\n" + legacy_block
            (root / "CLAUDE.md").write_text(legacy_claude, encoding="utf-8")
            self._write_legacy_state(
                root,
                {
                    "claude_md_created": False,
                    "claude_md_existed": True,
                    "claude_md_trailing_newline": True,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            )
            state_before = (root / ".harness" / "state.json").read_text(encoding="utf-8")
            result = setup_cmd.run_setup(root, goal_text="目标", dry_run=True)
            self.assertTrue(result["migrated_from_claude_md"])
            self.assertIn("AGENTS.md", result["written"])
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), legacy_claude
            )
            self.assertFalse((root / "AGENTS.md").exists())
            self.assertEqual(
                (root / ".harness" / "state.json").read_text(encoding="utf-8"),
                state_before,
            )

    def test_setup_invalid_settings_aborts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            bad_text = '{"hooks": {'
            _settings_path(root).write_text(bad_text, encoding="utf-8")

            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertFalse(result["settings_ok"])
            self.assertIsNone(result["backup"])
            self.assertEqual(result["hooks_added"], [])
            self.assertEqual(result["written"], [])
            # 什么都没写
            self.assertFalse((root / ".harness").exists())
            self.assertFalse((root / "AGENTS.md").exists())
            self.assertFalse((root / "CLAUDE.md").exists())
            self.assertFalse((root / ".claude" / "commands").exists())
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), bad_text)

    def test_setup_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            result = setup_cmd.run_setup(root, goal_text="目标", dry_run=True)
            self.assertTrue(result["settings_ok"])
            self.assertIsNone(result["backup"])
            self.assertEqual(sorted(result["hooks_added"]), sorted(EVENTS))
            self.assertIn(".harness/goal.md", result["written"])
            self.assertIn(".claude/commands/ahac.md", result["written"])
            # 只存在 .git
            self.assertEqual(sorted(p.name for p in root.iterdir()), [".git"])

    def test_setup_cli_goal_json_and_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rc, out, err = run_cli(["setup", "--goal", "CLI目标文本", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["settings_ok"])
            self.assertIn(".harness/goal.md", payload["written"])
            self.assertIn(
                "CLI目标文本",
                (root / ".harness" / "goal.md").read_text(encoding="utf-8"),
            )
            rc, out, err = run_cli(["uninstall", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["settings_ok"])

    def test_setup_cli_dry_run_and_invalid_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rc, out, err = run_cli(["setup", "--dry-run", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertIn(".harness/goal.md", json.loads(out)["written"])
            self.assertFalse((root / ".harness").exists())

        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            (root / ".claude").mkdir(parents=True)
            _settings_path(root).write_text("{broken", encoding="utf-8")
            rc, out, err = run_cli(["setup"], cwd=root)
            self.assertNotEqual(rc, 0)
            self.assertFalse((root / ".harness").exists())
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), "{broken")


class CrossPlatformSetupWarningTest(unittest.TestCase):
    def test_setup_reports_cross_platform_script_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "cross-proj")
            (root / "build_win.bat").write_text(
                "@echo off\r\necho win\r\n", encoding="utf-8"
            )
            (root / "build_linux.sh").write_text(
                "#!/bin/sh\necho linux\n", encoding="utf-8"
            )
            result = setup_cmd.run_setup(root, goal_text="目标", dry_run=True)
            note = result.get("cross_platform_note") or ""
            self.assertIn("检测到跨平台脚本", note)
            self.assertIn("build", note)
            self.assertIn("windows=build_win.bat", note)
            self.assertIn("linux=build_linux.sh", note)
            self.assertIn("未实测请勿将待办标 completed", note)

            rc, out, err = run_cli(["setup", "--dry-run", "--goal", "目标"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertIn("跨平台提示:", out)
            self.assertIn("检测到跨平台脚本", out)

            # 无跨平台脚本的项目不产生该提示
            plain = make_project(base / "plain-proj")
            result_plain = setup_cmd.run_setup(plain, goal_text="目标", dry_run=True)
            self.assertEqual(result_plain.get("cross_platform_note"), "")


class ClaudeMdPointerMigrationTest(unittest.TestCase):
    def test_setup_migrates_claude_md_content_to_agents_md_and_writes_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_content = "# 项目说明\n\n- 原有 CLAUDE.md 规则\n"
            (root / "CLAUDE.md").write_text(claude_content, encoding="utf-8")

            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["migrated_from_claude_md"])
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn(claude_content.strip(), agents_text)
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertIn(".harness/goal.md", agents_text)
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            self.assertIn("CLAUDE.md", result["written"])
            self.assertIn("AGENTS.md", result["written"])
            state = json.loads(
                (root / ".harness" / "state.json").read_text(encoding="utf-8")
            )
            self.assertTrue(state["setup"]["agents_md_created"])
            self.assertFalse(state["setup"]["agents_md_existed"])

            # 重跑幂等：不重复追加内容，CLAUDE.md 保持指针
            r2 = setup_cmd.run_setup(root, goal_text="目标")
            self.assertFalse(r2["migrated_from_claude_md"])
            self.assertEqual(
                (root / "AGENTS.md").read_text(encoding="utf-8"), agents_text
            )
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8").count(claude_content.strip()), 1)
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )

    def test_setup_appends_claude_content_to_existing_agents_md_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            agents_original = "# AGENTS 约定\n\n- 保持测试通过\n"
            claude_content = "# 项目说明\n\n- 来自 CLAUDE.md 的规则\n"
            (root / "AGENTS.md").write_text(agents_original, encoding="utf-8")
            (root / "CLAUDE.md").write_text(claude_content, encoding="utf-8")

            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertTrue(result["settings_ok"])
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(agents_text.startswith(agents_original))
            self.assertEqual(agents_text.count(claude_content.strip()), 1)
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )

            # 用户之后又在 CLAUDE.md 写入新内容：只追加新内容（未在 AGENTS.md 中出现过），
            # 已存在的内容不重复
            (root / "CLAUDE.md").write_text(
                claude_content + "\n- 新增规则\n", encoding="utf-8"
            )
            new_custom = (claude_content + "\n- 新增规则").strip()
            setup_cmd.run_setup(root, goal_text="目标")
            agents_text2 = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text2.count(claude_content.strip()), 2)
            self.assertIn(new_custom, agents_text2)
            self.assertEqual(
                agents_text2.count("<!-- ahac:begin -->"), 1
            )
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )

    def test_setup_does_not_duplicate_claude_content_already_in_agents_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            shared = "# 共用约定\n\n- 相同规则"
            (root / "AGENTS.md").write_text(shared + "\n", encoding="utf-8")
            (root / "CLAUDE.md").write_text(shared + "\n", encoding="utf-8")

            setup_cmd.run_setup(root, goal_text="目标")
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text.count(shared), 1)
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )

    def test_setup_with_pointer_only_claude_md_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            (root / "AGENTS.md").write_text("# AGENTS\n", encoding="utf-8")
            (root / "CLAUDE.md").write_text("@ AGENTS.md\n", encoding="utf-8")
            result = setup_cmd.run_setup(root, goal_text="目标")
            self.assertFalse(result["migrated_from_claude_md"])
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text.count("<!-- ahac:begin -->"), 1)
            self.assertNotIn("CLAUDE.md", result["written"])

    def test_uninstall_leaves_pointer_claude_md_and_migrated_agents_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_content = "# 项目说明\n\n- 原有规则\n"
            (root / "CLAUDE.md").write_text(claude_content, encoding="utf-8")
            setup_cmd.run_setup(root, goal_text="目标")
            setup_cmd.run_uninstall(root)
            # AGENTS.md 保留迁移来的原有内容、只移除 ahac 区块
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(agents_text, claude_content)
            # CLAUDE.md 指针文件原样保留，不删除不改写
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )


class UninstallTest(unittest.TestCase):
    def test_uninstall_removes_only_ahac_hook_and_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            original_settings = (
                '{\n  "permissions": {"allow": ["Bash(ls)"]},\n'
                '  "hooks": {"SessionStart": [{"hooks": [{"type": "command", '
                '"command": "echo start"}]}]}\n}\n'
            )
            _settings_path(root).write_text(original_settings, encoding="utf-8")
            original_agents = "# 项目说明\n\n原有内容\n"
            (root / "AGENTS.md").write_text(original_agents, encoding="utf-8")

            setup_cmd.run_setup(root, goal_text="目标")
            self.assertIn("<!-- ahac:begin -->", (root / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertFalse((root / "CLAUDE.md").exists())
            self.assertEqual(len(_ahac_entries(root, "Stop")), 1)

            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["settings_restored"])
            self.assertTrue(result["block_removed"])
            self.assertEqual(result["blocks_removed"], ["AGENTS.md"])
            # 整文件恢复原样（含格式）
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), original_settings)
            self.assertFalse(_backup_path(root).exists())
            # 指令区块移除，原有内容保留
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), original_agents)
            # 默认保留 .harness 与记录
            self.assertTrue((root / ".harness" / "goal.md").is_file())
            # 命令文件移除
            self.assertFalse((root / ".claude" / "commands" / "ahac.md").exists())
            # settings 中无 ahac hook
            data = _read_settings(root)
            for event in EVENTS:
                entries = (data.get("hooks") or {}).get(event) or []
                self.assertEqual([e for e in entries if isinstance(e, dict) and e.get("ahac")], [])

    def test_uninstall_keeps_other_settings_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            claude_dir = root / ".claude"
            claude_dir.mkdir(parents=True)
            _settings_path(root).write_text(
                '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo s"}]}]}}\n',
                encoding="utf-8",
            )
            setup_cmd.run_setup(root, goal_text=None)
            # 用户之后又加了权限
            data = _read_settings(root)
            data["permissions"] = {"allow": ["Read"]}
            _settings_path(root).write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )

            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["settings_ok"])
            self.assertFalse(result["settings_restored"])
            after = _read_settings(root)
            self.assertEqual(after.get("permissions"), {"allow": ["Read"]})
            self.assertEqual(len(after["hooks"].get("SessionStart") or []), 1)
            for event in EVENTS:
                entries = after["hooks"].get(event) or []
                self.assertEqual([e for e in entries if isinstance(e, dict) and e.get("ahac")], [])

    def test_uninstall_preserves_agents_md_without_trailing_newline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            original = "# 标题\n\n正文"
            (root / "AGENTS.md").write_text(original, encoding="utf-8")
            setup_cmd.run_setup(root, goal_text=None)
            self.assertIn("<!-- ahac:begin -->", (root / "AGENTS.md").read_text(encoding="utf-8"))
            setup_cmd.run_uninstall(root)
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), original)

    def test_uninstall_created_agents_md_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            self.assertFalse((root / "AGENTS.md").exists())
            setup_cmd.run_setup(root, goal_text=None)
            self.assertTrue((root / "AGENTS.md").exists())
            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["block_removed"])
            self.assertTrue(result["agents_md_removed"])
            self.assertFalse((root / "AGENTS.md").exists())
            # 没有 backup 时 settings 不再含 ahac hook（文件为空对象或被清理）
            if _settings_path(root).exists():
                data = _read_settings(root)
                for event in EVENTS:
                    entries = (data.get("hooks") or {}).get(event) or []
                    self.assertEqual(
                        [e for e in entries if isinstance(e, dict) and e.get("ahac")], []
                    )

    def test_uninstall_handles_legacy_claude_md_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            original = "# 旧项目\n\n规则\n"
            (root / "CLAUDE.md").write_text(
                original + "\n" + legacy_block, encoding="utf-8"
            )
            root.joinpath(".harness").mkdir(parents=True, exist_ok=True)
            state = {
                "v": 1,
                "iteration": 0,
                "last_evolve": None,
                "sessions_since_evolve": 0,
                "sessions": {},
                "baseline": None,
                "setup": {
                    "claude_md_created": False,
                    "claude_md_existed": True,
                    "claude_md_trailing_newline": True,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            }
            (root / ".harness" / "state.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["settings_ok"])
            self.assertTrue(result["block_removed"])
            self.assertEqual(result["blocks_removed"], ["CLAUDE.md"])
            self.assertFalse(result["claude_md_removed"])
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), original
            )

    def test_uninstall_legacy_created_claude_md_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            (root / "CLAUDE.md").write_text(legacy_block, encoding="utf-8")
            root.joinpath(".harness").mkdir(parents=True, exist_ok=True)
            state = {
                "v": 1,
                "iteration": 0,
                "last_evolve": None,
                "sessions_since_evolve": 0,
                "sessions": {},
                "baseline": None,
                "setup": {
                    "claude_md_created": True,
                    "claude_md_existed": False,
                    "claude_md_trailing_newline": True,
                    "settings_backup": ".claude/settings.json.ahac-bak",
                },
            }
            (root / ".harness" / "state.json").write_text(
                json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["block_removed"])
            self.assertTrue(result["claude_md_removed"])
            self.assertFalse((root / "CLAUDE.md").exists())
            self.assertFalse(result["agents_md_removed"])
            self.assertFalse((root / "AGENTS.md").exists())

    def test_uninstall_removes_both_agents_and_legacy_claude_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            legacy_block = (
                "<!-- ahac:begin -->\n## ahac 旧区块\n<!-- ahac:end -->\n"
            )
            setup_cmd.run_setup(root, goal_text="目标")
            (root / "CLAUDE.md").write_text("# 遗留\n\n" + legacy_block, encoding="utf-8")
            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["block_removed"])
            self.assertEqual(sorted(result["blocks_removed"]), ["AGENTS.md", "CLAUDE.md"])
            self.assertTrue(result["agents_md_removed"])
            self.assertFalse((root / "AGENTS.md").exists())
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "# 遗留\n"
            )

    def test_uninstall_removes_session_start_reminder_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            original_settings = (
                '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", '
                '"command": "echo start"}]}]}}\n'
            )
            (root / ".claude").mkdir(parents=True)
            _settings_path(root).write_text(original_settings, encoding="utf-8")
            setup_cmd.run_setup(root, goal_text="目标", reminders=True)
            self.assertEqual(len(_ahac_entries(root, "SessionStart")), 1)
            self.assertEqual(len(_entries(root, "SessionStart")), 2)

            result = setup_cmd.run_uninstall(root)
            self.assertTrue(result["settings_ok"])
            self.assertIn("SessionStart", result["hooks_removed"])
            self.assertTrue(result["settings_restored"])
            self.assertEqual(_settings_path(root).read_text(encoding="utf-8"), original_settings)
            self.assertEqual(_entries(root, "SessionStart"), [
                {"hooks": [{"type": "command", "command": "echo start"}]}
            ])

    def test_uninstall_purge_removes_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            setup_cmd.run_setup(root, goal_text="目标")
            imp = root / ".harness" / "ledger" / "improvements.jsonl"
            imp.write_text('{"id": "imp-1"}\n', encoding="utf-8")

            # 默认 uninstall 保留 .harness 与改进记录
            result = setup_cmd.run_uninstall(root)
            self.assertTrue(imp.is_file())
            self.assertFalse(result["harness_removed"])

            # 再次 setup 后 --purge 删除 .harness
            setup_cmd.run_setup(root, goal_text="目标")
            result = setup_cmd.run_uninstall(root, purge=True)
            self.assertTrue(result["harness_removed"])
            self.assertFalse((root / ".harness").exists())
            self.assertFalse((root / "AGENTS.md").exists())


if __name__ == "__main__":
    unittest.main()
