"""Task 4 测试：观测 hook（增量 transcript 解析、脱敏指纹、失败静默）。

转录 fixture 形状假设（Claude Code transcript JSONL 实测结构）：
- 每行一个 JSON 对象，含 ``type``（user/assistant/system…）、``timestamp``（ISO）
  与 ``message``（``role`` + ``content``）。
- assistant 条目的 ``content`` 是内容块数组，工具调用为
  ``{"type":"tool_use","name":...,"input":{...}}``。
- 工具结果位于 user 条目的 ``content`` 数组，块为
  ``{"type":"tool_result","is_error":bool,"content":[...或字符串...]}``。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import ledger, observe  # noqa: E402
from tests.helpers import SCRIPTS_DIR, make_project, run_cli  # noqa: E402

TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 30, 18, 0, 0, tzinfo=TZ)


def _write_config(root: Path, enabled: bool = True, reminders: bool = False) -> None:
    cfg = {
        "v": 1,
        "observe": {"enabled": enabled},
        "reminders": {"enabled": reminders},
        "thresholds": {
            "evolve_every_sessions": 8,
            "verify_after_sessions": 4,
        },
    }
    (root / ".harness" / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False), encoding="utf-8"
    )


def _setup_root(tmp: Path, **cfg_kwargs) -> Path:
    root = make_project(tmp / "proj")
    (root / ".harness" / "ledger").mkdir(parents=True)
    (root / ".harness" / "state.json").write_text(
        json.dumps({"v": 1, "iteration": 0, "sessions": {}}), encoding="utf-8"
    )
    _write_config(root, **cfg_kwargs)
    return root


def _tool_use(name: str, inp: dict, tid: str = "t1") -> dict:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


def _assistant(ts: str, *blocks: dict) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {"role": "assistant", "content": list(blocks)},
    }


def _user_text(ts: str, text: str) -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {"role": "user", "content": text},
    }


def _tool_result(ts: str, text: str, is_error: bool = False, tid: str = "t1") -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tid,
                    "is_error": is_error,
                    "content": [_text(text)],
                }
            ],
        },
    }


def _dump(entries: list) -> str:
    return "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries)


def _append_lines(path: Path, *entries: dict) -> None:
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        for e in entries:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")


def _payload(
    root: Path, transcript: Path, session_id: str = "s1", event: str = "Stop"
) -> dict:
    return {
        "session_id": session_id,
        "transcript_path": str(transcript),
        "cwd": str(root),
        "hook_event_name": event,
    }


def _ledger_rows(root: Path) -> list:
    return ledger.read_jsonl(root / ".harness" / "ledger" / "sessions.jsonl")


def _ledger_text(root: Path) -> str:
    return (root / ".harness" / "ledger" / "sessions.jsonl").read_text(encoding="utf-8")


def _state(root: Path) -> dict:
    return json.loads((root / ".harness" / "state.json").read_text(encoding="utf-8"))


def _write_sessions(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "sessions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _sess_row(sid: str, ts: str) -> dict:
    return {
        "v": 1,
        "session_id": sid,
        "ts": ts,
        "turn": 1,
        "tool_calls": 1,
        "errors": {"count": 0, "fingerprints": []},
        "commands": [],
        "edited_files": [],
        "user_corrections": 0,
        "assistant_turns": 0,
    }


class ObserveCoreTest(unittest.TestCase):
    def test_counts_tools_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        _user_text("2026-12-30T10:00:00.000Z", "帮我修复这个问题"),
                        _assistant(
                            "2026-12-30T10:00:05.000Z",
                            _text("好的"),
                            _tool_use(
                                "Bash",
                                {
                                    "command": "pytest -q tests/test_x.py",
                                    "description": "run tests",
                                },
                                "t1",
                            ),
                            _tool_use(
                                "Edit",
                                {
                                    "file_path": str(root / "src" / "a.py"),
                                    "old_string": "a",
                                    "new_string": "b",
                                },
                                "t2",
                            ),
                            _tool_use(
                                "Write",
                                {"file_path": str(root / "src" / "b.py"), "content": "x=1"},
                                "t3",
                            ),
                        ),
                        _tool_result(
                            "2026-12-30T10:00:10.000Z",
                            "FileNotFoundError: [Errno 2] No such file or directory: '/tmp/x.py'",
                            is_error=True,
                            tid="t1",
                        ),
                        _assistant(
                            "2026-12-30T10:00:20.000Z",
                            _tool_use("Bash", {"command": "pytest -q tests/test_x.py"}, "t4"),
                            _tool_use("Bash", {"command": "git status"}, "t5"),
                        ),
                        _tool_result(
                            "2026-12-30T10:00:21.000Z",
                            "all passed",
                            is_error=False,
                            tid="t4",
                        ),
                        _assistant("2026-12-30T10:00:30.000Z", _text("完成")),
                        _user_text("2026-12-30T10:00:35.000Z", "不对，别改这个文件"),
                    ]
                ),
                encoding="utf-8",
            )
            rec = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["v"], 1)
            self.assertEqual(rec["ts"], "2026-12-30T18:00:00+08:00")
            self.assertEqual(rec["event"], "stop")
            self.assertEqual(rec["session_id"], "s1")
            self.assertEqual(rec["turn"], 1)
            self.assertEqual(rec["tool_calls"], 5)
            self.assertEqual(rec["tools"], {"Bash": 3, "Edit": 1, "Write": 1})
            self.assertEqual(rec["errors"]["count"], 1)
            self.assertEqual(len(rec["errors"]["fingerprints"]), 1)
            fp = rec["errors"]["fingerprints"][0]
            self.assertTrue(fp.startswith("FileNotFoundError"), fp)
            self.assertNotIn("/tmp/x.py", fp)
            self.assertLessEqual(len(fp), 60)
            self.assertEqual(rec["commands"], ["pytest -q", "git status"])
            self.assertEqual(rec["edited_files"], ["src/a.py", "src/b.py"])
            self.assertEqual(rec["user_corrections"], 1)
            self.assertEqual(rec["assistant_turns"], 3)
            self.assertEqual(rec["duration_s"], 0)  # 首次无上次 last_ts
            self.assertEqual(rec["branch"], "")
            self.assertEqual(rec["head"], "")
            self.assertEqual(rec["transcript"], str(tp))

            rows = _ledger_rows(root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0], rec)

            state = _state(root)
            sess = state["sessions"]["s1"]
            self.assertEqual(sess["offset"], tp.stat().st_size)
            self.assertEqual(sess["turn"], 1)
            # last_ts 规范化为 UTC 偏移 ISO
            self.assertTrue(sess["last_ts"].startswith("2026-12-30T10:00:35"), sess["last_ts"])

    def test_command_fingerprint_masks_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            cmds = [
                'curl -H "Authorization: Bearer SECRET_TOKEN_abc123" https://api.example.com/v1?token=SECRET_TOKEN_abc123',
                "cat /home/u/secret.txt SECRET_TOKEN_abc123",
                "python script.py --token SECRET_TOKEN_abc123",
                "git status",
                "pytest -q tests/a.py",
                "pytest -q tests/b.py",
                "echo SECRET_TOKEN_abc123",
                "git status",
            ]
            blocks = [
                _tool_use("Bash", {"command": cmd}, "c{}".format(i))
                for i, cmd in enumerate(cmds)
            ]
            tp.write_text(
                _dump([_assistant("2026-12-30T10:00:00.000Z", *blocks)]),
                encoding="utf-8",
            )
            rec = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec)
            self.assertEqual(
                rec["commands"],
                [
                    "curl -H",
                    "cat <arg>",
                    "python <arg>",
                    "git status",
                    "pytest -q",
                    "echo <arg>",
                ],
            )
            text = _ledger_text(root)
            for leaked in (
                "SECRET_TOKEN_abc123",
                "Authorization",
                "secret.txt",
                "tests/a.py",
                "tests/b.py",
                "api.example.com",
            ):
                self.assertNotIn(leaked, text)

    def test_incremental_offset_no_double_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        _user_text("2026-12-30T10:00:00.000Z", "开始"),
                        _assistant(
                            "2026-12-30T10:00:30.000Z",
                            _tool_use("Bash", {"command": "git status"}, "t1"),
                        ),
                        _tool_result(
                            "2026-12-30T10:00:40.000Z",
                            "Error: boom",
                            is_error=True,
                            tid="t1",
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            rec1 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertEqual(rec1["turn"], 1)
            self.assertEqual(rec1["tool_calls"], 1)
            self.assertEqual(rec1["tools"], {"Bash": 1})
            self.assertEqual(rec1["errors"]["count"], 1)
            self.assertEqual(rec1["commands"], ["git status"])
            self.assertEqual(rec1["assistant_turns"], 1)
            offset1 = _state(root)["sessions"]["s1"]["offset"]
            self.assertEqual(offset1, tp.stat().st_size)

            # 追加新条目（时间 10:01:00，距上次 last_ts 20 秒）
            _append_lines(
                tp,
                _assistant(
                    "2026-12-30T10:01:00.000Z",
                    _tool_use("Read", {"file_path": str(root / "README.md")}, "t2"),
                ),
                _tool_result(
                    "2026-12-30T10:01:05.000Z",
                    "ok",
                    is_error=False,
                    tid="t2",
                ),
            )
            rec2 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec2)
            self.assertEqual(rec2["turn"], 2)
            self.assertEqual(rec2["tool_calls"], 1)
            self.assertEqual(rec2["tools"], {"Read": 1})  # 不重复计 Bash
            self.assertEqual(rec2["errors"], {"count": 0, "fingerprints": []})
            self.assertEqual(rec2["commands"], [])
            self.assertEqual(rec2["edited_files"], [])
            self.assertEqual(rec2["assistant_turns"], 1)
            # 上次 last_ts 10:00:40 → 本批最新条目 10:01:05（tool_result）= 25 秒
            self.assertEqual(rec2["duration_s"], 25)

            rows = _ledger_rows(root)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1], rec2)

            # 无新增字节的第三次调用：全零、duration 0、turn 递增
            rec3 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertEqual(rec3["turn"], 3)
            self.assertEqual(rec3["tool_calls"], 0)
            self.assertEqual(rec3["tools"], {})
            self.assertEqual(rec3["duration_s"], 0)
            self.assertEqual(len(_ledger_rows(root)), 3)

    def test_bad_json_line_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            good1 = _assistant(
                "2026-12-30T10:00:00.000Z",
                _tool_use("Bash", {"command": "git status"}, "t1"),
            )
            good2 = _assistant(
                "2026-12-30T10:00:05.000Z",
                _tool_use("Edit", {"file_path": str(root / "a.py")}, "t2"),
            )
            content = (
                json.dumps(good1) + "\n"
                "{broken json line\n"
                "\n"
                "[1, 2, 3]\n"
                + json.dumps(good2) + "\n"
            )
            tp.write_text(content, encoding="utf-8")
            rec = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["tool_calls"], 2)
            self.assertEqual(rec["tools"], {"Bash": 1, "Edit": 1})
            self.assertEqual(rec["assistant_turns"], 2)
            self.assertEqual(_state(root)["sessions"]["s1"]["offset"], tp.stat().st_size)

    def test_trailing_incomplete_line_not_advanced(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            first = _assistant(
                "2026-12-30T10:00:00.000Z",
                _tool_use("Bash", {"command": "git status"}, "t1"),
            )
            partial = _assistant(
                "2026-12-30T10:00:05.000Z",
                _tool_use("Read", {"file_path": str(root / "x.py")}, "t2"),
            )
            prefix = (json.dumps(first) + "\n").encode("utf-8")
            tail = json.dumps(partial).encode("utf-8")  # 故意无换行结尾
            tp.write_bytes(prefix + tail)
            rec1 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertEqual(rec1["tool_calls"], 1)
            self.assertEqual(_state(root)["sessions"]["s1"]["offset"], len(prefix))

            with open(tp, "ab") as fh:
                fh.write(b"\n")
            rec2 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertEqual(rec2["tool_calls"], 1)
            self.assertEqual(rec2["tools"], {"Read": 1})
            self.assertEqual(_state(root)["sessions"]["s1"]["offset"], tp.stat().st_size)

    def test_oversized_single_line_advances_offset(self):
        """单行超过 MAX_READ_BYTES：offset 必须前进，而不是每次重读同一块。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            huge = b"x" * (observe.MAX_READ_BYTES + 50) + b"\n"
            follow = (
                json.dumps(
                    _assistant(
                        "2026-12-30T10:00:05.000Z",
                        _tool_use("Bash", {"command": "git status"}, "t1"),
                    ),
                    ensure_ascii=False,
                )
                + "\n"
            ).encode("utf-8")
            tp.write_bytes(huge + follow)

            rec1 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec1)
            self.assertEqual(rec1["tool_calls"], 0)
            offset1 = _state(root)["sessions"]["s1"]["offset"]
            self.assertEqual(offset1, observe.MAX_READ_BYTES)

            rec2 = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec2)
            self.assertEqual(rec2["tool_calls"], 1)
            self.assertEqual(rec2["tools"], {"Bash": 1})
            self.assertEqual(rec2["commands"], ["git status"])
            self.assertEqual(_state(root)["sessions"]["s1"]["offset"], tp.stat().st_size)

    def test_missing_transcript_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            missing = root / "nope.jsonl"
            res = observe.process_event(_payload(root, missing), now=NOW)
            self.assertIsNone(res)
            self.assertEqual(_ledger_rows(root), [])
            self.assertEqual(_state(root)["sessions"], {})

            # 缺少 transcript_path 键
            payload = _payload(root, missing)
            payload.pop("transcript_path")
            self.assertIsNone(observe.process_event(payload, now=NOW))
            # 路径指向目录
            self.assertIsNone(observe.process_event(_payload(root, root), now=NOW))

    def test_disabled_config_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp), enabled=False)
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        _assistant(
                            "2026-12-30T10:00:00.000Z",
                            _tool_use("Bash", {"command": "git status"}, "t1"),
                        )
                    ]
                ),
                encoding="utf-8",
            )
            self.assertIsNone(observe.process_event(_payload(root, tp), now=NOW))
            self.assertEqual(_ledger_rows(root), [])
            self.assertEqual(_state(root)["sessions"], {})

    def test_non_harness_project_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "plain")  # 只有 .git，无 .harness
            tp = Path(tmp) / "t.jsonl"
            tp.write_text(
                _dump([_user_text("2026-12-30T10:00:00Z", "hi")]), encoding="utf-8"
            )
            self.assertIsNone(observe.process_event(_payload(root, tp), now=NOW))
            # 缺 cwd 也静默
            self.assertIsNone(
                observe.process_event({"session_id": "s1", "transcript_path": str(tp)}, now=NOW)
            )

    def test_no_secret_or_output_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            secret = "SECRET_TOKEN_abc123"
            body = "OUTPUT_BODY_UNIQUE_xyz789"
            tp.write_text(
                _dump(
                    [
                        _assistant(
                            "2026-12-30T10:00:00.000Z",
                            _tool_use(
                                "Bash",
                                {
                                    "command": (
                                        'curl -H "Authorization: Bearer SECRET_TOKEN_abc123" '
                                        "https://api.example.com/v1?token=SECRET_TOKEN_abc123"
                                    )
                                },
                                "t1",
                            ),
                            _tool_use(
                                "Write",
                                {
                                    "file_path": str(root / "out.txt"),
                                    "content": "secret={} body={}".format(secret, body),
                                },
                                "t2",
                            ),
                        ),
                        _tool_result(
                            "2026-12-30T10:00:10.000Z",
                            'Error: invalid token "{}" at /home/user/secret/key.txt (exit 3)\n{}'.format(
                                secret, body
                            ),
                            is_error=True,
                            tid="t1",
                        ),
                    ]
                ),
                encoding="utf-8",
            )
            rec = observe.process_event(_payload(root, tp), now=NOW)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["commands"], ["curl -H"])
            self.assertEqual(
                rec["errors"]["fingerprints"],
                ["Error: invalid token <q> at <path> (exit <n>)"],
            )
            self.assertEqual(rec["edited_files"], ["out.txt"])

            ledger_text = _ledger_text(root)
            state_text = (root / ".harness" / "state.json").read_text(encoding="utf-8")
            for text in (ledger_text, state_text):
                for leaked in (
                    secret,
                    body,
                    "Authorization",
                    "/home/user/secret/key.txt",
                    "api.example.com",
                    "content",
                ):
                    self.assertNotIn(leaked, text)

    def test_user_corrections_heuristic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        # 尚无 assistant 轮次 → 不计
                        _user_text("2026-12-30T10:00:00.000Z", "不对，先等等"),
                        _assistant("2026-12-30T10:00:05.000Z", _text("好的")),
                        _user_text("2026-12-30T10:00:10.000Z", "不对，我说的是另一个文件"),
                        _assistant("2026-12-30T10:00:15.000Z", _text("明白")),
                        _user_text("2026-12-30T10:00:20.000Z", "继续"),
                        _user_text("2026-12-30T10:00:25.000Z", "Still broken on linux"),
                        _user_text("2026-12-30T10:00:30.000Z", "Wrong, revert that"),
                    ]
                ),
                encoding="utf-8",
            )
            rec = observe.process_event(_payload(root, tp), now=NOW)
            self.assertEqual(rec["user_corrections"], 3)
            self.assertEqual(rec["assistant_turns"], 2)

    def test_session_end_event_and_vcs_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            # 写入最小 git HEAD / ref，验证 branch/head 读取
            (root / ".git" / "refs" / "heads").mkdir(parents=True)
            (root / ".git" / "HEAD").write_text("ref: refs/heads/feature-x\n", encoding="utf-8")
            sha = "abcdef1234567890abcdef1234567890abcdef12"
            (root / ".git" / "refs" / "heads" / "feature-x").write_text(sha + "\n", encoding="utf-8")
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump([_user_text("2026-12-30T10:00:00.000Z", "hi")]), encoding="utf-8"
            )
            rec = observe.process_event(
                _payload(root, tp, event="SessionEnd"), now=NOW
            )
            self.assertEqual(rec["event"], "session_end")
            self.assertEqual(rec["branch"], "feature-x")
            self.assertEqual(rec["head"], sha)
            self.assertEqual(rec["tools"], {})
            self.assertEqual(rec["tool_calls"], 0)


