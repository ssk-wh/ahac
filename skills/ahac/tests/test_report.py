"""Task 10 测试：迭代报告 report（指标表、价值分表、经验摘要、上下文预算、ROI、只读）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import experience, report, value  # noqa: E402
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
    budgets: dict | None = None,
    **thresholds_extra,
) -> None:
    thresholds = {
        "evolve_every_sessions": 8,
        "verify_after_sessions": verify_after,
    }
    thresholds.update(thresholds_extra)
    cfg = {
        "v": 1,
        "observe": {"enabled": True},
        "reminders": {"enabled": False},
        "thresholds": thresholds,
    }
    if budgets is not None:
        cfg["budgets"] = budgets
    write_text(
        root / ".harness" / "config.json",
        json.dumps(cfg, ensure_ascii=False, indent=2),
    )


def write_state(root: Path, state: dict) -> None:
    write_text(
        root / ".harness" / "state.json",
        json.dumps(state, ensure_ascii=False, indent=2),
    )


def default_sessions() -> list:
    return [
        {
            "v": 1,
            "ts": "2026-12-30T10:00:00+08:00",
            "event": "stop",
            "session_id": "sess01",
            "turn": 1,
            "tools": {},
            "tool_calls": 10,
            "errors": {"count": 2, "fingerprints": ["Bash:FileNotFoundError"]},
            "commands": ["pytest -q", "pytest -q"],
            "edited_files": ["a.py", "b.py"],
            "user_corrections": 1,
            "assistant_turns": 4,
            "branch": "master",
            "head": "abc1234",
            "transcript": "",
        },
        {
            "v": 1,
            "ts": "2026-12-30T10:10:00+08:00",
            "event": "stop",
            "session_id": "sess02",
            "turn": 1,
            "tools": {},
            "tool_calls": 10,
            "errors": {"count": 2, "fingerprints": ["Bash:FileNotFoundError"]},
            "commands": ["pytest -q"],
            "edited_files": ["a.py"],
            "user_corrections": 1,
            "assistant_turns": 4,
            "branch": "master",
            "head": "abc1234",
            "transcript": "",
        },
    ]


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


def make_improvement(imp_id: str, **overrides) -> dict:
    row = {
        "id": imp_id,
        "title": "改进 {}".format(imp_id),
        "category": "repeat-error",
        "evidence": ["ev-1"],
        "goal_ref": "减少重复踩坑",
        "metric": "error_rate",
        "direction": "lower",
        "risk": "low",
        "severity": "P1",
        "applied_at": "2026-12-30T09:00:00+08:00",
        "status": "applied",
    }
    row.update(overrides)
    return row


class TempProjectCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_project(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()


class ReportMetricTests(TempProjectCase):
    def _fixture(self) -> None:
        write_config(self.root, budgets={"context_chars": 8000})
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(
            self.root,
            {
                "v": 1,
                "iteration": 3,
                "last_evolve": "2026-12-30T09:00:00+08:00",
                "baseline_metrics": {
                    "always_context_chars": 200,
                    "error_rate": 0.5,
                    "retry_rate": 0.5,
                    "repeat_error_sessions": 2,
                    "user_correction_rate": 0.5,
                    "rework_files_per_task": 3.0,
                    "manual_step_repeat": 2,
                    "plan_stall_days": None,
                    "evolve_health": {
                        "applied": 0,
                        "verified-effective": 0,
                        "provisional": 0,
                        "verified-ineffective": 0,
                        "reverted": 0,
                        "no-data": 0,
                        "effective_rate": 0.0,
                    },
                },
            },
        )

    def test_report_contains_metric_table_raw_values(self) -> None:
        self._fixture()
        md = report.build(self.root, now=T0)
        self.assertIn("# ahac 迭代报告", md)
        self.assertIn("生成时间：2026-12-30T12:00:00", md)
        self.assertIn("迭代代数：3", md)
        self.assertIn("## 2. 指标：基线 vs 最新", md)
        # 基线 vs 最新（含变化列）
        self.assertIn(
            "| error_rate | 0.5000 | 0.2000 | -0.3000 | errors_total=4 / tool_calls_total=20（n=2 会话） |",
            md,
        )
        self.assertIn("retry_extra=1 / commands_total=3", md)
        self.assertIn("0.3333", md)
        self.assertIn(
            "| repeat_error_sessions | 2 | 1 | -1 | ≥2 会话的错误指纹 1 个 / 会话总数 n=2 |",
            md,
        )
        self.assertIn(
            "user_corrections_total=2 / assistant_turns_total=8（启发式）", md
        )
        self.assertIn("0.2500", md)
        self.assertIn("edited_files_total=3 / n_sessions=2", md)
        self.assertIn("1.5000", md)
        self.assertIn(
            "| manual_step_repeat | 2 | 1 | -1 | 跨 ≥2 会话的命令指纹 1 个（n=2） |", md
        )
        self.assertIn(
            "| always_context_chars | 200 | 3 | -197 | 指令文件字符数合计（确定性） |",
            md,
        )
        self.assertIn("停滞待办 0 个（无 plans/ 或无停滞）", md)
        self.assertIn("effective_rate=0.0000", md)


class ReportValueTests(TempProjectCase):
    def _fixture(self) -> None:
        write_config(self.root, verify_after=4)
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(self.root, {"v": 1, "iteration": 1, "last_evolve": None})
        write_improvements(
            self.root,
            [
                make_improvement(
                    "imp-prov",
                    title="降低错误率",
                    baseline={"error_rate": 0.4},
                    status="provisional",
                    severity="P1",
                    context_chars_added=100,
                    files=["CLAUDE.md"],
                    evidence=["ev-1"],
                ),
                make_improvement(
                    "imp-inef",
                    title="无效改进",
                    baseline={"error_rate": 0.1},
                    status="applied",
                    severity="P1",
                    occ=1,
                    evidence=["ev-2"],
                ),
            ],
        )

    def test_report_value_table_fields_and_provisional(self) -> None:
        self._fixture()
        md = report.build(self.root, now=T0)
        self.assertIn("## 3. 改进价值分表", md)
        self.assertIn(
            "| id | 标题 | 状态 | metric | benefit | cost | value | confidence | verdict |",
            md,
        )
        self.assertIn(
            "| imp-prov | 降低错误率 | provisional | error_rate | 2.0000 | 0.4500 | 1.5500 | low | provisional |",
            md,
        )
        self.assertIn(
            "| imp-inef | 无效改进 | applied | error_rate | -4.0000 | 0.0000 | -4.0000 | low | verified-ineffective |",
            md,
        )
        self.assertNotIn("[fixture]", md)
        fixture_md = report.build(self.root, now=T0, label_fixture=True)
        self.assertIn("[fixture]", fixture_md)

    def _value_table_rows(self, md: str) -> list:
        rows = []
        in_section = False
        for line in md.splitlines():
            if line.startswith("## 3. "):
                in_section = True
                continue
            if in_section and line.startswith("## "):
                break
            if in_section and line.startswith("|"):
                stripped = line.strip()
                if stripped.startswith("| id |") or stripped.startswith("|---"):
                    continue
                rows.append(stripped)
        return rows

    def test_report_value_table_includes_no_data_and_reverted(self) -> None:
        write_config(self.root, verify_after=4)
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(self.root, {"v": 1, "iteration": 1, "last_evolve": None})
        write_improvements(
            self.root,
            [
                make_improvement(
                    "imp-ok",
                    title="有效改进",
                    baseline={"error_rate": 0.4},
                    status="applied",
                    severity="P1",
                    occ=1,
                    evidence=["ev-1"],
                ),
                make_improvement(
                    "imp-nodata",
                    title="无数据改进",
                    metric="plan_stall_days",
                    baseline={},
                    status="no-data",
                    benefit=0.0,
                    cost=0.25,
                    value=0.0,
                    confidence="none",
                    verdict="no-data",
                ),
                make_improvement(
                    "imp-rev",
                    title="已回滚改进",
                    baseline={"error_rate": 0.4},
                    status="applied",
                    severity="P1",
                ),
                make_improvement(
                    "imp-rev",
                    title="已回滚改进",
                    metric="error_rate",
                    status="verified-effective",
                    benefit=2.0,
                    cost=0.5,
                    value=1.5,
                    confidence="high",
                    verdict="verified-effective",
                ),
                {
                    "id": "imp-rev",
                    "status": "reverted",
                    "prev_status": "verified-effective",
                    "ts": "2026-12-30T11:30:00+08:00",
                    "force": False,
                    "reason": "user/revert",
                },
                make_improvement(
                    "imp-rev-min",
                    title="仅回滚无分数",
                    baseline={"error_rate": 0.4},
                    status="applied",
                ),
                {
                    "id": "imp-rev-min",
                    "status": "reverted",
                    "prev_status": "applied",
                    "ts": "2026-12-30T11:31:00+08:00",
                    "force": False,
                    "reason": "user/revert",
                },
            ],
        )

        md = report.build(self.root, now=T0)
        rows = self._value_table_rows(md)
        self.assertEqual(len(rows), 4)
        self.assertIn("- 改进记录：4 条（待验证 2 条）", md)
        self.assertIn(
            "| imp-ok | 有效改进 | applied | error_rate | 2.0000 | 0.0000 | 2.0000 | low | provisional |",
            rows,
        )
        self.assertIn(
            "| imp-nodata | 无数据改进 | no-data | plan_stall_days | 0.0000 | 0.2500 | 0.0000 | none | no-data |",
            rows,
        )
        self.assertIn(
            "| imp-rev | 已回滚改进 | reverted | error_rate | 2.0000 | 0.5000 | 1.5000 | high | verified-effective |",
            rows,
        )
        self.assertIn(
            "| imp-rev-min | 仅回滚无分数 | reverted | error_rate | — | — | — | — | — |",
            rows,
        )
        self.assertIn(
            "- 价值 no-data 改进 1 条（样本或基线不足）：imp-nodata。", md
        )
        self.assertNotIn("价值 no-data 改进 1 条（样本或基线不足）：imp-ok", md)


    def test_report_value_table_no_data_does_not_consume_no_id_scores(self):
        write_config(self.root, verify_after=4)
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(self.root, {"v": 1, "iteration": 1, "last_evolve": None})
        write_improvements(
            self.root,
            [
                # 有 id 的 no-data 记录排在最前（且自带分数）
                make_improvement(
                    "imp-nodata",
                    title="无数据改进",
                    metric="plan_stall_days",
                    baseline={},
                    status="no-data",
                    benefit=0.0,
                    cost=0.25,
                    value=0.0,
                    confidence="none",
                    verdict="no-data",
                ),
                # 无 id 记录：其重算分数进入 no_id_scores，不能被上面的 no-data 误消费
                {
                    "title": "无id改进",
                    "category": "repeat-error",
                    "metric": "error_rate",
                    "direction": "lower",
                    "risk": "low",
                    "severity": "P1",
                    "applied_at": "2026-12-30T09:00:00+08:00",
                    "status": "applied",
                    "baseline": {"error_rate": 0.4},
                    "occ": 1,
                },
                make_improvement(
                    "imp-rev",
                    title="已回滚改进",
                    baseline={"error_rate": 0.4},
                    status="applied",
                    severity="P1",
                ),
                make_improvement(
                    "imp-rev",
                    title="已回滚改进",
                    metric="error_rate",
                    status="verified-effective",
                    benefit=2.0,
                    cost=0.5,
                    value=1.5,
                    confidence="high",
                    verdict="verified-effective",
                ),
                {
                    "id": "imp-rev",
                    "status": "reverted",
                    "prev_status": "verified-effective",
                    "ts": "2026-12-30T11:30:00+08:00",
                    "force": False,
                    "reason": "user/revert",
                },
            ],
        )

        md = report.build(self.root, now=T0)
        rows = self._value_table_rows(md)
        self.assertEqual(len(rows), 3)
        # no-data 行保留自身分数字段，不改用 no_id_scores
        self.assertIn(
            "| imp-nodata | 无数据改进 | no-data | plan_stall_days | 0.0000 | 0.2500 | 0.0000 | none | no-data |",
            rows,
        )
        # 无 id 行拿到的是它自己的重算分数（与 value.list_values 一致）
        vals = value.list_values(self.root, now=T0)
        no_id = [
            item
            for item in vals["improvements"]
            if not str(item.get("id") or "").strip()
        ]
        self.assertEqual(len(no_id), 1)
        score = no_id[0]
        self.assertIn(
            "| (无 id) | 无id改进 | applied | error_rate | {:.4f} | {:.4f} | {:.4f} | {} | {} |".format(
                float(score["benefit"]),
                float(score["cost"]),
                float(score["value"]),
                score.get("confidence") or "—",
                score.get("verdict") or "—",
            ),
            rows,
        )
        # 有 id 的 reverted 仍取回滚前溯分数
        self.assertIn(
            "| imp-rev | 已回滚改进 | reverted | error_rate | 2.0000 | 0.5000 | 1.5000 | high | verified-effective |",
            rows,
        )


class ReportExperienceTests(TempProjectCase):
    def test_report_experience_summary_not_detail_body(self) -> None:
        write_config(self.root)
        experience.add(
            self.root,
            slug="build-rule",
            title="构建规则",
            summary="构建前先检查环境变量",
            body="SENTINEL-DETAIL-BODY-9f3a2b 这里是很长的详情正文，不应出现在报告里。",
            now=T0,
        )
        experience.lookup(self.root, "build-rule", resolved=True, now=T0)
        experience.lookup(self.root, "build-rule", resolved=True, now=T0)

        md = report.build(self.root, now=T0)
        self.assertIn("## 4. 经验净价值 Top", md)
        self.assertIn("| slug | 权重 | resolved_rate | exp_value | 状态 | 摘要 |", md)
        self.assertIn(
            "| build-rule | 2.000 | 1.000 | 2.0000 | cold | 构建前先检查环境变量 |", md
        )
        self.assertNotIn("SENTINEL-DETAIL-BODY-9f3a2b", md)


class ReportContextTests(TempProjectCase):
    def test_report_context_chars_baseline_comparison(self) -> None:
        write_config(self.root, budgets={"context_chars": 1000})
        write_text(self.root / "CLAUDE.md", "a" * 500)
        write_state(
            self.root,
            {
                "v": 1,
                "iteration": 1,
                "baseline_metrics": {"always_context_chars": 300},
            },
        )
        md = report.build(self.root, now=T0)
        self.assertIn("## 5. 常驻上下文体积与预算", md)
        self.assertIn("当前常驻上下文：500 字符", md)
        self.assertIn("预算上限：1000 字符；当前占用 50.0%；剩余 500 字符", md)
        self.assertIn("300 → 500 字符（+200）", md)
        self.assertIn("| always_context_chars | 300 | 500 | +200 |", md)

    def test_report_context_no_baseline_and_over_budget(self) -> None:
        write_config(self.root, budgets={"context_chars": 400})
        write_text(self.root / "CLAUDE.md", "a" * 500)
        write_state(self.root, {"v": 1, "iteration": 0})
        md = report.build(self.root, now=T0)
        self.assertIn("无基线（state.json 未记录 baseline_metrics）", md)
        self.assertIn("预算上限：400 字符；当前占用 125.0%；超出预算 100 字符", md)
        self.assertIn("超预算", md)
        self.assertIn("超出 100", md)


class ReportRoiTests(TempProjectCase):
    def test_report_roi_line_has_mechanism_cost_numbers(self) -> None:
        write_config(self.root, budgets={"context_chars": 8000})
        write_text(self.root / "CLAUDE.md", "b" * 100)
        write_sessions(self.root, default_sessions())
        write_state(
            self.root,
            {
                "v": 1,
                "iteration": 4,
                "evolve_count": 7,
                "last_evolve": "2026-12-30T11:00:00+08:00",
                "baseline_metrics": {
                    "always_context_chars": 50,
                    "error_rate": 0.5,
                    "retry_rate": 0.5,
                    "repeat_error_sessions": 2,
                    "user_correction_rate": 0.5,
                    "manual_step_repeat": 2,
                },
            },
        )
        experience.add(
            self.root, slug="exp-pop", title="高频经验", summary="一句话摘要", body="正文", now=T0
        )
        for _ in range(3):
            experience.lookup(self.root, "exp-pop", resolved=True, now=T0)

        harness = self.root / ".harness"
        files_before = [p for p in harness.rglob("*") if p.is_file()]
        expected_bytes = sum(p.stat().st_size for p in files_before)
        expected_files = len(files_before)

        md = report.build(self.root, now=T0)
        self.assertIn("## 7. harness ROI（只报事实，不编造工时节省）", md)
        self.assertIn("机制成本：", md)
        self.assertIn("常驻上下文：100 / 8000 字符", md)
        self.assertIn(
            "`.harness/` 台账体积：{:.1f} KB（{} 字节，{} 个文件）".format(
                expected_bytes / 1024.0, expected_bytes, expected_files
            ),
            md,
        )
        self.assertIn("观测覆盖会话数：2", md)
        self.assertIn("`/ahac` 使用次数：7 次（state.json evolve_count）", md)
        self.assertIn("机制收益（关键指标 vs 基线）：", md)
        self.assertIn("repeat_error_sessions：2 → 1（变化 -1）", md)
        self.assertIn("error_rate：0.5000 → 0.2000（变化 -0.3000）", md)
        self.assertIn("always_context_chars：50 → 100（变化 +50）", md)
        self.assertIn(
            "有效改进 0 条 / 回滚 0 条 / 失效改进 0 条；高权重经验 1 条", md
        )
        self.assertEqual(
            expected_bytes,
            sum(p.stat().st_size for p in harness.rglob("*") if p.is_file()),
        )


class ReportReadOnlyTests(TempProjectCase):
    def test_report_is_read_only(self) -> None:
        write_config(self.root, verify_after=4)
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(
            self.root,
            {
                "v": 1,
                "iteration": 2,
                "baseline_metrics": {"always_context_chars": 3},
            },
        )
        write_improvements(
            self.root,
            [
                make_improvement(
                    "imp-stale",
                    title="价值转负候选",
                    baseline={"error_rate": 0.1},
                    status="applied",
                    occ=1,
                )
            ],
        )
        experience.add(
            self.root, slug="exp-ro", title="只读经验", summary="摘要", body="正文", now=T0
        )
        experience.lookup(self.root, "exp-ro", resolved=True, now=T0)

        def snapshot() -> dict:
            return {
                str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*")
                if p.is_file()
            }

        before = snapshot()
        md = report.build(self.root, now=T0)
        after = snapshot()
        self.assertEqual(before, after)
        self.assertIn("imp-stale", md)
        self.assertIn("stale 候选", md)
        self.assertIn("回滚建议顺序（价值升序）：imp-stale", md)
        self.assertIn("未写入台账", md)


class ReportCliTests(TempProjectCase):
    def _fixture(self) -> None:
        write_config(self.root, budgets={"context_chars": 8000})
        write_text(self.root / "CLAUDE.md", "abc")
        write_sessions(self.root, default_sessions())
        write_state(self.root, {"v": 1, "iteration": 3, "last_evolve": None})

    def test_cli_report_out_and_json(self) -> None:
        self._fixture()
        out_path = self.root / "docs" / "report.md"
        rc, out, err = run_cli(["report", "--out", str(out_path)], cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertTrue(out_path.is_file())
        content = out_path.read_text(encoding="utf-8")
        self.assertIn("# ahac 迭代报告", content)
        self.assertIn("error_rate", content)
        self.assertIn(str(out_path), out)

        rc, out, err = run_cli(["report", "--json"], cwd=self.root)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertIn("# ahac 迭代报告", payload["markdown"])
        self.assertIsNone(payload["path"])

    def test_write_returns_path_and_matches_build(self) -> None:
        self._fixture()
        out_path = self.root / "out" / "report.md"
        written = report.write(self.root, out_path, now=T0)
        self.assertEqual(written, out_path)
        self.assertEqual(
            out_path.read_text(encoding="utf-8"), report.build(self.root, now=T0)
        )

    def test_report_empty_project_degrades(self) -> None:
        rc, out, err = run_cli(["report"], cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertIn("# ahac 迭代报告", out)
        md = report.build(self.root)
        self.assertIn("无基线", md)
        self.assertIn("暂无", md)


if __name__ == "__main__":
    unittest.main()
