"""Task 6 测试：证据落盘与 plans 待办校验/自动归档。"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import evidence, plans_cmd  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

EVIDENCE_REL = ".harness/ledger/evidence"
ARCHIVE_DIR_NAME = "已归档"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^\d{14}-[A-Za-z0-9_-]+$")


def py_cmd(code: str) -> str:
    """跨平台可执行命令：显式使用当前解释器路径并加引号。"""
    return '"{}" -c "{}"'.format(sys.executable, code)


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


DEFAULT_ACCEPT = "实际执行验证命令并留证据 id，日志附件断言通过"
BUILD_ACCEPT = (
    "真实执行构建命令 exit_code=0 且检测到构建产物 dist/app.bin（artifact_found=true）"
)


def task_row(mark: str = "✓", task: str = "任务一", accept: str = DEFAULT_ACCEPT) -> str:
    """生成一行任务表格（「任务项」「验收标准」两列）。"""
    return "| [{}] {} | {} |".format(mark, task, accept)


def tasks_table(*rows: str) -> str:
    """拼出固定表头的任务表格；rows 为 ``task_row(...)`` 或自定义表格行。"""
    return "\n".join(["| 任务项 | 验收标准 |", "| --- | --- |"] + list(rows))


def make_doc(
    type_: str = "feature",
    status: str = "in_progress",
    priority: str = "P1",
    created: str = "2026-12-30",
    title: str = "测试待办",
    background: str = "背景说明",
    goal: str = "- 目标一",
    design: str = "设计说明",
    tasks: str | None = None,
    verify: str = "（验证方式与证据）",
    state: str = "- 下一步动作",
    progress: str = "- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表",
    sections: list | None = None,
    progress_heading: str = "当前状态 / 下一步",
) -> str:
    """拼一份待办文档；``sections`` 可传自定义顺序的 (heading, body) 列表。"""
    if tasks is None:
        tasks = tasks_table(task_row())
    fm = (
        "---\n"
        "type: {}\n"
        "status: {}\n"
        "priority: {}\n"
        "created: {}\n"
        "---\n\n"
    ).format(type_, status, priority, created)
    if sections is None:
        sections = [
            ("背景", background),
            ("目标", goal),
            ("设计", design),
            ("任务", tasks),
            ("验证", verify),
            (progress_heading, state),
            ("进展", progress),
        ]
    parts = [fm, "# " + title + "\n"]
    for heading, body in sections:
        parts.append("\n## {}\n{}\n".format(heading, body))
    return "".join(parts)


def make_plan(root: Path, name: str, text: str) -> Path:
    path = root / "plans" / (name if name.endswith(".md") else name + ".md")
    return write_text(path, text)


def fake_evidence_id(prefix: str = "20261230120000") -> str:
    return prefix + "-fake"


class EvidenceTest(unittest.TestCase):
    def test_evidence_add_records_exit_and_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            ok_cmd = py_cmd("print(1)")
            rec_ok = evidence.add_evidence(root, ok_cmd, "ok")

            self.assertEqual(rec_ok["exit_code"], 0)
            self.assertIn("1", rec_ok["stdout_head"])
            self.assertLessEqual(len(rec_ok["stdout_head"]), 2000)
            self.assertLessEqual(len(rec_ok["stderr_head"]), 2000)
            self.assertRegex(rec_ok["stdout_sha256"], HEX64)
            self.assertRegex(rec_ok["stderr_sha256"], HEX64)
            self.assertEqual(rec_ok["cmd"], ok_cmd)
            self.assertEqual(rec_ok["cwd"], str(root.resolve()))
            self.assertRegex(rec_ok["id"], ID_RE)
            self.assertTrue(rec_ok["id"].endswith("-ok"))
            self.assertTrue(rec_ok["ts"])
            # 证据带归一化平台与原始 sys.platform
            self.assertEqual(rec_ok["platform"], evidence.current_platform())
            self.assertIn(rec_ok["platform"], ("windows", "linux", "macos"))
            self.assertEqual(rec_ok["platform_raw"], sys.platform)

            rec_path = root / EVIDENCE_REL / rec_ok["id"] / "record.json"
            self.assertTrue(rec_path.is_file(), "证据 record.json 未落盘")
            on_disk = json.loads(rec_path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk, rec_ok)

            fail_cmd = py_cmd("import sys; sys.exit(3)")
            rec_fail = evidence.add_evidence(root, fail_cmd, "fail")
            self.assertEqual(rec_fail["exit_code"], 3)
            self.assertRegex(rec_fail["stderr_sha256"], HEX64)
            self.assertNotEqual(rec_fail["id"], rec_ok["id"])
            self.assertTrue((root / EVIDENCE_REL / rec_fail["id"] / "record.json").is_file())

            # 同名 tag 同秒再次执行：id 追加 -2 后缀，不覆盖旧证据（固定时钟保证确定性）
            real_datetime = evidence.datetime

            class _FixedDateTime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls(2026, 12, 30, 12, 0, 0, tzinfo=tz)

            try:
                evidence.datetime = _FixedDateTime
                rec_dup1 = evidence.add_evidence(root, ok_cmd, "dup")
                rec_dup2 = evidence.add_evidence(root, ok_cmd, "dup")
            finally:
                evidence.datetime = real_datetime
            self.assertEqual(rec_dup1["id"], "20261230120000-dup")
            self.assertEqual(rec_dup2["id"], "20261230120000-dup-2")
            self.assertTrue((root / EVIDENCE_REL / rec_dup1["id"] / "record.json").is_file())
            self.assertTrue((root / EVIDENCE_REL / rec_dup2["id"] / "record.json").is_file())

    def test_evidence_timeout_records_no_exit_code_with_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")

            def slow_runner(cmd: str, cwd: str, timeout: int):
                raise subprocess.TimeoutExpired(cmd, timeout)

            rec = evidence.add_evidence(root, "slow-cmd", "slow", runner=slow_runner, timeout=1)
            self.assertIsNone(rec["exit_code"])
            self.assertIn("timeout", rec.get("error", ""))
            self.assertTrue((root / EVIDENCE_REL / rec["id"] / "record.json").is_file())

    def test_evidence_real_timeout_kills_and_records_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            cmd = py_cmd("import time; time.sleep(5)")
            started = time.monotonic()
            rec = evidence.add_evidence(root, cmd, "real-timeout", timeout=1)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 4.0, "超时应杀进程树并快速返回")
            self.assertIsNone(rec["exit_code"])
            self.assertIn("timeout", rec.get("error", ""))
            self.assertEqual(rec["platform"], evidence.current_platform())
            self.assertTrue(
                (root / EVIDENCE_REL / rec["id"] / "record.json").is_file()
            )

    def test_evidence_exec_error_records_no_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")

            def broken_runner(cmd: str, cwd: str, timeout: int):
                raise OSError("boom")

            rec = evidence.add_evidence(root, "cmd", "err", runner=broken_runner)
            self.assertIsNone(rec["exit_code"])
            self.assertIn("OSError", rec.get("error", ""))

    def test_evidence_runner_type_error_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            calls = []

            def bad_runner(cmd: str, cwd: str, timeout: int):
                calls.append(cmd)
                raise TypeError("runner internal bug")

            rec = evidence.add_evidence(root, "cmd-once", "typeerr", runner=bad_runner)
            self.assertEqual(len(calls), 1, "TypeError 不应触发重复执行")
            self.assertIsNone(rec["exit_code"])
            self.assertIn("TypeError", rec.get("error", ""))


    def test_evidence_artifacts_record_exists_kind_size_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            artifact = root / "dist" / "app.bin"
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(b"hello-bin")
            outside = Path(tmp) / "outside.bin"
            outside.write_bytes(b"x")
            rec = evidence.add_evidence(
                root,
                py_cmd("print('ok')"),
                "build",
                artifacts=["dist/app.bin", "dist/missing.bin", "dist", "../outside.bin"],
            )
            self.assertEqual(rec["exit_code"], 0)
            self.assertTrue(rec["artifact_found"])
            items = rec["artifacts"]
            self.assertEqual(len(items), 4)
            self.assertEqual(items[0]["path"], "dist/app.bin")
            self.assertTrue(items[0]["exists"])
            self.assertEqual(items[0]["kind"], "file")
            self.assertEqual(items[0]["size"], len(b"hello-bin"))
            self.assertEqual(
                items[0]["sha256"], hashlib.sha256(b"hello-bin").hexdigest()
            )
            self.assertFalse(items[1]["exists"])
            self.assertIsNone(items[1]["kind"])
            self.assertIsNone(items[1]["size"])
            self.assertIsNone(items[1]["sha256"])
            self.assertTrue(items[2]["exists"])
            self.assertEqual(items[2]["kind"], "dir")
            self.assertIsNone(items[2]["size"])
            self.assertIsNone(items[2]["sha256"])
            self.assertFalse(items[3]["exists"], "项目根之外的路径不视为产物")
            self.assertTrue(items[3].get("note"))
            on_disk = json.loads(
                (root / EVIDENCE_REL / rec["id"] / "record.json").read_text(encoding="utf-8")
            )
            self.assertEqual(on_disk, rec)
            self.assertEqual(rec["platform"], evidence.current_platform())

            # 单个字符串产物也接受
            single = evidence.add_evidence(
                root, py_cmd("print(1)"), "single", artifacts="dist/app.bin"
            )
            self.assertTrue(single["artifact_found"])
            self.assertEqual(len(single["artifacts"]), 1)

            # 未指定产物 → 空列表 + artifact_found=false
            none_rec = evidence.add_evidence(root, py_cmd("print(1)"), "none")
            self.assertEqual(none_rec["artifacts"], [])
            self.assertFalse(none_rec["artifact_found"])

            # 全部缺失 → artifact_found=false（即使 exit_code=0）
            miss = evidence.add_evidence(
                root, py_cmd("print(1)"), "miss", artifacts=["dist/nope.bin"]
            )
            self.assertEqual(miss["exit_code"], 0)
            self.assertFalse(miss["artifact_found"])

            # 0 字节文件存在也算检测到
            write_text(root / "dist" / "empty.txt", "")
            zero = evidence.add_evidence(
                root, py_cmd("print(1)"), "zero", artifacts=["dist/empty.txt"]
            )
            self.assertTrue(zero["artifacts"][0]["exists"])
            self.assertEqual(zero["artifacts"][0]["size"], 0)
            self.assertTrue(zero["artifact_found"])


class PlansCheckTest(unittest.TestCase):
    def test_check_valid_doc_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "verify-fix")
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="- 修复后重新运行测试通过，证据 id: {}".format(rec["id"]),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n- 261230 12:10:00 ✅已完成全部任务：验证通过并固化证据",
            )
            path = make_plan(root, "20261230-bug-demo", doc)
            self.assertEqual(plans_cmd.check(root, path), [])
            # 传 str 路径也接受
            self.assertEqual(plans_cmd.check(root, str(path)), [])

    def test_check_valid_doc_without_space_around_slash_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(status="in_progress", progress_heading="当前状态/下一步")
            path = make_plan(root, "20261230-demo", doc)
            self.assertEqual(plans_cmd.check(root, path), [])

    def test_check_bad_section_order_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            sections = [
                ("背景", "背景说明"),
                ("设计", "设计说明"),
                ("目标", "- 目标一"),
                ("任务", tasks_table(task_row())),
                ("验证", "无"),
                ("当前状态 / 下一步", "- 下一步"),
                ("进展", "- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表"),
            ]
            doc = make_doc(status="in_progress", sections=sections)
            path = make_plan(root, "20261230-bad-order", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(problems, "章节乱序应报问题")
            joined = "\n".join(problems)
            self.assertIn("顺序", joined)

    def test_check_missing_section_and_frontmatter_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            sections = [
                ("背景", "背景说明"),
                ("目标", "- 目标一"),
                ("设计", "设计说明"),
                ("任务", tasks_table(task_row())),
                ("验证", "无"),
                ("当前状态 / 下一步", "- 下一步"),
            ]
            doc = make_doc(status="in_progress", sections=sections)
            path = make_plan(root, "20261230-missing-progress", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(any("进展" in p for p in problems), problems)

            # 缺 frontmatter 字段
            no_priority = make_doc(status="draft").replace("priority: P1\n", "")
            path2 = make_plan(root, "20261230-no-priority", no_priority)
            problems2 = plans_cmd.check(root, path2)
            self.assertTrue(any("priority" in p for p in problems2), problems2)

            # status 非法
            bad_status = make_doc(status="weird")
            path3 = make_plan(root, "20261230-bad-status", bad_status)
            problems3 = plans_cmd.check(root, path3)
            self.assertTrue(any("status" in p for p in problems3), problems3)

            # 文件不存在
            problems4 = plans_cmd.check(root, root / "plans" / "nope.md")
            self.assertTrue(problems4)

    def test_check_progress_lines_need_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n- 没有时间戳的一行",
            )
            path = make_plan(root, "20261230-no-ts", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(problems)
            self.assertTrue(any("时间戳" in p for p in problems), problems)

            # 时间戳格式非法（月份越界）也报
            doc2 = make_doc(progress="- 261331 25:61:61 ✅创建待办：坏时间戳")
            path2 = make_plan(root, "20261230-bad-ts", doc2)
            problems2 = plans_cmd.check(root, path2)
            self.assertTrue(problems2, "非法时间戳应报问题")

    def test_check_progress_new_format_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            good = (
                "- 261231 09:05:30 ✅已完成任务4：在 Windows 实机构建通过并检测到新产物，已固化证据 ev-xxx\n"
                "- 261231 10:12:00 ❌方案A不可行：gdb 交互模式挂死，改用批处理模式采集日志\n"
                "- 261231 11:00:00 ℹ️补充信息：已核对日志时间戳，下一步复验 Linux 端\n"
                "- 2026-12-30 12:00:00 ✅旧时间格式兼容：沿用旧日期时间格式但使用新标识与结论\n"
                "- 20261230 12:00:00 ✅紧凑旧时间格式：YYYYMMDD HH:mm:ss 兼容\n"
                "- 261231 12:00:00 ✅英文冒号兼容: detail 使用英文冒号分隔\n"
            )
            good_doc = make_doc(progress=good)
            self.assertEqual(
                plans_cmd.check(root, make_plan(root, "20261230-progress-good", good_doc)),
                [],
            )
            # 模板占位符 {{datetime}} 跳过时间校验
            tpl_doc = make_doc(
                progress="- {{datetime}} ✅创建待办：已登记背景、目标与任务表"
            )
            self.assertEqual(
                plans_cmd.check(root, make_plan(root, "20261230-progress-tpl", tpl_doc)),
                [],
            )
            # 详细说明恰好 150 字符通过
            exact = "- 261231 12:00:00 ✅恰好一百五十字：{}".format("字" * 150)
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-progress-150", make_doc(progress=exact))
                ),
                [],
            )
            bad_cases = {
                "too-long": (
                    "- 261231 12:00:00 ✅详细说明超长：{}".format("字" * 151),
                    "超过 150",
                ),
                "old-no-marker": ("- 2026-12-30 12:00:00 创建待办", "标识"),
                "wrong-marker": ("- 261231 12:00:00 √已完成任务4：详细说明", "标识"),
                "x-marker": ("- 261231 12:00:00 x已完成任务4：详细说明", "标识"),
                "no-conclusion": ("- 261231 12:00:00 ✅：详细说明", "缺少一句话结论"),
                "no-colon": ("- 261231 12:00:00 ✅已完成任务4 详细说明", "缺少 `：`"),
                "no-detail": ("- 261231 12:00:00 ✅已完成任务4：", "缺少详细说明"),
                "bad-time-shape": (
                    "- 26-12-31 12:00:00 ✅已完成任务4：详细说明",
                    "时间戳",
                ),
                "bad-time-value": (
                    "- 261332 25:61:61 ✅已完成任务4：详细说明",
                    "时间戳非法",
                ),
            }
            for name, (progress, expected) in bad_cases.items():
                problems = plans_cmd.check(
                    root,
                    make_plan(
                        root,
                        "20261230-progress-" + name,
                        make_doc(progress=progress),
                    ),
                )
                joined = "\n".join(problems)
                self.assertTrue(problems, "{} 应报错".format(name))
                self.assertIn(expected, joined, "{}: {}".format(name, problems))

    def test_check_fixed_frontmatter_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 合法 canonical 文档通过（含模板行内注释也可解析）
            canonical = make_doc(type_="bug", status="in_progress")
            path = make_plan(root, "20261230-fm-ok", canonical)
            self.assertEqual(plans_cmd.check(root, path), [])
            commented = canonical.replace(
                "type: bug\n",
                "type: bug            # bug | feature | chore | docs\n",
            ).replace(
                "status: in_progress\n",
                "status: in_progress  # draft | in_progress | need-manual-verify | completed | aborted\n",
            ).replace("priority: P1\n", "priority: P1         # P0 | P1 | P2\n")
            path_c = make_plan(root, "20261230-fm-comment", commented)
            self.assertEqual(plans_cmd.check(root, path_c), [])

            # 缺字段
            missing = make_doc().replace("created: 2026-12-30\n", "")
            problems = plans_cmd.check(root, make_plan(root, "20261230-fm-missing", missing))
            self.assertTrue(any("缺少字段: created" in p for p in problems), problems)
            # 额外字段
            extra = make_doc().replace("created: 2026-12-30\n", "created: 2026-12-30\nowner: me\n")
            problems = plans_cmd.check(root, make_plan(root, "20261230-fm-extra", extra))
            self.assertTrue(any("未知字段" in p and "owner" in p for p in problems), problems)
            # 非法 type
            for bad_type in ("task", "Bug", ""):
                bad = make_doc().replace("type: feature\n", "type: {}\n".format(bad_type) if bad_type else "")
                problems = plans_cmd.check(root, make_plan(root, "20261230-fm-type-" + (bad_type or "empty"), bad))
                self.assertTrue(
                    any("type" in p for p in problems), "{}: {}".format(bad_type, problems)
                )
            # 非法 priority
            bad_pri = make_doc().replace("priority: P1\n", "priority: P3\n")
            problems = plans_cmd.check(root, make_plan(root, "20261230-fm-pri", bad_pri))
            self.assertTrue(any("priority" in p for p in problems), problems)
            # 非法 created：格式 / 非真实日期
            for bad_created in ("2026/12/30", "2026-13-40", "20261230"):
                bad = make_doc().replace("created: 2026-12-30\n", "created: {}\n".format(bad_created))
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-fm-created-" + bad_created.replace("/", "_"), bad)
                )
                self.assertTrue(
                    any("created" in p for p in problems), "{}: {}".format(bad_created, problems)
                )

    def test_check_tasks_table_format_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 未勾选 [ ]、对勾 [✓]、旧写法 [x]/[X]/[✔] 与单元格内 `- [ ]` 均接受
            ok = make_doc(
                tasks=tasks_table(
                    task_row(" ", "任务一"),
                    task_row("✓", "任务二"),
                    task_row("x", "任务三"),
                    task_row("X", "任务四"),
                    task_row("✔", "任务五"),
                    "| - [ ] 任务六 | {} |".format(DEFAULT_ACCEPT),
                )
            )
            self.assertEqual(plans_cmd.check(root, make_plan(root, "20261230-task-ok", ok)), [])
            # 允许省略首尾竖线、表头/单元格带空格
            rows = make_doc().split("## 任务\n")[1].split("\n## 验证")[0]
            self.assertIn("| 任务项 | 验收标准 |", rows)
            no_outer = make_doc(
                tasks="任务项 | 验收标准\n--- | ---\n[ ] 任务一 | {}".format(DEFAULT_ACCEPT)
            )
            self.assertEqual(
                plans_cmd.check(root, make_plan(root, "20261230-task-no-outer-pipe", no_outer)),
                [],
            )
            # 解析结果：对勾/旧写法按已完成处理，未勾选为 False
            ok_tasks = ok.split("## 任务\n")[1].split("\n## 验证")[0]
            items, problems = plans_cmd._parse_tasks(ok_tasks)
            self.assertEqual(problems, [])
            self.assertEqual(
                [checked for _t, _a, checked in items],
                [False, True, True, True, True, False],
            )

    def test_check_old_checkbox_list_rejected_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            for name, tasks in (
                ("old-unchecked", "- [ ] 任务一"),
                ("old-checked", "- [x] 任务一\n- [ ] 任务二"),
                ("plain", "- 任务一\n- [ ] 任务二"),
                ("placeholder", "（待补充任务）"),
            ):
                doc = make_doc(tasks=tasks)
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-task-" + name, doc)
                )
                joined = "\n".join(problems)
                self.assertTrue(problems, "{} 应被拒绝".format(name))
                self.assertIn("任务项", joined, name)
                self.assertIn("验收标准", joined, name)
                self.assertIn("表格", joined, name)
                self.assertIn("[ ]", joined, name)

    def test_check_task_table_malformed_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            cases = {
                "bad-header": (
                    "| 任务 | 验收 |\n| --- | --- |\n| [ ] 任务一 | {} |".format(DEFAULT_ACCEPT),
                    ["任务项", "验收标准"],
                ),
                "no-sep": (
                    "| 任务项 | 验收标准 |\n| [ ] 任务一 | {} |".format(DEFAULT_ACCEPT),
                    ["分隔行"],
                ),
                "no-data": (
                    "| 任务项 | 验收标准 |\n| --- | --- |",
                    ["至少需要一行"],
                ),
                "three-cols": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| [ ] 任务一 | {} | 多余 |".format(
                        DEFAULT_ACCEPT
                    ),
                    ["两列"],
                ),
                "no-marker": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| 任务一 | {} |".format(
                        DEFAULT_ACCEPT
                    ),
                    ["任务项", "[✓]", "[ ]"],
                ),
                "bad-marker": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| [❌] 任务一 | {} |".format(
                        DEFAULT_ACCEPT
                    ),
                    ["对勾", "[✓]"],
                ),
                "empty-task": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| [ ]  | {} |".format(
                        DEFAULT_ACCEPT
                    ),
                    ["缺少任务内容"],
                ),
                "empty-accept": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| [ ] 任务一 |  |",
                    ["验收标准", "不能为空"],
                ),
                "placeholder": (
                    "| 任务项 | 验收标准 |\n| --- | --- |\n| [ ] 任务一 | （验收标准写这里） |",
                    ["占位符"],
                ),
            }
            for name, (tasks, expected) in cases.items():
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-task-" + name, make_doc(tasks=tasks))
                )
                joined = "\n".join(problems)
                self.assertTrue(problems, "{} 应被拒绝".format(name))
                for token in expected:
                    self.assertIn(token, joined, "{}: {}".format(name, problems))

    def test_check_acceptance_material_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            good_rows = {
                "build-artifact": task_row(
                    " ",
                    "构建 Linux 版",
                    "真实执行构建命令 exit_code=0 且检测到新构建产物 dist/app.bin"
                    "（--artifact，artifact_found=true）",
                ),
                "compile-generated": task_row(
                    " ",
                    "编译工程",
                    "执行 cmake --build build exit_code=0，检测到生成文件 build/app",
                ),
                "deploy-version": task_row(
                    " ",
                    "部署到测试机",
                    "确认部署成功，核对部署路径 /opt/app 文件版本号/哈希与本次产物一致并留日志证据",
                ),
                "ui-screenshot": task_row(
                    " ", "删除弹窗多余文字", "有修复前后对比截图（同名附件目录，前后各一张）"
                ),
                "general-log": task_row(
                    " ", "整理文档", "运行 pytest 并保存日志附件，断言测试通过"
                ),
                "dependency-install-not-deploy": task_row(
                    " ",
                    "安装依赖并运行测试",
                    "执行 pytest 并保存日志附件，断言通过（exit_code=0）",
                ),
            }
            for name, row in good_rows.items():
                doc = make_doc(tasks=tasks_table(row))
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-acc-ok-" + name, doc)
                )
                self.assertEqual(problems, [], "{} 应通过: {}".format(name, problems))

            bad_rows = {
                "vague-done": ("任务一", "完成", "实际材料证明"),
                "vague-already": ("任务一", "已完成", "实际材料证明"),
                "vague-pass": ("任务一", "验证通过", "实际材料证明"),
                "vague-script": ("任务一", "有构建脚本", "实际材料证明"),
                "vague-manifest": ("任务一", "能力清单列出命令", "实际材料证明"),
                "vague-capability": ("任务一", "识别到能力", "实际材料证明"),
                "manifest-not-run": (
                    "任务一",
                    "能力清单列出命令，尚未执行构建",
                    "实际材料证明",
                ),
                "build-no-artifact": (
                    "构建 Linux 版",
                    "真实执行构建命令，exit_code=0 构建成功，日志已保存",
                    "产物",
                ),
                "build-no-exec": (
                    "构建 Linux 版",
                    "检测到构建产物 dist/app.bin 并留存日志",
                    "构建类",
                ),
                "deploy-no-version": (
                    "部署到测试机",
                    "执行部署命令 exit_code=0 并保存日志附件",
                    "新版本",
                ),
                "ui-no-screenshot": (
                    "修改弹窗文案",
                    "界面显示新文案已更新并留存日志",
                    "截图",
                ),
            }
            for name, (task, accept, expected) in bad_rows.items():
                doc = make_doc(tasks=tasks_table(task_row(" ", task, accept)))
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-acc-bad-" + name, doc)
                )
                joined = "\n".join(problems)
                self.assertTrue(problems, "{} 应被拒绝".format(name))
                self.assertIn(expected, joined, "{}: {}".format(name, problems))

    def test_status_enum_final_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            self.assertEqual(
                plans_cmd.ALLOWED_STATUS,
                ("draft", "in_progress", "need-manual-verify", "completed", "aborted"),
            )
            self.assertEqual(plans_cmd.ARCHIVE_STATUS, ("completed", "aborted"))
            # done / checked / 旧 needs-manual-verify 均非法
            for index, bad in enumerate(("done", "checked", "needs-manual-verify")):
                doc = make_doc(type_="docs", status=bad, verify="已完成")
                problems = plans_cmd.check(
                    root, make_plan(root, "20261230-old-status-{}".format(index), doc)
                )
                joined = "\n".join(problems)
                self.assertIn("status 非法", joined)
                self.assertIn(bad, joined)
                self.assertIn("completed", joined)
                self.assertIn("need-manual-verify", joined)
            stem = "20261230-completed-ok"
            write_text(root / "plans" / stem / "verify.log", "all green\n")
            completed = make_doc(
                type_="docs",
                status="completed",
                verify="校验日志：`plans/{}/verify.log`，已校验通过".format(stem),
            )
            self.assertEqual(
                plans_cmd.check(root, make_plan(root, stem, completed)), []
            )

    def test_check_progress_requires_leading_dash_and_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 缺 `- ` 前缀
            no_dash = make_doc(progress="261230 12:00:00 ✅创建待办：已登记背景、目标与任务表")
            problems = plans_cmd.check(root, make_plan(root, "20261230-progress-nodash", no_dash))
            self.assertTrue(any("时间戳" in p or "`- `" in p for p in problems), problems)
            # 只有时间戳没有内容？仍视为格式合法；缺时间戳报错
            no_ts = make_doc(progress="- 创建待办")
            problems = plans_cmd.check(root, make_plan(root, "20261230-progress-nots", no_ts))
            self.assertTrue(any("时间戳" in p for p in problems), problems)
            # 进展章节为空 → 至少要一条
            empty = make_doc(progress="")
            problems = plans_cmd.check(root, make_plan(root, "20261230-progress-empty", empty))
            self.assertTrue(any("至少需要一条" in p for p in problems), problems)
            # 缩进续行允许；缩进列表项不允许
            cont = make_doc(
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n  继续说明（缩进续行）\n  - 缩进列表项"
            )
            problems = plans_cmd.check(root, make_plan(root, "20261230-progress-cont", cont))
            self.assertEqual(len([p for p in problems if "进展" in p]), 1, problems)

    def test_check_valid_canonical_doc_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = (
                "---\n"
                "type: bug            # bug | feature | chore | docs\n"
                "status: in_progress  # draft | in_progress | need-manual-verify | completed | aborted\n"
                "priority: P1         # P0 | P1 | P2\n"
                "created: 2026-12-30    # YYYY-MM-DD\n"
                "---\n\n"
                "# 启动崩溃\n\n"
                "## 背景\n现象说明\n\n"
                "## 目标\n- 修复后正常启动\n\n"
                "## 设计\n定位根因并修复\n\n"
                "## 任务\n"
                "| 任务项 | 验收标准 |\n"
                "| --- | --- |\n"
                "| [ ] 复现并留证据 | 执行复现命令并留证据 id，日志附件断言预期失败 |\n"
                "| [✓] 定位根因 | 修复后执行验证命令并留日志附件，断言测试通过 |\n\n"
                "## 验证\n（待验证）\n\n"
                "## 当前状态 / 下一步\n- 继续复现\n\n"
                "## 进展\n- 261230 10:00:00 ✅创建待办：已登记背景、目标与任务表，开始复现\n"
            )
            path = make_plan(root, "20261230-canonical", doc)
            self.assertEqual(plans_cmd.check(root, path), [])

    def test_check_user_verification_table_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-user-verify"
            write_text(root / "plans" / stem / "verify.log", "user verified\n")
            verify = (
                "用户验证轮次：\n\n"
                "| 轮次 | 日期时间 | 验证人 | 操作/场景 | 结果 |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 1 | 2026-12-30 13:00:00 | 用户 | 真机复现 | 通过 |\n"
                "\n日志：`plans/{}/verify.log`\n".format(stem)
            )
            doc = make_doc(type_="bug", status="completed", verify=verify)
            path = make_plan(root, stem, doc)
            self.assertEqual(plans_cmd.check(root, path), [])

    def test_check_media_attachment_passes_as_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-media"
            write_text(
                root / "plans" / stem / "01-修复后截图.png",
                "fake-png",
            )
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="人工审核截图：`plans/{}/01-修复后截图.png`".format(stem),
            )
            path = make_plan(root, stem, doc)
            self.assertEqual(plans_cmd.check(root, path), [])

            # 附件存在但验证章节未提及时仍拒绝
            doc2 = make_doc(type_="bug", status="completed", verify="已验证")
            path2 = make_plan(root, stem + "-unmentioned", doc2)
            write_text(
                root / "plans" / (stem + "-unmentioned") / "01.png",
                "fake-png",
            )
            problems = plans_cmd.check(root, path2)
            self.assertTrue(any("验证记录" in p for p in problems), problems)

    def test_check_fake_evidence_id_without_record_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="已验证，证据 id: {}".format(fake_evidence_id()),
            )
            path = make_plan(root, "20261230-bug-fake-evidence", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(any("验证记录" in p for p in problems), problems)

            result = plans_cmd.archive(root)
            self.assertEqual(result["archived"], [])
            self.assertEqual(len(result["refused"]), 1)
            refused = result["refused"][0]
            self.assertEqual(refused["path"], "plans/20261230-bug-fake-evidence.md")
            self.assertTrue(any("验证记录" in r for r in refused["reasons"]), refused)
            self.assertTrue(path.is_file())

    def test_check_failed_user_verification_round_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            verify_fail = (
                "用户验证轮次：\n\n"
                "| 轮次 | 日期时间 | 验证人 | 操作/场景 | 结果 |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 1 | 2026-12-30 13:00:00 | 用户 | 真机复现 | 不通过 |\n"
            )
            for name, result in (("fail", "不通过"), ("pass", "通过")):
                stem = "20261230-user-verify-" + name
                write_text(root / "plans" / stem / "verify.log", "round log\n")
                doc = make_doc(
                    type_="bug",
                    status="completed",
                    verify=verify_fail.replace("不通过", result)
                    + "\n日志：`plans/{}/verify.log`\n".format(stem),
                )
                path = make_plan(root, stem, doc)
                problems = plans_cmd.check(root, path)
                if name == "fail":
                    self.assertTrue(
                        any("验证记录" in p for p in problems), problems
                    )
                else:
                    self.assertEqual(problems, [])

    def test_completed_non_bug_requires_persistent_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(type_="docs", status="completed", verify="已完成")
            path = make_plan(root, "20261230-docs-completed-no-evidence", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(any("固化校验证据" in p for p in problems), problems)

    def test_check_need_manual_verify_bug_doc_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(
                type_="bug",
                status="need-manual-verify",
                verify="无法实测（缺真机）；待人工复验：在真实大屏执行场景 1",
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n"
                "- 261230 12:20:00 ℹ️需要人工复验：当前环境无法实测，待人工复验",
            )
            path = make_plan(root, "20261230-bug-manual", doc)
            self.assertEqual(
                plans_cmd.check(root, path),
                [],
                "need-manual-verify 是合法状态，且不要求验证记录",
            )

    def test_completed_terminal_status_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "completed-ok")
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="- 修复后测试通过，证据 id: {}".format(rec["id"]),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n"
                "- 261230 12:10:00 ✅任务完成待校验：等待校验\n"
                "- 261230 12:20:00 ✅校验通过并完成：已固化持久证据",
            )
            path = make_plan(root, "20261230-bug-completed", doc)
            self.assertEqual(plans_cmd.check(root, path), [])

            # completed 任意 type 均须固化校验证据（仅口头声称不够）
            tmp_doc = make_plan(
                root,
                "20261230-bug-completed-nov",
                make_doc(
                    type_="bug",
                    status="completed",
                    verify="仅口头声称已校验通过",
                ),
            )
            problems = plans_cmd.check(root, tmp_doc)
            self.assertTrue(any("固化校验证据" in p for p in problems), problems)
            self.assertFalse(any("status" in p for p in problems), problems)

    def test_completed_requires_all_tasks_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "completed-tasks")
            verify = "证据 id: {}".format(rec["id"])
            partial = make_doc(
                type_="feature",
                status="completed",
                tasks=tasks_table(
                    task_row("✓", "任务一"),
                    task_row(" ", "任务二"),
                ),
                verify=verify,
            )
            problems = plans_cmd.check(
                root, make_plan(root, "20261230-completed-unchecked", partial)
            )
            joined = "\n".join(problems)
            self.assertIn("所有行必须已勾选", joined)
            self.assertIn("need-manual-verify", joined)
            self.assertIn("任务二", joined)
            all_done = make_doc(
                type_="feature",
                status="completed",
                tasks=tasks_table(
                    task_row("✓", "任务一"),
                    task_row("✓", "任务二"),
                ),
                verify=verify,
            )
            self.assertEqual(
                plans_cmd.check(root, make_plan(root, "20261230-completed-all-done", all_done)),
                [],
            )

    def test_completed_requires_persistent_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 任意 type 置 completed 都必须固化校验证据（不能仅文字声明）
            doc = make_doc(type_="feature", status="completed", verify="已完成，校验通过")
            path = make_plan(root, "20261230-feat-completed-no-evidence", doc)
            problems = plans_cmd.check(root, path)
            self.assertTrue(any("固化校验证据" in p for p in problems), problems)

            # bug 仅有用户验证轮次表格、无持久化产物 → 仍拒绝 completed
            verify_table = (
                "用户验证轮次：\n\n"
                "| 轮次 | 日期时间 | 验证人 | 操作/场景 | 结果 |\n"
                "| --- | --- | --- | --- | --- |\n"
                "| 1 | 2026-12-30 13:00:00 | 用户 | 真机复现 | 通过 |\n"
            )
            bug_doc = make_doc(type_="bug", status="completed", verify=verify_table)
            bug_path = make_plan(root, "20261230-bug-completed-table-only", bug_doc)
            bug_problems = plans_cmd.check(root, bug_path)
            self.assertTrue(
                any("固化校验证据" in p for p in bug_problems), bug_problems
            )

            # 归档同样拒绝（不移动文档）
            result = plans_cmd.archive(root)
            self.assertEqual(result["archived"], [])
            self.assertEqual(
                sorted(item["path"] for item in result["refused"]),
                [
                    "plans/20261230-bug-completed-table-only.md",
                    "plans/20261230-feat-completed-no-evidence.md",
                ],
            )
            self.assertTrue(path.is_file())
            self.assertTrue(bug_path.is_file())

            # 同名附件目录里的持久文件（非媒体也可，如日志）被验证章节引用 → 通过
            stem = "20261230-feat-completed-log"
            write_text(root / "plans" / stem / "check.log", "all checks passed\n")
            ok_doc = make_doc(
                type_="feature",
                status="completed",
                verify="复核日志：`plans/{}/check.log`，校验通过".format(stem),
            )
            ok_path = make_plan(root, stem, ok_doc)
            self.assertEqual(plans_cmd.check(root, ok_path), [])

    def _write_platform_record(
        self,
        root: Path,
        evidence_id: str,
        platform: str,
        artifact_rel: str | None = None,
        exit_code: int = 0,
    ) -> None:
        artifacts = []
        if artifact_rel:
            target = root / artifact_rel
            write_text(target, "artifact-{}-{}".format(platform, evidence_id))
            data = target.read_bytes()
            artifacts.append(
                {
                    "path": artifact_rel,
                    "exists": True,
                    "kind": "file",
                    "size": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        write_text(
            root / EVIDENCE_REL / evidence_id / "record.json",
            json.dumps(
                {
                    "id": evidence_id,
                    "ts": "2026-12-30T12:00:00+08:00",
                    "cmd": "build",
                    "cwd": str(root.resolve()),
                    "platform": platform,
                    "exit_code": exit_code,
                    "stdout_head": "ok",
                    "stderr_head": "",
                    "stdout_sha256": "0" * 64,
                    "stderr_sha256": "0" * 64,
                    "artifacts": artifacts,
                    "artifact_found": any(a["exists"] for a in artifacts),
                },
                ensure_ascii=False,
            ),
        )

    def test_cross_platform_requirement_detection(self):
        self.assertEqual(
            plans_cmd._cross_platform_requirement("双端构建验证"),
            ["windows", "linux"],
        )
        self.assertEqual(
            plans_cmd._cross_platform_requirement("支持 Windows 与 Linux 构建"),
            ["windows", "linux"],
        )
        self.assertEqual(
            plans_cmd._cross_platform_requirement("跨平台需求，需覆盖 macOS 实机"),
            ["two-distinct"],
        )
        self.assertIsNone(plans_cmd._cross_platform_requirement("单平台普通待办"))
        self.assertEqual(plans_cmd._evidence_record_platform({}), "")
        self.assertEqual(plans_cmd._evidence_record_platform({"platform": "any"}), "")

    def test_checked_cross_platform_requires_windows_and_linux_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            host = evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            win_artifact = "dist/win/app.exe"
            linux_artifact = "dist/linux/app"
            write_text(root / win_artifact, "win-bin")
            write_text(root / linux_artifact, "linux-bin")
            host_artifact = win_artifact if host == "windows" else linux_artifact
            # 当前主机证据（真实落盘，含构建产物）
            rec_host = evidence.add_evidence(
                root, py_cmd("print('ok')"), "cross-host", artifacts=[host_artifact]
            )
            self.assertEqual(rec_host["platform"], host)
            win_id = (
                rec_host["id"]
                if host == "windows"
                else "20261230120001-cross-win"
            )
            linux_id = (
                rec_host["id"]
                if host == "linux"
                else "20261230120002-cross-linux"
            )
            if host != "windows":
                self._write_platform_record(
                    root, win_id, "windows", artifact_rel=win_artifact
                )
            if host != "linux":
                self._write_platform_record(
                    root, linux_id, "linux", artifact_rel=linux_artifact
                )
            cross_tasks = tasks_table(
                task_row("✓", "在 Windows 实机构建并留产物证据", BUILD_ACCEPT),
                task_row("✓", "在 Linux 实机/CI 构建并留产物证据", BUILD_ACCEPT),
            )

            stem_one = "20261230-cross-only-host"
            doc_one = make_doc(
                type_="feature",
                status="completed",
                title="双端构建能力验证",
                background="Windows 与 Linux 双端都需要构建",
                tasks=cross_tasks,
                verify="当前主机实测，证据 id: {}".format(rec_host["id"]),
            )
            path_one = make_plan(root, stem_one, doc_one)
            problems = plans_cmd.check(root, path_one)
            joined = "\n".join(problems)
            self.assertIn("跨平台待办 completed 需要 Windows 与 Linux 各自持久证据", joined)
            self.assertIn("已发现平台：{}".format(host), joined)
            self.assertIn("跨平台构建验收", joined)
            self.assertIn(
                "Linux 端" if other == "linux" else "Windows 端", joined
            )
            # archive 拒绝归档
            archived = plans_cmd.archive(root, dry_run=True)
            refused_paths = [item["path"] for item in archived["refused"]]
            self.assertIn("plans/{}.md".format(stem_one), refused_paths)
            self.assertNotIn(
                "plans/{}.md".format(stem_one),
                [item["src"] for item in archived["archived"]],
            )

            # 双端构建成功且各有产物证据 → 通过
            stem_two = "20261230-cross-both"
            doc_two = make_doc(
                type_="feature",
                status="completed",
                title="双端构建能力验证",
                background="Windows 与 Linux 双端都需要构建",
                tasks=cross_tasks,
                verify="Windows 证据 id: {}；Linux 证据 id: {}".format(
                    win_id, linux_id
                ),
            )
            path_two = make_plan(root, stem_two, doc_two)
            self.assertEqual(plans_cmd.check(root, path_two), [])
            result = plans_cmd.archive(root, dry_run=True)
            self.assertNotIn(
                "plans/{}.md".format(stem_two),
                [item["path"] for item in result["refused"]],
            )
            self.assertIn(
                "plans/{}.md".format(stem_two),
                [item["src"] for item in result["archived"]],
            )

            # 旧证据记录（无 platform 字段）视为未知，不能替代另一端
            legacy_id = "20261230120003-legacy"
            write_text(
                root / EVIDENCE_REL / legacy_id / "record.json",
                json.dumps({"id": legacy_id, "exit_code": 0, "cmd": "x"}),
            )
            stem_three = "20261230-cross-legacy"
            doc_three = make_doc(
                type_="feature",
                status="completed",
                title="跨平台构建",
                tasks=cross_tasks,
                verify="证据 id: {} 与 {}".format(rec_host["id"], legacy_id),
            )
            path_three = make_plan(root, stem_three, doc_three)
            problems_three = plans_cmd.check(root, path_three)
            self.assertTrue(
                any("跨平台待办 completed" in p for p in problems_three),
                problems_three,
            )

            # 非跨平台待办不受影响（仅当前主机证据即可，非构建类无需产物）
            stem_plain = "20261230-plain-checked"
            doc_plain = make_doc(
                type_="feature",
                status="completed",
                title="普通单端需求",
                verify="证据 id: {}".format(rec_host["id"]),
            )
            path_plain = make_plan(root, stem_plain, doc_plain)
            self.assertEqual(plans_cmd.check(root, path_plain), [])
            self.assertNotEqual(other, host)

    def test_cross_platform_tasks_need_per_platform_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 跨平台但任务未按端拆分 → 拒绝（与状态无关）
            doc_bad = make_doc(
                status="in_progress",
                title="双端构建支持",
                background="需要支持 Windows 与 Linux 双端",
                tasks=tasks_table(task_row(" ", "在双端构建并验证", BUILD_ACCEPT)),
            )
            problems = plans_cmd.check(
                root, make_plan(root, "20261230-cross-unsplit", doc_bad)
            )
            self.assertIn(
                "跨平台待办的任务需按端拆分（分别列出 Windows 端与 Linux 端任务）",
                problems,
            )
            # 同一行同时写两端不算拆分
            doc_same = make_doc(
                status="in_progress",
                title="双端构建支持",
                tasks=tasks_table(
                    task_row(" ", "在 Windows 与 Linux 双端构建并验证", BUILD_ACCEPT)
                ),
            )
            problems_same = plans_cmd.check(
                root, make_plan(root, "20261230-cross-same-line", doc_same)
            )
            self.assertTrue(
                any("按端拆分" in p for p in problems_same), problems_same
            )
            # 按端拆分后通过（in_progress 不要求证据）
            doc_ok = make_doc(
                status="in_progress",
                title="双端构建支持",
                background="需要支持 Windows 与 Linux 双端",
                tasks=tasks_table(
                    task_row(" ", "在 Windows 实机构建并留产物证据", BUILD_ACCEPT),
                    task_row(" ", "在 Linux 实机/CI 构建并留产物证据", BUILD_ACCEPT),
                ),
            )
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-cross-split-ok", doc_ok)
                ),
                [],
            )
            # 单平台待办不受拆分规则影响
            single = make_doc(
                status="in_progress", title="普通功能", tasks=tasks_table(task_row())
            )
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-single-ok", single)
                ),
                [],
            )

    def test_cross_platform_completed_requires_both_platforms_and_checked_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            host = evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            other_label = "Linux" if other == "linux" else "Windows"
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "cross-done-host")
            partial_accept = "执行实测命令并保存日志附件，证据 id 落盘"
            tasks_partial = tasks_table(
                task_row(
                    "✓",
                    "{} 端实测".format("Windows" if host == "windows" else "Linux"),
                    partial_accept,
                ),
                task_row(" ", "{} 端实测".format(other_label), partial_accept),
            )
            # 未勾选另一端 + completed → 拒绝并提示 need-manual-verify
            doc_done = make_doc(
                type_="feature",
                status="completed",
                title="双端功能对齐",
                background="Windows 与 Linux 双端",
                tasks=tasks_partial,
                verify="当前主机证据 id: {}".format(rec["id"]),
            )
            problems = plans_cmd.check(
                root, make_plan(root, "20261230-cross-done-partial", doc_done)
            )
            joined = "\n".join(problems)
            self.assertIn(
                "跨平台待办 completed 需要 Windows 与 Linux 各自持久证据", joined
            )
            self.assertTrue(
                any("need-manual-verify" in p for p in problems), problems
            )
            # 未实测端保持 [ ] 且状态 need-manual-verify → 通过
            doc_manual = make_doc(
                type_="feature",
                status="need-manual-verify",
                title="双端功能对齐",
                background="Windows 与 Linux 双端",
                tasks=tasks_partial,
                verify="{} 端未实测，待人工复验".format(other_label),
            )
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-cross-manual", doc_manual)
                ),
                [],
            )
            # 两端均勾选但仅单端证据 + completed → 拒绝
            doc_checked = make_doc(
                type_="feature",
                status="completed",
                title="双端功能对齐",
                background="Windows 与 Linux 双端",
                tasks=tasks_table(
                    task_row("✓", "Windows 端实测", "执行实测命令并保存日志附件，证据 id 落盘"),
                    task_row("✓", "Linux 端实测", "执行实测命令并保存日志附件，证据 id 落盘"),
                ),
                verify="当前主机证据 id: {}".format(rec["id"]),
            )
            problems_checked = plans_cmd.check(
                root, make_plan(root, "20261230-cross-checked-one", doc_checked)
            )
            self.assertTrue(
                any(
                    "跨平台待办 completed 需要 Windows 与 Linux 各自持久证据" in p
                    for p in problems_checked
                ),
                problems_checked,
            )

    def test_completed_build_requires_real_build_and_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            artifact_rel = "dist/app.bin"
            write_text(root / artifact_rel, "built")

            # 1) 仅 exit 0、无产物检测 → 拒绝（有构建脚本/命令清单不算完成）
            rec_no_art = evidence.add_evidence(
                root, py_cmd("print('built')"), "build-no-art"
            )
            doc1 = make_doc(
                type_="feature",
                status="completed",
                title="Linux 构建验证",
                tasks=tasks_table(task_row("✓", "构建并验证，留证据", BUILD_ACCEPT)),
                verify="构建成功，证据 id: {}".format(rec_no_art["id"]),
            )
            problems1 = plans_cmd.check(
                root, make_plan(root, "20261230-build-no-art", doc1)
            )
            self.assertIn(plans_cmd.BUILD_ACCEPTANCE_PROBLEM, problems1)

            # 2) exit 0 但声明的产物不存在 → 拒绝
            rec_missing = evidence.add_evidence(
                root,
                py_cmd("print('built')"),
                "build-missing-art",
                artifacts=["dist/missing.bin"],
            )
            doc2 = make_doc(
                type_="feature",
                status="completed",
                title="Linux 构建验证",
                tasks=tasks_table(task_row("✓", "构建并验证，留证据", BUILD_ACCEPT)),
                verify="构建成功，证据 id: {}".format(rec_missing["id"]),
            )
            problems2 = plans_cmd.check(
                root, make_plan(root, "20261230-build-missing-art", doc2)
            )
            self.assertIn(plans_cmd.BUILD_ACCEPTANCE_PROBLEM, problems2)

            # 3) 构建失败（exit != 0）即使检测到产物 → 拒绝
            rec_fail = evidence.add_evidence(
                root,
                py_cmd("import sys; sys.exit(2)"),
                "build-fail",
                artifacts=[artifact_rel],
            )
            doc3 = make_doc(
                type_="feature",
                status="completed",
                title="Linux 构建验证",
                tasks=tasks_table(task_row("✓", "构建并验证，留证据", BUILD_ACCEPT)),
                verify="构建命令，证据 id: {}".format(rec_fail["id"]),
            )
            problems3 = plans_cmd.check(
                root, make_plan(root, "20261230-build-fail", doc3)
            )
            self.assertIn(plans_cmd.BUILD_ACCEPTANCE_PROBLEM, problems3)

            # 4) exit 0 + 产物存在 → 通过并可归档
            rec_ok = evidence.add_evidence(
                root,
                py_cmd("print('built')"),
                "build-ok",
                artifacts=[artifact_rel],
            )
            self.assertEqual(rec_ok["exit_code"], 0)
            self.assertTrue(rec_ok["artifact_found"])
            doc4 = make_doc(
                type_="feature",
                status="completed",
                title="Linux 构建验证",
                tasks=tasks_table(task_row("✓", "构建并验证，留证据", BUILD_ACCEPT)),
                verify="构建成功并检测到产物，证据 id: {}".format(rec_ok["id"]),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n"
                "- 261230 12:30:00 ✅构建校验通过：构建成功并检测到产物",
            )
            path4 = make_plan(root, "20261230-build-ok", doc4)
            self.assertEqual(plans_cmd.check(root, path4), [])
            archived = plans_cmd.archive(root, dry_run=True)
            self.assertIn(
                "plans/20261230-build-ok.md",
                [item["src"] for item in archived["archived"]],
            )

            # 5) 非构建类 checked 保持原有行为（不要求产物）
            rec_plain = evidence.add_evidence(
                root, py_cmd("print('ok')"), "plain"
            )
            doc5 = make_doc(
                type_="docs",
                status="completed",
                title="文档整理",
                tasks=tasks_table(
                    task_row("✓", "整理文档", "核对文档 diff 文件并留附件，断言校验通过")
                ),
                verify="校验通过，证据 id: {}".format(rec_plain["id"]),
            )
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-docs-no-build", doc5)
                ),
                [],
            )

    def test_checked_cross_platform_build_requires_both_platform_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            host = evidence.current_platform()
            other = "linux" if host == "windows" else "windows"
            host_art = "dist/host.bin"
            write_text(root / host_art, "host-bin")
            rec_host = evidence.add_evidence(
                root, py_cmd("print('host')"), "cross-build-host", artifacts=[host_art]
            )
            win_id = rec_host["id"] if host == "windows" else "20261230120011-cross-build-win"
            linux_id = rec_host["id"] if host == "linux" else "20261230120012-cross-build-linux"
            if host != "windows":
                self._write_platform_record(
                    root, win_id, "windows", artifact_rel="dist/win-app.exe"
                )
            if host != "linux":
                self._write_platform_record(
                    root, linux_id, "linux", artifact_rel="dist/linux-app"
                )
            tasks = tasks_table(
                task_row("✓", "Windows 端真实构建并留产物证据", BUILD_ACCEPT),
                task_row("✓", "Linux 端真实构建并留产物证据", BUILD_ACCEPT),
            )
            doc_ok = make_doc(
                type_="feature",
                status="completed",
                title="双端构建支持",
                background="Windows 与 Linux 双端构建",
                tasks=tasks,
                verify="Windows 证据 id: {}；Linux 证据 id: {}".format(
                    win_id, linux_id
                ),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n"
                "- 261230 12:30:00 ✅两端构建校验通过：两端构建成功并检测到产物",
            )
            self.assertEqual(
                plans_cmd.check(
                    root, make_plan(root, "20261230-cross-build-ok", doc_ok)
                ),
                [],
            )

            # 另一端 exit 0 但无产物 → 拒绝并指出缺少该端产物证据
            other_no_art_id = "20261230120013-cross-build-noart"
            self._write_platform_record(root, other_no_art_id, other)
            if host == "windows":
                verify_bad = "Windows 证据 id: {}；Linux 证据 id: {}".format(
                    win_id, other_no_art_id
                )
            else:
                verify_bad = "Windows 证据 id: {}；Linux 证据 id: {}".format(
                    other_no_art_id, linux_id
                )
            doc_bad = make_doc(
                type_="feature",
                status="completed",
                title="双端构建支持",
                background="Windows 与 Linux 双端构建",
                tasks=tasks,
                verify=verify_bad,
            )
            problems = plans_cmd.check(
                root, make_plan(root, "20261230-cross-build-noart", doc_bad)
            )
            joined = "\n".join(problems)
            self.assertIn("跨平台构建验收", joined)
            self.assertIn("Linux 端" if other == "linux" else "Windows 端", joined)
            self.assertIn("artifact_found", joined)

    def test_checked_refuses_temp_evidence_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            cases = [
                ("tmp-path", "校验截图：tmp/screenshot.png"),
                (
                    "win-temp",
                    "校验截图：C:\\Users\\dev\\AppData\\Local\\Temp\\shot.png",
                ),
                ("env-temp", "校验截图：%TEMP%/shot.png"),
                ("unix-tmp", "校验截图：/tmp/shot.png"),
            ]
            for name, verify in cases:
                stem = "20261230-" + name
                doc = make_doc(type_="feature", status="completed", verify=verify)
                path = make_plan(root, stem, doc)
                problems = plans_cmd.check(root, path)
                self.assertTrue(
                    any("临时目录" in p for p in problems),
                    "{}: {}".format(name, problems),
                )
            result = plans_cmd.archive(root)
            self.assertEqual(result["archived"], [])
            self.assertEqual(len(result["refused"]), len(cases))
            for name, _ in cases:
                self.assertTrue(
                    (root / "plans" / ("20261230-" + name + ".md")).is_file(),
                    "临时目录证据的待办不应被归档",
                )

            # 即使同时存在持久证据，验证章节仍引用临时路径也拒绝
            stem = "20261230-temp-mixed"
            write_text(root / "plans" / stem / "ok.log", "ok\n")
            mixed_doc = make_doc(
                type_="feature",
                status="completed",
                verify="日志 ok.log 通过；中间截图 tmp/mid.png",
            )
            mixed_path = make_plan(root, stem, mixed_doc)
            mixed_problems = plans_cmd.check(root, mixed_path)
            self.assertTrue(
                any("临时目录" in p for p in mixed_problems), mixed_problems
            )

            # 普通词 template 不误判为临时目录
            stem_ok = "20261230-template-ok"
            write_text(root / "plans" / stem_ok / "check.log", "ok\n")
            ok_doc = make_doc(
                type_="feature",
                status="completed",
                verify="按 template 规范完成校验，日志 check.log",
            )
            ok_path = make_plan(root, stem_ok, ok_doc)
            self.assertEqual(plans_cmd.check(root, ok_path), [])


class PlansArchiveTest(unittest.TestCase):
    def test_completed_bug_doc_archived_after_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "completed-arch")
            stem = "20261230-bug-completed-arch"
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="证据 id: {}".format(rec["id"]),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n- 261230 12:10:00 ✅已完成全部任务：验证通过并固化证据",
            )
            path = make_plan(root, stem, doc)
            self.assertEqual(plans_cmd.check(root, path), [])

            result = plans_cmd.archive(root)
            self.assertEqual(result["refused"], [])
            self.assertEqual(
                [entry["src"] for entry in result["archived"]],
                ["plans/{}.md".format(stem)],
            )
            self.assertFalse(path.exists(), "completed 校验通过应归档移出顶层")
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / (stem + ".md")).is_file()
            )

            # in_progress 即使有证据也留在顶层（skipped）
            wip_stem = "20261230-bug-wip"
            make_plan(
                root,
                wip_stem,
                make_doc(
                    type_="bug",
                    status="in_progress",
                    tasks=tasks_table(task_row(" ", "待完成任务")),
                    verify="证据 id: {}".format(rec["id"]),
                ),
            )
            result2 = plans_cmd.archive(root)
            self.assertIn("plans/{}.md".format(wip_stem), result2["skipped"])
            self.assertTrue((root / "plans" / (wip_stem + ".md")).is_file())

    def test_checked_doc_with_persistent_evidence_archived(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-docs-checked"
            write_text(root / "plans" / stem / "verify.log", "all green\n")
            doc = make_doc(
                type_="docs",
                status="completed",
                verify="校验日志：`plans/{}/verify.log`，已校验通过".format(stem),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n- 261230 12:40:00 ✅校验通过：已固化持久证据",
            )
            md_path = make_plan(root, stem, doc)
            self.assertEqual(plans_cmd.check(root, md_path), [])

            result = plans_cmd.archive(root)
            self.assertEqual(result["refused"], [])
            self.assertEqual(len(result["archived"]), 1)
            self.assertEqual(result["archived"][0]["src"], "plans/{}.md".format(stem))
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / (stem + ".md")).is_file()
            )
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / stem / "verify.log").is_file()
            )
            self.assertFalse(md_path.exists())

    def test_archive_refuses_checked_bug_without_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="已验证（无证据）",
            )
            path = make_plan(root, "20261230-bug-no-evidence", doc)
            result = plans_cmd.archive(root)
            self.assertEqual(result["archived"], [])
            self.assertEqual(len(result["refused"]), 1)
            refused = result["refused"][0]
            self.assertEqual(refused["path"], "plans/20261230-bug-no-evidence.md")
            self.assertTrue(any("验证记录" in r for r in refused["reasons"]), refused)
            self.assertTrue(any("固化校验证据" in r for r in refused["reasons"]), refused)
            self.assertTrue(path.is_file(), "被拒绝的待办不应被移动")
            self.assertFalse((root / "plans" / ARCHIVE_DIR_NAME / path.name).exists())

    def test_archive_moves_doc_with_attached_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = evidence.add_evidence(root, py_cmd("print('ok')"), "fix")
            stem = "20261230-bug-fixed"
            write_text(root / "plans" / stem / "01-修复后.png", "fake-png")
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="证据 id: {}；截图 `plans/{}/01-修复后.png`".format(rec["id"], stem),
                progress="- 261230 12:00:00 ✅创建待办：已登记背景、目标与任务表\n- 261230 12:30:00 ✅校验通过并完成：已固化持久证据",
            )
            md_path = make_plan(root, stem, doc)

            result = plans_cmd.archive(root)
            self.assertEqual(result["refused"], [])
            self.assertEqual(len(result["archived"]), 1)
            entry = result["archived"][0]
            self.assertEqual(entry["src"], "plans/{}.md".format(stem))
            self.assertEqual(entry["dst"], "plans/{}/{}.md".format(ARCHIVE_DIR_NAME, stem))
            self.assertFalse(md_path.exists())
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / (stem + ".md")).is_file()
            )
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / stem / "01-修复后.png").is_file()
            )
            self.assertFalse((root / "plans" / stem).exists())

    def test_archive_aborted_moves_without_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            doc = make_doc(type_="chore", status="aborted", verify="未验证（中止）")
            make_plan(root, "20261230-aborted", doc)
            result = plans_cmd.archive(root)
            self.assertEqual(result["refused"], [])
            self.assertEqual(len(result["archived"]), 1)
            self.assertTrue(
                (root / "plans" / ARCHIVE_DIR_NAME / "20261230-aborted.md").is_file()
            )

    def test_archive_conflict_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-conflict"
            archived = root / "plans" / ARCHIVE_DIR_NAME
            # 已归档里已有同名文档与同名目录
            write_text(archived / (stem + ".md"), "# 旧归档\n")
            write_text(archived / stem / "old.txt", "old")
            write_text(root / "plans" / stem / "new.png", "fake-png")
            doc = make_doc(
                type_="docs",
                status="completed",
                verify="附件 new.png，已校验通过",
            )
            make_plan(root, stem, doc)

            result = plans_cmd.archive(root)
            self.assertEqual(result["refused"], [])
            self.assertEqual(len(result["archived"]), 1)
            entry = result["archived"][0]
            self.assertEqual(
                entry["dst"], "plans/{}/{}-2.md".format(ARCHIVE_DIR_NAME, stem)
            )
            self.assertTrue((archived / (stem + "-2.md")).is_file())
            self.assertTrue((archived / (stem + "-2") / "new.png").is_file())
            # 原有归档保持不变
            self.assertEqual((archived / (stem + ".md")).read_text(encoding="utf-8"), "# 旧归档\n")
            self.assertTrue((archived / stem / "old.txt").is_file())

    def test_archive_skips_in_progress_and_other_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            make_plan(root, "20261230-wip", make_doc(status="in_progress"))
            make_plan(root, "20261230-draft", make_doc(status="draft"))
            make_plan(
                root,
                "20261230-manual",
                make_doc(type_="bug", status="need-manual-verify"),
            )
            result = plans_cmd.archive(root)
            self.assertEqual(result["archived"], [])
            self.assertEqual(result["refused"], [])
            self.assertTrue((root / "plans" / "20261230-wip.md").is_file())
            self.assertTrue((root / "plans" / "20261230-draft.md").is_file())
            self.assertTrue((root / "plans" / "20261230-manual.md").is_file())
            self.assertFalse(
                (root / "plans" / ARCHIVE_DIR_NAME / "20261230-manual.md").exists()
            )
            self.assertIn("plans/20261230-manual.md", result["skipped"])
            self.assertIn("plans/20261230-wip.md", result["skipped"])
            self.assertIn("plans/20261230-draft.md", result["skipped"])
            self.assertEqual(len(result["skipped"]), 3)

    def test_archive_doc_move_failure_rolls_back_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-rollback"
            write_text(root / "plans" / stem / "01.png", "fake-png")
            doc = make_doc(type_="docs", status="completed", verify="附件 01.png，已校验通过")
            md_path = make_plan(root, stem, doc)
            real_move = plans_cmd.shutil.move

            def fail_on_md(src, dst, *args, **kwargs):
                if str(src).endswith(".md"):
                    raise OSError("simulated doc move failure")
                return real_move(src, dst, *args, **kwargs)

            plans_cmd.shutil.move = fail_on_md
            try:
                result = plans_cmd.archive(root)
            finally:
                plans_cmd.shutil.move = real_move

            self.assertEqual(result["archived"], [])
            self.assertEqual(len(result["refused"]), 1)
            self.assertTrue(any("移动失败" in r for r in result["refused"][0]["reasons"]))
            self.assertTrue(md_path.is_file(), "失败时文档应留在原处")
            self.assertTrue((root / "plans" / stem / "01.png").is_file(), "附件目录应回滚")
            self.assertFalse(
                (root / "plans" / ARCHIVE_DIR_NAME / (stem + ".md")).exists()
            )
            self.assertFalse((root / "plans" / ARCHIVE_DIR_NAME / stem).exists())

    def test_archive_dry_run_reports_without_moving(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            stem = "20261230-dry"
            write_text(root / "plans" / stem / "01.png", "fake-png")
            doc = make_doc(type_="docs", status="completed", verify="附件 01.png，已校验通过")
            make_plan(root, stem, doc)
            result = plans_cmd.archive(root, dry_run=True)
            self.assertEqual(len(result["archived"]), 1)
            self.assertEqual(result["archived"][0]["src"], "plans/{}.md".format(stem))
            self.assertTrue((root / "plans" / (stem + ".md")).is_file())
            self.assertTrue((root / "plans" / stem / "01.png").is_file())
            self.assertFalse((root / "plans" / ARCHIVE_DIR_NAME).exists())


class EvidencePlansCliTest(unittest.TestCase):
    def test_cli_evidence_add_and_plans_check_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            cmd = py_cmd("print('cli-ok')")
            rc, out, err = run_cli(
                ["evidence", "add", "--cmd", cmd, "--tag", "cli", "--json"], cwd=root
            )
            self.assertEqual(rc, 0, err)
            rec = json.loads(out)
            self.assertEqual(rec["exit_code"], 0)
            self.assertIn("cli-ok", rec["stdout_head"])
            self.assertTrue((root / EVIDENCE_REL / rec["id"] / "record.json").is_file())

            stem = "20261230-cli-bug"
            doc = make_doc(
                type_="bug",
                status="completed",
                verify="证据 id: {}".format(rec["id"]),
            )
            make_plan(root, stem, doc)

            rc, out, err = run_cli(["plans", "check", "plans/{}.md".format(stem), "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["problems"], [])

            rc, out, err = run_cli(["plans", "archive", "--dry-run", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertEqual(len(payload["archived"]), 1)
            self.assertTrue((root / "plans" / (stem + ".md")).is_file())

            rc, out, err = run_cli(["plans", "archive", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertEqual(len(payload["archived"]), 1)
            self.assertFalse((root / "plans" / (stem + ".md")).exists())
            self.assertTrue((root / "plans" / ARCHIVE_DIR_NAME / (stem + ".md")).is_file())

    def test_cli_evidence_add_multiple_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_text(root / "dist" / "a.bin", "aaa")
            write_text(root / "dist" / "b.bin", "bb")
            rc, out, err = run_cli(
                [
                    "evidence",
                    "add",
                    "--cmd",
                    py_cmd("print('ok')"),
                    "--tag",
                    "build",
                    "--artifact",
                    "dist/a.bin",
                    "--artifact",
                    "dist/b.bin",
                    "--json",
                ],
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            rec = json.loads(out)
            self.assertEqual(
                [item["path"] for item in rec["artifacts"]],
                ["dist/a.bin", "dist/b.bin"],
            )
            self.assertTrue(all(item["exists"] for item in rec["artifacts"]))
            self.assertTrue(rec["artifact_found"])
            self.assertTrue((root / EVIDENCE_REL / rec["id"] / "record.json").is_file())

    def test_cli_plans_check_reports_problems_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            bad = make_doc(progress="- 没有时间戳")
            make_plan(root, "20261230-bad", bad)
            rc, out, err = run_cli(["plans", "check", "plans/20261230-bad.md", "--json"], cwd=root)
            self.assertNotEqual(rc, 0)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertTrue(payload["problems"])


if __name__ == "__main__":
    unittest.main()