class ObserveSessionStartTest(unittest.TestCase):
    def test_session_start_reminder_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp), reminders=False)
            self.assertEqual(observe.session_start(root, {}), "")
            # 即使会话数达阈值，未开启提醒也返回空
            state = _state(root)
            state["sessions_since_evolve"] = 99
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            self.assertEqual(observe.session_start(root, {}), "")
            # config 无 reminders 字段 / 无 .harness 也返回空
            (root / ".harness" / "config.json").write_text("{}", encoding="utf-8")
            self.assertEqual(observe.session_start(root, {}), "")
            with tempfile.TemporaryDirectory() as tmp2:
                self.assertEqual(observe.session_start(Path(tmp2), {}), "")

    def test_session_start_counts_sessions_from_ledger_and_last_evolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp), reminders=True)
            state = _state(root)
            state["last_evolve"] = "2026-12-30T10:00:00+08:00"
            # 手改计数器不再决定提醒：先故意写一个很大的旧计数，验证按台账仍不触发
            state["sessions_since_evolve"] = 99
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            # 1 条早于 last_evolve + 7 条唯一的 after 会话（含同会话重复行）
            rows = [
                _sess_row("old", "2026-12-30T09:00:00+08:00"),
                _sess_row("s1", "2026-12-30T11:00:00+08:00"),
                _sess_row("s1", "2026-12-30T11:05:00+08:00"),
                _sess_row("s2", "2026-12-30T12:00:00+08:00"),
                _sess_row("s3", "2026-12-30T13:00:00+08:00"),
                _sess_row("s4", "2026-12-30T14:00:00+08:00"),
                _sess_row("s5", "2026-12-30T15:00:00+08:00"),
                _sess_row("s6", "2026-12-30T16:00:00+08:00"),
                _sess_row("s7", "2026-12-30T17:00:00+08:00"),
            ]
            _write_sessions(root, rows)
            self.assertEqual(observe.session_start(root, {}, now=NOW), "")

            # 手改计数器为 0 也不影响：补第 8 个 after 会话（12:30）即触发
            state["sessions_since_evolve"] = 0
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            _write_sessions(
                root, rows + [_sess_row("s8", "2026-12-30T12:30:00+08:00")]
            )
            text = observe.session_start(root, {}, now=NOW)
            self.assertIn("/ahac evolve", text)
            self.assertNotIn("\n", text)

            # last_evolve 晚于全部会话 → 0 条 → 静默
            state["last_evolve"] = "2026-12-30T18:30:00+08:00"
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            self.assertEqual(observe.session_start(root, {}, now=NOW), "")

            # last_evolve 缺失（从未 evolve）：全部聚合会话计入首次阈值
            state.pop("last_evolve")
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            self.assertIn("/ahac evolve", observe.session_start(root, {}, now=NOW))

    def test_session_start_applied_at_fallback_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp), reminders=True)
            state = _state(root)
            # last_evolve 晚于全部会话：确认提醒来自待验证改进而非 evolve 阈值
            state["last_evolve"] = "2026-12-30T18:00:00+08:00"
            (root / ".harness" / "state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            imp_path = root / ".harness" / "ledger" / "improvements.jsonl"
            imp_path.write_text(
                json.dumps(
                    {
                        "id": "imp-applied-at",
                        "status": "applied",
                        "metric": "error_rate",
                        "applied_at": "2026-12-30T10:00:00+08:00",
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            # 1 条早于 applied_at 不计；applied_at 之后 3 条 < verify_after(4)
            _write_sessions(
                root,
                [
                    _sess_row("before", "2026-12-30T09:00:00+08:00"),
                    _sess_row("a1", "2026-12-30T11:00:00+08:00"),
                    _sess_row("a2", "2026-12-30T12:00:00+08:00"),
                    _sess_row("a3", "2026-12-30T13:00:00+08:00"),
                ],
            )
            self.assertEqual(observe.session_start(root, {}, now=NOW), "")
            # 补到 4 条 after 会话 → 到期提醒
            _write_sessions(
                root,
                [
                    _sess_row("before", "2026-12-30T09:00:00+08:00"),
                    _sess_row("a1", "2026-12-30T11:00:00+08:00"),
                    _sess_row("a2", "2026-12-30T12:00:00+08:00"),
                    _sess_row("a3", "2026-12-30T13:00:00+08:00"),
                    _sess_row("a4", "2026-12-30T14:00:00+08:00"),
                ],
            )
            text = observe.session_start(root, {}, now=NOW)
            self.assertIn("到期待验证", text)
            self.assertNotIn("\n", text)


class ObserveHookEntryTest(unittest.TestCase):
    def test_hook_cli_stop_and_session_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        _assistant(
                            "2026-12-30T10:00:00.000Z",
                            _tool_use("Bash", {"command": "git status"}, "t1"),
                        )
                    ]
                ),
                encoding="utf-8",
            )
            payload = _payload(root, tp)
            ev_file = root / "event.json"
            ev_file.write_text(json.dumps(payload), encoding="utf-8")

            rc, out, err = run_cli(
                ["hook", "stop", "--event-file", str(ev_file), "--json"], cwd=root
            )
            self.assertEqual(rc, 0, err)
            rec = json.loads(out)
            self.assertEqual(rec["tool_calls"], 1)
            self.assertEqual(rec["turn"], 1)
            self.assertEqual(len(_ledger_rows(root)), 1)

            # 无 --json 时静默
            rc, out, err = run_cli(
                ["hook", "stop", "--event-file", str(ev_file)], cwd=root
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(out, "")
            self.assertEqual(err, "")
            self.assertEqual(len(_ledger_rows(root)), 2)

            # session-start 提醒默认关闭 → 静默返回 0
            rc, out, err = run_cli(
                ["hook", "session-start", "--event-file", str(ev_file)], cwd=root
            )
            self.assertEqual(rc, 0, err)
            self.assertEqual(out, "")

    def test_observe_hook_session_start_additional_context_only_when_due(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp), reminders=True)
            payload = {
                "session_id": "cur",
                "transcript_path": str(root / "none.jsonl"),
                "cwd": str(root),
                "hook_event_name": "SessionStart",
            }
            hook = SCRIPTS_DIR / "observe_hook.py"
            # 无会话/无到期改进 → 静默
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")

            # 8 条聚合会话（last_evolve 缺失 → 全部计入）→ 输出 SessionStart additionalContext
            _write_sessions(
                root,
                [
                    _sess_row(
                        "s{}".format(i),
                        "2026-12-30T1{}:00:00+08:00".format(i % 10),
                    )
                    for i in range(8)
                ],
            )
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "")
            data = json.loads(proc.stdout)
            out = data["hookSpecificOutput"]
            self.assertEqual(out["hookEventName"], "SessionStart")
            self.assertIn("/ahac evolve", out["additionalContext"])
            self.assertNotIn("\n", out["additionalContext"])

            # 关闭 reminders → 再次静默
            _write_config(root, reminders=False)
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, "")

    def test_observe_hook_script_and_copied_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            # 模拟 setup 复制到目标项目 .harness/scripts/
            dst = root / ".harness" / "scripts"
            shutil.copytree(
                SCRIPTS_DIR,
                dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
            )
            hook = dst / "observe_hook.py"
            tp = root / "transcript.jsonl"
            tp.write_text(
                _dump(
                    [
                        _assistant(
                            "2026-12-30T10:00:00.000Z",
                            _tool_use("Edit", {"file_path": str(root / "a.py")}, "t1"),
                        )
                    ]
                ),
                encoding="utf-8",
            )
            payload = _payload(root, tp)
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")
            rows = _ledger_rows(root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["edited_files"], ["a.py"])

            # 非法 stdin JSON：静默退出 0
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input="{not json",
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")

            # 缺 transcript 的 payload：静默退出 0，无输出
            bad_payload = _payload(root, root / "missing.jsonl")
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=json.dumps(bad_payload),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0)
            self.assertEqual(proc.stdout, "")
            self.assertEqual(proc.stderr, "")

    def test_stdin_payload_utf8_chinese_paths(self):
        """stdin payload 为 UTF-8（含中文 cwd/transcript_path），必须正常落账。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp) / "中文目录" / "项目根")
            tp = root / "对话记录.jsonl"
            tp.write_text(
                _dump(
                    [
                        _assistant(
                            "2026-12-30T10:00:00.000Z",
                            _tool_use("Edit", {"file_path": str(root / "源文件.py")}, "t1"),
                        )
                    ]
                ),
                encoding="utf-8",
            )
            payload = _payload(root, tp)
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

            # 独立 hook 脚本入口（二进制 stdin pipe）
            hook = SCRIPTS_DIR / "observe_hook.py"
            proc = subprocess.run(
                [sys.executable, str(hook)],
                input=data,
                capture_output=True,
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")
            self.assertEqual(proc.stderr, b"")
            rows = _ledger_rows(root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["edited_files"], ["源文件.py"])
            self.assertEqual(rows[0]["transcript"], str(tp))

            # ahac hook CLI 的 stdin 分支（lib.observe._load_payload）
            from tests.helpers import AHAC_PY

            proc = subprocess.run(
                [sys.executable, str(AHAC_PY), "hook", "stop", "--json"],
                input=data,
                capture_output=True,
                cwd=str(root),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            rec = json.loads(proc.stdout.decode("utf-8"))
            self.assertEqual(rec["turn"], 2)
            self.assertEqual(rec["tool_calls"], 0)  # 同一 transcript 已读至末尾
            self.assertEqual(rec["transcript"], str(tp))
            self.assertEqual(len(_ledger_rows(root)), 2)

    def test_process_event_silent_on_internal_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            tp.write_text("{}\n", encoding="utf-8")
            # 传入不可序列化的 now 触发内部异常 → 应静默返回 None
            res = observe.process_event(_payload(root, tp), now=object())
            self.assertIsNone(res)

    def test_single_call_under_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _setup_root(Path(tmp))
            tp = root / "transcript.jsonl"
            entries = []
            for i in range(800):
                entries.append(
                    _assistant(
                        "2026-12-30T10:00:{:02d}.000Z".format(i % 60),
                        _text("输出内容 " + "x" * 200),
                        _tool_use("Bash", {"command": "pytest -q tests/test_a.py"}, "t{}".format(i)),
                    )
                )
            tp.write_text(_dump(entries), encoding="utf-8")
            start = time.monotonic()
            rec = observe.process_event(_payload(root, tp), now=NOW)
            elapsed = time.monotonic() - start
            self.assertIsNotNone(rec)
            self.assertEqual(rec["tool_calls"], 800)
            self.assertLess(elapsed, 1.5)


if __name__ == "__main__":
    unittest.main()
