"""文档契约测试：SKILL.md 与 references 必须与 CLI、代码常量一致。"""

from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

AHAC_ROOT = Path(__file__).resolve().parent.parent
SKILL_PATH = AHAC_ROOT / "SKILL.md"
REF_DIR = AHAC_ROOT / "references"
AHAC_PY = AHAC_ROOT / "scripts" / "ahac.py"

sys.path.insert(0, str(AHAC_ROOT / "scripts"))

from lib import capabilities, experience, setup_cmd  # noqa: E402

REFERENCE_FILES = [
    "setup-protocol.md",
    "evolve-protocol.md",
    "issue-protocol.md",
    "capabilities.md",
    "experience.md",
    "metrics.md",
    "value.md",
    "self-learning.md",
    "patterns.md",
    "schemas.md",
    "commands-guide.md",
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _cli_commands() -> set:
    tree = ast.parse(_read(AHAC_PY), filename=str(AHAC_PY))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "COMMANDS":
                    return set(ast.literal_eval(node.value))
    raise AssertionError("ahac.py 中未找到 COMMANDS 列表")


def _skill_frontmatter(text: str) -> dict:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    return meta


def _all_docs() -> list:
    docs = [SKILL_PATH]
    docs.extend(sorted(REF_DIR.glob("*.md")))
    return [p for p in docs if p.is_file()]


class DocsContractTests(unittest.TestCase):
    def test_skill_frontmatter(self) -> None:
        self.assertTrue(SKILL_PATH.is_file(), "缺少 SKILL.md")
        text = _read(SKILL_PATH)
        meta = _skill_frontmatter(text)
        self.assertEqual(meta.get("name"), "ahac")
        description = meta.get("description", "")
        self.assertTrue(description.strip(), "description 不能为空")
        self.assertIn("/ahac", description)
        self.assertIn("日常", description)
        self.assertTrue(
            "不主动" in description or "不自动" in description,
            "description 需明确日常开发会话不主动运行 ahac",
        )

    def test_reference_files_exist_and_linked(self) -> None:
        skill_text = _read(SKILL_PATH) if SKILL_PATH.is_file() else ""
        missing = [name for name in REFERENCE_FILES if not (REF_DIR / name).is_file()]
        self.assertEqual(missing, [], "references 缺少文件")
        unlinked = [
            name for name in REFERENCE_FILES if "references/" + name not in skill_text
        ]
        self.assertEqual(unlinked, [], "SKILL.md 未链接全部 references")

    def test_hard_rules_present(self) -> None:
        text = _read(SKILL_PATH) if SKILL_PATH.is_file() else ""
        required_groups = {
            "用户主动触发/零打扰": ("用户主动触发", "零打扰"),
            "证据不做假": ("不做假",),
            "plans 待办": ("plans/", "时间戳"),
            "归档": ("归档",),
            "三级处置顺序": ("三级处置顺序", "高权", "低权", "再沉淀"),
            "能力 skill 复用": ("复用",),
            "只改项目内文件": ("项目内文件",),
            "不自动 git commit": ("git commit",),
            "多 agent 支持（AGENTS.md/Codex）": (
                "AGENTS.md",
                "Codex",
                "Claude Code",
                "自包含 CLI",
            ),
            "中文与 --json": ("中文", "--json"),
            "不写密钥": ("密钥", "凭据"),
        }
        missing = []
        for label, tokens in required_groups.items():
            for token in tokens:
                if token not in text:
                    missing.append(f"{label}:{token}")
        self.assertEqual(missing, [], "SKILL.md 硬规则缺少关键词")

    def test_help_and_archive_modes_documented(self) -> None:
        skill = _read(SKILL_PATH)
        self.assertIn("`/ahac:help`", skill)
        self.assertIn("`/ahac:archive`", skill)
        self.assertIn("命令速查", skill)
        tpl = _read(AHAC_ROOT / "templates" / "ahac-command.md")
        self.assertIn("help", tpl)
        self.assertIn("archive", tpl)

    def test_plugin_commands_complete(self) -> None:
        plugin_root = AHAC_ROOT.parent.parent
        for path in (plugin_root / ".claude-plugin" / "plugin.json",
                     plugin_root / ".claude-plugin" / "marketplace.json"):
            self.assertTrue(path.is_file(), "缺少插件清单: {}".format(path))
        expected = {"help", "setup", "evolve", "issue", "capabilities", "experience",
                    "value", "report", "archive", "revert", "uninstall", "lint"}
        cmds_dir = plugin_root / "commands"
        found = {p.stem for p in cmds_dir.glob("*.md")}
        self.assertEqual(found, expected)
        for name in expected:
            text = _read(cmds_dir / (name + ".md"))
            self.assertTrue(text.startswith("---\n"), name)
            self.assertIn("description:", text.splitlines()[1], name)
            self.assertIn("$ARGUMENTS", text, name)

    def test_documented_commands_exist(self) -> None:
        commands = _cli_commands()
        pattern_py = re.compile(r"ahac\.py\s+([a-z][a-z0-9-]*)")
        pattern_cli = re.compile(r"`ahac\s+([a-z][a-z0-9-]*)")
        bad = []
        for doc in _all_docs():
            text = _read(doc)
            tokens = pattern_py.findall(text) + pattern_cli.findall(text)
            for token in tokens:
                if token not in commands:
                    bad.append(f"{doc.name}: ahac {token}")
        self.assertEqual(bad, [], "文档提到不存在的 CLI 子命令")
        self.assertNotIn("issue", commands)
        for doc in _all_docs():
            text = _read(doc)
            self.assertIsNone(
                re.search(r"ahac\.py\s+issue\b|`ahac\s+issue\b", text),
                f"{doc.name} 不应把 issue 写成 ahac CLI 子命令（用 /ahac issue + plans/）",
            )

    def test_schemas_markers_match_code(self) -> None:
        schemas_path = REF_DIR / "schemas.md"
        self.assertTrue(schemas_path.is_file(), "缺少 references/schemas.md")
        text = _read(schemas_path)
        markers = {
            "setup_cmd.BLOCK_BEGIN": setup_cmd.BLOCK_BEGIN,
            "setup_cmd.BLOCK_END": setup_cmd.BLOCK_END,
            "capabilities.GENERATED_MARKER": capabilities.GENERATED_MARKER,
            "experience.BLOCK_BEGIN": experience.BLOCK_BEGIN,
            "experience.BLOCK_END": experience.BLOCK_END,
            "experience.RULES_REL": experience.RULES_REL,
        }
        missing = [
            f"{name}={value}" for name, value in markers.items() if value not in text
        ]
        self.assertEqual(missing, [], "schemas.md 标记/路径与代码常量不一致")

    def test_patterns_library_has_real_rows(self) -> None:
        text = _read(REF_DIR / "patterns.md")
        self.assertNotIn("当前初始为空", text)
        self.assertNotIn("（暂无）", text)
        self.assertIn("| 日期 | 模式 | 来源项目 | 证据 | 适用条件 / 做法 |", text)
        self.assertRegex(
            text,
            r"\n\| 2026-\d{2}-\d{2} \| [^|]+ \| [^|]+ \| [^|]+ \| [^|]+ \|",
        )
        self.assertIn("setup 必须把 templates", text)
        self.assertIn("no-data", text)
        # setup 协议与自学习协议需说明模式库随 setup 复制到项目
        self.assertIn(".harness/patterns.md", _read(REF_DIR / "setup-protocol.md"))
        self.assertIn(".harness/patterns.md", _read(REF_DIR / "self-learning.md"))

    def test_issue_two_modes_and_fixed_todo_format_documented(self) -> None:
        plugin_root = AHAC_ROOT.parent.parent
        issue_cmd = _read(plugin_root / "commands" / "issue.md")
        for token in ("只建档", "立即执行", "不开始修复", "need-manual-verify", "plans/YYYYMMDD"):
            self.assertIn(token, issue_cmd)
        proto = _read(REF_DIR / "issue-protocol.md")
        for token in ("模式 A", "只建档", "模式 B", "立即执行", "判定规则", "templates/plans-todo.md"):
            self.assertIn(token, proto)
        setup_cmd_doc = _read(plugin_root / "commands" / "setup.md")
        for token in ("AGENTS.md", "CLAUDE.md", "@ AGENTS.md"):
            self.assertIn(token, setup_cmd_doc)
        tpl = _read(AHAC_ROOT / "templates" / "plans-todo.md")
        for token in (
            "type:", "status:", "priority:", "created:",
            "## 背景", "## 目标", "## 设计", "## 任务",
            "| 任务项 | 验收标准 |", "| --- | --- |", "[ ]", "[✓]",
            "completed", "need-manual-verify",
            "## 验证", "## 当前状态 / 下一步", "## 进展",
            "✅创建待办", "{{datetime}}", "150",
        ):
            self.assertIn(token, tpl)
        schemas = _read(REF_DIR / "schemas.md")
        for token in (
            "仅允许", "P0|P1|P2", "bug|feature|chore|docs", "任务项", "验收标准",
            "顶格", "completed", "[✓]", "need-manual-verify",
            "yyMMdd HH:mm:ss", "✅", "❌", "ℹ️", "150",
        ):
            self.assertIn(token, schemas)

    def test_key_protocol_docs_content(self) -> None:
        checks = {
            "setup-protocol.md": ["--dry-run", "--force", "--revert-all", "--purge", "ahac setup", "AGENTS.md", "Codex"],
            "evolve-protocol.md": ["/ahac evolve", "ahac apply", "ahac verify", "ahac revert", "ahac plans archive", "ahac value recheck"],
            "issue-protocol.md": ["plans/", "ahac evidence add", "ahac plans check", "ahac plans archive", "yyMMdd HH:mm:ss", "need-manual-verify", "✅", "❌", "ℹ️", "150"],
            "capabilities.md": ["ahac capabilities", "--verify", "<!-- ahac:generated -->", "capability-manifest.json"],
            "experience.md": ["experience", "promote", "demote", "0.5"],
            "metrics.md": ["always_context_chars", "repeat_error_sessions", "ahac context", "ahac status"],
            "value.md": ["benefit", "cost", "value", "provisional", "verified-ineffective", "stale", "ahac value recheck"],
            "self-learning.md": ["generalizations.md", "patterns.md"],
            "patterns.md": ["模式", "来源项目"],
        }
        for name, tokens in checks.items():
            path = REF_DIR / name
            text = _read(path) if path.is_file() else ""
            missing = [token for token in tokens if token not in text]
            self.assertEqual(missing, [], f"{name} 缺少关键内容: {missing}")


if __name__ == "__main__":
    unittest.main()
