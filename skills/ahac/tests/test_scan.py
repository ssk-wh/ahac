"""Task 2 测试：scan 项目画像与常驻上下文体积。"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import scan  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

# 恰好 120 字符的项目指令文件内容（brief 要求）
CLAUDE_TEXT = ("# 项目指令\n" + "常驻规则说明。" * 30)[:120]
RULE_TEXT = "# 规则\n" + "规则内容。" * 8
PLAN_OLD_TEXT = "---\ntitle: 示例待办\nstatus: in_progress\n---\n\n# 示例待办\n\n- [ ] 待完成\n"
PLAN_FRESH_TEXT = "---\ntitle: 新待办\nstatus: in_progress\n---\n\n# 新待办\n"
PLAN_DONE_TEXT = "---\ntitle: 已完成\nstatus: completed\n---\n\n# 已完成\n"


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def write_bytes(path: Path, data: bytes) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def set_mtime_days_ago(path: Path, days: float) -> None:
    ts = time.time() - days * 86400
    os.utime(str(path), (ts, ts))


def make_node_fixture(root: Path) -> Path:
    """node 项目 fixture：package.json + CLAUDE.md(120 字符) + 项目规则 + settings + 一条旧待办。"""
    root = make_project(root)
    write_text(
        root / "package.json",
        json.dumps(
            {
                "name": "demo-app",
                "scripts": {"build": "tsc -p .", "run": "node dist/index.js", "test": "jest"},
            },
            ensure_ascii=False,
        ),
    )
    write_text(root / "CLAUDE.md", CLAUDE_TEXT)
    write_text(root / ".claude" / "rules" / "style.md", RULE_TEXT)
    write_text(
        root / ".claude" / "settings.json",
        json.dumps(
            {
                "hooks": {
                    "Stop": [{"hooks": [{"type": "command", "command": "python observe_hook.py"}]}]
                }
            },
            ensure_ascii=False,
        ),
    )
    plan = write_text(root / "plans" / "20261201-x.md", PLAN_OLD_TEXT)
    set_mtime_days_ago(plan, 10.5)
    return root


class ScanProjectTest(unittest.TestCase):
    def test_fixture_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_node_fixture(base / "proj")
            home = base / "home"
            home.mkdir()

            self.assertEqual(len(CLAUDE_TEXT), 120)
            res = scan.scan_project(root, home=home)

            self.assertEqual(res["root"], str(root.resolve()))
            self.assertEqual(
                res["vcs"],
                {"kind": "git", "branch": None, "head": None, "dirty_files": []},
            )
            self.assertEqual(res["stacks"], ["node"])
            self.assertEqual(res["manifests"], ["package.json"])
            self.assertEqual(
                res["commands"],
                {"build": "npm run build", "run": "npm run run", "test": "npm test", "debug": None},
            )

            claude_chars = len((root / "CLAUDE.md").read_text(encoding="utf-8"))
            rule_chars = len((root / ".claude" / "rules" / "style.md").read_text(encoding="utf-8"))
            self.assertEqual(claude_chars, 120)
            self.assertEqual(
                res["instructions"],
                {
                    "files": [
                        {"path": "CLAUDE.md", "chars": claude_chars},
                        {"path": ".claude/rules/style.md", "chars": rule_chars},
                    ],
                    "block_chars": 0,
                },
            )
            self.assertEqual(res["always_context_chars"], 120 + rule_chars)
            self.assertEqual(res["global_context"], [])
            self.assertEqual(res["skills"], {"project": [], "global_matches": []})
            self.assertEqual(
                res["hooks"],
                {"settings_path": ".claude/settings.json", "has_stop": True, "has_session_end": False},
            )
            self.assertTrue(res["plans"]["present"])
            self.assertEqual(res["plans"]["count"], 1)
            self.assertEqual(len(res["plans"]["stalled"]), 1)
            stalled = res["plans"]["stalled"][0]
            self.assertEqual(stalled["path"], "plans/20261201-x.md")
            self.assertIn(stalled["days"], (10, 11))
            self.assertIs(res["harness"]["initialized"], False)

    def test_scan_global_context_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            a = write_text(home / ".claude" / "rules" / "a.md", "# 全局规则\n" + "规则。" * 10)
            slug = scan.project_slug(root)
            mem = write_text(
                home / ".claude" / "projects" / slug / "memory" / "MEMORY.md",
                "> memory line\n",
            )

            def snapshot():
                return {
                    str(p.relative_to(home)): (p.read_bytes(), p.stat().st_mtime_ns)
                    for p in home.rglob("*")
                    if p.is_file()
                }

            before = snapshot()
            res = scan.scan_project(root, home=home)
            items = res["global_context"]
            self.assertEqual(len(items), 2)
            by_path = {it["path"]: it["chars"] for it in items}
            self.assertEqual(by_path[str(a.resolve())], len(a.read_text(encoding="utf-8")))
            self.assertEqual(by_path[str(mem.resolve())], len(mem.read_text(encoding="utf-8")))
            # 全局上下文不计入项目常驻上下文体积
            self.assertEqual(res["always_context_chars"], 0)
            # 只读统计：不修改、不新增全局文件
            self.assertEqual(before, snapshot())

    def test_scan_empty_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "empty"
            root.mkdir()
            home = base / "home"
            home.mkdir()
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["root"], str(root.resolve()))
            self.assertEqual(
                res["vcs"],
                {"kind": None, "branch": None, "head": None, "dirty_files": []},
            )
            self.assertEqual(res["stacks"], ["unknown"])
            self.assertEqual(res["manifests"], [])
            self.assertEqual(
                res["commands"], {"build": None, "run": None, "test": None, "debug": None}
            )
            self.assertEqual(res["instructions"], {"files": [], "block_chars": 0})
            self.assertEqual(res["always_context_chars"], 0)
            self.assertEqual(res["global_context"], [])
            self.assertEqual(res["skills"], {"project": [], "global_matches": []})
            self.assertEqual(
                res["hooks"],
                {"settings_path": None, "has_stop": False, "has_session_end": False},
            )
            self.assertEqual(res["plans"], {"present": False, "count": 0, "stalled": []})
            self.assertEqual(res["harness"], {"initialized": False})

            # 只有空 .git 目录的项目同样不抛异常
            git_only = make_project(base / "gitonly")
            res2 = scan.scan_project(git_only, home=home)
            self.assertEqual(res2["vcs"]["kind"], "git")
            self.assertIsNone(res2["vcs"]["branch"])
            self.assertIsNone(res2["vcs"]["head"])

    def test_scan_ahac_block_and_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            block = "<!-- ahac:begin -->\n## ahac 注入区块\n- 规则摘要\n<!-- ahac:end -->"
            text = "# 项目指令\n\n" + block + "\n\n尾部说明。\n"
            write_text(root / "CLAUDE.md", text)
            (root / ".harness").mkdir()
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["instructions"]["block_chars"], len(block))
            self.assertEqual(res["always_context_chars"], len(text))
            self.assertEqual(
                res["instructions"]["files"], [{"path": "CLAUDE.md", "chars": len(text)}]
            )
            self.assertIs(res["harness"]["initialized"], True)

    def test_plans_fresh_and_done_not_stalled(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            old = write_text(root / "plans" / "old.md", PLAN_OLD_TEXT)
            set_mtime_days_ago(old, 20.5)
            write_text(root / "plans" / "fresh.md", PLAN_FRESH_TEXT)
            done = write_text(root / "plans" / "done.md", PLAN_DONE_TEXT)
            set_mtime_days_ago(done, 30.5)
            write_text(root / "plans" / "notes.txt", "忽略非 md")
            res = scan.scan_project(root, home=home)
            plans = res["plans"]
            self.assertTrue(plans["present"])
            self.assertEqual(plans["count"], 3)
            self.assertEqual([s["path"] for s in plans["stalled"]], ["plans/old.md"])
            self.assertIn(plans["stalled"][0]["days"], (20, 21))

    def test_skills_and_hooks_session_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            write_text(root / "package.json", json.dumps({"name": "demo"}))
            write_text(
                root / ".claude" / "skills" / "demo-build" / "SKILL.md",
                "---\nname: demo-build\ndescription: 构建演示项目\n---\n\n# demo-build\n",
            )
            write_text(
                home / ".claude" / "skills" / "node-helper" / "SKILL.md",
                "---\nname: node-helper\ndescription: node 项目构建辅助\n---\n\n# node-helper\n",
            )
            write_text(
                home / ".claude" / "skills" / "unrelated" / "SKILL.md",
                "---\nname: unrelated\ndescription: 与项目无关\n---\n\n# unrelated\n",
            )
            write_text(
                root / ".claude" / "settings.json",
                json.dumps(
                    {
                        "hooks": {
                            "Stop": [{"hooks": []}],
                            "SessionEnd": [{"hooks": []}],
                        }
                    }
                ),
            )
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["skills"]["project"], ["demo-build"])
            matches = res["skills"]["global_matches"]
            self.assertEqual([m["name"] for m in matches], ["node-helper"])
            self.assertTrue(matches[0]["path"].endswith("SKILL.md"))
            self.assertIn("node", matches[0]["purpose"])
            self.assertTrue(res["hooks"]["has_stop"])
            self.assertTrue(res["hooks"]["has_session_end"])

    def test_skips_binary_and_oversized_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            write_text(root / "CLAUDE.md", CLAUDE_TEXT)
            write_bytes(root / ".claude" / "rules" / "bin.md", b"\x00\x01\x02\xff\xfe")
            write_text(root / ".claude" / "rules" / "ok.md", "# 正常规则\n")
            write_text(root / ".claude" / "rules" / "huge.md", "a" * (scan.MAX_TEXT_BYTES + 10))
            res = scan.scan_project(root, home=home)
            paths = [f["path"] for f in res["instructions"]["files"]]
            self.assertEqual(paths, ["CLAUDE.md", ".claude/rules/ok.md"])
            self.assertEqual(res["always_context_chars"], 120 + len("# 正常规则\n"))

    def test_single_stack_commands(self):
        cases = [
            (
                "pyproject.toml",
                '[project]\nname = "demo"\n[tool.pytest.ini_options]\n',
                "python",
                {"build": "python -m build", "run": None, "test": "python -m pytest", "debug": None},
            ),
            (
                "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.10)\n",
                "cmake",
                {
                    "build": "cmake --build build",
                    "run": None,
                    "test": "ctest --test-dir build",
                    "debug": None,
                },
            ),
            (
                "Cargo.toml",
                '[package]\nname = "demo"\n',
                "rust",
                {"build": "cargo build", "run": "cargo run", "test": "cargo test", "debug": None},
            ),
            (
                "go.mod",
                "module demo\n",
                "go",
                {"build": "go build ./...", "run": "go run .", "test": "go test ./...", "debug": None},
            ),
            (
                "App.csproj",
                "<Project />\n",
                "dotnet",
                {"build": "dotnet build", "run": "dotnet run", "test": "dotnet test", "debug": None},
            ),
            (
                "pom.xml",
                "<project />\n",
                "java",
                {"build": "mvn package", "run": None, "test": "mvn test", "debug": None},
            ),
        ]
        for filename, content, stack, expected in cases:
            with self.subTest(manifest=filename), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = make_project(base / "proj")
                home = base / "home"
                home.mkdir()
                write_text(root / filename, content)
                res = scan.scan_project(root, home=home)
                self.assertEqual(res["stacks"], [stack])
                self.assertIn(filename, res["manifests"])
                self.assertEqual(res["commands"], expected)

    def test_stacks_order_and_multi_manifests(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            write_text(root / "pom.xml", "<project />\n")
            write_text(root / "go.mod", "module demo\n")
            write_text(root / "Cargo.toml", '[package]\nname = "demo"\n')
            write_text(root / "CMakeLists.txt", "cmake_minimum_required(VERSION 3.10)\n")
            write_text(root / "pyproject.toml", '[project]\nname = "demo"\n')
            write_text(root / "package.json", json.dumps({"scripts": {"test": "jest"}}))
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["stacks"], ["node", "python", "cmake", "rust", "go", "java"])
            for name in ("package.json", "pyproject.toml", "CMakeLists.txt", "Cargo.toml", "go.mod", "pom.xml"):
                self.assertIn(name, res["manifests"])

    def test_makefile_targets_as_command_clues(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            write_text(
                root / "Makefile",
                "build:\n\tgcc -o app main.c\n\ntest:\n\t./run_tests.sh\n\n.PHONY: build test\n",
            )
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["stacks"], ["make"])
            self.assertIn("Makefile", res["manifests"])
            self.assertEqual(res["commands"]["build"], "make build")
            self.assertEqual(res["commands"]["test"], "make test")
            self.assertIsNone(res["commands"]["run"])

    def test_project_slug_sanitizes_path(self):
        slug = scan.project_slug(Path("D:/iflytek_projects/demo app"))
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9-]+", slug))

    def test_vcs_reads_head_ref(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "proj")
            home = base / "home"
            home.mkdir()
            head = "0123456789abcdef0123456789abcdef01234567"
            write_text(root / ".git" / "HEAD", "ref: refs/heads/main\n")
            write_text(root / ".git" / "refs" / "heads" / "main", head + "\n")
            res = scan.scan_project(root, home=home)
            self.assertEqual(res["vcs"]["kind"], "git")
            self.assertEqual(res["vcs"]["branch"], "main")
            self.assertTrue(res["vcs"]["head"].startswith("0123456789"))
            self.assertTrue(res["vcs"]["head"].startswith(head[:7]))
            # 非 git 成功路径：无效 .git 不应抛异常
            self.assertIsInstance(res["vcs"]["dirty_files"], list)


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """以临时内联身份调用 git（不改动任何 git config）。"""
    return subprocess.run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.name=Test User",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def remove_tree(path: Path) -> None:
    """清理含 .git 的临时目录；Windows 下 git 对象可能为只读，先清只读位。"""
    path = Path(path)
    for dirpath, dirnames, filenames in os.walk(str(path)):
        for name in list(dirnames) + list(filenames):
            try:
                os.chmod(os.path.join(dirpath, name), 0o700)
            except OSError:
                pass
    shutil.rmtree(str(path), ignore_errors=True)


@unittest.skipIf(shutil.which("git") is None, "需要 git 可执行文件")
class ScanGitIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        remove_tree(self._tmp)

    def _init_repo(self, root: Path) -> str:
        root.mkdir(parents=True, exist_ok=True)
        proc = run_git(root, "init")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_git(root, "config", "core.quotepath", "true")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        write_text(root / "测试文件.txt", "初始内容\n")
        write_text(root / "readme.txt", "readme\n")
        proc = run_git(root, "add", "-A")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_git(root, "commit", "-m", "初始提交")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        sha = run_git(root, "rev-parse", "HEAD").stdout.strip()
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        return sha

    def test_dirty_files_keep_chinese_paths(self):
        base = self._tmp / "dirty"
        root = base / "repo"
        home = base / "home"
        home.mkdir(parents=True)
        sha = self._init_repo(root)
        write_text(root / "测试文件.txt", "修改后的内容\n")
        write_text(root / "未跟踪中文.txt", "新文件\n")
        proc = run_git(root, "mv", "readme.txt", "重命名文档.txt")
        self.assertEqual(proc.returncode, 0, proc.stderr)

        vcs = scan.scan_project(root, home=home)["vcs"]
        self.assertEqual(vcs["kind"], "git")
        branch = run_git(root, "symbolic-ref", "--short", "HEAD").stdout.strip()
        self.assertEqual(vcs["branch"], branch)
        self.assertEqual(vcs["head"], sha)
        self.assertIn("测试文件.txt", vcs["dirty_files"])
        self.assertIn("未跟踪中文.txt", vcs["dirty_files"])
        self.assertIn("重命名文档.txt", vcs["dirty_files"])
        for path in vcs["dirty_files"]:
            self.assertNotIn('"', path)
            self.assertNotIn("\\3", path)

    def test_worktree_resolves_head_via_commondir(self):
        base = self._tmp / "wt"
        main = base / "main"
        worktree = base / "worktree"
        home = base / "home"
        home.mkdir(parents=True)
        sha = self._init_repo(main)
        proc = run_git(main, "worktree", "add", str(worktree), "-b", "wtbranch")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((worktree / ".git").is_file())

        # 松散引用：refs/heads/wtbranch 在 commondir 指向的共享仓库目录中
        res = scan.scan_project(worktree, home=home)
        self.assertEqual(res["vcs"]["kind"], "git")
        self.assertEqual(res["vcs"]["branch"], "wtbranch")
        self.assertEqual(res["vcs"]["head"], sha)
        self.assertEqual(res["vcs"]["dirty_files"], [])

        # 打包引用：packed-refs 在共享仓库目录中同样可解析
        proc = run_git(main, "pack-refs", "--all")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        packed = (main / ".git" / "packed-refs").read_text(encoding="utf-8")
        self.assertIn("refs/heads/wtbranch", packed)
        res_packed = scan.scan_project(worktree, home=home)
        self.assertEqual(res_packed["vcs"]["branch"], "wtbranch")
        self.assertEqual(res_packed["vcs"]["head"], sha)


class ScanCliTest(unittest.TestCase):
    def test_cli_scan_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_node_fixture(base / "proj")
            rc, out, err = run_cli(["scan", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertEqual(data["stacks"], ["node"])
            self.assertEqual(data["always_context_chars"], 120 + len(RULE_TEXT))
            self.assertIs(data["harness"]["initialized"], False)
            self.assertEqual(data["commands"]["build"], "npm run build")

    def test_cli_scan_human_output_and_root_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_node_fixture(base / "proj")
            other = base / "other"
            other.mkdir()
            rc, out, err = run_cli(["--root", str(root), "scan"], cwd=other)
            self.assertEqual(rc, 0, err)
            self.assertIn("项目画像", out)
            self.assertIn("node", out)
            self.assertIn("CLAUDE.md", out)
            self.assertNotIn("Traceback", err)
            # 从项目根直接调用也能工作
            rc2, out2, err2 = run_cli(["scan"], cwd=root)
            self.assertEqual(rc2, 0, err2)
            self.assertIn("项目画像", out2)


if __name__ == "__main__":
    unittest.main()
