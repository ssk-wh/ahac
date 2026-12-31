"""Task 1 基础测试：paths / ledger / CLI 骨架。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import ledger, paths  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

COMMANDS = [
    "scan",
    "setup",
    "uninstall",
    "capabilities",
    "evidence",
    "plans",
    "experience",
    "context",
    "apply",
    "verify",
    "revert",
    "report",
    "status",
    "hook",
    "lint",
]


class LedgerTest(unittest.TestCase):
    def test_read_jsonl_skips_bad_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.jsonl"
            p.write_text(
                '{"a": 1}\n'
                "not json line\n"
                "\n"
                "[1, 2, 3]\n"
                '"just a string"\n'
                '{"b": "中文"}\n',
                encoding="utf-8",
            )
            rows = ledger.read_jsonl(p)
            self.assertEqual(rows, [{"a": 1}, {"b": "中文"}])

    def test_read_jsonl_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ledger.read_jsonl(Path(tmp) / "nope.jsonl"), [])

    def test_append_jsonl_creates_parents(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "deep" / "dir" / "items.jsonl"
            self.assertFalse(p.exists())
            ledger.append_jsonl(p, {"n": 1, "text": "中文"})
            ledger.append_jsonl(p, {"n": 2})
            self.assertTrue(p.is_file())
            self.assertTrue(p.read_text(encoding="utf-8").endswith("\n"))
            self.assertEqual(
                ledger.read_jsonl(p),
                [{"n": 1, "text": "中文"}, {"n": 2}],
            )

    def test_write_json_atomic_and_read_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sub" / "state.json"
            ledger.write_json_atomic(p, {"x": [1, 2], "名": "值"})
            self.assertEqual(ledger.read_json(p), {"x": [1, 2], "名": "值"})
            # 覆盖写后无残留临时文件、内容完整
            ledger.write_json_atomic(p, {"y": 2})
            self.assertEqual(ledger.read_json(p), {"y": 2})
            self.assertEqual(list(p.parent.iterdir()), [p])

    def test_read_json_bad_or_missing_returns_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.json"
            self.assertEqual(ledger.read_json(p), None)
            self.assertEqual(ledger.read_json(p, default={}), {})
            p.write_text("{broken", encoding="utf-8")
            self.assertEqual(ledger.read_json(p, default={"d": 1}), {"d": 1})


class PathsTest(unittest.TestCase):
    def test_find_project_root_from_subdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            sub = root / "a" / "b" / "c"
            sub.mkdir(parents=True)
            self.assertEqual(paths.find_project_root(sub), root.resolve())

    def test_find_project_root_prefers_harness_and_nearest(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = make_project(Path(tmp) / "outer")
            inner = outer / "inner"
            (inner / ".harness").mkdir(parents=True)
            self.assertEqual(paths.find_project_root(inner), inner.resolve())

    def test_find_project_root_none_returns_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            start = Path(tmp) / "lonely"
            start.mkdir()
            self.assertEqual(paths.find_project_root(start), start)

    def test_setup_stdout_is_callable(self):
        paths.setup_stdout()


class CliTest(unittest.TestCase):
    def test_cli_help_lists_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(tmp)
            rc, out, err = run_cli(["--help"], cwd=root)
            self.assertEqual(rc, 0, err)
            for cmd in COMMANDS:
                self.assertIn(cmd, out)

    def test_cli_placeholder_commands_exit_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(tmp)
            for cmd in COMMANDS:
                rc, out, err = run_cli([cmd], cwd=root)
                self.assertEqual(rc, 0, f"{cmd}: {err}")

    def test_cli_accepts_global_root_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "cwd")
            target = make_project(base / "target")
            (target / ".harness").mkdir()
            (target / ".harness" / "state.json").write_text(
                '{"v": 1, "iteration": 7, "last_evolve": null}',
                encoding="utf-8",
            )
            rc, out, err = run_cli(["--root", str(target), "status"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertIn("迭代代数 7", out)

    def test_cli_unknown_command_returns_two(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(tmp)
            rc, out, err = run_cli(["definitely-not-a-command"], cwd=root)
            self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
