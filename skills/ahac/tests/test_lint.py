"""P0-4 测试：零 token 确定性体检 lint（各检查项、CLI 退出码、report 集成、零网络）。"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import lint, report  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

T0 = datetime(2026, 12, 31, 12, 0, 0)
AHAC_ROOT = Path(__file__).resolve().parent.parent
LINT_PY = AHAC_ROOT / "scripts" / "lib" / "lint.py"


def write_text(path: Path, text: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path


def make_config(
    root: Path,
    context_chars: int | None = None,
    experience_cap: int | None = None,
) -> None:
    thresholds: dict = {
        "evolve_every_sessions": 8,
        "verify_after_sessions": 4,
        "experience_promote": 3,
        "experience_cap": experience_cap if experience_cap is not None else 12,
    }
    if context_chars is not None:
        thresholds["value"] = {"budgets": {"context_chars": context_chars}}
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


def exp_doc(
    slug: str,
    title: str = "主题A",
    summary: str = "摘要A",
    status: str = "cold",
    body: str = "正文",
    **overrides: str,
) -> str:
    fields = {
        "slug": slug,
        "title": title,
        "summary": summary,
        "lookups": "0",
        "hits": "0",
        "resolved": "0",
        "last_lookup": "",
        "last_hit": "",
        "weight": "0.0",
        "status": status,
        "promoted_rule_chars": "0",
        "created": "2026-12-31T10:00:00",
    }
    fields.update(overrides)
    lines = ["---"]
    for key, value in fields.items():
        if value is None:
            continue
        lines.append("{}: {}".format(key, value))
    lines.append("---")
    lines.append("")
    lines.append(body)
    return "\n".join(lines) + "\n"


def index_row(
    slug: str,
    title: str = "主题A",
    summary: str = "摘要A",
    status: str = "cold",
) -> str:
    return "| {} | {} | 1.000 | 0/0 | {} | {} | [详情]({}.md) |".format(
        slug, title, status, summary, slug
    )


INDEX_HEADER = (
    "# 经验索引\n\n"
    "| slug | 主题 | 权重 | lookups/hits | 状态 | 摘要 | 链接 |\n"
    "|------|------|------|--------------|------|------|------|\n"
)


def make_skill(
    name: str,
    description: str = "Use when 需要构建 demo 时使用。",
    body: str = "## 适用场景\n构建 demo。\n",
    marker: bool = True,
    frontmatter: bool = True,
) -> str:
    parts = []
    if frontmatter:
        parts.append("---\nname: {}\ndescription: {}\n---\n".format(name, description))
    if marker:
        parts.append("<!-- ahac:generated -->\n")
    parts.append("# {}\n\n{}".format(name, body))
    return "\n".join(parts)


def valid_plan_text() -> str:
    return (
        "---\n"
        "type: feature\n"
        "status: in_progress\n"
        "priority: P1\n"
        "created: 2026-12-31\n"
        "---\n\n"
        "# 示例待办\n\n"
        "## 背景\n背景说明\n\n"
        "## 目标\n- 目标一\n\n"
        "## 设计\n设计说明\n\n"
        "## 任务\n"
        "| 任务项 | 验收标准 |\n"
        "| --- | --- |\n"
        "| [ ] 任务一 | 执行验证命令并保存日志附件，断言测试通过 |\n\n"
        "## 验证\n（验证方式与证据）\n\n"
        "## 当前状态 / 下一步\n- 下一步动作\n\n"
        "## 进展\n- 261231 12:00:00 ✅创建待办：已登记背景、目标与任务表\n"
    )


def build_clean_fixture(root: Path) -> None:
    make_config(root)
    write_text(
        root / ".harness" / "goal.md",
        "# 工作目标\n\n## 工作目标\n维护项目\n\n## 非目标 / 红线\n- 不修改产品代码。\n",
    )
    write_text(
        root / ".harness" / "patterns.md",
        "# 跨项目通用模式库\n\n"
        "| 日期 | 模式 | 来源项目 | 证据 | 适用条件 / 做法 |\n"
        "|------|------|----------|------|-----------------|\n"
        "| 2026-12-31 | 模式一（情境→做法→效果） | demo | exp:alpha | 适用条件 |\n",
    )
    write_text(root / ".harness" / "experience" / "INDEX.md", INDEX_HEADER + index_row("alpha") + "\n")
    write_text(root / ".harness" / "experience" / "alpha.md", exp_doc("alpha"))
    write_text(
        root / ".claude" / "rules" / "ahac-experience.md",
        "# ahac 常驻经验（自动整理）\n\n"
        "<!-- ahac:begin -->\n"
        "- 主题A：摘要A（详情：.harness/experience/alpha.md）\n"
        "<!-- ahac:end -->\n",
    )
    write_text(
        root / ".claude" / "rules" / "ahac-extra.md",
        "# 项目规则\n\n- 使用 ahac report 生成报告。\n",
    )
    write_text(
        root / ".claude" / "skills" / "build-demo" / "SKILL.md",
        make_skill("build-demo"),
    )
    write_text(root / "plans" / "20261231-demo.md", valid_plan_text())


def codes(result: dict) -> list:
    return [item["code"] for item in result["issues"]]


class LintBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = make_project(Path(self._tmp.name) / "proj")

    def lint(self) -> dict:
        return lint.lint(self.root, now=T0)


class CleanFixtureTests(LintBase):
    def test_clean_fixture_has_zero_issues(self) -> None:
        build_clean_fixture(self.root)
        result = self.lint()
        self.assertEqual(result["issues"], [], result["issues"])
        self.assertEqual(result["summary"]["errors"], 0)
        self.assertEqual(result["summary"]["warnings"], 0)
        self.assertGreater(result["summary"]["checked"], 0)

    def test_empty_project_has_zero_issues(self) -> None:
        result = self.lint()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["summary"], {"errors": 0, "warnings": 0, "checked": 0})


class RefMissingTests(LintBase):
    def test_missing_markdown_backtick_and_backlink_refs_reported(self) -> None:
        write_text(
            self.root / ".claude" / "rules" / "ahac-refs.md",
            "# 规则\n\n"
            "- [详情](.harness/experience/ghost.md)\n"
            "- 参考 `plans/missing.md` 与 `references/missing.md`\n"
            "- 经验 backlink：.harness/experience/ghost2.md\n"
            "- 外链 [站点](https://example.com/x) 与 [锚点](#section)\n"
            "- 占位符 `.harness/experience/<slug>.md`、`plans/YYYYMMDD-简述.md`\n"
            "- 多级 `../outside/nope.md`\n",
        )
        result = self.lint()
        ref = [i for i in result["issues"] if i["code"] == "ref-missing"]
        messages = [i["message"] for i in ref]
        self.assertTrue(all(i["severity"] == "error" for i in ref))
        self.assertTrue(any("ghost.md" in m for m in messages), messages)
        self.assertTrue(any("plans/missing.md" in m for m in messages), messages)
        self.assertTrue(any("references/missing.md" in m for m in messages), messages)
        self.assertTrue(any("ghost2.md" in m for m in messages), messages)
        # 外链 / 锚点 / 占位符不报
        for ignored in ("https://", "#section", "<slug>", "YYYYMMDD", "../outside"):
            self.assertFalse(any(ignored in m for m in messages), ignored)

    def test_existing_targets_do_not_report(self) -> None:
        build_clean_fixture(self.root)
        write_text(
            self.root / ".claude" / "rules" / "ahac-ok.md",
            "# 规则\n\n- 参见 [经验](.harness/experience/alpha.md) 与 `plans/20261231-demo.md`\n",
        )
        result = self.lint()
        self.assertNotIn("ref-missing", codes(result))

    def test_patterns_reference_doc_link_not_false_positive(self) -> None:
        write_text(
            self.root / ".harness" / "patterns.md",
            "# patterns\n\n> 见 [self-learning.md](self-learning.md)\n\n"
            "| 日期 | 模式 | 来源项目 | 证据 | 适用条件 / 做法 |\n"
            "|------|------|----------|------|-----------------|\n"
            "| 2026-12-31 | 模式一 | demo | exp:a | 条件 |\n",
        )
        result = self.lint()
        self.assertEqual([i for i in result["issues"] if i["code"] == "ref-missing"], [])


class FrontmatterTests(LintBase):
    def test_experience_frontmatter_invalid(self) -> None:
        write_text(
            self.root / ".harness" / "experience" / "bad.md",
            "---\nslug: wrong\ntitle: T\nlookups: 0\nhits: 0\nresolved: 0\nweight: 0.0\nstatus: weird\n---\nbody\n",
        )
        write_text(self.root / ".harness" / "experience" / "nofm.md", "# 无 frontmatter\n")
        result = self.lint()
        invalid = [i for i in result["issues"] if i["code"] == "frontmatter-invalid"]
        paths = {i["path"] for i in invalid}
        self.assertIn(".harness/experience/bad.md", paths)
        self.assertIn(".harness/experience/nofm.md", paths)
        bad_msg = [i["message"] for i in invalid if i["path"].endswith("bad.md")][0]
        self.assertIn("status", bad_msg)
        self.assertIn("slug", bad_msg)
        self.assertTrue(all(i["severity"] == "error" for i in invalid))

    def test_generated_skill_frontmatter_and_trigger_and_size(self) -> None:
        write_text(
            self.root / ".claude" / "skills" / "build-a" / "SKILL.md",
            make_skill("build-a", description="本项目构建能力：由 ahac 自动识别生成。"),
        )
        long_body = "\n".join("第 {} 行内容".format(i) for i in range(501))
        write_text(
            self.root / ".claude" / "skills" / "test-b" / "SKILL.md",
            make_skill("test-b", description="Use when 需要运行测试时", body=long_body),
        )
        write_text(
            self.root / ".claude" / "skills" / "run-c" / "SKILL.md",
            make_skill("run-c", description=""),
        )
        write_text(
            self.root / ".claude" / "skills" / "run-d" / "SKILL.md",
            "# 无 frontmatter\n\n<!-- ahac:generated -->\n",
        )
        result = self.lint()
        by_code = {}
        for item in result["issues"]:
            by_code.setdefault(item["code"], []).append(item)
        trigger = by_code.get("description-trigger", [])
        self.assertEqual([i["path"] for i in trigger], [".claude/skills/build-a/SKILL.md"])
        self.assertEqual(trigger[0]["severity"], "warning")
        size = by_code.get("skill-size", [])
        self.assertEqual([i["path"] for i in size], [".claude/skills/test-b/SKILL.md"])
        self.assertEqual(size[0]["severity"], "warning")
        invalid_paths = {i["path"] for i in by_code.get("frontmatter-invalid", [])}
        self.assertIn(".claude/skills/run-c/SKILL.md", invalid_paths)
        self.assertIn(".claude/skills/run-d/SKILL.md", invalid_paths)
        # test-b 描述带触发词，不应报 description-trigger
        self.assertNotIn(".claude/skills/test-b/SKILL.md", [i["path"] for i in trigger])


class PlanTests(LintBase):
    def test_plan_invalid_top_level_and_archived_skipped(self) -> None:
        write_text(self.root / "plans" / "bad.md", "# 标题\n\n只有一行。\n")
        write_text(self.root / "plans" / "20261231-ok.md", valid_plan_text())
        write_text(self.root / "plans" / "已归档" / "old.md", "# 旧待办\n")
        result = self.lint()
        plans = [i for i in result["issues"] if i["code"] == "plan-invalid"]
        self.assertTrue(plans)
        self.assertTrue(all(i["path"] == "plans/bad.md" for i in plans))
        self.assertTrue(all(i["severity"] == "error" for i in plans))
        self.assertFalse(any("已归档" in i["path"] for i in plans))
        self.assertFalse(any(i["path"] == "plans/20261231-ok.md" for i in plans))


class IndexTests(LintBase):
    def test_index_orphan_and_missing(self) -> None:
        write_text(
            self.root / ".harness" / "experience" / "INDEX.md",
            INDEX_HEADER
            + index_row("ghost", title="孤儿行", summary="孤儿摘要")
            + "\n"
            + index_row("real", title="真实", summary="真实摘要")
            + "\n",
        )
        write_text(self.root / ".harness" / "experience" / "real.md", exp_doc("real", "真实", "真实摘要"))
        write_text(
            self.root / ".harness" / "experience" / "orphan.md",
            exp_doc("orphan", "未登记", "未登记摘要"),
        )
        result = self.lint()
        orphan_rows = [i for i in result["issues"] if i["code"] == "index-orphan"]
        missing_rows = [i for i in result["issues"] if i["code"] == "index-missing"]
        self.assertEqual([i["path"] for i in orphan_rows], [".harness/experience/INDEX.md"])
        self.assertIn("ghost", orphan_rows[0]["message"])
        self.assertEqual(orphan_rows[0]["severity"], "warning")
        self.assertEqual([i["path"] for i in missing_rows], [".harness/experience/orphan.md"])
        self.assertIn("orphan", missing_rows[0]["message"])
        self.assertEqual(missing_rows[0]["severity"], "warning")


class BudgetTests(LintBase):
    def test_context_budget_warning_with_numbers(self) -> None:
        make_config(self.root, context_chars=10)
        write_text(self.root / "CLAUDE.md", "x" * 200)
        result = self.lint()
        budget = [i for i in result["issues"] if i["code"] == "context-budget"]
        self.assertEqual(len(budget), 1)
        self.assertEqual(budget[0]["severity"], "warning")
        self.assertIn("200", budget[0]["message"])
        self.assertIn("10", budget[0]["message"])

    def test_rules_cap_default_and_config(self) -> None:
        lines = ["- 经验{}：摘要{}".format(i, i) for i in range(13)]
        write_text(
            self.root / ".claude" / "rules" / "ahac-experience.md",
            "# 常驻\n\n<!-- ahac:begin -->\n" + "\n".join(lines) + "\n<!-- ahac:end -->\n",
        )
        result = self.lint()
        cap_issues = [i for i in result["issues"] if i["code"] == "rules-cap"]
        self.assertEqual(len(cap_issues), 1)
        self.assertIn("13", cap_issues[0]["message"])
        self.assertIn("12", cap_issues[0]["message"])
        self.assertEqual(cap_issues[0]["severity"], "warning")

        make_config(self.root, experience_cap=5)
        result2 = self.lint()
        cap2 = [i for i in result2["issues"] if i["code"] == "rules-cap"]
        self.assertEqual(len(cap2), 1)
        self.assertIn("5", cap2[0]["message"])


class SecretPathTests(LintBase):
    def test_secrets_and_personal_paths_detected_masked(self) -> None:
        sk = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1"
        ghp = "ghp_" + "B" * 24
        gpat = "github_pat_" + "C" * 26
        bearer = "Bearer " + "D" * 24
        password = "password=RealSecret123"
        token = "token: abcdefghijklmnop123456"
        write_text(
            self.root / ".claude" / "rules" / "ahac-secrets.md",
            "# 密钥样例\n\n"
            "- key: {}\n- ghp: {}\n- pat: {}\n- auth: {}\n- {}\n- {}\n"
            "- win: C:\\Users\\pcfan\\proj\\a.txt\n"
            "- unix: /home/alice/proj\n"
            "- mac: /Users/bob/proj\n".format(sk, ghp, gpat, bearer, password, token),
        )
        result = self.lint()
        secret = [i for i in result["issues"] if i["code"] == "secret-or-path"]
        self.assertGreaterEqual(len(secret), 9)
        self.assertTrue(all(i["severity"] == "error" for i in secret))
        serialized = json.dumps(result, ensure_ascii=False)
        for raw in (sk, ghp, gpat, "D" * 24, "RealSecret123", "abcdefghijklmnop123456", "pcfan", "alice", "bob"):
            self.assertNotIn(raw, serialized, "问题信息不得回显完整密钥/用户名")
        self.assertTrue(any("sk-A..." in i["message"] for i in secret))

    def test_placeholders_not_flagged(self) -> None:
        write_text(
            self.root / ".claude" / "rules" / "ahac-placeholders.md",
            "# 占位符\n\n"
            "- password=<redacted>\n"
            "- password=***\n"
            "- token: <redacted>\n"
            "- token: ...\n"
            "- win: C:\\Users\\<user>\\proj\n"
            "- win2: C:\\Users\\*\\proj\n"
            "- unix: /home/<user>/proj\n"
            "- unix2: /home/*/proj\n"
            "- mac: /Users/<user>/proj\n",
        )
        result = self.lint()
        secret = [i for i in result["issues"] if i["code"] == "secret-or-path"]
        self.assertEqual(secret, [], secret)


class DuplicateTests(LintBase):
    def test_duplicate_entries_patterns_and_skills(self) -> None:
        write_text(
            self.root / ".harness" / "experience" / "INDEX.md",
            INDEX_HEADER
            + index_row("dup", title="重复主题", summary="摘要1")
            + "\n"
            + index_row("dup", title="重复主题", summary="摘要1")
            + "\n"
            + index_row("d1", title="同标题", summary="同摘要")
            + "\n"
            + index_row("d2", title="同标题", summary="同摘要")
            + "\n",
        )
        write_text(self.root / ".harness" / "experience" / "dup.md", exp_doc("dup", "重复主题", "摘要1"))
        write_text(self.root / ".harness" / "experience" / "d1.md", exp_doc("d1", "同标题", "同摘要"))
        write_text(self.root / ".harness" / "experience" / "d2.md", exp_doc("d2", "同标题", "同摘要"))
        write_text(
            self.root / ".harness" / "patterns.md",
            "# patterns\n\n"
            "| 日期 | 模式 | 来源项目 | 证据 | 适用条件 / 做法 |\n"
            "|------|------|----------|------|-----------------|\n"
            "| 2026-12-30 | 先写测试再实现 (TDD) | p1 | exp:a | 条件 |\n"
            "| 2026-12-31 | 先写测试再实现  (tdd) | p2 | exp:b | 条件 |\n",
        )
        write_text(
            self.root / ".claude" / "skills" / "build-one" / "SKILL.md",
            make_skill("same-name"),
        )
        write_text(
            self.root / ".claude" / "skills" / "build-two" / "SKILL.md",
            make_skill("same-name"),
        )
        result = self.lint()
        dup_entry = [i for i in result["issues"] if i["code"] == "duplicate-entry"]
        self.assertTrue(any("slug 重复" in i["message"] for i in dup_entry))
        self.assertTrue(any("主题重复" in i["message"] for i in dup_entry))
        self.assertTrue(any("标题重复" in i["message"] for i in dup_entry))
        self.assertTrue(any("摘要重复" in i["message"] for i in dup_entry))
        self.assertTrue(all(i["severity"] == "warning" for i in dup_entry))
        dup_pattern = [i for i in result["issues"] if i["code"] == "duplicate-pattern"]
        self.assertEqual(len(dup_pattern), 1)
        self.assertEqual(dup_pattern[0]["severity"], "warning")
        dup_skill = [i for i in result["issues"] if i["code"] == "duplicate-skill"]
        self.assertEqual(len(dup_skill), 1)
        self.assertEqual(dup_skill[0]["path"], ".claude/skills/build-two/SKILL.md")


class GoalConflictTests(LintBase):
    def test_goal_conflict_conservative_heuristic(self) -> None:
        write_text(
            self.root / ".harness" / "goal.md",
            "# 工作目标\n\n## 工作目标\n维护项目\n\n"
            "## 非目标 / 红线\n- 不修改产品代码；不提交密钥/凭据。\n",
        )
        write_text(
            self.root / ".claude" / "rules" / "ahac-conflict.md",
            "# 规则\n\n"
            "- 可以直接修改产品代码以加快修复。\n"
            "- 不修改产品代码。\n"
            "- 使用 ahac report 生成报告。\n",
        )
        write_text(
            self.root / ".claude" / "skills" / "run-demo" / "SKILL.md",
            make_skill("run-demo", body="## 命令\n可以直接修改产品代码。\n"),
        )
        result = self.lint()
        conflicts = [i for i in result["issues"] if i["code"] == "goal-conflict"]
        self.assertEqual(len(conflicts), 2, conflicts)
        paths = {i["path"] for i in conflicts}
        self.assertEqual(
            paths,
            {".claude/rules/ahac-conflict.md", ".claude/skills/run-demo/SKILL.md"},
        )
        self.assertTrue(all(i["severity"] == "warning" for i in conflicts))
        self.assertTrue(all("修改产品代码" in i["message"] for i in conflicts))
        # 否定行与无关行不误报
        self.assertFalse(any("不修改产品代码" in i["message"] for i in conflicts))

    def test_no_redline_clauses_no_conflict(self) -> None:
        write_text(
            self.root / ".claude" / "rules" / "ahac-plain.md",
            "# 规则\n- 可以直接修改产品代码。\n",
        )
        result = self.lint()
        self.assertEqual([i for i in result["issues"] if i["code"] == "goal-conflict"], [])


class CliTests(LintBase):
    def test_cli_json_and_exit_codes(self) -> None:
        # 干净项目：返回 0
        build_clean_fixture(self.root)
        rc, out, err = run_cli(["lint", "--json"], cwd=self.root)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["issues"], [])
        self.assertEqual(payload["summary"], {"errors": 0, "warnings": 0, "checked": payload["summary"]["checked"]})
        self.assertGreater(payload["summary"]["checked"], 0)

        # 错误：返回 1
        write_text(
            self.root / ".claude" / "rules" / "ahac-broken.md",
            "# 规则\n- [断链](.harness/experience/nope.md)\n",
        )
        rc, out, err = run_cli(["lint", "--json"], cwd=self.root)
        self.assertEqual(rc, 1, err)
        payload = json.loads(out)
        self.assertGreater(payload["summary"]["errors"], 0)
        self.assertIn("ref-missing", [i["code"] for i in payload["issues"]])

        # 仅警告：默认返回 0，--strict 返回 1
        (self.root / ".claude" / "rules" / "ahac-broken.md").unlink()
        write_text(
            self.root / ".claude" / "skills" / "build-warn" / "SKILL.md",
            make_skill("build-warn", description="本项目构建能力：自动识别生成。"),
        )
        rc, out, err = run_cli(["lint", "--json"], cwd=self.root)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["summary"]["errors"], 0)
        self.assertEqual(payload["summary"]["warnings"], 1)
        self.assertEqual(payload["issues"][0]["code"], "description-trigger")
        rc, out, err = run_cli(["lint", "--json", "--strict"], cwd=self.root)
        self.assertEqual(rc, 1, err)

    def test_cli_human_output_grouped(self) -> None:
        write_text(
            self.root / ".claude" / "rules" / "ahac-broken.md",
            "# 规则\n- [断链](.harness/experience/nope.md)\n",
        )
        rc, out, err = run_cli(["lint"], cwd=self.root)
        self.assertEqual(rc, 1, err)
        self.assertIn("ahac lint 体检结果", out)
        self.assertIn("检查文件：", out)
        self.assertIn("[错误] ref-missing", out)
        self.assertIn("断链引用不存在", out)

    def test_root_option_after_subcommand(self) -> None:
        write_text(self.root / ".claude" / "skills" / "build-warn" / "SKILL.md", make_skill("build-warn", description="自动识别。"))
        other = make_project(Path(self._tmp.name) / "cwd")
        rc, out, err = run_cli(["lint", "--root", str(self.root), "--json"], cwd=other)
        self.assertEqual(rc, 0, err)
        payload = json.loads(out)
        self.assertEqual(payload["summary"]["warnings"], 1)


class ReportIntegrationTests(LintBase):
    def test_report_includes_lint_section(self) -> None:
        build_clean_fixture(self.root)
        md = report.build(self.root, now=T0)
        self.assertIn("## 9. 健康检查（ahac lint）", md)
        self.assertIn("未发现问题", md)
        self.assertIn("ahac lint", md)

        write_text(
            self.root / ".claude" / "rules" / "ahac-broken.md",
            "# 规则\n- [断链](.harness/experience/nope.md)\n",
        )
        md2 = report.build(self.root, now=T0)
        self.assertIn("## 9. 健康检查（ahac lint）", md2)
        self.assertIn("ref-missing", md2)
        self.assertIn("错误 1 条", md2)

    def test_report_lint_section_top_10_only(self) -> None:
        lines = ["- [断链{}](.harness/experience/nope{}.md)".format(i, i) for i in range(15)]
        write_text(self.root / ".claude" / "rules" / "ahac-many.md", "# 规则\n" + "\n".join(lines) + "\n")
        result = lint.lint(self.root, now=T0)
        md = report.build(self.root, now=T0)
        self.assertGreater(len(result["issues"]), 10)
        self.assertIn("最多 10 条", md)
        section = md.split("## 9. 健康检查（ahac lint）", 1)[1]
        self.assertEqual(section.count("  - [error] ref-missing"), 10)

    def test_report_empty_project_has_lint_section(self) -> None:
        md = report.build(self.root, now=T0)
        self.assertIn("## 9. 健康检查（ahac lint）", md)
        self.assertIn("未发现问题", md)

    def test_report_remains_read_only(self) -> None:
        build_clean_fixture(self.root)
        write_text(
            self.root / ".claude" / "rules" / "ahac-broken.md",
            "# 规则\n- [断链](.harness/experience/nope.md)\n",
        )

        def snapshot() -> dict:
            return {
                str(p.relative_to(self.root)): p.read_bytes()
                for p in self.root.rglob("*")
                if p.is_file()
            }

        before = snapshot()
        report.build(self.root, now=T0)
        self.assertEqual(before, snapshot())


class ZeroNetworkTests(LintBase):
    def test_lint_source_has_no_network_imports(self) -> None:
        tree = ast.parse(LINT_PY.read_text(encoding="utf-8"), filename=str(LINT_PY))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0:
                    imported.add(node.module.split(".")[0])
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
        forbidden = {"socket", "urllib", "http", "requests", "ftplib", "smtplib", "asyncio", "subprocess", "ssl"}
        self.assertEqual(imported & forbidden, set())

    def test_lint_makes_no_network_calls(self) -> None:
        import socket
        from unittest import mock

        build_clean_fixture(self.root)

        def boom(*args, **kwargs):
            raise AssertionError("lint 不得发起网络调用")

        with mock.patch.object(socket, "socket", side_effect=boom):
            result = lint.lint(self.root, now=T0)
        self.assertEqual(result["summary"]["errors"], 0)
        self.assertEqual(result["summary"]["warnings"], 0)


class SchemasDocTests(unittest.TestCase):
    def test_schemas_lists_all_lint_codes(self) -> None:
        schemas = (AHAC_ROOT / "references" / "schemas.md").read_text(encoding="utf-8")
        missing = [code for code in lint.ISSUE_CODES if code not in schemas]
        self.assertEqual(missing, [], "schemas.md 缺少 lint 问题代码文档")


if __name__ == "__main__":
    unittest.main()
