"""端到端 fixture 测试：在临时项目上跑 ahac 完整生命周期 + install.py 安装/卸载。

覆盖：scan → setup → observe(hook) → capabilities --verify → evidence → plans
（check/archive，含证据与附件）→ experience（add/lookup×3/promote/list）→ context
→ apply → verify（注入 4 条会话）→ report → revert → uninstall；
以及 install.py 拷贝 skill 包到临时 target、dry-run、--uninstall 幂等与安全拒绝。

不触碰真实工作区与 ~/.claude/skills（capabilities 的 AHAC_HOME 与 install 的 HOME
均指向临时目录）。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from tests.helpers import AHAC_ROOT, make_project, run_cli

INSTALL_PY = AHAC_ROOT.parent.parent / "install.py"
SKILLS_HOME = ("build", "run", "debug", "test")
EXPERIENCE_BODY_MARKER = "DETAIL_BODY_MARKER_9f3a"


def _write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def _cli_env(tmp_home: Path) -> dict:
    env = os.environ.copy()
    env["AHAC_HOME"] = str(tmp_home)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run(root: Path, env: dict, *argv: str) -> tuple[int, str, str]:
    return run_cli(list(argv), cwd=root, env=env)


def _json(text: str) -> dict:
    return json.loads(text)


def _read_jsonl(path: Path) -> list:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _make_fixture(root: Path) -> dict:
    """创建临时 python 项目（含既有 AGENTS.md/CLAUDE.md、settings.json、pytest 线索）。"""
    make_project(root)
    agents_md = "# Fixture AGENTS\n\n既有项目约定：保持测试通过。\n"
    claude_md = "# Fixture 项目\n\n既有 CLAUDE.md 说明（不写入 ahac 区块）。\n"
    settings = {
        "model": "fixture-model",
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "echo pre-tool"}],
                }
            ]
        },
    }
    _write_text(root / "AGENTS.md", agents_md)
    _write_text(root / "CLAUDE.md", claude_md)
    _write_text(root / "README.md", "# ahac fixture 项目\n")
    _write_text(
        root / "pyproject.toml",
        (
            '[project]\nname = "ahac-fixture"\nversion = "0.1.0"\n\n'
            "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n"
        ),
    )
    _write_text(root / "tests" / "test_smoke.py", "def test_ok():\n    assert True\n")
    _write_text(
        root / ".claude" / "settings.json",
        json.dumps(settings, ensure_ascii=False, indent=2) + "\n",
    )
    return {"agents_md": agents_md, "claude_md": claude_md, "settings": settings}


def _write_transcript(path: Path) -> Path:
    entries = [
        {
            "type": "user",
            "timestamp": "2026-12-30T03:00:00.000Z",
            "message": {"role": "user", "content": "修复测试失败"},
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-30T03:00:05.000Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "name": "Bash", "input": {"command": "python -m pytest -q"}},
                    {"type": "tool_use", "name": "Bash", "input": {"command": "python -m pytest -q"}},
                ],
            },
        },
        {
            "type": "user",
            "timestamp": "2026-12-30T03:00:10.000Z",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "is_error": True,
                        "content": "AssertionError: boom",
                    }
                ],
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-30T03:00:15.000Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "README.md"}}
                ],
            },
        },
    ]
    lines = [json.dumps(e, ensure_ascii=False) for e in entries]
    return _write_text(path, "\n".join(lines) + "\n")


def _run_observe_hook(root: Path, payload: dict) -> subprocess.CompletedProcess:
    hook_py = root / ".harness" / "scripts" / "observe_hook.py"
    return subprocess.run(
        [sys.executable, str(hook_py)],
        cwd=str(root),
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
    )


def _bug_doc(evidence_id: str, status: str = "checked") -> str:
    return (
        "---\n"
        "type: bug\n"
        "status: {status}\n"
        "priority: P1\n"
        "created: 2026-12-30\n"
        "---\n"
        "\n"
        "# 修复样例缺陷\n"
        "\n"
        "## 背景\n"
        "fixture 中 pytest 断言失败。\n"
        "\n"
        "## 目标\n"
        "修复后测试通过。\n"
        "\n"
        "## 设计\n"
        "定位失败断言并修正实现。\n"
        "\n"
        "## 任务\n"
        "| 任务项 | 验收标准 |\n"
        "| --- | --- |\n"
        "| [✓] 复现并定位 | 运行复现命令并保存日志附件，断言与报错一致 |\n"
        "| [✓] 修复并验证 | 运行验证命令并保存日志附件，断言测试通过 |\n"
        "\n"
        "## 验证\n"
        "- 证据 id: {eid}\n"
        "- 附件：plans/20261230-bug-demo/1.png（用户验证通过）\n"
        "\n"
        "## 当前状态 / 下一步\n"
        "已校验通过并归档。\n"
        "\n"
        "## 进展\n"
        "- 2026-12-30 12:00:00 复现问题并创建待办\n"
        "- 2026-12-30 12:02:00 修复完成，置 completed 等待校验\n"
        "- 2026-12-30 12:03:00 校验通过并固化证据，置 checked\n"
    ).format(status=status, eid=evidence_id)


def _session_row(sid: str, ts: str, tool_calls: int, errors: int) -> dict:
    return {
        "v": 1,
        "ts": ts,
        "event": "stop",
        "session_id": sid,
        "turn": 1,
        "tools": {"Bash": tool_calls},
        "tool_calls": tool_calls,
        "errors": {"count": errors, "fingerprints": ["AssertionError: boom"] if errors else []},
        "commands": [],
        "edited_files": [],
        "user_corrections": 0,
        "assistant_turns": 1,
        "branch": "master",
        "head": "",
        "transcript": "",
    }


class E2EFixtureTest(unittest.TestCase):
    def test_full_lifecycle_on_temp_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "proj"
            home = base / "home"
            home.mkdir()
            fixture = _make_fixture(root)
            env = _cli_env(home)
            goal = "减少测试失败并沉淀可复用经验"

            # 1) scan --json 返回项目画像
            rc, out, err = _run(root, env, "scan", "--json")
            self.assertEqual(rc, 0, err)
            profile = _json(out)
            self.assertEqual(Path(profile["root"]).resolve(), root.resolve())
            self.assertIn("python", profile["stacks"])
            self.assertTrue(profile["harness"]["initialized"] is False)
            self.assertIn("test", profile["commands"])
            self.assertEqual(profile["commands"]["test"], "python -m pytest")

            # 2) setup --goal 创建底座/命令/hook/指令区块
            rc, out, err = _run(root, env, "setup", "--goal", goal, "--json")
            self.assertEqual(rc, 0, err)
            setup_res = _json(out)
            self.assertTrue(setup_res["settings_ok"])
            self.assertEqual(sorted(setup_res["hooks_added"]), ["SessionEnd", "Stop"])
            self.assertEqual(setup_res["backup"], ".claude/settings.json.ahac-bak")
            for rel in (
                ".harness/goal.md",
                ".harness/config.json",
                ".harness/state.json",
                ".harness/ledger/sessions.jsonl",
                ".harness/scripts/ahac.py",
                ".harness/scripts/observe_hook.py",
                ".claude/commands/ahac.md",
            ):
                self.assertTrue((root / rel).is_file(), rel)
            self.assertTrue((root / "plans" / "已归档").is_dir())
            self.assertTrue((root / "docs").is_dir())
            settings = json.loads((root / ".claude" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["model"], "fixture-model")
            self.assertEqual(len(settings["hooks"]["PreToolUse"]), 1)
            for event in ("Stop", "SessionEnd"):
                entries = settings["hooks"][event]
                ahac_entries = [e for e in entries if e.get("ahac") is True]
                self.assertEqual(len(ahac_entries), 1, event)
                command = ahac_entries[0]["hooks"][0]["command"]
                self.assertIn("observe_hook.py", command)
            backup = json.loads(
                (root / ".claude" / "settings.json.ahac-bak").read_text(encoding="utf-8")
            )
            self.assertEqual(backup, fixture["settings"])
            agents_text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(agents_text.startswith(fixture["agents_md"]))
            self.assertIn("<!-- ahac:begin -->", agents_text)
            self.assertIn("<!-- ahac:end -->", agents_text)
            self.assertIn("Codex", agents_text)
            # CLAUDE.md 原有内容迁移到 AGENTS.md，CLAUDE.md 改为 `@ AGENTS.md` 指针
            self.assertIn(fixture["claude_md"].strip(), agents_text)
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            state_res = json.loads(
                (root / ".harness" / "state.json").read_text(encoding="utf-8")
            )
            self.assertTrue(state_res["setup"]["agents_md_existed"])
            self.assertFalse(state_res["setup"]["agents_md_created"])
            goal_md = (root / ".harness" / "goal.md").read_text(encoding="utf-8")
            self.assertIn(goal, goal_md)

            # 3) observe hook：合成 transcript + Stop payload → sessions.jsonl 追加
            transcript = _write_transcript(base / "transcript.jsonl")
            payload = {
                "session_id": "sess-001",
                "transcript_path": str(transcript),
                "cwd": str(root),
                "hook_event_name": "Stop",
            }
            proc = _run_observe_hook(root, payload)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")
            sessions_path = root / ".harness" / "ledger" / "sessions.jsonl"
            rows = _read_jsonl(sessions_path)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["session_id"], "sess-001")
            self.assertEqual(rows[0]["tool_calls"], 3)
            self.assertEqual(rows[0]["errors"]["count"], 1)
            self.assertEqual(rows[0]["commands"], ["python -m"])
            state = json.loads((root / ".harness" / "state.json").read_text(encoding="utf-8"))
            self.assertGreater(state["sessions"]["sess-001"]["offset"], 0)

            # 4) capabilities --verify：manifest 合法且验证状态真实（verified/inferred 与证据一致）
            rc, out, err = _run(root, env, "capabilities", "--verify", "--json")
            self.assertEqual(rc, 0, err)
            manifest = _json(out)
            self.assertEqual(manifest["v"], 1)
            skills = manifest["skills"]
            self.assertTrue(skills)
            kinds = {s["kind"] for s in skills}
            self.assertIn("test", kinds)
            self.assertIn("build", kinds)
            for entry in skills:
                self.assertIn(entry["kind"], SKILLS_HOME)
                self.assertTrue(entry["command"])
                self.assertIn(entry["verified"], ("verified", "inferred", "unknown"))
                self.assertTrue(entry["evidence"])
                record_path = (
                    root / ".harness" / "ledger" / "evidence" / entry["evidence"] / "record.json"
                )
                self.assertTrue(record_path.is_file(), entry)
                record = json.loads(record_path.read_text(encoding="utf-8"))
                if entry["verified"] == "verified":
                    self.assertEqual(record["exit_code"], 0, entry)
                elif entry["verified"] == "inferred":
                    self.assertTrue(
                        record.get("error") or record.get("exit_code") != 0, entry
                    )
            test_entry = [s for s in skills if s["kind"] == "test"][0]
            self.assertEqual(test_entry["command"], "python -m pytest")
            self.assertEqual(test_entry["status"], "generated")
            generated_skill = root / test_entry["path"]
            self.assertTrue(generated_skill.is_file())
            self.assertIn("<!-- ahac:generated -->", generated_skill.read_text(encoding="utf-8"))

            # 5) evidence add（真实执行命令落盘证据）
            ev_cmd = 'python -c "print(\'ref-fixed\')"'
            rc, out, err = _run(
                root, env, "evidence", "add", "--cmd", ev_cmd, "--tag", "e2e", "--json"
            )
            self.assertEqual(rc, 0, err)
            ev = _json(out)
            self.assertRegex(ev["id"], r"^\d{14}-e2e$")
            self.assertEqual(ev["exit_code"], 0)
            self.assertIn("ref-fixed", ev["stdout_head"])
            self.assertEqual(len(ev["stdout_sha256"]), 64)
            ev_record = (
                root / ".harness" / "ledger" / "evidence" / ev["id"] / "record.json"
            )
            self.assertTrue(ev_record.is_file())
            evidence_id = ev["id"]

            # 6) plans：建 bug 待办 completed（留 plans/ 等待校验，不归档）→ checked（固化证据）→ check → archive
            bug_md = root / "plans" / "20261230-bug-demo.md"
            attach = root / "plans" / "20261230-bug-demo" / "1.png"
            attach.parent.mkdir(parents=True, exist_ok=True)
            attach.write_bytes(b"\x89PNG\r\n\x1a\n")

            _write_text(bug_md, _bug_doc(evidence_id, status="completed"))
            rc, out, err = _run(root, env, "plans", "archive", "--dry-run", "--json")
            self.assertEqual(rc, 0, err)
            done_arch = _json(out)
            self.assertEqual(done_arch["archived"], [])
            self.assertEqual(done_arch["refused"], [])
            self.assertIn("plans/20261230-bug-demo.md", done_arch["skipped"])
            self.assertTrue(bug_md.is_file(), "completed 待办应留在 plans/ 等待校验")

            _write_text(bug_md, _bug_doc(evidence_id, status="checked"))
            rc, out, err = _run(root, env, "plans", "check", "plans/20261230-bug-demo.md", "--json")
            self.assertEqual(rc, 0, out + err)
            check_res = _json(out)
            self.assertTrue(check_res["ok"], check_res)

            rc, out, err = _run(root, env, "plans", "archive", "--json")
            self.assertEqual(rc, 0, err)
            arch = _json(out)
            self.assertEqual(
                [a["src"] for a in arch["archived"]], ["plans/20261230-bug-demo.md"]
            )
            self.assertEqual(arch["refused"], [])
            archived_md = root / "plans" / "已归档" / "20261230-bug-demo.md"
            archived_png = root / "plans" / "已归档" / "20261230-bug-demo" / "1.png"
            self.assertTrue(archived_md.is_file())
            self.assertTrue(archived_png.is_file())
            self.assertFalse(bug_md.exists())
            self.assertFalse(attach.exists())

            # 7) experience：add → lookup×3(resolved) → weight≥3 → promote → list
            rc, out, err = _run(
                root,
                env,
                "experience",
                "add",
                "--slug",
                "build-cache",
                "--title",
                "构建缓存失效",
                "--summary",
                "改动依赖后清理 build 缓存",
                "--body",
                "## 现象\n" + EXPERIENCE_BODY_MARKER + " 构建缓存陈旧导致失败\n",
                "--json",
            )
            self.assertEqual(rc, 0, err)
            exp_added = _json(out)
            self.assertEqual(exp_added["slug"], "build-cache")
            self.assertEqual(exp_added["lookups"], 0)
            self.assertEqual(exp_added["status"], "cold")

            exp_last = None
            for _ in range(3):
                rc, out, err = _run(
                    root, env, "experience", "lookup", "build-cache", "--resolved", "--json"
                )
                self.assertEqual(rc, 0, err)
                exp_last = _json(out)
            self.assertEqual(exp_last["lookups"], 3)
            self.assertEqual(exp_last["resolved"], 3)
            self.assertGreaterEqual(exp_last["weight"], 3.0)

            rc, out, err = _run(root, env, "experience", "promote", "--json")
            self.assertEqual(rc, 0, err)
            promo = _json(out)
            self.assertIn("build-cache", promo["promoted"])
            rules_path = root / ".claude" / "rules" / "ahac-experience.md"
            self.assertTrue(rules_path.is_file())
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertIn("<!-- ahac:begin -->", rules_text)
            self.assertIn("<!-- ahac:end -->", rules_text)
            self.assertIn("build-cache", rules_text)
            self.assertIn(".harness/experience/build-cache.md", rules_text)

            rc, out, err = _run(root, env, "experience", "list", "--json")
            self.assertEqual(rc, 0, err)
            listed = _json(out)
            item = [e for e in listed if e["slug"] == "build-cache"][0]
            self.assertEqual(item["status"], "hot")
            self.assertGreaterEqual(item["weight"], 3.0)
            self.assertIn("build-cache", (root / ".harness" / "experience" / "INDEX.md").read_text(encoding="utf-8"))

            # 8) context：包含 goal 与索引摘要，不包含经验正文详情
            rc, out, err = _run(root, env, "context", "--json")
            self.assertEqual(rc, 0, err)
            pack = _json(out)["pack"]
            self.assertIn(goal, pack)
            self.assertIn("build-cache", pack)
            self.assertIn("改动依赖后清理 build 缓存", pack)
            self.assertNotIn(EXPERIENCE_BODY_MARKER, pack)
            self.assertIn("## 6. 经验索引 Top", pack)
            self.assertIn("sess-001", pack)

            # 9) apply：候选 JSON 落盘 edits + 快照 + 补丁 + 台账
            candidate = {
                "title": "补充 ahac 使用笔记",
                "summary": "记录 ahac 在 fixture 中的使用要点",
                "evidence": evidence_id,
                "goal_ref": "减少测试失败",
                "metric": "error_rate",
                "direction": "lower",
                "risk": "low",
                "edits": [
                    {
                        "path": "docs/ahac-note.md",
                        "content": "# ahac 笔记\n\n由 e2e 测试生成。\n",
                    }
                ],
            }
            cand_path = _write_text(
                base / "candidate.json", json.dumps(candidate, ensure_ascii=False, indent=2)
            )
            rc, out, err = _run(root, env, "apply", "--candidate", str(cand_path), "--json")
            self.assertEqual(rc, 0, err)
            applied = _json(out)
            imp_id = applied["id"]
            self.assertTrue(imp_id.startswith("imp-"))
            self.assertEqual(applied["status"], "applied")
            self.assertEqual(applied["files"], ["docs/ahac-note.md"])
            self.assertEqual(applied["metric"], "error_rate")
            note_path = root / "docs" / "ahac-note.md"
            self.assertEqual(note_path.read_text(encoding="utf-8"), candidate["edits"][0]["content"])
            self.assertTrue(
                (root / ".harness" / "ledger" / "snapshots" / imp_id / "manifest.json").is_file()
            )
            self.assertTrue((root / ".harness" / "ledger" / "patches" / (imp_id + ".patch")).is_file())

            # 10) 在 applied_at 之后注入 4 条会话（error_rate 明显下降）
            applied_dt = datetime.fromisoformat(applied["applied_at"])
            with open(str(sessions_path), "a", encoding="utf-8", newline="\n") as fh:
                for i in range(4):
                    ts = (applied_dt + timedelta(minutes=10 * (i + 1))).isoformat()
                    row = _session_row("post-{}".format(i + 1), ts, tool_calls=10, errors=0)
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")

            # 11) verify：4 条会话 + 证据 + 非启发式指标 → 高置信 verified-effective
            rc, out, err = _run(root, env, "verify", imp_id, "--json")
            self.assertEqual(rc, 0, err)
            verified = _json(out)
            self.assertEqual(verified["status"], "verified-effective")
            self.assertEqual(verified["verdict"], "verified-effective")
            self.assertEqual(verified["confidence"], "high")
            self.assertEqual(verified["n_sessions"], 4)
            self.assertGreater(verified["benefit"], 0)
            self.assertGreater(verified["value"], 0)
            self.assertGreaterEqual(verified["cost"], 0)
            self.assertGreater(verified["baseline_value"], verified["current_value"])
            self.assertGreater(verified["improvement_ratio"], 0.5)
            latest_rows = _read_jsonl(root / ".harness" / "ledger" / "improvements.jsonl")
            self.assertEqual(latest_rows[-1]["id"], imp_id)
            self.assertEqual(latest_rows[-1]["status"], "verified-effective")

            # 12) report --out：包含价值分表与 ROI
            report_path = root / "docs" / "ahac-report.md"
            rc, out, err = _run(root, env, "report", "--out", str(report_path))
            self.assertEqual(rc, 0, err)
            self.assertTrue(report_path.is_file())
            report_text = report_path.read_text(encoding="utf-8")
            self.assertIn("# ahac 迭代报告", report_text)
            self.assertIn("## 3. 改进价值分表", report_text)
            self.assertIn(imp_id, report_text)
            self.assertIn("verified-effective", report_text)
            self.assertIn("## 7. harness ROI", report_text)
            self.assertIn("build-cache", report_text)
            self.assertNotIn(EXPERIENCE_BODY_MARKER, report_text)

            # 13) revert：按快照删除 apply 新建的文件，记录 reverted
            rc, out, err = _run(root, env, "revert", imp_id, "--json")
            self.assertEqual(rc, 0, err)
            reverted = _json(out)
            self.assertTrue(reverted["reverted"])
            self.assertFalse(reverted["refused"])
            self.assertEqual(reverted["files"], ["docs/ahac-note.md"])
            self.assertFalse(note_path.exists())
            latest_rows = _read_jsonl(root / ".harness" / "ledger" / "improvements.jsonl")
            self.assertEqual(latest_rows[-1]["id"], imp_id)
            self.assertEqual(latest_rows[-1]["status"], "reverted")

            # 14) uninstall：移除 hook/区块/命令并恢复 settings，保留 .harness 与已归档待办
            rc, out, err = _run(root, env, "uninstall", "--json")
            self.assertEqual(rc, 0, err)
            un = _json(out)
            self.assertTrue(un["settings_ok"])
            self.assertEqual(sorted(un["hooks_removed"]), ["SessionEnd", "Stop"])
            self.assertTrue(un["settings_restored"])
            self.assertTrue(un["backup_removed"])
            self.assertTrue(un["block_removed"])
            self.assertTrue(un["command_removed"])
            self.assertFalse(un["harness_removed"])

            restored_settings = json.loads(
                (root / ".claude" / "settings.json").read_text(encoding="utf-8")
            )
            self.assertEqual(restored_settings, fixture["settings"])
            self.assertFalse((root / ".claude" / "settings.json.ahac-bak").exists())
            self.assertEqual(
                (root / "AGENTS.md").read_text(encoding="utf-8"),
                fixture["agents_md"].rstrip("\n")
                + "\n\n"
                + fixture["claude_md"].strip()
                + "\n",
            )
            self.assertEqual(
                (root / "CLAUDE.md").read_text(encoding="utf-8"), "@ AGENTS.md\n"
            )
            self.assertFalse((root / ".claude" / "commands" / "ahac.md").exists())
            self.assertTrue((root / ".harness" / "goal.md").is_file())
            self.assertTrue((root / ".harness" / "ledger" / "sessions.jsonl").is_file())
            self.assertTrue(archived_md.is_file())
            self.assertTrue(archived_png.is_file())


class InstallScriptTest(unittest.TestCase):
    def _run_install(self, argv: list, cwd: Path, env_extra: dict | None = None) -> tuple[int, str, str]:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            [sys.executable, str(INSTALL_PY), *argv],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def test_install_script_copies_package_and_uninstalls(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "ahac"

            # dry-run：只打印计划，不落盘
            rc, out, err = self._run_install(
                ["--target", str(target), "--dry-run"], cwd=base
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(target.exists())
            self.assertIn("dry-run", out)

            # 安装：拷贝 SKILL.md/references/scripts/templates/README，不拷贝 tests/install.py
            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertEqual(rc, 0, out + err)
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertTrue((target / "README.md").is_file())
            self.assertTrue((target / "references" / "setup-protocol.md").is_file())
            self.assertTrue((target / "scripts" / "ahac.py").is_file())
            self.assertTrue((target / "scripts" / "observe_hook.py").is_file())
            self.assertTrue((target / "scripts" / "lib" / "setup_cmd.py").is_file())
            self.assertTrue((target / "templates" / "config.json").is_file())
            self.assertFalse((target / "tests").exists())
            self.assertFalse((target / "install.py").exists())
            self.assertFalse(any(p.name == "__pycache__" for p in target.rglob("*")))
            self.assertFalse(any(p.suffix in (".pyc", ".pyo") for p in target.rglob("*")))
            self.assertEqual(
                (target / "SKILL.md").read_text(encoding="utf-8"),
                (AHAC_ROOT / "SKILL.md").read_text(encoding="utf-8"),
            )

            # 重装幂等（覆盖已有 skill 目录）
            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertEqual(rc, 0, out + err)
            self.assertTrue((target / "SKILL.md").is_file())

            # 卸载：删除目标目录
            rc, out, err = self._run_install(
                ["--target", str(target), "--uninstall"], cwd=base
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(target.exists())

            # 重复卸载幂等
            rc, out, err = self._run_install(
                ["--target", str(target), "--uninstall"], cwd=base
            )
            self.assertEqual(rc, 0, out + err)

    def test_install_default_target_respects_home(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fake_home = base / "fakehome"
            fake_home.mkdir()
            env_extra = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
            rc, out, err = self._run_install([], cwd=base, env_extra=env_extra)
            self.assertEqual(rc, 0, out + err)
            default_target = fake_home / ".claude" / "skills" / "ahac"
            self.assertTrue((default_target / "SKILL.md").is_file())
            self.assertTrue((default_target / "scripts" / "ahac.py").is_file())
            rc, out, err = self._run_install(
                ["--uninstall"], cwd=base, env_extra=env_extra
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(default_target.exists())

    def test_install_refuses_non_skill_existing_target(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "ahac"
            _write_text(target / "unrelated.txt", "keep me")
            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertNotEqual(rc, 0)
            self.assertTrue((target / "unrelated.txt").is_file())
            self.assertFalse((target / "SKILL.md").exists())

    def test_install_and_uninstall_refuse_other_skill_dir(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 另一个 skill：有 SKILL.md（name: other）甚至也有 scripts/ahac.py，但不是 ahac
            target = base / "skills" / "other"
            skill_text = "---\nname: other\ndescription: 别的 skill\n---\n\n# other\n"
            _write_text(target / "SKILL.md", skill_text)
            _write_text(target / "scripts" / "ahac.py", "# dummy\n")
            _write_text(target / "marker.txt", "keep me")

            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertNotEqual(rc, 0, out + err)
            self.assertIn("不是 ahac skill", err)
            self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), skill_text)
            self.assertTrue((target / "marker.txt").is_file())

            rc, out, err = self._run_install(
                ["--target", str(target), "--uninstall"], cwd=base
            )
            self.assertNotEqual(rc, 0, out + err)
            self.assertIn("不是 ahac skill", err)
            self.assertEqual((target / "SKILL.md").read_text(encoding="utf-8"), skill_text)
            self.assertTrue((target / "marker.txt").is_file())
            self.assertTrue((target / "scripts" / "ahac.py").is_file())

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # name: ahac 但缺少 scripts/ahac.py 也不视为 ahac skill（不满足身份校验）
            target = base / "skills" / "ahac"
            _write_text(target / "SKILL.md", "---\nname: ahac\n---\n\n# no scripts\n")
            _write_text(target / "marker.txt", "keep me")
            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertNotEqual(rc, 0, out + err)
            self.assertTrue((target / "marker.txt").is_file())
            rc, out, err = self._run_install(
                ["--target", str(target), "--uninstall"], cwd=base
            )
            self.assertNotEqual(rc, 0, out + err)
            self.assertTrue((target / "marker.txt").is_file())

    def test_install_replaces_existing_ahac_skill_atomically(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target = base / "skills" / "ahac"
            _write_text(target / "SKILL.md", "---\nname: ahac\n---\n\n# old ahac\n")
            _write_text(target / "scripts" / "ahac.py", "# old\n")
            _write_text(target / "stale.txt", "should disappear")
            rc, out, err = self._run_install(["--target", str(target)], cwd=base)
            self.assertEqual(rc, 0, out + err)
            self.assertEqual(
                (target / "SKILL.md").read_text(encoding="utf-8"),
                (AHAC_ROOT / "SKILL.md").read_text(encoding="utf-8"),
            )
            self.assertEqual(
                (target / "scripts" / "ahac.py").read_text(encoding="utf-8"),
                (AHAC_ROOT / "scripts" / "ahac.py").read_text(encoding="utf-8"),
            )
            self.assertFalse((target / "stale.txt").exists())
            # 临时安装/备份目录不残留
            leftovers = [
                p.name
                for p in (base / "skills").iterdir()
                if p.name.startswith(".ahac-")
            ]
            self.assertEqual(leftovers, [])
            rc, out, err = self._run_install(
                ["--target", str(target), "--uninstall"], cwd=base
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(target.exists())

    def test_install_and_uninstall_symlink_target_safe(self):
        self.assertTrue(INSTALL_PY.is_file(), "install.py 尚未实现")
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            skills = base / "skills"
            skills.mkdir()
            real = base / "real-ahac"
            _write_text(real / "SKILL.md", "---\nname: ahac\n---\n\n# real\n")
            _write_text(real / "scripts" / "ahac.py", "# real\n")
            _write_text(real / "keep.txt", "keep me")
            link = skills / "ahac"
            try:
                os.symlink(str(real), str(link), target_is_directory=True)
            except (OSError, NotImplementedError, TypeError):
                self.skipTest("当前环境无创建目录符号链接权限")

            # 卸载符号链接目标：只移除链接，不删除链接指向的真实目录
            rc, out, err = self._run_install(
                ["--target", str(link), "--uninstall"], cwd=base
            )
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(link.exists() or link.is_symlink())
            self.assertTrue((real / "keep.txt").is_file())
            self.assertTrue((real / "SKILL.md").is_file())

            # 安装到指向 ahac 的符号链接：替换链接本身，真实目录保持不动
            os.symlink(str(real), str(link), target_is_directory=True)
            rc, out, err = self._run_install(["--target", str(link)], cwd=base)
            self.assertEqual(rc, 0, out + err)
            self.assertFalse(link.is_symlink())
            self.assertTrue((link / "SKILL.md").is_file())
            self.assertEqual((real / "keep.txt").read_text(encoding="utf-8"), "keep me")


if __name__ == "__main__":
    unittest.main()
