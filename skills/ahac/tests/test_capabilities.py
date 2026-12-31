"""Task 5 测试：能力识别、复用/生成与实测证据。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import capabilities, ledger, scan  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

AHAC_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_REL = ".harness/capability-manifest.json"
MARKER = "<!-- ahac:generated -->"
REQUIRED_SECTIONS = [
    "## 适用场景",
    "## 前置条件",
    "## 命令",
    "## 产物与日志位置",
    "## 常见错误",
    "## 验证方式",
    "## 来源与状态",
]


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def write_json(path: Path, obj: object) -> Path:
    return write_text(path, json.dumps(obj, ensure_ascii=False, indent=2))


def read_manifest(root: Path) -> dict:
    data = ledger.read_json(root / MANIFEST_REL, default=None)
    assert isinstance(data, dict), "缺少 capability-manifest.json"
    return data


def by_kind(manifest: dict) -> dict:
    return {entry["kind"]: entry for entry in manifest["skills"]}


def py_cmd(code: str) -> str:
    """跨平台可执行命令：显式使用当前解释器路径并加引号。"""
    return '"{}" -c "{}"'.format(sys.executable, code)


def make_node_project(root: Path, scripts: dict | None = None) -> Path:
    root = make_project(root)
    if scripts is None:
        scripts = {"build": "tsc -p .", "start": "node dist/index.js", "test": "jest"}
    write_json(root / "package.json", {"name": "web-demo", "scripts": scripts})
    return root


class DetectCapabilitiesTest(unittest.TestCase):
    def test_detect_python_cmake_rust_go(self):
        cases = [
            (
                "pyproject.toml",
                '[project]\nname = "demo"\nversion = "0.1.0"\n[tool.pytest.ini_options]\n',
                {
                    "build": "python -m build",
                    "test": "python -m pytest",
                },
            ),
            (
                "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.10)\nproject(demo)\n",
                {
                    "build": "cmake -S . -B build && cmake --build build",
                },
            ),
            (
                "Cargo.toml",
                '[package]\nname = "demo"\nversion = "0.1.0"\n',
                {"build": "cargo build", "test": "cargo test"},
            ),
            (
                "go.mod",
                "module demo\n\ngo 1.21\n",
                {"build": "go build ./...", "test": "go test ./..."},
            ),
        ]
        for manifest_name, content, expected in cases:
            with self.subTest(manifest=manifest_name), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = make_project(base / "proj")
                write_text(root / manifest_name, content)
                home = base / "home"
                home.mkdir()
                profile = scan.scan_project(root, home=home)
                candidates = capabilities.detect_capabilities(root, profile)
                kinds = {c["kind"]: c for c in candidates}
                for kind, command in expected.items():
                    self.assertIn(kind, kinds, f"{manifest_name}: 缺少 {kind}")
                    self.assertEqual(kinds[kind]["command"], command)
                    self.assertTrue(kinds[kind]["source"])
                    self.assertIn(kinds[kind]["confidence"], ("high", "low"))
                for cand in candidates:
                    self.assertEqual(
                        set(cand.keys()), {"kind", "command", "source", "confidence"}
                    )
                    self.assertIn(cand["kind"], ("build", "run", "debug", "test"))
                    self.assertTrue(cand["command"])
                # 最小清单没有足够线索时不臆造 debug/run
                self.assertNotIn("debug", kinds, f"{manifest_name}: 不应臆造 debug")
                if manifest_name in ("Cargo.toml", "go.mod"):
                    self.assertNotIn("run", kinds, f"{manifest_name}: 无入口线索不应臆造 run")

    def test_detect_node_makefile_and_debug_clues(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()

            node = make_node_project(
                base / "node-app",
                {"build": "tsc", "dev": "vite", "debug": "node --inspect", "test": "jest"},
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(node, None)}
            self.assertEqual(kinds["build"]["command"], "npm run build")
            self.assertEqual(kinds["run"]["command"], "npm run dev")
            self.assertEqual(kinds["debug"]["command"], "npm run debug")
            self.assertEqual(kinds["debug"]["confidence"], "high")
            self.assertEqual(kinds["test"]["command"], "npm test")
            self.assertIn("package.json", kinds["build"]["source"])

            # start + dev 时 run 取 start，dev 作为 debug 低置信线索
            node2 = make_node_project(
                base / "node-app2", {"start": "node .", "dev": "vite", "test": "jest"}
            )
            kinds2 = {c["kind"]: c for c in capabilities.detect_capabilities(node2, None)}
            self.assertEqual(kinds2["run"]["command"], "npm start")
            self.assertEqual(kinds2["debug"]["command"], "npm run dev")
            self.assertEqual(kinds2["debug"]["confidence"], "low")

            mk = make_project(base / "mk")
            write_text(mk / "Makefile", "build:\n\tgcc -o app main.c\n\nrun:\n\t./app\n")
            kinds3 = {c["kind"]: c for c in capabilities.detect_capabilities(mk, None)}
            self.assertEqual(kinds3["build"]["command"], "make build")
            self.assertEqual(kinds3["run"]["command"], "make run")

    def test_detect_cmake_presets_and_debug_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "cmake-app")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\n"
                "project(demo)\n"
                "enable_testing()\n"
                "add_executable(demo main.cpp)\n",
            )
            with mock.patch.object(capabilities, "_is_windows", return_value=False):
                kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertEqual(kinds["test"]["command"], "ctest --test-dir build")
            self.assertEqual(kinds["test"]["confidence"], "high")
            self.assertEqual(kinds["debug"]["confidence"], "low")
            self.assertIn("gdb", kinds["debug"]["command"])
            self.assertIn("demo", kinds["debug"]["command"])

            root2 = make_project(base / "preset-app")
            write_text(root2 / "CMakeLists.txt", "cmake_minimum_required(VERSION 3.16)\n")
            write_json(
                root2 / "CMakePresets.json",
                {
                    "version": 3,
                    "configurePresets": [{"name": "dev"}],
                    "buildPresets": [{"name": "dev-build", "configurePreset": "dev"}],
                },
            )
            kinds2 = {c["kind"]: c for c in capabilities.detect_capabilities(root2, None)}
            self.assertEqual(kinds2["build"]["command"], "cmake --build --preset dev-build")
            self.assertEqual(kinds2["build"]["confidence"], "high")
            self.assertIn("CMakePresets.json", kinds2["build"]["source"])

    def test_cmake_test_requires_strong_clue_and_uses_preset_binary_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 无 enable_testing/add_test/include(CTest) → 不得给出 test 候选
            root = make_project(base / "plain-cmake")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\n"
                "add_executable(demo main.cpp)\n",
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertNotIn("test", kinds, "无测试线索不应臆造 ctest")
            self.assertIn("build", kinds)

            # add_test 也算强线索
            root_add = make_project(base / "addtest-cmake")
            write_text(
                root_add / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nadd_test(NAME t COMMAND demo)\n",
            )
            kinds_add = {c["kind"]: c for c in capabilities.detect_capabilities(root_add, None)}
            self.assertEqual(kinds_add["test"]["command"], "ctest --test-dir build")

            # preset 配置的 binaryDir 应用于 ctest --test-dir
            root_preset = make_project(base / "preset-dir")
            write_text(
                root_preset / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n",
            )
            write_json(
                root_preset / "CMakePresets.json",
                {
                    "version": 3,
                    "configurePresets": [
                        {"name": "dev", "binaryDir": "${sourceDir}/out/build/dev"},
                    ],
                    "buildPresets": [
                        {"name": "dev-build", "configurePreset": "dev"},
                    ],
                },
            )
            kinds_preset = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_preset, None)
            }
            self.assertEqual(kinds_preset["test"]["command"], "ctest --test-dir out/build/dev")
            # 不安全 binaryDir 回退 build
            root_bad_dir = make_project(base / "bad-dir")
            write_text(
                root_bad_dir / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n",
            )
            write_json(
                root_bad_dir / "CMakePresets.json",
                {
                    "version": 3,
                    "configurePresets": [
                        {"name": "dev", "binaryDir": "${sourceDir}/out; rm -rf /"},
                    ],
                },
            )
            kinds_bad = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_bad_dir, None)
            }
            self.assertEqual(kinds_bad["test"]["command"], "ctest --test-dir build")

    def test_cmake_hostile_preset_name_not_injected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "evil-cmake")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n",
            )
            write_json(
                root / "CMakePresets.json",
                {
                    "version": 3,
                    "configurePresets": [{"name": "evil; echo pwned", "binaryDir": "out"}],
                    "buildPresets": [{"name": "evil-build & calc", "configurePreset": "evil; echo pwned"}],
                },
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            build_cmd = kinds["build"]["command"]
            self.assertEqual(build_cmd, "cmake -S . -B build && cmake --build build")
            for bad in ("evil", "pwned", "calc", "echo"):
                self.assertNotIn(bad, build_cmd)
            self.assertEqual(kinds["test"]["command"], "ctest --test-dir build")

            # 合法 buildPreset 名为安全字符时仍可用
            root_ok = make_project(base / "ok-cmake")
            write_text(
                root_ok / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n",
            )
            write_json(
                root_ok / "CMakePresets.json",
                {
                    "version": 3,
                    "configurePresets": [{"name": "dev.1+local", "binaryDir": "${sourceDir}/build-dev"}],
                    "buildPresets": [{"name": "dev-build_1", "configurePreset": "dev.1+local"}],
                },
            )
            kinds_ok = {c["kind"]: c for c in capabilities.detect_capabilities(root_ok, None)}
            self.assertEqual(kinds_ok["build"]["command"], "cmake --build --preset dev-build_1")
            self.assertEqual(kinds_ok["test"]["command"], "ctest --test-dir build-dev")

    def test_project_scripts_take_priority_over_cmake_and_readme(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "script-first")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n"
                "add_executable(demo main.cpp)\n",
            )
            write_text(root / "build.py", "print('ok')\n")
            write_text(
                root / "README.md",
                "# demo\n\n```bash\ncmake -S . -B out && cmake --build out\nctest --test-dir out\n```\n",
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            # 项目根脚本优先于 README 与 CMake；README 仅补脚本未覆盖的 test
            self.assertEqual(kinds["build"]["command"], "python build.py")
            self.assertEqual(kinds["build"]["source"], "project script build.py")
            self.assertEqual(kinds["build"]["confidence"], "high")
            self.assertEqual(kinds["test"]["command"], "ctest --test-dir out")
            self.assertEqual(kinds["test"]["source"], "README.md")
            self.assertNotIn("cmake -S . -B build", kinds["build"]["command"])

            # 无项目脚本时，README 命令覆盖 CMake 兜底
            root2 = make_project(base / "readme-second")
            write_text(
                root2 / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\n",
            )
            write_text(
                root2 / "README.md",
                "# demo\n\n```bash\ncmake -S . -B out && cmake --build out\n```\n",
            )
            kinds2 = {c["kind"]: c for c in capabilities.detect_capabilities(root2, None)}
            self.assertEqual(kinds2["build"]["command"], "cmake -S . -B out && cmake --build out")
            self.assertEqual(kinds2["build"]["source"], "README.md")

    def test_build_directory_script_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "build-dir")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\n",
            )
            write_text(root / "build" / "build.py", "print('ok')\n")
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertEqual(kinds["build"]["command"], "python build/build.py")
            self.assertEqual(kinds["build"]["source"], "project script build/build.py")

            # 根 build.bat 与 scripts/ 下的 .sh/.ps1 分类
            root_bat = make_project(base / "bat-root")
            write_text(root_bat / "build.bat", "@echo off\r\necho ok\r\n")
            kinds_bat = {c["kind"]: c for c in capabilities.detect_capabilities(root_bat, None)}
            self.assertEqual(kinds_bat["build"]["command"], ".\\build.bat")
            self.assertEqual(kinds_bat["build"]["source"], "project script build.bat")

            root_mix = make_project(base / "mix")
            write_text(root_mix / "scripts" / "build.sh", "#!/bin/sh\necho ok\n")
            write_text(root_mix / "scripts" / "run.py", "print('run')\n")
            write_text(root_mix / "tools" / "test.sh", "#!/bin/sh\necho test\n")
            write_text(
                root_mix / "tools" / "debug.ps1", "Write-Output 'debug'\n"
            )
            kinds_mix = {c["kind"]: c for c in capabilities.detect_capabilities(root_mix, None)}
            self.assertEqual(kinds_mix["build"]["command"], "bash scripts/build.sh")
            self.assertEqual(kinds_mix["run"]["command"], "python scripts/run.py")
            self.assertEqual(kinds_mix["test"]["command"], "bash tools/test.sh")
            self.assertEqual(
                kinds_mix["debug"]["command"],
                "powershell -ExecutionPolicy Bypass -File tools/debug.ps1",
            )

            # 嵌套 .bat：Windows cmd 需要反斜杠才能运行嵌套路径
            root_nested = make_project(base / "nested-bat")
            write_text(root_nested / "build" / "build.bat", "@echo off\r\necho ok\r\n")
            kinds_nested = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_nested, None)
            }
            self.assertEqual(kinds_nested["build"]["command"], ".\\build\\build.bat")
            self.assertEqual(
                kinds_nested["build"]["source"], "project script build/build.bat"
            )

            # build_<variant>/ 目录也算脚本目录，且根脚本优先于目录脚本
            root_variant = make_project(base / "variant")
            write_text(root_variant / "build_linux" / "build.sh", "#!/bin/sh\necho ok\n")
            write_text(root_variant / "build_win" / "build.cmd", "@echo off\r\necho ok\r\n")
            kinds_variant = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_variant, None)
            }
            self.assertEqual(kinds_variant["build"]["source"], "project script build_linux/build.sh")
            self.assertEqual(kinds_variant["build"]["confidence"], "high")

    def test_cross_platform_scripts_produce_platform_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "cross")
            write_text(root / "build_win.bat", "@echo off\r\necho win ok\r\n")
            write_text(root / "build_linux.sh", "#!/bin/sh\necho linux ok\n")
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            build = kinds["build"]
            self.assertEqual(build["confidence"], "high")
            self.assertIn("platforms", build)
            variants = {v["platform"]: v for v in build["platforms"]}
            self.assertEqual(set(variants), {"windows", "linux"})
            self.assertEqual(variants["windows"]["command"], ".\\build_win.bat")
            self.assertIn("build_win.bat", variants["windows"]["source"])
            self.assertEqual(variants["linux"]["command"], "bash build_linux.sh")
            self.assertIn("build_linux.sh", variants["linux"]["source"])
            for variant in build["platforms"]:
                self.assertEqual(variant["confidence"], "high")
                self.assertEqual(variant["status"], "untested")
                self.assertIsNone(variant["evidence"])
            # 顶层 command 取当前主机变体
            host = capabilities.evidence.current_platform()
            if host in variants:
                self.assertEqual(build["command"], variants[host]["command"])
            # 来源包含跨平台信息
            self.assertIn("build_win.bat", build["source"])
            self.assertIn("build_linux.sh", build["source"])

            # 单平台标记脚本也带 platforms（仅该平台）
            root_win = make_project(base / "single-win")
            write_text(root_win / "build_win.bat", "@echo off\r\necho ok\r\n")
            win_build = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_win, None)
            }["build"]
            self.assertEqual(
                [(v["platform"], v["command"]) for v in win_build["platforms"]],
                [("windows", ".\\build_win.bat")],
            )
            self.assertEqual(win_build["command"], ".\\build_win.bat")
            self.assertEqual(win_build["source"], "project script build_win.bat")

            # 平台无关脚本（无平台 token）为单一 any 变体
            root_any = make_project(base / "any")
            write_text(root_any / "build.py", "print('ok')\n")
            any_build = {
                c["kind"]: c for c in capabilities.detect_capabilities(root_any, None)
            }["build"]
            self.assertEqual(
                any_build["platforms"],
                [
                    {
                        "platform": "any",
                        "command": "python build.py",
                        "source": "project script build.py",
                        "confidence": "high",
                        "status": "untested",
                        "evidence": None,
                        "notes": "",
                    }
                ],
            )

    def test_cmake_debug_only_on_posix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "cmake-debug")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\n"
                "add_executable(demo main.cpp)\n",
            )
            with mock.patch.object(capabilities, "_is_windows", return_value=True):
                kinds_win = {
                    c["kind"]: c for c in capabilities.detect_capabilities(root, None)
                }
            self.assertNotIn("debug", kinds_win, "Windows/VS2019 不应生成 gdb debug 候选")
            self.assertIn("build", kinds_win)
            with mock.patch.object(capabilities, "_is_windows", return_value=False):
                kinds_posix = {
                    c["kind"]: c for c in capabilities.detect_capabilities(root, None)
                }
            self.assertIn("debug", kinds_posix)
            self.assertIn("gdb", kinds_posix["debug"]["command"])

    def test_readme_commands_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = make_project(base / "readme-demo")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\nenable_testing()\n"
                "add_executable(demo main.cpp)\n",
            )
            write_text(
                root / "README.md",
                "# demo\n\n"
                "## Build\n\n"
                "```bash\n"
                "# 注释行不应被识别\n"
                "$ cmake -S . -B out && cmake --build out\n"
                "ctest --test-dir out\n"
                "./run.sh\n"
                "```\n\n"
                "调试时运行 `npm run debug` 即可。\n",
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertEqual(kinds["build"]["command"], "cmake -S . -B out && cmake --build out")
            self.assertEqual(kinds["build"]["source"], "README.md")
            self.assertEqual(kinds["build"]["confidence"], "high")
            self.assertEqual(kinds["test"]["command"], "ctest --test-dir out")
            self.assertEqual(kinds["test"]["source"], "README.md")
            self.assertEqual(kinds["run"]["command"], "./run.sh")
            self.assertEqual(kinds["run"]["source"], "README.md")
            # 行内反引号命令也能识别，且优先于 CMake 的 gdb low 兜底
            self.assertEqual(kinds["debug"]["command"], "npm run debug")
            self.assertEqual(kinds["debug"]["source"], "README.md")
            for kind in ("build", "test", "run", "debug"):
                self.assertNotIn("CMakeLists.txt", kinds[kind]["source"])

            # 非 README.md 文件名 / `cd <dir> &&` 组合命令 / 提示行
            root2 = make_project(base / "readme-rst")
            write_text(
                root2 / "README.rst",
                "Demo\n====\n\n::\n\n    $ cd frontend && npm test\n",
            )
            kinds2 = {c["kind"]: c for c in capabilities.detect_capabilities(root2, None)}
            self.assertEqual(kinds2["test"]["command"], "cd frontend && npm test")
            self.assertEqual(kinds2["test"]["source"], "README.rst")

    def test_cmake_fallback_when_no_scripts_or_readme(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "plain-cmake")
            write_text(
                root / "CMakeLists.txt",
                "cmake_minimum_required(VERSION 3.16)\nproject(demo)\n",
            )
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertEqual(kinds["build"]["command"], "cmake -S . -B build && cmake --build build")
            self.assertEqual(kinds["build"]["source"], "CMakeLists.txt")

    def test_script_classification_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # test.sh 归 test 而非 run；run_tests.sh 也归 test；debug.sh 归 debug
            root = make_project(base / "classify")
            write_text(root / "test.sh", "#!/bin/sh\necho test\n")
            write_text(root / "debug.sh", "#!/bin/sh\necho debug\n")
            write_text(root / "run.sh", "#!/bin/sh\necho run\n")
            kinds = {c["kind"]: c for c in capabilities.detect_capabilities(root, None)}
            self.assertEqual(kinds["test"]["command"], "bash test.sh")
            self.assertEqual(kinds["run"]["command"], "bash run.sh")
            self.assertEqual(kinds["debug"]["command"], "bash debug.sh")

            root2 = make_project(base / "run-tests")
            write_text(root2 / "run_tests.sh", "#!/bin/sh\necho tests\n")
            kinds2 = {c["kind"]: c for c in capabilities.detect_capabilities(root2, None)}
            self.assertIn("test", kinds2)
            self.assertNotIn("run", kinds2)

            # 模板/注释/非 token 词不误判（子串 build/test 不算）
            root3 = make_project(base / "no-false-positive")
            write_text(root3 / "template.sh", "#!/bin/sh\necho template\n")
            write_text(root3 / "rebuild.sh", "#!/bin/sh\necho rebuild\n")
            write_text(root3 / "greatest.py", "print('greatest')\n")
            write_text(root3 / "install.py", "print('install')\n")
            kinds3 = {c["kind"]: c for c in capabilities.detect_capabilities(root3, None)}
            self.assertEqual(kinds3, {})

            # 中文关键词脚本名
            root4 = make_project(base / "cjk")
            write_text(root4 / "构建.sh", "#!/bin/sh\necho build\n")
            kinds4 = {c["kind"]: c for c in capabilities.detect_capabilities(root4, None)}
            self.assertEqual(kinds4["build"]["command"], "bash 构建.sh")

            # README 中非命令描述行/注释行不误判
            root5 = make_project(base / "readme-noise")
            write_text(
                root5 / "README.md",
                "# demo\n\n"
                "```bash\n"
                "# make build\n"
                "// npm test\n"
                "echo run tests with pytest\n"
                "pip install -r requirements.txt\n"
                "```\n\n"
                "脚本 `build.sh` 与 `run.sh` 只是文件名，不是可执行命令。\n",
            )
            kinds5 = {c["kind"]: c for c in capabilities.detect_capabilities(root5, None)}
            self.assertEqual(kinds5, {})


class ReconcileCapabilitiesTest(unittest.TestCase):
    def test_reuse_existing_and_generate_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(base / "web-demo")
            existing = write_text(
                root / ".claude" / "skills" / "build-web" / "SKILL.md",
                "---\nname: build-web\ndescription: 构建 web 前端项目（node/npm）\n---\n\n# build-web\n\n"
                "已有手工 skill，不应被覆盖。\n",
            )
            existing_text = existing.read_text(encoding="utf-8")

            manifest = capabilities.reconcile(root, None, home=home)
            self.assertEqual(manifest["v"], 1)
            on_disk = read_manifest(root)
            self.assertEqual(set(on_disk.keys()), {"v", "skills"})
            self.assertEqual(on_disk["skills"], manifest["skills"])
            self.assertEqual(
                set(by_kind(manifest)), {"build", "run", "test"}
            )
            entries = by_kind(manifest)

            build = entries["build"]
            self.assertEqual(build["status"], "reused")
            self.assertEqual(build["name"], "build-web")
            self.assertEqual(build["path"], ".claude/skills/build-web/SKILL.md")
            self.assertEqual(build["command"], "npm run build")
            self.assertIsNone(build["evidence"])
            # 复用已有 skill：不新建同名/带 slug 的 build skill，也不改原文件
            self.assertFalse(
                (root / ".claude" / "skills" / "build-web-demo" / "SKILL.md").exists()
            )
            self.assertEqual(existing.read_text(encoding="utf-8"), existing_text)
            skill_dirs = sorted(p.name for p in (root / ".claude" / "skills").iterdir())
            self.assertIn("build-web", skill_dirs)
            self.assertNotIn("build-web-demo", skill_dirs)
            self.assertIn("run-web-demo", skill_dirs)
            self.assertIn("test-web-demo", skill_dirs)

            run = entries["run"]
            self.assertEqual(run["status"], "generated")
            self.assertEqual(run["name"], "run-web-demo")
            self.assertEqual(run["path"], ".claude/skills/run-web-demo/SKILL.md")
            self.assertEqual(run["command"], "npm start")
            self.assertEqual(run["verified"], "inferred")
            self.assertIsNone(run["evidence"])
            self.assertIsNone(run["verified_at"])
            self.assertIn("package.json", run["source"])
            run_md = root / run["path"]
            self.assertTrue(run_md.is_file())
            run_text = run_md.read_text(encoding="utf-8")
            self.assertIn(MARKER, run_text)
            self.assertIn("npm start", run_text)

            test = entries["test"]
            self.assertEqual(test["status"], "generated")
            self.assertEqual(test["path"], ".claude/skills/test-web-demo/SKILL.md")
            self.assertEqual(test["command"], "npm test")
            self.assertTrue((root / test["path"]).is_file())
            self.assertIn("npm test", (root / test["path"]).read_text(encoding="utf-8"))

            for entry in manifest["skills"]:
                for key in (
                    "kind",
                    "name",
                    "path",
                    "status",
                    "command",
                    "verified",
                    "evidence",
                    "source",
                    "verified_at",
                ):
                    self.assertIn(key, entry, f"{entry.get('kind')}: 缺字段 {key}")
                self.assertIn(entry["status"], ("reused", "generated"))
                self.assertIn(entry["verified"], ("verified", "inferred", "unknown"))

    def test_generated_skill_has_frontmatter_and_marker(self):
        template = AHAC_ROOT / "templates" / "capability-skill.md"
        self.assertTrue(template.is_file(), "缺少 templates/capability-skill.md")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(base / "web-demo")
            manifest = capabilities.reconcile(root, None, home=home)
            generated = [e for e in manifest["skills"] if e["status"] == "generated"]
            self.assertEqual(len(generated), 3)
            for entry in generated:
                skill_path = root / entry["path"]
                self.assertTrue(skill_path.is_file(), entry["path"])
                text = skill_path.read_text(encoding="utf-8")
                self.assertTrue(text.startswith("---\n"), "frontmatter 必须在文件开头")
                parts = text.split("---\n", 2)
                frontmatter = parts[1]
                self.assertIn("name: " + entry["name"], frontmatter)
                self.assertRegex(frontmatter, r"(?m)^description: .+$")
                self.assertIn(MARKER, text)
                self.assertIn(entry["command"], text)
                for section in REQUIRED_SECTIONS:
                    self.assertIn(section, text)
                self.assertIn("inferred", text)
                self.assertTrue("未实测" in text or "证据" in text)

    def test_global_skill_reused_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            global_skill = write_text(
                home / ".claude" / "skills" / "cargo-build-helper" / "SKILL.md",
                "---\nname: cargo-build-helper\ndescription: 构建 Rust 项目\n---\n\n# 全局构建\n",
            )
            root = make_project(base / "rust-demo")
            write_text(root / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
            write_text(root / "src" / "main.rs", "fn main() {}\n")

            first = capabilities.reconcile(root, None, home=home)
            entries = by_kind(first)
            self.assertEqual(entries["build"]["status"], "reused")
            self.assertEqual(entries["build"]["name"], "cargo-build-helper")
            self.assertEqual(entries["build"]["path"], global_skill.resolve().as_posix())
            self.assertFalse(
                (root / ".claude" / "skills" / "build-rust-demo" / "SKILL.md").exists()
            )
            self.assertEqual(entries["run"]["status"], "generated")
            self.assertEqual(entries["run"]["command"], "cargo run")
            self.assertEqual(entries["test"]["status"], "generated")

            generated_files = {
                e["kind"]: root / e["path"] for e in first["skills"] if e["status"] == "generated"
            }
            before = {k: p.read_text(encoding="utf-8") for k, p in generated_files.items()}
            dirs_before = sorted(p.name for p in (root / ".claude" / "skills").iterdir())

            # 幂等重跑：不重复生成、内容不变、不产生新目录
            second = capabilities.reconcile(root, None, home=home)
            self.assertEqual(
                [(e["kind"], e["status"], e["name"], e["path"]) for e in first["skills"]],
                [(e["kind"], e["status"], e["name"], e["path"]) for e in second["skills"]],
            )
            self.assertEqual(
                sorted(p.name for p in (root / ".claude" / "skills").iterdir()),
                dirs_before,
            )
            for kind, path in generated_files.items():
                self.assertEqual(path.read_text(encoding="utf-8"), before[kind])
            self.assertEqual(
                global_skill.read_text(encoding="utf-8"),
                "---\nname: cargo-build-helper\ndescription: 构建 Rust 项目\n---\n\n# 全局构建\n",
            )

            # 已验证状态在命令未变时保留（重跑 reconcile 不降级）
            manifest_path = root / MANIFEST_REL
            saved = read_manifest(root)
            for entry in saved["skills"]:
                if entry["kind"] == "test":
                    entry["verified"] = "verified"
                    entry["evidence"] = "20261230-120000-cap-test"
                    entry["verified_at"] = "2026-12-30T12:00:00+08:00"
            write_json(manifest_path, saved)
            third = capabilities.reconcile(root, None, home=home)
            test_entry = by_kind(third)["test"]
            self.assertEqual(test_entry["verified"], "verified")
            self.assertEqual(test_entry["evidence"], "20261230-120000-cap-test")
            self.assertEqual(test_entry["verified_at"], "2026-12-30T12:00:00+08:00")
            self.assertIn("20261230-120000-cap-test", generated_files["test"].read_text(encoding="utf-8"))

    def test_reused_skill_not_matched_by_unrelated_keyword(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            write_text(
                home / ".claude" / "skills" / "latest-notes" / "SKILL.md",
                "---\nname: latest-notes\ndescription: 记录 latest 变更\n---\n\n# notes\n",
            )
            write_text(
                home / ".claude" / "skills" / "unrelated" / "SKILL.md",
                "---\nname: unrelated\ndescription: 与测试无关的文档整理\n---\n\n# x\n",
            )
            root = make_node_project(base / "web-demo")
            manifest = capabilities.reconcile(root, None, home=home)
            entries = by_kind(manifest)
            # 描述里的「测试」不算：名称未命中 test 类型，也无 node 技术栈关键词 → 全部生成
            self.assertEqual(entries["test"]["status"], "generated")
            self.assertEqual(entries["test"]["name"], "test-web-demo")
            self.assertEqual(entries["build"]["status"], "generated")
            self.assertEqual(entries["run"]["status"], "generated")

    def test_unrelated_global_skills_not_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            # 同名含 build token，但写的是 python 技术栈：node 项目不得复用
            write_text(
                home / ".claude" / "skills" / "build-otherproject" / "SKILL.md",
                "---\nname: build-otherproject\ndescription: 构建 Python 项目（python/pytest）\n---\n\n"
                "# python build\npython -m build\n",
            )
            # 名称无 build/run/debug/test token：描述含「测试」也不得复用
            write_text(
                home / ".claude" / "skills" / "machine-info" / "SKILL.md",
                "---\nname: machine-info\ndescription: 记录验证机信息与测试机连接方式（node 环境）\n---\n\n"
                "# machine\n",
            )
            # 名称含 debug，但描述仍是其它栈/无本栈关键词
            write_text(
                home / ".claude" / "skills" / "remote-assist-tool-remote-debug" / "SKILL.md",
                "---\nname: remote-assist-tool-remote-debug\ndescription: 连接远端 Windows/Linux 机器只读诊断\n---\n\n"
                "# remote\n",
            )
            root = make_node_project(base / "web-demo")
            manifest = capabilities.reconcile(root, None, home=home)
            entries = by_kind(manifest)
            for kind in ("build", "run", "test"):
                self.assertEqual(entries[kind]["status"], "generated", kind)
                self.assertEqual(entries[kind]["name"], kind + "-web-demo", kind)
            self.assertNotIn("debug", entries)

    def test_makefile_only_project_detected_as_make_stack_and_reuses_make_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            make_skill = write_text(
                home / ".claude" / "skills" / "make-build-guide" / "SKILL.md",
                "---\nname: make-build-guide\ndescription: 用 Makefile / make 构建与测试项目\n---\n\n"
                "# make build\nmake build\n",
            )
            root = make_project(base / "make-demo")
            write_text(
                root / "Makefile",
                "build:\n\tgcc -o app main.c\n\ntest:\n\t./run_tests.sh\n",
            )
            self.assertEqual(capabilities._detect_project_stacks(root), ["make"])
            profile = scan.scan_project(root, home=home)
            self.assertEqual(profile["stacks"], ["make"])

            manifest = capabilities.reconcile(root, None, home=home)
            entries = by_kind(manifest)
            build = entries["build"]
            self.assertEqual(build["status"], "reused")
            self.assertEqual(build["name"], "make-build-guide")
            self.assertEqual(build["path"], make_skill.resolve().as_posix())
            self.assertEqual(build["command"], "make build")
            test = entries["test"]
            self.assertEqual(test["status"], "generated")
            self.assertEqual(test["command"], "make test")

            # 非 Makefile 项目（node）不应因 make 关键词误复用该 skill
            node_root = make_node_project(base / "web-demo")
            node_manifest = capabilities.reconcile(node_root, None, home=home)
            node_entries = by_kind(node_manifest)
            self.assertEqual(node_entries["build"]["status"], "generated")
            self.assertEqual(node_entries["build"]["name"], "build-web-demo")

    def test_same_project_same_stack_skill_reused_and_run_tests_prefers_test(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(base / "web-demo")
            # 项目内 build-<slug>：名称命中 build 且提到 node/npm → 复用为 build
            write_text(
                root / ".claude" / "skills" / "build-web-demo" / "SKILL.md",
                "---\nname: build-web-demo\ndescription: 用 npm 构建本项目前端\n---\n\n# build\n",
            )
            # run-tests：名称同时含 run 与 test，应归 test 而非 run
            write_text(
                root / ".claude" / "skills" / "run-tests" / "SKILL.md",
                "---\nname: run-tests\ndescription: 运行 jest 测试（node）\n---\n\n# test\n",
            )
            manifest = capabilities.reconcile(root, None, home=home)
            entries = by_kind(manifest)
            self.assertEqual(entries["build"]["status"], "reused")
            self.assertEqual(entries["build"]["name"], "build-web-demo")
            self.assertEqual(entries["build"]["path"], ".claude/skills/build-web-demo/SKILL.md")
            self.assertEqual(entries["test"]["status"], "reused")
            self.assertEqual(entries["test"]["name"], "run-tests")
            # run-tests 不被误当 run 复用，run 仍生成
            self.assertEqual(entries["run"]["status"], "generated")
            self.assertEqual(entries["run"]["name"], "run-web-demo")
            self.assertNotIn(
                MARKER,
                (root / ".claude" / "skills" / "build-web-demo" / "SKILL.md").read_text(
                    encoding="utf-8"
                ),
            )

    def test_explicit_frontmatter_kind_and_tags_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(base / "web-demo")
            # 名称无 kind token，但 frontmatter 显式 kind: test 且提到技术栈
            write_text(
                root / ".claude" / "skills" / "verify-npm" / "SKILL.md",
                "---\nname: verify-npm\nkind: test\ndescription: 检查 node 项目回归\n---\n\n# x\n",
            )
            manifest = capabilities.reconcile(root, None, home=home)
            entries = by_kind(manifest)
            self.assertEqual(entries["test"]["status"], "reused")
            self.assertEqual(entries["test"]["name"], "verify-npm")
            self.assertEqual(entries["build"]["status"], "generated")


class VerifyCapabilitiesTest(unittest.TestCase):
    def test_verify_sets_inferred_when_cmd_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            ok_cmd = py_cmd("print('ok')")
            fail_cmd = py_cmd("import sys; sys.exit(3)")
            missing_cmd = "ahac-no-such-binary-xyz --version"
            write_json(
                root / MANIFEST_REL,
                {
                    "v": 1,
                    "skills": [
                        {
                            "kind": "build",
                            "name": "build-proj",
                            "path": ".claude/skills/build-proj/SKILL.md",
                            "status": "generated",
                            "command": ok_cmd,
                            "verified": "inferred",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        },
                        {
                            "kind": "test",
                            "name": "test-proj",
                            "path": ".claude/skills/test-proj/SKILL.md",
                            "status": "generated",
                            "command": fail_cmd,
                            "verified": "inferred",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        },
                        {
                            "kind": "run",
                            "name": "run-proj",
                            "path": ".claude/skills/run-proj/SKILL.md",
                            "status": "reused",
                            "command": missing_cmd,
                            "verified": "unknown",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        },
                    ],
                },
            )

            result = capabilities.verify_manifest(root)
            entries = by_kind(result)
            on_disk = by_kind(read_manifest(root))
            self.assertEqual(entries, on_disk)

            build = entries["build"]
            self.assertEqual(build["verified"], "verified")
            self.assertTrue(build["evidence"])
            self.assertTrue(build["verified_at"])
            rec_path = root / ".harness" / "ledger" / "evidence" / build["evidence"] / "record.json"
            self.assertTrue(rec_path.is_file(), "成功证据 record.json 未落盘")
            rec = ledger.read_json(rec_path)
            self.assertEqual(rec["id"], build["evidence"])
            self.assertEqual(rec["cmd"], ok_cmd)
            self.assertEqual(rec["cwd"], str(root.resolve()))
            self.assertEqual(rec["exit_code"], 0)
            self.assertIn("ok", rec["stdout_head"])
            self.assertTrue(len(rec["stdout_head"]) <= 2000)
            self.assertTrue(len(rec["stderr_head"]) <= 2000)
            for key in (
                "id",
                "ts",
                "cmd",
                "cwd",
                "exit_code",
                "stdout_head",
                "stderr_head",
                "stdout_sha256",
                "stderr_sha256",
            ):
                self.assertIn(key, rec)
            self.assertRegex(rec["stdout_sha256"], r"^[0-9a-f]{64}$")
            self.assertRegex(rec["stderr_sha256"], r"^[0-9a-f]{64}$")
            # 证据 id 形如 <时间戳>-<tag 去非法字符>（Task 6 接管后时间戳格式可能略有差异）
            self.assertRegex(build["evidence"], r"^\d{8}[-T]?\d{6}[-_]?[A-Za-z0-9_-]*-cap-build$")
            self.assertRegex(build["evidence"], r"^[A-Za-z0-9_-]+$")

            test_entry = entries["test"]
            self.assertEqual(test_entry["verified"], "inferred")
            self.assertTrue(test_entry["evidence"])
            fail_rec_path = (
                root / ".harness" / "ledger" / "evidence" / test_entry["evidence"] / "record.json"
            )
            self.assertTrue(fail_rec_path.is_file())
            fail_rec = ledger.read_json(fail_rec_path)
            self.assertEqual(fail_rec["exit_code"], 3)
            self.assertIn("失败", test_entry.get("notes", ""))
            self.assertTrue(test_entry["verified_at"])
            self.assertNotIn("verified", test_entry["verified"])

            run_entry = entries["run"]
            self.assertEqual(run_entry["verified"], "inferred")
            self.assertTrue(run_entry["evidence"])
            run_rec = ledger.read_json(
                root / ".harness" / "ledger" / "evidence" / run_entry["evidence"] / "record.json"
            )
            self.assertIsNotNone(run_rec["exit_code"])
            self.assertNotEqual(run_rec["exit_code"], 0)
            self.assertIn("失败", run_entry.get("notes", ""))

    def test_verify_failure_never_marked_verified_and_updates_generated_skill(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(
                base / "web-demo",
                {"build": "tsc -p .", "start": "node dist/index.js", "test": "jest"},
            )
            manifest = capabilities.reconcile(root, None, home=home)
            test_entry = by_kind(manifest)["test"]
            test_entry["command"] = py_cmd("import sys; sys.exit(2)")
            write_json(root / MANIFEST_REL, {"v": 1, "skills": [test_entry]})

            result = capabilities.verify_manifest(root)
            entry = by_kind(result)["test"]
            self.assertEqual(entry["verified"], "inferred")
            self.assertTrue(entry["evidence"])
            skill_text = (root / entry["path"]).read_text(encoding="utf-8")
            self.assertIn(entry["evidence"], skill_text)
            self.assertIn("inferred", skill_text)
            self.assertIn("失败", skill_text)

            # Fake runner 注入：成功路径必须来自真实 exit_code 判定
            ok = capabilities.verify_manifest(
                root, runner=lambda cmd, cwd, timeout: _FakeProc(0, "ok\n", "")
            )
            self.assertEqual(by_kind(ok)["test"]["verified"], "verified")
            failed = capabilities.verify_manifest(
                root, runner=lambda cmd, cwd, timeout: _FakeProc(7, "", "boom\n")
            )
            self.assertEqual(by_kind(failed)["test"]["verified"], "inferred")
            self.assertIn("失败", by_kind(failed)["test"]["notes"])

    def test_verify_cross_platform_marks_partial_and_other_untested(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_project(base / "cross-verify")
            write_text(root / "build_win.bat", "@echo off\r\necho win ok\r\n")
            write_text(root / "build_linux.sh", "#!/bin/sh\necho linux ok\n")
            manifest = capabilities.reconcile(root, None, home=home)
            entry = by_kind(manifest)["build"]
            self.assertEqual(entry["verified"], "inferred")
            self.assertEqual(len(entry["platforms"]), 2)

            host = capabilities.evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            result = capabilities.verify_manifest(root)
            verified_entry = by_kind(result)["build"]
            variants = {v["platform"]: v for v in verified_entry["platforms"]}
            self.assertEqual(variants[host]["status"], "verified")
            self.assertTrue(variants[host]["evidence"])
            self.assertEqual(variants[other]["status"], "untested")
            self.assertIsNone(variants[other]["evidence"])
            self.assertIn("实机/CI", variants[other]["notes"])
            self.assertEqual(verified_entry["verified"], "partial")
            self.assertIn("当前主机 {}".format(host), verified_entry["notes"])
            self.assertIn("{} 端未实测".format(other), verified_entry["notes"])
            self.assertIn("留证据", verified_entry["notes"])
            # 当前主机证据记录带平台字段
            rec = ledger.read_json(
                root
                / ".harness"
                / "ledger"
                / "evidence"
                / variants[host]["evidence"]
                / "record.json"
            )
            self.assertEqual(rec["platform"], host)
            self.assertEqual(rec["platform_raw"], sys.platform)
            # 重跑 reconcile（命令未变）保留 partial 与各变体实测状态
            again = by_kind(capabilities.reconcile(root, None, home=home))["build"]
            self.assertEqual(again["verified"], "partial")
            again_variants = {v["platform"]: v for v in again["platforms"]}
            self.assertEqual(again_variants[host]["status"], "verified")
            self.assertEqual(again_variants[other]["status"], "untested")

    def test_verify_cross_platform_generated_skill_notes_untested_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_project(base / "cross-skill")
            write_text(root / "build_win.bat", "@echo off\r\necho win ok\r\n")
            write_text(root / "build_linux.sh", "#!/bin/sh\necho linux ok\n")
            result = capabilities.verify_manifest(
                root,
                runner=lambda cmd, cwd, timeout: _FakeProc(0, "ok\n", ""),
            )
            entry = by_kind(result)["build"]
            host = capabilities.evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            self.assertEqual(entry["verified"], "partial")
            skill_text = (root / entry["path"]).read_text(encoding="utf-8")
            self.assertIn("partial", skill_text)
            self.assertIn("{} 端未实测".format(other), skill_text)

    def test_verify_timeout_finishes_fast_and_keeps_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "timeout-proj")
            cmd = py_cmd("import time; time.sleep(5)")
            write_json(
                root / MANIFEST_REL,
                {
                    "v": 1,
                    "skills": [
                        {
                            "kind": "run",
                            "name": "run-proj",
                            "path": ".claude/skills/run-proj/SKILL.md",
                            "status": "generated",
                            "command": cmd,
                            "verified": "inferred",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        }
                    ],
                },
            )
            started = time.monotonic()
            with mock.patch.object(capabilities, "TIMEOUT_S", 1):
                result = capabilities.verify_manifest(root)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 4.0, "timeout 后应快速结束，不能等满 5 秒")
            entry = by_kind(result)["run"]
            self.assertEqual(entry["verified"], "inferred")
            self.assertIn("timeout", entry.get("notes", ""))
            self.assertTrue(entry["evidence"])
            rec = ledger.read_json(
                root / ".harness" / "ledger" / "evidence" / entry["evidence"] / "record.json"
            )
            self.assertIsNone(rec["exit_code"])
            self.assertIn("timeout", rec.get("error", ""))

    def test_verify_stdin_is_devnull_so_interactive_cmd_does_not_hang(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "stdin-proj")
            cmd = py_cmd("import sys; data = sys.stdin.read(); print('eof-ok')")
            write_json(
                root / MANIFEST_REL,
                {
                    "v": 1,
                    "skills": [
                        {
                            "kind": "test",
                            "name": "test-proj",
                            "path": ".claude/skills/test-proj/SKILL.md",
                            "status": "generated",
                            "command": cmd,
                            "verified": "inferred",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        }
                    ],
                },
            )
            started = time.monotonic()
            with mock.patch.object(capabilities, "TIMEOUT_S", 3):
                result = capabilities.verify_manifest(root)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.5, "stdin 必须为 DEVNULL，交互读取应立即 EOF 而非挂起")
            entry = by_kind(result)["test"]
            self.assertEqual(entry["verified"], "verified")
            rec = ledger.read_json(
                root / ".harness" / "ledger" / "evidence" / entry["evidence"] / "record.json"
            )
            self.assertIn("eof-ok", rec["stdout_head"])

    def test_verify_failure_notes_keep_exit_and_stderr_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "fail-reason")
            cmd = py_cmd(
                "import sys; sys.stderr.write('boom-reason\\n'); sys.exit(3)"
            )
            write_json(
                root / MANIFEST_REL,
                {
                    "v": 1,
                    "skills": [
                        {
                            "kind": "build",
                            "name": "build-proj",
                            "path": ".claude/skills/build-proj/SKILL.md",
                            "status": "generated",
                            "command": cmd,
                            "verified": "inferred",
                            "evidence": None,
                            "source": "test fixture",
                            "verified_at": None,
                        }
                    ],
                },
            )
            result = capabilities.verify_manifest(root)
            entry = by_kind(result)["build"]
            self.assertEqual(entry["verified"], "inferred")
            notes = entry.get("notes", "")
            self.assertIn("失败", notes)
            self.assertIn("exit=3", notes)
            self.assertIn("boom-reason", notes)

    def test_script_command_verifies_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_project(base / "script-proj")
            write_text(root / "build.py", "print('build ok')\n")
            manifest = capabilities.reconcile(root, None, home=home)
            build = by_kind(manifest)["build"]
            self.assertEqual(build["command"], "python build.py")
            self.assertEqual(build["source"], "project script build.py")
            self.assertEqual(build["verified"], "inferred")

            result = capabilities.verify_manifest(root)
            verified = by_kind(result)["build"]
            self.assertEqual(verified["verified"], "verified")
            self.assertTrue(verified["evidence"])
            rec = ledger.read_json(
                root / ".harness" / "ledger" / "evidence" / verified["evidence"] / "record.json"
            )
            self.assertEqual(rec["exit_code"], 0)
            self.assertIn("build ok", rec["stdout_head"])

            # Windows 下 .bat（含嵌套目录）命令必须能被 shell=True 实际执行
            if os.name == "nt":
                root_bat = make_project(base / "bat-proj")
                write_text(root_bat / "build" / "build.bat", "@echo off\r\necho bat ok\r\n")
                bat_manifest = capabilities.reconcile(root_bat, None, home=home)
                self.assertEqual(by_kind(bat_manifest)["build"]["command"], ".\\build\\build.bat")
                # 模拟启用 NoDefaultCurrentDirectoryInExePath=1：.\ 前缀仍可找到当前目录脚本
                with mock.patch.dict(
                    os.environ, {"NoDefaultCurrentDirectoryInExePath": "1"}
                ):
                    bat_result = capabilities.verify_manifest(root_bat)
                self.assertEqual(by_kind(bat_result)["build"]["verified"], "verified")
                bat_rec = ledger.read_json(
                    root_bat
                    / ".harness"
                    / "ledger"
                    / "evidence"
                    / by_kind(bat_result)["build"]["evidence"]
                    / "record.json"
                )
                self.assertIn("bat ok", bat_rec["stdout_head"])


class _FakeProc:
    def __init__(self, returncode: int, stdout: str, stderr: str) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class CapabilitiesCliTest(unittest.TestCase):
    def test_cli_capabilities_json_and_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_node_project(base / "web-demo")
            write_text(
                root / ".claude" / "skills" / "build-web" / "SKILL.md",
                "---\nname: build-web\ndescription: 构建 web 前端项目（node/npm）\n---\n\n# build-web\n",
            )
            env = dict(os.environ)
            env["AHAC_HOME"] = str(home)

            rc, out, err = run_cli(["capabilities", "--json"], cwd=root, env=env)
            self.assertEqual(rc, 0, err)
            self.assertNotIn("Traceback", err)
            data = json.loads(out)
            entries = by_kind(data)
            self.assertEqual(entries["build"]["status"], "reused")
            self.assertEqual(entries["run"]["status"], "generated")
            self.assertEqual(entries["test"]["status"], "generated")
            self.assertTrue((root / MANIFEST_REL).is_file())

            rc2, out2, err2 = run_cli(["capabilities"], cwd=root, env=env)
            self.assertEqual(rc2, 0, err2)
            self.assertNotIn("Traceback", err2)
            for token in ("build", "run", "test", "reused", "generated", "inferred"):
                self.assertIn(token, out2)
            self.assertIn("能力", out2)
            self.assertIn("npm run build", out2)

    def test_cli_cross_platform_output_has_platforms_and_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_project(base / "cross-cli")
            write_text(root / "build_win.bat", "@echo off\r\necho win ok\r\n")
            write_text(root / "build_linux.sh", "#!/bin/sh\necho linux ok\n")
            env = dict(os.environ)
            env["AHAC_HOME"] = str(home)
            # 未实测（无 --verify）时也应显示平台状态与跨平台警告
            rc0, out0, err0 = run_cli(["capabilities"], cwd=root, env=env)
            self.assertEqual(rc0, 0, err0)
            self.assertIn("windows=untested", out0)
            self.assertIn("linux=untested", out0)
            self.assertIn(capabilities.CROSS_PLATFORM_WARNING, out0)

            rc, out, err = run_cli(["capabilities", "--verify"], cwd=root, env=env)
            self.assertEqual(rc, 0, err)
            self.assertNotIn("Traceback", err)
            self.assertIn("platforms:", out)
            host = capabilities.evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            self.assertIn("{}=verified(".format(host), out)
            self.assertIn("{}=untested(需实机/CI)".format(other), out)
            self.assertIn("partial", out)
            self.assertIn(capabilities.CROSS_PLATFORM_WARNING, out)

    def test_cli_capabilities_empty_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = make_project(base / "empty")
            env = dict(os.environ)
            env["AHAC_HOME"] = str(home)
            rc, out, err = run_cli(["capabilities", "--json"], cwd=root, env=env)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertEqual(data["skills"], [])
            rc2, out2, err2 = run_cli(["capabilities"], cwd=root, env=env)
            self.assertEqual(rc2, 0, err2)
            self.assertIn("无", out2)
            # --verify 在无候选时也应正常返回
            rc3, out3, err3 = run_cli(["capabilities", "--verify", "--json"], cwd=root, env=env)
            self.assertEqual(rc3, 0, err3)
            self.assertEqual(json.loads(out3)["skills"], [])


if __name__ == "__main__":
    unittest.main()
