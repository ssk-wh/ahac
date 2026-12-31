"""Task 8 测试：度量指标、context 回顾上下文包与 status 摘要。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import experience, ledger, metrics, observe  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, 0)
SESS_A = "sessAAAA1111"
SESS_B = "sessBBBB2222"
SESS_C = "sessCCCC3333"
CLAUDE_TEXT = "# 测试项目\n常驻指令字符。\n"
DETAIL_SENTINEL = "DETAIL_BODY_SENTINEL_98765"


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def session_line(
    session_id: str,
    ts: str,
    tool_calls: int = 0,
    error_count: int = 0,
    fingerprints: list | None = None,
    commands: list | None = None,
    edited_files: list | None = None,
    user_corrections: int = 0,
    assistant_turns: int = 0,
    turn: int = 1,
) -> dict:
    return {
        "v": 1,
        "ts": ts,
        "event": "stop",
        "session_id": session_id,
        "turn": turn,
        "duration_s": 10,
        "tools": {},
        "tool_calls": tool_calls,
        "errors": {"count": error_count, "fingerprints": list(fingerprints or [])},
        "commands": list(commands or []),
        "edited_files": list(edited_files or []),
        "user_corrections": user_corrections,
        "assistant_turns": assistant_turns,
        "branch": "master",
        "head": "abc1234",
        "transcript": "",
    }


def synthetic_rows() -> list:
    """3 个会话、5 条 ledger 记录：E1 跨 2 个会话重复，git status 跨 2 个会话重复。"""
    return [
        session_line(
            SESS_A,
            "2026-12-30T10:00:00+08:00",
            tool_calls=4,
            error_count=1,
            fingerprints=["E1"],
            commands=["git status", "pytest"],
            edited_files=["a.py", "b.py"],
            user_corrections=0,
            assistant_turns=2,
            turn=1,
        ),
        session_line(
            SESS_A,
            "2026-12-30T10:05:00+08:00",
            tool_calls=2,
            error_count=1,
            fingerprints=["E1", "E2"],
            commands=["pytest"],
            edited_files=["b.py", "c.py"],
            user_corrections=1,
            assistant_turns=1,
            turn=2,
        ),
        session_line(
            SESS_B,
            "2026-12-30T11:00:00+08:00",
            tool_calls=4,
            error_count=0,
            fingerprints=[],
            commands=["git status"],
            edited_files=["a.py"],
            user_corrections=0,
            assistant_turns=2,
        ),
        session_line(
            SESS_C,
            "2026-12-30T12:00:00+08:00",
            tool_calls=2,
            error_count=1,
            fingerprints=["E1"],
            commands=["make test"],
            edited_files=[],
            user_corrections=0,
            assistant_turns=1,
        ),
    ]


def write_sessions(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "sessions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_config(root: Path, observe_enabled: bool = True, **thresholds) -> None:
    cfg = {
        "v": 1,
        "observe": {"enabled": observe_enabled},
        "reminders": {"enabled": False},
        "thresholds": {
            "evolve_every_sessions": 8,
            "verify_after_sessions": 4,
        },
    }
    cfg["thresholds"].update(thresholds)
    write_text(
        root / ".harness" / "config.json",
        json.dumps(cfg, ensure_ascii=False, indent=2),
    )


def write_state(root: Path, **overrides) -> None:
    state = {
        "v": 1,
        "iteration": 0,
        "last_evolve": None,
        "sessions_since_evolve": 0,
        "sessions": {},
    }
    state.update(overrides)
    write_text(
        root / ".harness" / "state.json",
        json.dumps(state, ensure_ascii=False, indent=2),
    )


def write_improvements(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "improvements.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def seed_context_project(root: Path) -> None:
    """构造含 goal / 会话 / 改进 / 经验 / 观察的完整 .harness。"""
    write_config(root)
    write_state(
        root,
        iteration=2,
        last_evolve="2026-12-30T12:00:00+08:00",
        sessions_since_evolve=3,
    )
    write_text(
        root / "CLAUDE.md",
        CLAUDE_TEXT,
    )
    write_text(
        root / ".harness" / "goal.md",
        "# 工作目标（ahac goal）\n\n"
        "> 项目：demo\n\n"
        "## 工作目标\n"
        "交付 X 功能，减少重复踩坑。\n\n"
        "## 非目标 / 红线\n"
        "不修改与目标无关的产品代码。\n",
    )
    write_sessions(root, synthetic_rows())
    write_improvements(
        root,
        [
            {
                "id": "imp-1",
                "title": "补充构建规则",
                "summary": "构建前置检查",
                "status": "applied",
                "metric": "error_rate",
                "applied_sessions": 0,
                "applied_at": "2026-12-30T09:00:00+08:00",
            },
            {
                "id": "imp-2",
                "title": "旧改进",
                "status": "verified-effective",
                "metric": "retry_rate",
            },
        ],
    )
    write_text(
        root / ".harness" / "ledger" / "observations.md",
        "# 摩擦观察（ahac observations）\n\n"
        "- 格式：`- YYYY-MM-DD HH:MM:SS <观察内容>（来源：agent/用户）`\n"
        "- 2026-12-30 12:30:00 观察条目OBS_123（来源：agent）\n",
    )
    experience.add(
        root,
        "build-timeout",
        "构建超时",
        "## 现象\n{} 正文不应进入上下文包\n".format(DETAIL_SENTINEL),
        "索引摘要行XYZ",
        now=T0,
    )
    experience.add(
        root,
        "git-push-reject",
        "推送被拒",
        "## 现象\nhook declined",
        "索引摘要行SECOND",
        now=T0,
    )


class MetricsComputeTest(unittest.TestCase):
    def test_metrics_values_from_synthetic_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_text(root / "CLAUDE.md", CLAUDE_TEXT)
            rows = synthetic_rows()
            write_sessions(root, rows)

            res = metrics.compute(root)

            # 聚合：4 条记录 -> 3 个会话
            self.assertEqual(res["n_sessions"], 3)
            self.assertEqual(res["always_context_chars"], len(CLAUDE_TEXT))
            self.assertIsNone(res["plan_stall_days"])

            raw = res["raw"]
            self.assertEqual(raw["n_sessions"], 3)
            self.assertEqual(raw["tool_calls_total"], 12)
            self.assertEqual(raw["errors_total"], 3)
            self.assertEqual(raw["commands_total"], 5)
            self.assertEqual(raw["retry_extra"], 1)
            self.assertEqual(raw["user_corrections_total"], 1)
            self.assertEqual(raw["assistant_turns_total"], 6)
            self.assertEqual(raw["edited_files_total"], 4)

            # errors_total / tool_calls_total = 3 / 12
            self.assertAlmostEqual(res["error_rate"], 0.25, places=6)
            # retry_extra / commands_total = 1 / 5
            self.assertAlmostEqual(res["retry_rate"], 0.2, places=6)
            # E1 出现在 SESS_A 与 SESS_C（SESS_A 两行只算一个会话）
            self.assertEqual(res["repeat_error_sessions"], 1)
            self.assertEqual(raw["error_fingerprint_sessions"], {"E1": 2, "E2": 1})
            # 用户纠正 / assistant 回合 = 1 / 6
            self.assertAlmostEqual(res["user_correction_rate"], 1.0 / 6.0, places=6)
            # 每会话去重编辑文件：A=3, B=1, C=0 -> 4 / 3
            self.assertAlmostEqual(res["rework_files_per_task"], 4.0 / 3.0, places=6)
            # 仅 git status 出现在 >=2 个会话
            self.assertEqual(res["manual_step_repeat"], 1)
            self.assertEqual(raw["manual_repeat_fingerprints"], ["git status"])

            health = res["evolve_health"]
            self.assertEqual(health["applied"], 0)
            self.assertEqual(health["verified-effective"], 0)
            self.assertEqual(health["reverted"], 0)
            self.assertAlmostEqual(health["effective_rate"], 0.0, places=6)

            # 也可直接传入 sessions 列表（不读文件）
            res2 = metrics.compute(root, sessions=rows)
            self.assertEqual(res2["n_sessions"], 3)
            self.assertAlmostEqual(res2["error_rate"], 0.25, places=6)

    def test_metrics_empty_ledger_zeros(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            res = metrics.compute(root)
            self.assertEqual(res["n_sessions"], 0)
            self.assertEqual(res["always_context_chars"], 0)
            self.assertEqual(res["error_rate"], 0.0)
            self.assertEqual(res["retry_rate"], 0.0)
            self.assertEqual(res["repeat_error_sessions"], 0)
            self.assertEqual(res["user_correction_rate"], 0.0)
            self.assertEqual(res["rework_files_per_task"], 0.0)
            self.assertEqual(res["manual_step_repeat"], 0)
            self.assertIsNone(res["plan_stall_days"])
            health = res["evolve_health"]
            self.assertEqual(health["applied"], 0)
            self.assertEqual(health["verified-effective"], 0)
            self.assertEqual(health["provisional"], 0)
            self.assertEqual(health["verified-ineffective"], 0)
            self.assertEqual(health["reverted"], 0)
            self.assertEqual(health["no-data"], 0)
            self.assertEqual(health["effective_rate"], 0.0)
            self.assertEqual(res["raw"]["error_fingerprint_sessions"], {})
            self.assertEqual(res["raw"]["manual_repeat_fingerprints"], [])
            # 显式空 sessions 同样不崩
            res2 = metrics.compute(root, sessions=[])
            self.assertEqual(res2["n_sessions"], 0)

    def test_metrics_plan_stall_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            plans = root / "plans"
            old = write_text(
                plans / "20261201-old.md",
                "---\ntitle: 旧待办\nstatus: in_progress\n---\n\n# 旧待办\n",
            )
            mid = write_text(
                plans / "20261202-mid.md",
                "---\ntitle: 中待办\nstatus: in_progress\n---\n\n# 中待办\n",
            )
            done = write_text(
                plans / "20261203-done.md",
                "---\ntitle: 已完成\nstatus: completed\n---\n\n# 已完成\n",
            )
            now = time.time()
            os.utime(str(old), (now - (12 * 86400 + 7200), now - (12 * 86400 + 7200)))
            os.utime(str(mid), (now - (8 * 86400 + 7200), now - (8 * 86400 + 7200)))
            os.utime(str(done), (now - 20 * 86400, now - 20 * 86400))

            res = metrics.compute(root)

            stall = res["plan_stall_days"]
            self.assertIsNotNone(stall)
            self.assertEqual(stall["p50"], 10)
            self.assertEqual(stall["max"], 12)
            self.assertEqual(
                [item["path"] for item in res["raw"]["plan_stalled"]],
                ["plans/20261201-old.md", "plans/20261202-mid.md"],
            )

    def test_evolve_health_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_improvements(
                root,
                [
                    {"id": "imp1", "status": "applied"},
                    {"id": "imp2", "status": "verified-effective"},
                    {"id": "imp3", "status": "provisional"},
                    {"id": "imp4", "status": "verified-ineffective"},
                    {"id": "imp5", "status": "reverted"},
                    {"id": "imp6", "status": "no-data"},
                    # 同 id 后写覆盖前写：imp1 最终为 verified-effective
                    {"id": "imp1", "status": "verified-effective"},
                ],
            )
            res = metrics.compute(root)
            health = res["evolve_health"]
            self.assertEqual(health["applied"], 0)
            self.assertEqual(health["verified-effective"], 2)
            self.assertEqual(health["provisional"], 1)
            self.assertEqual(health["verified-ineffective"], 1)
            self.assertEqual(health["reverted"], 1)
            self.assertEqual(health["no-data"], 1)
            # 只按已定论结果计分母：2 / (2 有效 + 1 无效 + 1 回滚) = 0.5
            # applied / provisional / no-data 未验证，不计入分母
            self.assertAlmostEqual(health["effective_rate"], 0.5, places=6)

    def test_evolve_health_effective_rate_only_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_improvements(
                root,
                [
                    {"id": "e1", "status": "verified-effective"},
                    {"id": "i1", "status": "verified-ineffective"},
                    {"id": "r1", "status": "reverted"},
                    # 以下未定论项不得进入分母
                    {"id": "a1", "status": "applied"},
                    {"id": "p1", "status": "provisional"},
                    {"id": "n1", "status": "no-data"},
                ],
            )
            health = metrics.compute(root)["evolve_health"]
            self.assertEqual(health["verified-effective"], 1)
            self.assertEqual(health["verified-ineffective"], 1)
            self.assertEqual(health["reverted"], 1)
            # 1 / (1 + 1 + 1) = 1/3
            self.assertAlmostEqual(health["effective_rate"], 1.0 / 3.0, places=6)


class ContextPackTest(unittest.TestCase):
    def test_context_pack_contains_goal_and_index_no_detail_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed_context_project(root)

            pack = metrics.context_pack(root)

            # 1) goal 摘要
            self.assertIn("工作目标", pack)
            self.assertIn("交付 X 功能", pack)
            self.assertIn("不修改与目标无关的产品代码", pack)
            # 2) 最近会话摘要（短 session_id）
            self.assertIn("sessAAAA", pack)
            self.assertIn("sessBBBB", pack)
            self.assertIn("sessCCCC", pack)
            self.assertIn("tool_calls=6", pack)  # SESS_A 两行聚合 4+2
            self.assertIn("errors=2", pack)  # SESS_A 两行聚合 1+1
            # 3) 待验证改进：断言实际条目行（含状态与到期文本）
            self.assertIn("待验证", pack)
            self.assertIn(
                "- imp-1 [applied] 补充构建规则 | metric=error_rate | "
                "未到期（还需 1 条会话，阈值 4）",
                pack,
            )
            # 已定论项不进入待验证列表
            self.assertNotIn("imp-2 [verified-effective]", pack)
            # 4) 摩擦 Top
            self.assertIn("E1", pack)
            self.assertIn("git status", pack)
            self.assertIn("pytest", pack)
            # 5) 指标快照
            self.assertIn("n_sessions=3", pack)
            self.assertIn("error_rate=0.2500", pack)
            self.assertIn("retry_rate=0.2000", pack)
            # 6) 经验索引摘要行存在、单篇正文不得出现
            self.assertIn("build-timeout", pack)
            self.assertIn("索引摘要行XYZ", pack)
            self.assertIn("索引摘要行SECOND", pack)
            self.assertNotIn(DETAIL_SENTINEL, pack)
            # 7) observations 末尾
            self.assertIn("OBS_123", pack)

            # 最近 N 条限制：n=1 只展示最新会话 SESS_C
            pack1 = metrics.context_pack(root, n=1)
            self.assertIn("sessCCCC", pack1)
            self.assertNotIn("sessAAAA", pack1)
            self.assertNotIn("sessBBBB", pack1)

    def test_context_pack_includes_three_level_order_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed_context_project(root)
            pack = metrics.context_pack(root)
            self.assertIn("先看高权重", pack)
            self.assertIn("lookup", pack)
            self.assertIn("仍无解", pack)
            self.assertIn("再次沉淀", pack)

    def test_context_pack_empty_harness_no_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            pack = metrics.context_pack(root)
            self.assertIn("goal", pack)
            self.assertIn("暂无", pack)
            # n=0 不展示任何会话
            pack0 = metrics.context_pack(root, n=0)
            self.assertIn("最近 0 条会话摘要", pack0)
            self.assertIn("暂无会话记录", pack0)

    def test_context_pack_index_and_observations_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            for idx in range(12):
                slug = "exp{:02d}".format(idx)
                experience.add(
                    root,
                    slug,
                    "主题-" + slug,
                    "## 现象\n正文-{}".format(slug),
                    "摘要行-" + slug,
                    now=T0,
                )
            obs_lines = ["- 2026-12-30 12:00:00 OBS_LINE_{:02d}".format(i) for i in range(15)]
            write_text(
                root / ".harness" / "ledger" / "observations.md",
                "# 摩擦观察\n\n" + "\n".join(obs_lines) + "\n",
            )

            pack = metrics.context_pack(root)

            # INDEX 只取前 10 行（按 slug 排序：exp00..exp09）
            self.assertIn("摘要行-exp00", pack)
            self.assertIn("摘要行-exp09", pack)
            self.assertNotIn("摘要行-exp10", pack)
            self.assertNotIn("摘要行-exp11", pack)
            # 单篇正文均不进入上下文包
            self.assertNotIn("正文-exp00", pack)
            # observations 只取末尾 10 行
            self.assertIn("OBS_LINE_14", pack)
            self.assertIn("OBS_LINE_05", pack)
            self.assertNotIn("OBS_LINE_04", pack)
            self.assertNotIn("OBS_LINE_00", pack)


class TimestampComparisonTest(unittest.TestCase):
    def test_parse_ts_epoch_formats(self):
        # 同一时刻的不同书写形式解析为相同 epoch
        base = metrics._parse_ts_epoch("2026-12-30T08:00:00+08:00")
        self.assertIsNotNone(base)
        self.assertAlmostEqual(base, metrics._parse_ts_epoch("2026-12-30 08:00:00+08:00"), places=6)
        self.assertAlmostEqual(base, metrics._parse_ts_epoch("2026-12-30T00:00:00Z"), places=6)
        self.assertAlmostEqual(base, metrics._parse_ts_epoch("2026-12-30T00:00:00z"), places=6)
        self.assertAlmostEqual(
            base, metrics._parse_ts_epoch("2026-12-30T08:00:00.000+08:00"), places=6
        )
        # 小数秒 1 位 / 3 位 / 6 位
        frac = metrics._parse_ts_epoch("2026-12-30T08:00:00.5+08:00")
        self.assertAlmostEqual(frac, base + 0.5, places=6)
        # 无时区的空格格式（按本地时区）与日期格式均可解析
        self.assertIsNotNone(metrics._parse_ts_epoch("2026-12-30 09:00:00"))
        self.assertIsNotNone(metrics._parse_ts_epoch("2026-12-30"))
        # 非法输入返回 None
        self.assertIsNone(metrics._parse_ts_epoch(""))
        self.assertIsNone(metrics._parse_ts_epoch("not-a-time"))
        self.assertIsNone(metrics._parse_ts_epoch(None))
        self.assertIsNone(metrics._parse_ts_epoch(True))

    def test_context_pack_due_overdue_via_applied_at_mixed_formats(self):
        """applied_at 回退路径：按解析后的 epoch 比较（不按字符串字典序）。

        旧实现按字符串比较时，空格分隔的 ``... 09:00:00+08:00`` 小于 ``...T08:00:00+08:00``
        （' ' < 'T'），会漏算而误判未到期。
        """
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root, verify_after_sessions=3)
            write_sessions(
                root,
                [
                    session_line(SESS_B, "2026-12-30 07:30:00+08:00", tool_calls=1),
                    session_line(SESS_A, "2026-12-30 09:00:00+08:00", tool_calls=1),
                    session_line(SESS_B, "2026-12-30T01:30:00Z", tool_calls=1),
                    session_line(SESS_C, "2026-12-30T10:00:00.5+08:00", tool_calls=1),
                ],
            )
            write_improvements(
                root,
                [
                    {
                        "id": "imp-at",
                        "title": "按时间判定到期",
                        "status": "applied",
                        "metric": "error_rate",
                        "applied_at": "2026-12-30T08:00:00+08:00",
                    },
                    {
                        "id": "imp-bad",
                        "title": "时间不可解析",
                        "status": "applied",
                        "metric": "retry_rate",
                        "applied_at": "unknown-time",
                    },
                ],
            )
            pack = metrics.context_pack(root)
            self.assertIn(
                "- imp-at [applied] 按时间判定到期 | metric=error_rate | "
                "已到期（已过 3 条会话，阈值 3）",
                pack,
            )
            # applied_at 不可解析 -> 回退「待下次 evolve 验证」
            self.assertIn(
                "- imp-bad [applied] 时间不可解析 | metric=retry_rate | "
                "待下次 evolve 验证（阈值 3 条会话）",
                pack,
            )

    def test_recent_sessions_ordering_uses_parsed_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 09:00(空格) 晚于 08:00(T)；字符串比较会误把 T 格式的 08:00 排前
            write_sessions(
                root,
                [
                    session_line("sessT008", "2026-12-30T08:00:00+08:00", tool_calls=1),
                    session_line("sessS009", "2026-12-30 09:00:00+08:00", tool_calls=1),
                ],
            )
            pack1 = metrics.context_pack(root, n=1)
            self.assertIn("sessS009", pack1)
            self.assertNotIn("sessT008", pack1)

    def test_compute_honors_now_datetime_for_plan_stall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            plan = write_text(
                root / "plans" / "20261201-stalled.md",
                "---\ntitle: 停滞待办\nstatus: in_progress\n---\n\n# 停滞待办\n",
            )
            base = time.time()
            mtime = base - (10 * 86400 + 3600)
            os.utime(str(plan), (mtime, mtime))
            res = metrics.compute(root, now=datetime.fromtimestamp(base))
            self.assertEqual(res["plan_stall_days"], {"p50": 10, "max": 10})
            # 以更早的 now 计算：未满 STALL_DAYS 阈值 -> None
            res_early = metrics.compute(root, now=datetime.fromtimestamp(base - 5 * 86400))
            self.assertIsNone(res_early["plan_stall_days"])
            # epoch 秒直接传入等价
            res_epoch = metrics.compute(root, now=base)
            self.assertEqual(res_epoch["plan_stall_days"], {"p50": 10, "max": 10})


class StatusLineTest(unittest.TestCase):
    def test_status_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root, observe_enabled=True)
            write_state(
                root,
                iteration=3,
                last_evolve="2026-12-30 12:00:00",
            )
            write_improvements(
                root,
                [
                    {"id": "i1", "status": "applied"},
                    {"id": "i2", "status": "provisional"},
                    {"id": "i3", "status": "no-data"},
                    {"id": "i4", "status": "verified-effective"},
                    {"id": "i5", "status": "reverted"},
                ],
            )
            line = metrics.status_line(root)
            self.assertNotIn("\n", line)
            self.assertIn("迭代代数 3", line)
            self.assertIn("待验证改进 3", line)
            self.assertIn("2026-12-30 12:00:00", line)
            self.assertIn("hook 生效", line)

            # generation 键回退（state 缺 iteration）；hook 关闭；从未 evolve
            write_config(root, observe_enabled=False)
            write_text(
                root / ".harness" / "state.json",
                json.dumps(
                    {"v": 1, "generation": 4, "last_evolve": None},
                    ensure_ascii=False,
                ),
            )
            line2 = metrics.status_line(root)
            self.assertIn("迭代代数 4", line2)
            self.assertIn("hook 未启用", line2)
            self.assertIn("从未", line2)

            # 无 state / config 也不崩
            empty_root = make_project(Path(tmp) / "empty")
            line3 = metrics.status_line(empty_root)
            self.assertIn("迭代代数 0", line3)
            self.assertIn("待验证改进 0", line3)
            self.assertIn("hook 未启用", line3)


class EnhanceDisabledDefaultTest(unittest.TestCase):
    def test_enhance_disabled_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root)
            # 即使满足提醒触发条件，reminders 关闭（默认）也必须静默
            write_state(
                root,
                sessions_since_evolve=99,
                verify_due=True,
            )
            self.assertEqual(observe.session_start(root=root), "")

            # 配置里完全缺失 reminders 字段同样静默
            write_text(
                root / ".harness" / "config.json",
                json.dumps({"v": 1, "observe": {"enabled": True}}, ensure_ascii=False),
            )
            self.assertEqual(observe.session_start(root=root), "")

            # 正向对照：显式开启 reminders 后才输出 <=1 行提醒
            cfg = {
                "v": 1,
                "observe": {"enabled": True},
                "reminders": {"enabled": True},
                "thresholds": {"evolve_every_sessions": 8, "verify_after_sessions": 4},
            }
            write_text(
                root / ".harness" / "config.json",
                json.dumps(cfg, ensure_ascii=False),
            )
            text = observe.session_start(root=root)
            self.assertTrue(text)
            self.assertEqual(len(text.splitlines()), 1)


class CliMetricsContextTest(unittest.TestCase):
    def test_cli_context_and_status_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed_context_project(root)

            # context --json
            rc, out, err = run_cli(
                ["context", "--sessions", "1", "--json", "--root", str(root)],
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertIn("pack", data)
            self.assertIn("metrics", data)
            self.assertIn("sessCCCC", data["pack"])
            self.assertNotIn("sessAAAA", data["pack"])
            self.assertIn("索引摘要行XYZ", data["pack"])
            self.assertNotIn(DETAIL_SENTINEL, data["pack"])
            self.assertEqual(data["metrics"]["n_sessions"], 3)
            self.assertAlmostEqual(data["metrics"]["error_rate"], 0.25, places=6)

            # context 默认中文人类可读
            rc, out, err = run_cli(["context", "--root", str(root)], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertIn("回顾上下文包", out)
            self.assertNotIn(DETAIL_SENTINEL, out)

            # status 默认一行
            rc, out, err = run_cli(["status", "--root", str(root)], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertIn("迭代代数", out)
            self.assertEqual(len(out.strip().splitlines()), 1)

            # status --json
            rc, out, err = run_cli(["status", "--json", "--root", str(root)], cwd=root)
            self.assertEqual(rc, 0, err)
            data = json.loads(out)
            self.assertEqual(data["iteration"], 2)
            self.assertEqual(data["pending_verifications"], 1)
            self.assertEqual(data["hook_enabled"], True)
            self.assertEqual(data["last_evolve"], "2026-12-30T12:00:00+08:00")
            self.assertIn("迭代代数 2", data["line"])


if __name__ == "__main__":
    unittest.main()
