"""Task 9 测试：apply / verify / revert（快照、漂移检测、指标判定）。"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import improve, ledger, metrics, value  # noqa: E402
from tests.helpers import AHAC_PY, make_project, run_cli  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, 0)
T_VERIFY = datetime(2026, 12, 30, 18, 0, 0)


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def write_config(root: Path, verify_after: int = 4) -> None:
    cfg = {
        "v": 1,
        "observe": {"enabled": True},
        "reminders": {"enabled": False},
        "thresholds": {
            "evolve_every_sessions": 8,
            "verify_after_sessions": verify_after,
            "min_improve_pct": 10,
        },
    }
    write_text(
        root / ".harness" / "config.json",
        json.dumps(cfg, ensure_ascii=False, indent=2),
    )


def make_session(
    ts: str,
    tool_calls: int = 10,
    errors: int = 1,
    sid: str = "s1",
    fingerprints: list | None = None,
) -> dict:
    return {
        "v": 1,
        "ts": ts,
        "event": "stop",
        "session_id": sid,
        "turn": 1,
        "tools": {},
        "tool_calls": tool_calls,
        "errors": {"count": errors, "fingerprints": list(fingerprints or [])},
        "commands": [],
        "edited_files": [],
        "user_corrections": 0,
        "assistant_turns": 0,
        "branch": "master",
        "head": "abc1234",
        "transcript": "",
    }


def write_sessions(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "sessions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_improvements(root: Path) -> list:
    return ledger.read_jsonl(root / ".harness" / "ledger" / "improvements.jsonl")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def base_candidate(**overrides) -> dict:
    cand = {
        "title": "补充构建规则",
        "summary": "把构建前置检查写入规则",
        "category": "repeat-error",
        "evidence": ["sess-1 错误指纹 build-fail 重复 2 次"],
        "goal_ref": "减少重复踩坑",
        "metric": "error_rate",
        "direction": "lower",
        "risk": "low",
        "severity": "P1",
        "expected": "error_rate 下降 ≥10%",
    }
    cand.update(overrides)
    return cand


class TempProjectCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_project(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def snapshot_dir(self, imp_id: str) -> Path:
        return self.root / ".harness" / "ledger" / "snapshots" / imp_id

    def patch_file(self, imp_id: str) -> Path:
        return self.root / ".harness" / "ledger" / "patches" / (imp_id + ".patch")

    def assert_nothing_written(self, original: dict | None = None) -> None:
        ledger_dir = self.root / ".harness" / "ledger"
        self.assertFalse((ledger_dir / "improvements.jsonl").exists())
        snapshots = ledger_dir / "snapshots"
        self.assertTrue(not snapshots.exists() or not any(snapshots.iterdir()))
        patches = ledger_dir / "patches"
        self.assertTrue(not patches.exists() or not any(patches.iterdir()))
        for rel, content in (original or {}).items():
            self.assertEqual(
                (self.root / rel).read_text(encoding="utf-8"), content
            )


class ApplyTests(TempProjectCase):
    def test_apply_requires_evidence_and_goal_ref(self) -> None:
        write_config(self.root)
        write_text(self.root / "rules" / "build.md", "old rule\n")
        bad_cases = [
            {"evidence": None},
            {"evidence": ""},
            {"evidence": "   "},
            {"evidence": []},
            {"goal_ref": None},
            {"goal_ref": ""},
            {"title": None},
            {"title": ""},
            {"metric": None},
            {"metric": ""},
            {"direction": "up"},
            {"direction": ""},
            {"risk": "medium"},
            {"risk": None},
            {"severity": "P9"},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides=overrides):
                cand = base_candidate(files=["rules/build.md"], **overrides)
                with self.assertRaises(ValueError):
                    improve.apply(self.root, cand, now=T0)
                self.assert_nothing_written({"rules/build.md": "old rule\n"})

    def test_apply_missing_key_raises(self) -> None:
        write_config(self.root)
        cand = base_candidate()
        del cand["goal_ref"]
        with self.assertRaises(ValueError):
            improve.apply(self.root, cand, now=T0)
        self.assert_nothing_written()

    def test_apply_snapshots_and_writes_patch(self) -> None:
        write_config(self.root)
        original = "line1\nline2\nline3\n"
        updated = "line1\nline2 changed\nline3\nline4\n"
        write_text(self.root / "rules" / "build.md", original)
        cand = base_candidate(
            files=["rules/build.md"],
            edits=[{"path": "rules/build.md", "content": updated}],
        )
        rec = improve.apply(self.root, cand, now=T0)

        self.assertEqual(rec["id"], "imp-20261230120000")
        self.assertEqual(rec["status"], "applied")
        self.assertEqual(rec["applied_at"], "2026-12-30T12:00:00")
        # 不写 0 计数字段：metrics._due_text 会优先读它，导致按全局会话数误判到期
        self.assertNotIn("applied_sessions", rec)
        self.assertNotIn("apply_session_count", rec)
        self.assertEqual(rec["files"], ["rules/build.md"])
        self.assertTrue(rec["edits_applied"])
        self.assertEqual(rec["metric"], "error_rate")
        self.assertEqual(rec["direction"], "lower")
        self.assertEqual(rec["risk"], "low")
        self.assertEqual(rec["severity"], "P1")
        self.assertTrue(rec["evidence"])
        self.assertEqual(rec["goal_ref"], "减少重复踩坑")
        self.assertIsInstance(rec["baseline"], dict)
        self.assertIn("always_context_chars", rec["baseline"])
        self.assertEqual(
            rec["context_chars_baseline"], rec["baseline"]["always_context_chars"]
        )

        # 文件已按 edits 落盘
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"), updated
        )
        # 快照保留原内容 + manifest
        snap = self.snapshot_dir(rec["id"])
        self.assertEqual(
            (snap / "files" / "rules" / "build.md").read_text(encoding="utf-8"),
            original,
        )
        manifest = json.loads(
            (snap / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["id"], rec["id"])
        self.assertEqual(manifest["ts"], "2026-12-30T12:00:00")
        self.assertEqual(
            manifest["files"],
            [
                {
                    "path": "rules/build.md",
                    "existed": True,
                    "before_sha256": sha256_bytes(original.encode("utf-8")),
                }
            ],
        )
        self.assertEqual(
            manifest["after_sha256"],
            {"rules/build.md": sha256_bytes(updated.encode("utf-8"))},
        )
        # 补丁含 unified diff
        patch = self.patch_file(rec["id"])
        self.assertTrue(patch.is_file())
        patch_text = patch.read_text(encoding="utf-8")
        self.assertIn("--- a/rules/build.md", patch_text)
        self.assertIn("+++ b/rules/build.md", patch_text)
        self.assertIn("-line2", patch_text)
        self.assertIn("+line2 changed", patch_text)
        self.assertIn("+line4", patch_text)
        # 台账记录
        rows = read_improvements(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], rec)

    def test_apply_carries_explicit_context_chars_added(self) -> None:
        write_config(self.root)
        cand = base_candidate(context_chars_added=120, files_added=0)
        rec = improve.apply(self.root, cand, now=T0)
        self.assertEqual(rec["context_chars_added"], 120)
        rows = read_improvements(self.root)
        self.assertEqual(rows[-1]["context_chars_added"], 120)
        score = value.score_improvement(self.root, rec, now=T0)
        self.assertEqual(score["context_chars_added"], 120)
        # cost = 120 / 500 = 0.24
        self.assertAlmostEqual(score["cost"], 0.24, places=4)

        # 非法值拒绝且不落牌
        for bad in (-1, True, "abc"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    improve.apply(
                        self.root,
                        base_candidate(context_chars_added=bad),
                        now=T0,
                    )

        # 未提供时不写该字段（沿用 baseline 差值估算成本）
        rec2 = improve.apply(self.root, base_candidate(), now=T0)
        self.assertNotIn("context_chars_added", rec2)

    def test_apply_edits_applies_content_and_snapshot(self) -> None:
        write_config(self.root)
        original = "existing rule\n"
        write_text(self.root / "rules" / "build.md", original)
        cand = base_candidate(
            edits=[
                {"path": "rules/build.md", "content": "existing rule v2\n"},
                {"path": "skills/new-check/SKILL.md", "content": "# 新检查\n"},
            ]
        )
        rec = improve.apply(self.root, cand, now=T0)

        # files = files ∪ edits paths（排序）
        self.assertEqual(
            rec["files"], ["rules/build.md", "skills/new-check/SKILL.md"]
        )
        self.assertTrue(rec["edits_applied"])
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "existing rule v2\n",
        )
        self.assertEqual(
            (self.root / "skills" / "new-check" / "SKILL.md").read_text(
                encoding="utf-8"
            ),
            "# 新检查\n",
        )
        manifest = json.loads(
            (self.snapshot_dir(rec["id"]) / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            manifest["files"],
            [
                {
                    "path": "rules/build.md",
                    "existed": True,
                    "before_sha256": sha256_bytes(original.encode("utf-8")),
                },
                {
                    "path": "skills/new-check/SKILL.md",
                    "existed": False,
                    "before_sha256": None,
                },
            ],
        )
        self.assertIsNone(
            manifest["after_sha256"].get("__missing__")
        )
        self.assertEqual(
            manifest["after_sha256"]["skills/new-check/SKILL.md"],
            sha256_bytes("# 新检查\n".encode("utf-8")),
        )
        self.assertFalse(
            (
                self.snapshot_dir(rec["id"])
                / "files"
                / "skills"
                / "new-check"
                / "SKILL.md"
            ).exists()
        )
        # 新建文件的 diff 以空文件为 before
        patch_text = self.patch_file(rec["id"]).read_text(encoding="utf-8")
        self.assertIn("+++ b/skills/new-check/SKILL.md", patch_text)
        self.assertIn("+# 新检查", patch_text)

    def test_apply_snapshot_only_without_edits(self) -> None:
        write_config(self.root)
        original = "keep me\n"
        write_text(self.root / "notes.txt", original)
        rec = improve.apply(self.root, base_candidate(files=["notes.txt"]), now=T0)

        self.assertFalse(rec["edits_applied"])
        self.assertEqual(
            (self.root / "notes.txt").read_text(encoding="utf-8"), original
        )
        self.assertEqual(
            (self.snapshot_dir(rec["id"]) / "files" / "notes.txt").read_text(
                encoding="utf-8"
            ),
            original,
        )
        manifest = json.loads(
            (self.snapshot_dir(rec["id"]) / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            manifest["after_sha256"]["notes.txt"],
            sha256_bytes(original.encode("utf-8")),
        )
        self.assertTrue(self.patch_file(rec["id"]).is_file())
        self.assertEqual(self.patch_file(rec["id"]).read_text(encoding="utf-8"), "")
        self.assertEqual(
            ledger.read_jsonl(
                self.root / ".harness" / "ledger" / "improvements.jsonl"
            )[0]["status"],
            "applied",
        )

    def test_apply_auto_id_unique_when_same_timestamp(self) -> None:
        write_config(self.root)
        first = improve.apply(self.root, base_candidate(files=[]), now=T0)
        second = improve.apply(self.root, base_candidate(files=[]), now=T0)
        third = improve.apply(self.root, base_candidate(files=[]), now=T0)
        ids = [first["id"], second["id"], third["id"]]
        self.assertEqual(len(set(ids)), 3)
        self.assertEqual(ids[0], "imp-20261230120000")

    def test_apply_explicit_id_and_duplicate_rejected(self) -> None:
        write_config(self.root)
        rec = improve.apply(self.root, base_candidate(id="imp-custom-1"), now=T0)
        self.assertEqual(rec["id"], "imp-custom-1")
        with self.assertRaises(ValueError):
            improve.apply(self.root, base_candidate(id="imp-custom-1"), now=T0)
        with self.assertRaises(ValueError):
            improve.apply(self.root, base_candidate(id="../escape"), now=T0)
        self.assertFalse((self.root / ".harness" / "escape").exists())

    def test_apply_rejects_path_traversal(self) -> None:
        write_config(self.root)
        bad_paths = [
            ["../evil.txt"],
            ["rules/../../evil.txt"],
            ["C:/Windows/evil.txt"],
            ["/etc/passwd"],
            ["\\\\server\\share\\evil.txt"],
        ]
        for files in bad_paths:
            with self.subTest(files=files):
                with self.assertRaises(ValueError):
                    improve.apply(
                        self.root, base_candidate(files=files), now=T0
                    )
                self.assert_nothing_written()
        for edits in (
            [{"path": "../evil.txt", "content": "x"}],
            [{"path": "rules/../../evil.txt", "content": "x"}],
            [{"path": "/abs.txt", "content": "x"}],
        ):
            with self.subTest(edits=edits):
                with self.assertRaises(ValueError):
                    improve.apply(
                        self.root, base_candidate(edits=edits), now=T0
                    )
                self.assert_nothing_written()
        self.assertFalse((self.root.parent / "evil.txt").exists())

    def test_apply_rejects_parent_chain_conflict_without_writes(self) -> None:
        write_config(self.root)
        write_text(self.root / "a.txt", "original\n")
        # 既有文件 a.txt 与编辑 a.txt/sub 冲突：不得先写 a.txt 再失败留下半成品
        cand = base_candidate(
            edits=[
                {"path": "a.txt", "content": "changed\n"},
                {"path": "a.txt/sub", "content": "child\n"},
            ]
        )
        with self.assertRaises(ValueError):
            improve.apply(self.root, cand, now=T0)
        self.assert_nothing_written({"a.txt": "original\n"})

        # 本次新路径 new.txt 与 new.txt/sub 互相冲突同样在落盘前拒绝
        cand_new = base_candidate(
            edits=[
                {"path": "new.txt", "content": "x\n"},
                {"path": "new.txt/sub", "content": "y\n"},
            ]
        )
        with self.assertRaises(ValueError):
            improve.apply(self.root, cand_new, now=T0)
        self.assertFalse((self.root / "new.txt").exists())
        self.assert_nothing_written({"a.txt": "original\n"})

    def test_apply_rolls_back_partial_writes_on_io_failure(self) -> None:
        write_config(self.root)
        write_text(self.root / "a.txt", "original\n")
        cand = base_candidate(
            edits=[
                {"path": "a.txt", "content": "changed\n"},
                {"path": "new.txt", "content": "created\n"},
            ]
        )
        real_write = improve._write_new_content
        calls = []

        def flaky(target, content):
            calls.append(Path(target).name)
            if len(calls) == 2:
                raise OSError("disk full")
            return real_write(target, content)

        with mock.patch.object(improve, "_write_new_content", side_effect=flaky):
            with self.assertRaises(OSError):
                improve.apply(self.root, cand, now=T0)
        self.assert_nothing_written({"a.txt": "original\n"})
        self.assertFalse((self.root / "new.txt").exists())

    def test_apply_rejects_non_regular_target_without_writes(self) -> None:
        write_config(self.root)
        (self.root / "rules" / "build.md").mkdir(parents=True)
        with self.assertRaises(ValueError):
            improve.apply(
                self.root,
                base_candidate(files=["rules/build.md"]),
                now=T0,
            )
        self.assert_nothing_written()

        # 既有文件读取抛出 OSError（如权限不足）：应中止而非记成 existed=false
        write_text(self.root / "notes.txt", "keep\n")
        with mock.patch.object(
            improve, "_read_target_bytes", side_effect=ValueError("目标文件不可读：notes.txt")
        ):
            with self.assertRaises(ValueError):
                improve.apply(
                    self.root,
                    base_candidate(
                        edits=[{"path": "notes.txt", "content": "new\n"}]
                    ),
                    now=T0,
                )
        self.assert_nothing_written({"notes.txt": "keep\n"})

    def test_apply_record_not_due_despite_old_sessions(self) -> None:
        write_config(self.root, verify_after=4)
        old_rows = [
            {
                "v": 1,
                "ts": "2026-12-30T09:{:02d}:00".format(i * 10),
                "event": "stop",
                "session_id": "old{}".format(i + 1),
                "turn": 1,
                "tools": {},
                "tool_calls": 1,
                "errors": {"count": 0, "fingerprints": []},
                "commands": [],
                "edited_files": [],
                "user_corrections": 0,
                "assistant_turns": 0,
                "branch": "master",
                "head": "abc1234",
                "transcript": "",
            }
            for i in range(4)
        ]
        write_sessions(self.root, old_rows)
        rec = improve.apply(self.root, base_candidate(files=[]), now=T0)
        pack = metrics.context_pack(self.root)
        expected_line = (
            "- {} [applied] 补充构建规则 | metric=error_rate | "
            "未到期（还需 4 条会话，阈值 4）".format(rec["id"])
        )
        self.assertIn(expected_line, pack)
        self.assertNotIn("已到期", pack)


class VerifyTests(TempProjectCase):
    def _seed(self, post_count: int, post_errors: int = 1):
        write_config(self.root, verify_after=4)
        pre = [
            make_session(
                "2026-12-30T09:00:00",
                tool_calls=10,
                errors=4,
                sid="pre1",
            )
        ]
        write_sessions(self.root, pre)
        cand = base_candidate(
            files=[],
            metric="error_rate",
            direction="lower",
            severity="P1",
            evidence=["pre1 构建失败 4 次"],
        )
        rec = improve.apply(self.root, cand, now=T0)
        self.assertAlmostEqual(rec["baseline"]["error_rate"], 0.4)
        post = [
            make_session(
                "2026-12-30T13:{:02d}:00".format(5 + i * 5),
                tool_calls=10,
                errors=post_errors,
                sid="post{}".format(i + 1),
            )
            for i in range(post_count)
        ]
        write_sessions(self.root, pre + post)
        return rec

    def test_verify_effective_when_metric_improves(self) -> None:
        rec = self._seed(4, post_errors=1)
        verified = improve.verify(self.root, rec["id"], now=T_VERIFY)

        self.assertEqual(verified["id"], rec["id"])
        self.assertEqual(verified["status"], "verified-effective")
        self.assertEqual(verified["verdict"], "verified-effective")
        self.assertEqual(verified["confidence"], "high")
        self.assertEqual(verified["n_sessions"], 4)
        self.assertGreater(verified["value"], 0)
        for key in (
            "benefit",
            "cost",
            "value",
            "confidence",
            "verdict",
            "occ",
            "improvement_ratio",
            "n_sessions",
        ):
            self.assertIn(key, verified)
        self.assertAlmostEqual(verified["improvement_ratio"], 0.6)
        self.assertEqual(verified["verified_at"], "2026-12-30T18:00:00")
        # 保留原记录字段
        self.assertEqual(verified["metric"], "error_rate")
        self.assertEqual(verified["direction"], "lower")
        self.assertEqual(verified["applied_at"], "2026-12-30T12:00:00")
        self.assertEqual(verified["baseline"], rec["baseline"])
        self.assertEqual(verified["evidence"], rec["evidence"])
        # 只追加不改写
        rows = read_improvements(self.root)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["status"], "applied")
        self.assertEqual(rows[-1], verified)
        latest = metrics.latest_improvements(self.root)
        self.assertEqual(latest[0]["status"], "verified-effective")

    def test_verify_provisional_low_confidence(self) -> None:
        rec = self._seed(2, post_errors=1)
        verified = improve.verify(self.root, rec["id"], now=T_VERIFY)
        self.assertEqual(verified["confidence"], "low")
        self.assertEqual(verified["verdict"], "provisional")
        self.assertEqual(verified["status"], "provisional")
        self.assertEqual(verified["n_sessions"], 2)
        self.assertGreater(verified["value"], 0)

    def test_verify_no_data_when_too_few_sessions(self) -> None:
        rec = self._seed(1, post_errors=1)
        verified = improve.verify(self.root, rec["id"], now=T_VERIFY)
        self.assertEqual(verified["confidence"], "none")
        self.assertEqual(verified["verdict"], "no-data")
        self.assertEqual(verified["status"], "no-data")
        self.assertEqual(verified["n_sessions"], 1)
        self.assertEqual(verified["value"], 0.0)

    def test_verify_ineffective_when_metric_worsens(self) -> None:
        rec = self._seed(4, post_errors=9)
        verified = improve.verify(self.root, rec["id"], now=T_VERIFY)
        self.assertLess(verified["improvement_ratio"], 0)
        self.assertEqual(verified["verdict"], "verified-ineffective")
        self.assertEqual(verified["status"], "verified-ineffective")
        self.assertLessEqual(verified["value"], 0)

    def test_verify_unknown_id_raises(self) -> None:
        write_config(self.root)
        with self.assertRaises(ValueError):
            improve.verify(self.root, "imp-nope", now=T_VERIFY)


class RevertTests(TempProjectCase):
    def _apply_with_edits(self, now=None):
        write_config(self.root)
        write_text(self.root / "rules" / "build.md", "old rule\n")
        cand = base_candidate(
            files=["rules/build.md"],
            edits=[
                {"path": "rules/build.md", "content": "new rule\n"},
                {"path": "skills/new.md", "content": "created by apply\n"},
            ],
        )
        return improve.apply(self.root, cand, now=now or T0)

    def test_revert_restores_files(self) -> None:
        rec = self._apply_with_edits()
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "new rule\n",
        )
        self.assertTrue((self.root / "skills" / "new.md").is_file())

        res = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertTrue(res["reverted"])
        self.assertFalse(res["refused"])
        self.assertEqual(res["drift"], [])
        self.assertEqual(
            res["files"], ["rules/build.md", "skills/new.md"]
        )
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "old rule\n",
        )
        self.assertFalse((self.root / "skills" / "new.md").exists())
        # 快照保留作审计
        self.assertTrue(
            (self.snapshot_dir(rec["id"]) / "manifest.json").is_file()
        )
        rows = read_improvements(self.root)
        self.assertEqual(len(rows), 2)
        last = rows[-1]
        self.assertEqual(last["id"], rec["id"])
        self.assertEqual(last["status"], "reverted")
        self.assertEqual(last["prev_status"], "applied")
        self.assertFalse(last["force"])
        self.assertEqual(last["reason"], "user/revert")
        self.assertEqual(last["ts"], "2026-12-30T18:00:00")

        # 已回滚再次调用为 no-op
        again = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertFalse(again["reverted"])
        self.assertTrue(again.get("already_reverted"))
        self.assertEqual(len(read_improvements(self.root)), 2)

    def test_revert_refuses_on_drift_then_force(self) -> None:
        rec = self._apply_with_edits()
        drifted = "human later edit\n"
        write_text(self.root / "rules" / "build.md", drifted)
        rows_before = len(read_improvements(self.root))

        refused = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertFalse(refused["reverted"])
        self.assertTrue(refused["refused"])
        self.assertEqual(len(refused["drift"]), 1)
        entry = refused["drift"][0]
        self.assertEqual(entry["path"], "rules/build.md")
        self.assertEqual(
            entry["expected"], sha256_bytes("new rule\n".encode("utf-8"))
        )
        self.assertEqual(entry["current"], sha256_bytes(drifted.encode("utf-8")))
        self.assertIn("diff", entry)
        self.assertLessEqual(len(entry["diff"]), 200)
        self.assertIn("build.md", refused["diff_summary"])
        # 未修改任何文件，也未追加记录
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            drifted,
        )
        self.assertTrue((self.root / "skills" / "new.md").is_file())
        self.assertEqual(len(read_improvements(self.root)), rows_before)

        forced = improve.revert(self.root, rec["id"], force=True, now=T_VERIFY)
        self.assertTrue(forced["reverted"])
        self.assertFalse(forced["refused"])
        self.assertEqual(len(forced["drift"]), 1)
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "old rule\n",
        )
        self.assertFalse((self.root / "skills" / "new.md").exists())
        rows = read_improvements(self.root)
        self.assertEqual(len(rows), rows_before + 1)
        last = rows[-1]
        self.assertEqual(last["status"], "reverted")
        self.assertTrue(last["force"])
        self.assertEqual(last["prev_status"], "applied")

    def test_revert_detects_drift_when_file_created_after_snapshot_only(
        self,
    ) -> None:
        write_config(self.root)
        rec = improve.apply(
            self.root, base_candidate(files=["ghost.md"]), now=T0
        )
        write_text(self.root / "ghost.md", "unexpected\n")
        refused = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertTrue(refused["refused"])
        self.assertEqual(len(refused["drift"]), 1)
        self.assertIsNone(refused["drift"][0]["expected"])
        self.assertEqual(
            refused["drift"][0]["current"],
            sha256_bytes("unexpected\n".encode("utf-8")),
        )
        forced = improve.revert(
            self.root, rec["id"], force=True, now=T_VERIFY
        )
        self.assertTrue(forced["reverted"])
        self.assertFalse((self.root / "ghost.md").exists())

    def test_revert_missing_snapshot_raises(self) -> None:
        rec = self._apply_with_edits()
        shutil.rmtree(self.snapshot_dir(rec["id"]))
        with self.assertRaises(ValueError):
            improve.revert(self.root, rec["id"], now=T_VERIFY)

    def test_revert_after_verify_uses_latest_status_as_prev(self) -> None:
        write_config(self.root, verify_after=4)
        write_text(self.root / "rules" / "build.md", "old\n")
        rec = improve.apply(
            self.root,
            base_candidate(
                edits=[{"path": "rules/build.md", "content": "new\n"}]
            ),
            now=T0,
        )
        improve.verify(self.root, rec["id"], now=T_VERIFY)
        res = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertTrue(res["reverted"])
        last = read_improvements(self.root)[-1]
        self.assertEqual(last["status"], "reverted")
        self.assertEqual(last["prev_status"], "no-data")

    def test_revert_refuses_when_applied_file_replaced_by_dir(self) -> None:
        rec = self._apply_with_edits()
        created = self.root / "skills" / "new.md"
        created.unlink()
        created.mkdir()
        rows_before = len(read_improvements(self.root))

        refused = improve.revert(self.root, rec["id"], now=T_VERIFY)
        self.assertFalse(refused["reverted"])
        self.assertTrue(refused["refused"])
        self.assertEqual(len(refused["drift"]), 1)
        entry = refused["drift"][0]
        self.assertEqual(entry["path"], "skills/new.md")
        self.assertIsNone(entry["current"])
        self.assertIn("reason", entry)
        self.assertIn("不是普通文件", entry["reason"])
        # 未改动其他文件，也未追加记录
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "new rule\n",
        )
        self.assertTrue(created.is_dir())
        self.assertEqual(len(read_improvements(self.root)), rows_before)

        # force 也不能用目录覆盖，返回干净 ValueError 而非 traceback
        with self.assertRaises(ValueError):
            improve.revert(self.root, rec["id"], force=True, now=T_VERIFY)
        self.assertTrue(created.is_dir())
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"),
            "new rule\n",
        )
        self.assertEqual(len(read_improvements(self.root)), rows_before)

    def test_revert_all_catches_oserror(self) -> None:
        write_config(self.root)
        write_text(self.root / "a.txt", "a\n")
        write_text(self.root / "b.txt", "b\n")
        r1 = improve.apply(
            self.root,
            base_candidate(edits=[{"path": "a.txt", "content": "a2\n"}]),
            now=T0,
        )
        r2 = improve.apply(
            self.root,
            base_candidate(edits=[{"path": "b.txt", "content": "b2\n"}]),
            now=T0,
        )
        real_revert = improve.revert

        def flaky(root, imp_id, force=False, now=None):
            if imp_id == r1["id"]:
                raise OSError("disk full")
            return real_revert(root, imp_id, force=force, now=now)

        with mock.patch.object(improve, "revert", side_effect=flaky):
            reverted = improve.revert_all(self.root, now=T_VERIFY)
        self.assertEqual(reverted, [r2["id"]])
        self.assertEqual(
            (self.root / "b.txt").read_text(encoding="utf-8"), "b\n"
        )

    def test_revert_all_returns_reverted_ids(self) -> None:
        write_config(self.root)
        write_text(self.root / "a.txt", "a\n")
        write_text(self.root / "b.txt", "b\n")
        r1 = improve.apply(
            self.root,
            base_candidate(edits=[{"path": "a.txt", "content": "a2\n"}]),
            now=T0,
        )
        r2 = improve.apply(
            self.root,
            base_candidate(edits=[{"path": "b.txt", "content": "b2\n"}]),
            now=T0,
        )
        reverted = improve.revert_all(self.root, now=T_VERIFY)
        self.assertEqual(sorted(reverted), sorted([r1["id"], r2["id"]]))
        self.assertEqual(
            (self.root / "a.txt").read_text(encoding="utf-8"), "a\n"
        )
        self.assertEqual(
            (self.root / "b.txt").read_text(encoding="utf-8"), "b\n"
        )


class CliTests(TempProjectCase):
    def test_cli_apply_verify_revert_json(self) -> None:
        write_config(self.root, verify_after=4)
        write_text(self.root / "rules" / "build.md", "old\n")
        pre = [make_session("2026-12-30T09:00:00", tool_calls=10, errors=4)]
        write_sessions(self.root, pre)
        cand = base_candidate(
            edits=[{"path": "rules/build.md", "content": "new\n"}]
        )
        cand_path = write_text(
            self.root / "cand.json", json.dumps(cand, ensure_ascii=False)
        )

        rc, out, err = run_cli(
            ["apply", "--candidate", str(cand_path), "--json", "--root", str(self.root)],
            cwd=self.root,
        )
        self.assertEqual(rc, 0, err)
        applied = json.loads(out)
        imp_id = applied["id"]
        self.assertEqual(applied["status"], "applied")
        self.assertTrue(self.snapshot_dir(imp_id).is_dir())
        self.assertTrue(self.patch_file(imp_id).is_file())

        post = [
            make_session(
                "2026-12-30T13:{:02d}:00".format(5 + i * 5),
                tool_calls=10,
                errors=1,
                sid="post{}".format(i + 1),
            )
            for i in range(4)
        ]
        write_sessions(self.root, pre + post)
        # 用固定 applied_at 才能确定性判定，CLI apply 用系统时间，这里仅检查结构
        rc, out, err = run_cli(
            ["verify", imp_id, "--json", "--root", str(self.root)],
            cwd=self.root,
        )
        self.assertEqual(rc, 0, err)
        verified = json.loads(out)
        self.assertEqual(verified["id"], imp_id)
        self.assertIn(
            verified["status"],
            ("verified-effective", "provisional", "no-data", "verified-ineffective"),
        )
        for key in ("benefit", "cost", "value", "confidence", "verdict"):
            self.assertIn(key, verified)

        rc, out, err = run_cli(
            ["revert", imp_id, "--json", "--root", str(self.root)],
            cwd=self.root,
        )
        self.assertEqual(rc, 0, err)
        reverted = json.loads(out)
        self.assertTrue(reverted["reverted"])
        self.assertEqual(
            (self.root / "rules" / "build.md").read_text(encoding="utf-8"), "old\n"
        )

    def test_cli_human_output_and_drift_exit_code(self) -> None:
        write_config(self.root)
        write_text(self.root / "notes.txt", "v1\n")
        cand = base_candidate(
            edits=[{"path": "notes.txt", "content": "v2\n"}]
        )
        cand_path = write_text(
            self.root / "cand2.json", json.dumps(cand, ensure_ascii=False)
        )
        rc, out, err = run_cli(
            ["apply", "--candidate", str(cand_path), "--root", str(self.root)],
            cwd=self.root,
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("已应用改进", out)
        imp_id = improve.metrics.latest_improvements(self.root)[0]["id"]

        write_text(self.root / "notes.txt", "drifted\n")
        rc, out, err = run_cli(
            ["revert", imp_id, "--root", str(self.root)], cwd=self.root
        )
        self.assertEqual(rc, 1)
        self.assertIn("漂移", out)
        self.assertEqual(
            (self.root / "notes.txt").read_text(encoding="utf-8"), "drifted\n"
        )
        rc, out, err = run_cli(
            ["revert", imp_id, "--force", "--root", str(self.root)],
            cwd=self.root,
        )
        self.assertEqual(rc, 0, err)
        self.assertIn("已回滚", out)
        self.assertEqual(
            (self.root / "notes.txt").read_text(encoding="utf-8"), "v1\n"
        )

    def test_cli_apply_candidate_from_stdin(self) -> None:
        write_config(self.root)
        cand = base_candidate(files=[])
        proc = subprocess.run(
            [
                sys.executable,
                str(AHAC_PY),
                "apply",
                "--candidate",
                "-",
                "--json",
                "--root",
                str(self.root),
            ],
            cwd=str(self.root),
            input=json.dumps(cand, ensure_ascii=False),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["status"], "applied")

    def test_cli_missing_arguments_print_usage(self) -> None:
        write_config(self.root)
        for argv in (["apply"], ["verify"], ["revert"]):
            rc, out, err = run_cli(argv + ["--root", str(self.root)], cwd=self.root)
            self.assertEqual(rc, 0, err)
            self.assertIn("ahac", out)


if __name__ == "__main__":
    unittest.main()
