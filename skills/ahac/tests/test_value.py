"""Task 8b 测试：价值评估模块（净价值、置信度、复检、预算裁剪）。"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import experience, ledger, metrics, value  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, 0)


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def write_config(
    root: Path,
    verify_after: int = 4,
    value_cfg: dict | None = None,
    **thresholds_extra,
) -> None:
    thresholds = {
        "evolve_every_sessions": 8,
        "verify_after_sessions": verify_after,
    }
    thresholds.update(thresholds_extra)
    if value_cfg is not None:
        thresholds["value"] = value_cfg
    cfg = {
        "v": 1,
        "observe": {"enabled": True},
        "reminders": {"enabled": False},
        "thresholds": thresholds,
    }
    write_text(
        root / ".harness" / "config.json",
        json.dumps(cfg, ensure_ascii=False, indent=2),
    )


def make_sessions(n: int = 4, tool_calls: int = 10, errors: int = 1) -> list:
    rows = []
    for i in range(n):
        rows.append(
            {
                "v": 1,
                "ts": "2026-12-30T10:{:02d}:00+08:00".format(10 + i * 5),
                "event": "stop",
                "session_id": "sess{:02d}".format(i + 1),
                "turn": 1,
                "tools": {},
                "tool_calls": tool_calls,
                "errors": {"count": errors, "fingerprints": []},
                "commands": [],
                "edited_files": [],
                "user_corrections": 0,
                "assistant_turns": 0,
                "branch": "master",
                "head": "abc1234",
                "transcript": "",
            }
        )
    return rows


def write_sessions(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "sessions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_improvements(root: Path, rows: list) -> None:
    path = root / ".harness" / "ledger" / "improvements.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_improvement_rows(root: Path) -> list:
    return ledger.read_jsonl(root / ".harness" / "ledger" / "improvements.jsonl")


class TempProjectCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_project(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()


class ScoreImprovementTests(TempProjectCase):
    def test_score_improvement_effective_high_confidence(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        imp = {
            "id": "imp-1",
            "title": "降低错误率",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "applied_at": "2026-12-30T09:00:00+08:00",
            "evidence": ["ev-1"],
            "severity": "P1",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        self.assertAlmostEqual(res["improvement_ratio"], 0.75)
        self.assertEqual(res["n_sessions"], 4)
        self.assertEqual(res["severity_weight"], 2)
        self.assertEqual(res["occ"], 1)
        self.assertAlmostEqual(res["benefit"], 3.0)
        self.assertAlmostEqual(res["cost"], 0.0)
        self.assertAlmostEqual(res["value"], 3.0)
        self.assertEqual(res["context_chars_added"], 0)
        self.assertEqual(res["files_added"], 0)
        self.assertEqual(res["confidence"], "high")
        self.assertEqual(res["verdict"], "verified-effective")
        self.assertEqual(res["metric"], "error_rate")
        self.assertAlmostEqual(res["baseline_value"], 0.4)
        self.assertAlmostEqual(res["current_value"], 0.1)

    def test_low_confidence_is_provisional(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))

        # 2 条会话（< 4 阈值）→ low → provisional
        imp_two = {
            "id": "imp-two",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "applied_sessions": 2,
            "evidence": ["ev"],
            "severity": "P1",
        }
        res = value.score_improvement(self.root, imp_two, now=T0)
        self.assertEqual(res["n_sessions"], 2)
        self.assertEqual(res["confidence"], "low")
        self.assertEqual(res["verdict"], "provisional")
        self.assertGreater(res["value"], 0)

        # 4 条会话但缺证据 → low → provisional
        imp_no_ev = {
            "id": "imp-no-ev",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "applied_sessions": 4,
            "severity": "P1",
        }
        res2 = value.score_improvement(self.root, imp_no_ev, now=T0)
        self.assertEqual(res2["confidence"], "low")
        self.assertEqual(res2["verdict"], "provisional")

        # 启发式指标即使样本足够且带证据仍为 low
        imp_heur = {
            "id": "imp-heur",
            "metric": "user_correction_rate",
            "baseline": {"user_correction_rate": 0.5},
            "applied_sessions": 4,
            "evidence": ["ev"],
        }
        res3 = value.score_improvement(self.root, imp_heur, now=T0)
        self.assertEqual(res3["confidence"], "low")
        self.assertEqual(res3["verdict"], "provisional")

    def test_negative_value_ineffective(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        imp = {
            "id": "imp-neg",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.05},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P1",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        self.assertAlmostEqual(res["improvement_ratio"], -1.0)
        self.assertAlmostEqual(res["benefit"], -4.0)
        self.assertLess(res["value"], 0)
        self.assertEqual(res["confidence"], "high")
        self.assertEqual(res["verdict"], "verified-ineffective")

    def test_no_data_under_two_sessions(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        imp = {
            "id": "imp-nd",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "applied_sessions": 1,
            "evidence": ["ev"],
            "severity": "P0",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        self.assertEqual(res["n_sessions"], 1)
        self.assertEqual(res["confidence"], "none")
        self.assertEqual(res["verdict"], "no-data")
        self.assertAlmostEqual(res["value"], 0.0)

        # 缺 baseline 指标 → no-data
        imp_no_base = {
            "id": "imp-nd2",
            "metric": "error_rate",
            "baseline": {},
            "applied_sessions": 4,
            "evidence": ["ev"],
        }
        res2 = value.score_improvement(self.root, imp_no_base, now=T0)
        self.assertEqual(res2["confidence"], "none")
        self.assertEqual(res2["verdict"], "no-data")

    def test_cost_from_context_chars_and_files_high_risk(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=0))
        write_text(self.root / "CLAUDE.md", "# 测试项目\n" + "常驻指令字符。" * 20 + "\n")
        imp = {
            "id": "imp-cost",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P0",
            "occ": 3,
            "context_chars_added": 1000,
            "files_added": 4,
            "risk": "high",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        # benefit = 3 * (1 + min(3, log2(1+3)=2)) * 1.0 = 9.0
        self.assertAlmostEqual(res["benefit"], 9.0)
        # cost = 1000/500 + 4*0.25 + 0.5 = 3.5
        self.assertAlmostEqual(res["cost"], 3.5)
        self.assertEqual(res["context_chars_added"], 1000)
        self.assertEqual(res["files_added"], 4)
        self.assertAlmostEqual(res["value"], 5.5)

        # context_chars_baseline 与 files 列表回退
        cur_chars = metrics.compute(self.root, now=T0)["always_context_chars"]
        imp2 = {
            "id": "imp-cost2",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "context_chars_baseline": cur_chars - 500,
            "files": ["a.py", "b.py"],
        }
        res2 = value.score_improvement(self.root, imp2, now=T0)
        self.assertEqual(res2["context_chars_added"], 500)
        self.assertEqual(res2["files_added"], 2)
        # cost = 500/500 + 2*0.25 = 1.5；benefit = 1*2*1 = 2
        self.assertAlmostEqual(res2["cost"], 1.5)
        self.assertAlmostEqual(res2["benefit"], 2.0)
        self.assertAlmostEqual(res2["value"], 0.5)

    def test_severity_weights_from_config(self) -> None:
        write_config(
            self.root,
            verify_after=4,
            value_cfg={
                "severity_weights": {"P0": 5, "default": 2},
                "chars_cost_unit": 1000,
                "file_cost": 1.0,
                "high_risk_penalty": 0.75,
            },
        )
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=0))
        imp_p0 = {
            "id": "imp-p0",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P0",
            "context_chars_added": 2000,
            "files_added": 2,
            "risk": "high",
        }
        res = value.score_improvement(self.root, imp_p0, now=T0)
        self.assertEqual(res["severity_weight"], 5)
        self.assertAlmostEqual(res["benefit"], 10.0)
        self.assertAlmostEqual(res["cost"], 2.0 + 2.0 + 0.75)
        self.assertAlmostEqual(res["value"], 5.25)

        imp_default = {
            "id": "imp-def",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P9",
        }
        res2 = value.score_improvement(self.root, imp_default, now=T0)
        self.assertEqual(res2["severity_weight"], 2)
        self.assertAlmostEqual(res2["benefit"], 4.0)
        self.assertAlmostEqual(res2["value"], 4.0)

    def test_dict_metric_plan_stall_days(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        plans = self.root / "plans"
        base = T0.timestamp()
        draft = "---\ntitle: 待办\nstatus: in_progress\n---\n\n# 待办\n"
        old = write_text(plans / "20261210-old.md", draft)
        mid = write_text(plans / "20261215-mid.md", draft)
        os.utime(str(old), (base - (10 * 86400 + 3600), base - (10 * 86400 + 3600)))
        os.utime(str(mid), (base - (8 * 86400 + 3600), base - (8 * 86400 + 3600)))

        # dict 指标取 p50：当前 p50=9（中位 10/8）、max=10；基线 p50=19 → ratio=(19-9)/19
        imp = {
            "id": "imp-stall",
            "metric": "plan_stall_days",
            "baseline": {"plan_stall_days": {"p50": 19, "max": 25}},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P1",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        self.assertEqual(res["metric"], "plan_stall_days")
        self.assertAlmostEqual(res["baseline_value"], 19.0)
        self.assertAlmostEqual(res["current_value"], 9.0)
        ratio = 10.0 / 19.0
        self.assertAlmostEqual(res["improvement_ratio"], ratio, places=4)
        self.assertAlmostEqual(res["benefit"], 4.0 * ratio, places=3)
        self.assertAlmostEqual(res["value"], 4.0 * ratio, places=3)
        self.assertEqual(res["confidence"], "high")
        self.assertEqual(res["verdict"], "verified-effective")

        # dict 指标只有 max 时回退取 max：基线 20 → ratio=(20-9)/20=0.55
        imp_max = dict(imp, id="imp-stall-max", baseline={"plan_stall_days": {"max": 20}})
        res_max = value.score_improvement(self.root, imp_max, now=T0)
        self.assertAlmostEqual(res_max["baseline_value"], 20.0)
        self.assertAlmostEqual(res_max["improvement_ratio"], 0.55)

        # dict 指标缺可用数值键 → no-data
        imp_bad = dict(imp, id="imp-stall-bad", baseline={"plan_stall_days": {"other": 1}})
        res_bad = value.score_improvement(self.root, imp_bad, now=T0)
        self.assertEqual(res_bad["verdict"], "no-data")
        self.assertEqual(res_bad["confidence"], "none")
        self.assertIsNone(res_bad["baseline_value"])
        self.assertAlmostEqual(res_bad["current_value"], 9.0)

    def test_direction_higher_and_base_zero(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=0))

        # direction=higher（n_sessions 2→4）：ratio=(4-2)/2=1；小写 p2 → 权重 1
        imp_up = {
            "id": "imp-up",
            "metric": "n_sessions",
            "baseline": {"n_sessions": 2},
            "direction": "higher",
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "p2",
        }
        res_up = value.score_improvement(self.root, imp_up, now=T0)
        self.assertEqual(res_up["severity_weight"], 1)
        self.assertAlmostEqual(res_up["improvement_ratio"], 1.0)
        self.assertAlmostEqual(res_up["benefit"], 2.0)
        self.assertEqual(res_up["verdict"], "verified-effective")

        # direction=higher 且指标恶化（6→4）：ratio=(4-6)/6=-1/3；P0 权重 3
        imp_down = dict(imp_up, id="imp-down", baseline={"n_sessions": 6}, severity="p0")
        res_down = value.score_improvement(self.root, imp_down, now=T0)
        self.assertEqual(res_down["severity_weight"], 3)
        self.assertAlmostEqual(res_down["improvement_ratio"], -1.0 / 3.0, places=4)
        self.assertAlmostEqual(res_down["benefit"], -2.0)
        self.assertEqual(res_down["verdict"], "verified-ineffective")

        # higher 且基线为 0：0→4 记 +1，0→0 记 0
        imp_zero = dict(imp_up, id="imp-up0", baseline={"n_sessions": 0})
        res_zero = value.score_improvement(self.root, imp_zero, now=T0)
        self.assertAlmostEqual(res_zero["improvement_ratio"], 1.0)
        imp_same = {
            "id": "imp-same",
            "metric": "repeat_error_sessions",
            "baseline": {"repeat_error_sessions": 0},
            "direction": "higher",
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P1",
        }
        res_same = value.score_improvement(self.root, imp_same, now=T0)
        self.assertAlmostEqual(res_same["improvement_ratio"], 0.0)
        self.assertEqual(res_same["verdict"], "verified-ineffective")

        # lower-is-better 且基线为 0、当前也为 0：记 +1
        imp_low0 = {
            "id": "imp-low0",
            "metric": "error_rate",
            "baseline": {"error_rate": 0},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P1",
        }
        res_low0 = value.score_improvement(self.root, imp_low0, now=T0)
        self.assertAlmostEqual(res_low0["improvement_ratio"], 1.0)
        self.assertAlmostEqual(res_low0["benefit"], 4.0)

    def test_occ_from_fingerprints_and_applied_at(self) -> None:
        write_config(self.root, verify_after=4)
        rows = []
        for idx, (ts, fps) in enumerate(
            [
                ("2026-12-30T10:01:00+08:00", ["E1"]),
                ("2026-12-30T10:02:00+08:00", ["E1"]),
                ("2026-12-30T10:10:00+08:00", ["E1"]),
                ("2026-12-30T10:15:00+08:00", []),
                ("2026-12-30T10:20:00+08:00", []),
                ("2026-12-30T10:25:00+08:00", []),
            ]
        ):
            rows.append(
                {
                    "v": 1,
                    "ts": ts,
                    "event": "stop",
                    "session_id": "sess{:02d}".format(idx + 1),
                    "turn": 1,
                    "tools": {},
                    "tool_calls": 10,
                    "errors": {"count": 1, "fingerprints": fps},
                    "commands": [],
                    "edited_files": [],
                    "user_corrections": 0,
                    "assistant_turns": 0,
                    "branch": "master",
                    "head": "abc1234",
                    "transcript": "",
                }
            )
        write_sessions(self.root, rows)

        # applied_at=10:05：之后 4 条会话 → high；occ 统计 applied_at 及之前的指纹命中（2 次）
        imp = {
            "id": "imp-fp",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_at": "2026-12-30T10:05:00+08:00",
            "fingerprints": ["E1", "E2"],
            "evidence": ["ev"],
            "severity": "P1",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        self.assertEqual(res["n_sessions"], 4)
        self.assertEqual(res["occ"], 2)
        # 6 会话共 60 tool_calls、6 errors → error_rate=0.1 → ratio=(0.2-0.1)/0.2=0.5
        expected_benefit = 2.0 * (1.0 + math.log(3, 2)) * 0.5
        self.assertAlmostEqual(res["benefit"], expected_benefit, places=4)
        self.assertEqual(res["confidence"], "high")

        # applied_at=10:12：之后仅 3 条会话 → low；10:10 那条也计入 occ=3
        imp_late = dict(imp, id="imp-fp-late", applied_at="2026-12-30T10:12:00+08:00")
        res_late = value.score_improvement(self.root, imp_late, now=T0)
        self.assertEqual(res_late["n_sessions"], 3)
        self.assertEqual(res_late["occ"], 3)
        self.assertEqual(res_late["confidence"], "low")

        # 显式 occ 优先于指纹统计
        imp_occ = dict(imp, id="imp-fp-occ", occ=5)
        res_occ = value.score_improvement(self.root, imp_occ, now=T0)
        self.assertEqual(res_occ["occ"], 5)

    def test_config_fallbacks_and_invalid_values(self) -> None:
        write_config(
            self.root,
            verify_after=-1,
            value_cfg={
                "severity_weights": {"P0": "oops", "P1": 4},
                "chars_cost_unit": 0,
                "file_cost": -3,
                "high_risk_penalty": -2,
                "budgets": {"context_chars": 0},
            },
            experience_promote=0,
            experience_cap=0,
        )
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=0))

        imp = {
            "id": "imp-fb",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.2},
            "applied_sessions": 4,
            "evidence": ["ev"],
            "severity": "P1",
            "context_chars_added": 1000,
            "files_added": 4,
            "risk": "high",
        }
        res = value.score_improvement(self.root, imp, now=T0)
        # 无效成本参数回退默认：1000/500 + 4*0.25 + 0.5 = 3.5
        self.assertAlmostEqual(res["cost"], 3.5)
        self.assertEqual(res["severity_weight"], 4)
        self.assertAlmostEqual(res["benefit"], 8.0)
        # verify_after_sessions 无效回退默认 4 → 4 条会话达阈值 → high
        self.assertEqual(res["confidence"], "high")

        # P0 权重值为非法字符串 → 保留默认 3
        imp_p0 = dict(imp, id="imp-fb-p0", severity="P0")
        res_p0 = value.score_improvement(self.root, imp_p0, now=T0)
        self.assertEqual(res_p0["severity_weight"], 3)

        # budgets 非法值回退默认 8000
        res_rc = value.recheck(self.root, now=T0)
        self.assertEqual(res_rc["budget"]["limit"], 8000)

        # thresholds.value 无 budgets 时兼容顶层 config.budgets
        cfg = {
            "v": 1,
            "observe": {"enabled": True},
            "thresholds": {"verify_after_sessions": 4, "value": {}},
            "budgets": {"context_chars": 10},
        }
        write_text(
            self.root / ".harness" / "config.json",
            json.dumps(cfg, ensure_ascii=False, indent=2),
        )
        res_top = value.recheck(self.root, now=T0)
        self.assertEqual(res_top["budget"]["limit"], 10)


class ScoreExperienceTests(TempProjectCase):
    def test_score_experience_resolved_rate(self) -> None:
        exp = {
            "slug": "e1",
            "weight": 4.0,
            "lookups": 5,
            "resolved": 3,
            "promoted_rule_chars": 300,
            "status": "hot",
        }
        res = value.score_experience(self.root, exp, now=T0)
        self.assertAlmostEqual(res["resolved_rate"], 0.6)
        self.assertAlmostEqual(res["exp_value"], 1.8)
        self.assertEqual(res["promoted_rule_chars"], 300)
        self.assertEqual(res["status"], "hot")
        self.assertEqual(res["weight"], 4.0)

        # lookups=0 时 resolved_rate 用 max(1, lookups) 分母
        zero = value.score_experience(
            self.root,
            {"slug": "e0", "weight": 1.0, "lookups": 0, "resolved": 0, "promoted_rule_chars": 0},
            now=T0,
        )
        self.assertEqual(zero["resolved_rate"], 0.0)
        self.assertEqual(zero["exp_value"], 0.0)

        # 仅给 slug 时从磁盘经验库读取并重算权重
        experience.add(self.root, "exp-a", "标题A", "正文", "摘要", now=T0)
        experience.lookup(self.root, "exp-a", resolved=True, now=T0)
        experience.lookup(self.root, "exp-a", resolved=False, now=T0)
        via_disk = value.score_experience(self.root, {"slug": "exp-a"}, now=T0)
        self.assertEqual(via_disk["slug"], "exp-a")
        self.assertAlmostEqual(via_disk["weight"], 2.0)
        self.assertAlmostEqual(via_disk["resolved_rate"], 0.5)
        self.assertAlmostEqual(via_disk["exp_value"], 1.0)
        self.assertEqual(via_disk["promoted_rule_chars"], 0)

        # 未知 slug 退回空权重，不崩溃
        missing = value.score_experience(self.root, {"slug": "not-exist"}, now=T0)
        self.assertEqual(missing["weight"], 0.0)
        self.assertEqual(missing["exp_value"], 0.0)
        self.assertEqual(missing["status"], "")


class RecheckTests(TempProjectCase):
    def test_recheck_marks_stale_when_value_drops(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        ok = {
            "id": "imp-ok",
            "title": "有效改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.5},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        bad = {
            "id": "imp-bad",
            "title": "无效改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.0},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        worse = {
            "id": "imp-worse",
            "title": "更无效改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.0},
            "severity": "P0",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "provisional",
        }
        write_improvements(self.root, [ok, bad, worse])

        res = value.recheck(self.root, now=T0)
        stale_ids = {item["id"] for item in res["stale"]}
        self.assertEqual(stale_ids, {"imp-bad", "imp-worse"})
        # 按 value 升序（-6 < -4）
        self.assertEqual(res["revert_suggestions"], ["imp-worse", "imp-bad"])

        rows = read_improvement_rows(self.root)
        self.assertEqual(len(rows), 5)
        latest_bad = [r for r in rows if r.get("id") == "imp-bad"][-1]
        self.assertEqual(latest_bad["status"], "stale")
        self.assertEqual(latest_bad["prev_status"], "applied")
        self.assertAlmostEqual(latest_bad["value"], -4.0)
        self.assertEqual(latest_bad["ts"], "2026-12-30T12:00:00")
        self.assertTrue(latest_bad.get("reason"))
        latest_ok = [r for r in rows if r.get("id") == "imp-ok"][-1]
        self.assertEqual(latest_ok["status"], "applied")
        self.assertNotIn("prev_status", latest_ok)

        # 二次复检幂等：不再追加 stale
        res2 = value.recheck(self.root, now=T0)
        self.assertEqual(res2["stale"], [])
        self.assertEqual(len(read_improvement_rows(self.root)), 5)

    def test_budget_exceeded_trim_order_low_value_first(self) -> None:
        write_config(
            self.root,
            verify_after=4,
            value_cfg={"budgets": {"context_chars": 10}},
        )
        write_text(self.root / "CLAUDE.md", "# 项目\n" + "x" * 300 + "\n")
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))

        experience.add(self.root, "exp-low", "低价值经验", "正文", "摘要", now=T0)
        for _ in range(4):
            experience.lookup(self.root, "exp-low", resolved=False, now=T0)
        experience.add(self.root, "exp-mid", "中价值经验", "正文", "摘要", now=T0)
        for i in range(4):
            experience.lookup(self.root, "exp-mid", resolved=(i < 2), now=T0)
        promote_res = experience.promote(self.root, now=T0)
        self.assertIn("exp-low", promote_res["promoted"])
        self.assertIn("exp-mid", promote_res["promoted"])

        low = {
            "id": "imp-low",
            "title": "低价值改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.5},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        high = {
            "id": "imp-high",
            "title": "高价值改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "severity": "P0",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        write_improvements(self.root, [high, low])

        res = value.recheck(self.root, now=T0)
        self.assertEqual(res["budget"]["limit"], 10)
        self.assertGreater(res["budget"]["over"], 0)
        cur_chars = metrics.compute(self.root, now=T0)["always_context_chars"]
        self.assertEqual(res["budget"]["context_chars"], cur_chars)

        trim = res["trim_suggestions"]
        kinds = [item["kind"] for item in trim]
        # 先经验降级，再改进回滚
        self.assertIn("experience-demote", kinds)
        self.assertIn("improvement-revert", kinds)
        first_revert = kinds.index("improvement-revert")
        self.assertTrue(all(k == "experience-demote" for k in kinds[:first_revert]))
        self.assertTrue(all(k == "improvement-revert" for k in kinds[first_revert:]))

        exp_trims = [item for item in trim if item["kind"] == "experience-demote"]
        self.assertEqual([item["slug"] for item in exp_trims], ["exp-low", "exp-mid"])
        self.assertLess(exp_trims[0]["exp_value"], exp_trims[1]["exp_value"])
        imp_trims = [item for item in trim if item["kind"] == "improvement-revert"]
        self.assertEqual([item["id"] for item in imp_trims], ["imp-low", "imp-high"])

        # 低价值经验 exp_value<=0 → 单独列出降级建议
        exp_sugg = res["exp_suggestions"]
        self.assertEqual(len(exp_sugg), 1)
        self.assertEqual(exp_sugg[0]["kind"], "experience")
        self.assertEqual(exp_sugg[0]["slug"], "exp-low")
        self.assertLessEqual(exp_sugg[0]["exp_value"], 0)

    def test_list_values_sorted_and_cli(self) -> None:
        write_config(self.root, verify_after=4)
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        first_a = {
            "id": "i-a",
            "title": "A旧",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.9},
            "severity": "P0",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        a = {
            "id": "i-a",
            "title": "A",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.4},
            "severity": "P0",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        b = {
            "id": "i-b",
            "title": "B",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.5},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 2,
            "status": "provisional",
        }
        c = {
            "id": "i-c",
            "title": "C",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.1},
            "status": "reverted",
        }
        d = {
            "id": "i-d",
            "title": "D",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.0},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "verified-ineffective",
        }
        write_improvements(self.root, [first_a, a, b, c, d])

        experience.add(self.root, "exp-a", "A经验", "正文", "摘要", now=T0)
        for _ in range(3):
            experience.lookup(self.root, "exp-a", resolved=True, now=T0)
        experience.add(self.root, "exp-b", "B经验", "正文", "摘要", now=T0)
        experience.lookup(self.root, "exp-b", resolved=False, now=T0)

        res = value.list_values(self.root, now=T0)
        ids = [item["id"] for item in res["improvements"]]
        # 全部状态都出现在价值表：applied / provisional / reverted / verified-ineffective
        self.assertEqual(ids, ["i-a", "i-b", "i-c", "i-d"])
        statuses = {item["id"]: item["status"] for item in res["improvements"]}
        self.assertEqual(statuses["i-c"], "reverted")
        for item in res["improvements"]:
            for key in (
                "id",
                "title",
                "status",
                "metric",
                "value",
                "benefit",
                "cost",
                "confidence",
                "verdict",
            ):
                self.assertIn(key, item)
        values = [item["value"] for item in res["improvements"]]
        self.assertEqual(values, sorted(values, reverse=True))
        self.assertAlmostEqual(res["improvements"][0]["value"], 4.5)
        self.assertEqual(res["improvements"][0]["status"], "applied")
        self.assertEqual(res["improvements"][1]["verdict"], "provisional")
        by_id = {item["id"]: item for item in res["improvements"]}
        self.assertEqual(by_id["i-d"]["verdict"], "verified-ineffective")

        slugs = [item["slug"] for item in res["experiences"]]
        self.assertEqual(slugs, ["exp-a", "exp-b"])
        exp_values = [item["exp_value"] for item in res["experiences"]]
        self.assertEqual(exp_values, sorted(exp_values, reverse=True))
        self.assertAlmostEqual(exp_values[0], 3.0)

        # CLI JSON smoke
        rc, out, err = run_cli(
            ["--root", str(self.root), "value", "list", "--json"], cwd=self.root
        )
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(
            [i["id"] for i in payload["improvements"]],
            ["i-a", "i-b", "i-c", "i-d"],
        )
        self.assertEqual([e["slug"] for e in payload["experiences"]], ["exp-a", "exp-b"])

        rc2, out2, err2 = run_cli(
            ["--root", str(self.root), "value", "recheck", "--json"], cwd=self.root
        )
        self.assertEqual(rc2, 0, err2)
        payload2 = json.loads(out2)
        for key in ("stale", "revert_suggestions", "exp_suggestions", "budget", "trim_suggestions"):
            self.assertIn(key, payload2)

        # 中文人类可读输出
        rc3, out3, err3 = run_cli(["--root", str(self.root), "value", "list"], cwd=self.root)
        self.assertEqual(rc3, 0, err3)
        self.assertIn("i-a", out3)
        rc4, out4, err4 = run_cli(["--root", str(self.root), "value"], cwd=self.root)
        self.assertEqual(rc4, 0, err4)
        self.assertIn("value", out4)

    def test_recheck_human_output_and_unknown_action(self) -> None:
        write_config(
            self.root,
            verify_after=4,
            value_cfg={"budgets": {"context_chars": 10}},
        )
        write_text(self.root / "CLAUDE.md", "# 项目\n" + "x" * 300 + "\n")
        write_sessions(self.root, make_sessions(4, tool_calls=10, errors=1))
        experience.add(self.root, "exp-low", "低价值经验", "正文", "摘要", now=T0)
        for _ in range(4):
            experience.lookup(self.root, "exp-low", resolved=False, now=T0)
        experience.promote(self.root, now=T0)
        ok = {
            "id": "imp-ok",
            "title": "有效改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.5},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        bad = {
            "id": "imp-bad",
            "title": "无效改进",
            "metric": "error_rate",
            "baseline": {"error_rate": 0.0},
            "severity": "P1",
            "evidence": ["ev"],
            "applied_sessions": 4,
            "status": "applied",
        }
        write_improvements(self.root, [ok, bad])

        rc, out, err = run_cli(
            ["--root", str(self.root), "value", "recheck"], cwd=self.root
        )
        self.assertEqual(rc, 0, err)
        for text in (
            "标记 stale",
            "imp-bad",
            "回滚建议顺序",
            "降级经验",
            "exp-low",
            "裁剪建议",
            "回滚改进",
        ):
            self.assertIn(text, out)

        rc2, out2, err2 = run_cli(
            ["--root", str(self.root), "value", "recheck"], cwd=self.root
        )
        self.assertEqual(rc2, 0, err2)
        self.assertIn("无新增 stale", out2)

        # argparse choices 之外的 action 直接调用 run 时走未知动作分支
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            rc3 = value.run(
                argparse.Namespace(root_path=str(self.root), action="bogus", json=False)
            )
        self.assertEqual(rc3, 2)
        self.assertIn("未知动作", err_buf.getvalue())

    def test_cli_list_and_recheck_empty_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty = make_project(Path(tmp) / "empty")
            rc, out, err = run_cli(
                ["--root", str(empty), "value", "list"], cwd=empty
            )
            self.assertEqual(rc, 0, err)
            self.assertIn("暂无改进记录", out)
            self.assertIn("暂无经验", out)

            rc2, out2, err2 = run_cli(
                ["--root", str(empty), "value", "recheck"], cwd=empty
            )
            self.assertEqual(rc2, 0, err2)
            self.assertIn("无新增 stale", out2)
            self.assertIn("无经验降级建议", out2)
            self.assertIn("未超限", out2)
            self.assertIn("无需裁剪", out2)


if __name__ == "__main__":
    unittest.main()
