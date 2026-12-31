"""Task 7 测试：分层经验（查阅提权、promote、低权索引、降级）。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from lib import experience  # noqa: E402
from tests.helpers import make_project, run_cli  # noqa: E402

T0 = datetime(2026, 12, 30, 12, 0, 0)
EXP_REL = ".harness/experience"
INDEX_REL = ".harness/experience/INDEX.md"
RULES_REL = ".claude/rules/ahac-experience.md"
BLOCK_BEGIN = "<!-- ahac:begin -->"
BLOCK_END = "<!-- ahac:end -->"


def seed(
    root: Path,
    slug: str,
    lookups: int,
    resolved: bool = False,
    hits: int = 0,
    now: datetime = T0,
    title: str | None = None,
    summary: str | None = None,
    body: str | None = None,
) -> dict:
    experience.add(
        root,
        slug,
        title or ("主题-" + slug),
        body if body is not None else ("## 现象\n细节-" + slug),
        summary if summary is not None else ("摘要-" + slug),
        now=now,
    )
    for _ in range(lookups):
        experience.lookup(root, slug, resolved=resolved, now=now)
    for _ in range(hits):
        experience.hit(root, slug, now=now)
    return experience._load_one(root, slug, now)  # noqa: SLF001


def write_config(root: Path, **thresholds) -> None:
    path = root / ".harness" / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"v": 1, "thresholds": thresholds}, ensure_ascii=False),
        encoding="utf-8",
    )


def read_index(root: Path) -> str:
    return (root / INDEX_REL).read_text(encoding="utf-8")


def slug_rows(index_text: str, slug: str) -> list:
    return [line for line in index_text.splitlines() if ("| {} |".format(slug)) in line]


class WeightTest(unittest.TestCase):
    def test_lookup_increases_weight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rec = experience.add(root, "build-timeout", "构建超时", "## 现象\n构建卡住", "单行摘要", now=T0)
            self.assertEqual(rec["lookups"], 0)
            self.assertEqual(rec["weight"], 0.0)
            self.assertEqual(rec["status"], "cold")

            rec = experience.lookup(root, "build-timeout", resolved=False, now=T0)
            self.assertEqual(rec["lookups"], 1)
            self.assertEqual(rec["resolved"], 0)
            self.assertAlmostEqual(rec["weight"], 1.0, places=3)

            rec = experience.lookup(root, "build-timeout", resolved=True, now=T0)
            self.assertEqual(rec["lookups"], 2)
            self.assertEqual(rec["resolved"], 1)
            self.assertAlmostEqual(rec["weight"], 2.0, places=3)

            rec = experience.hit(root, "build-timeout", now=T0)
            self.assertEqual(rec["hits"], 1)
            # base = lookups + 0.5 * hits = 2.5
            self.assertAlmostEqual(rec["weight"], 2.5, places=3)

            entries = experience.list(root, now=T0)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["slug"], "build-timeout")
            self.assertEqual(entries[0]["hits"], 1)

    def test_weight_decays_with_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            experience.add(root, "decay-exp", "衰减实验", "## 现象\n细节", "摘要", now=T0)
            for _ in range(6):
                experience.lookup(root, "decay-exp", now=T0)
            base_weight = experience._load_one(root, "decay-exp", T0)["weight"]  # noqa: SLF001
            self.assertAlmostEqual(base_weight, 6.0, places=3)

            later = T0 + timedelta(days=100)
            expected = round(6.0 * (0.985 ** 100), 3)
            entries = experience.list(root, now=later)
            self.assertEqual(len(entries), 1)
            self.assertAlmostEqual(entries[0]["weight"], expected, places=3)
            self.assertLess(entries[0]["weight"], base_weight)

            # 地板 0.05：极久未查阅也保留最小可见度
            far = T0 + timedelta(days=5000)
            entries_far = experience.list(root, now=far)
            self.assertAlmostEqual(entries_far[0]["weight"], round(6.0 * 0.05, 3), places=3)

            # 一次新的 lookup 重置衰减
            rec = experience.lookup(root, "decay-exp", now=later)
            self.assertAlmostEqual(rec["weight"], 7.0, places=3)
            self.assertEqual(rec["last_lookup"], later.isoformat())

    def test_weight_uses_config_decay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root, experience_decay=0.5)
            experience.add(root, "fast-decay", "快速衰减", "## 现象\nx", "摘要", now=T0)
            experience.lookup(root, "fast-decay", now=T0)
            entries = experience.list(root, now=T0 + timedelta(days=2))
            self.assertAlmostEqual(entries[0]["weight"], 0.25, places=3)


class AddTest(unittest.TestCase):
    def test_add_merges_same_slug(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            first = experience.add(
                root,
                "same-root-cause",
                "旧标题",
                "## 现象\n第一次内容",
                "旧摘要",
                now=T0,
            )
            experience.lookup(root, "same-root-cause", resolved=True, now=T0)
            experience.lookup(root, "same-root-cause", resolved=False, now=T0)
            experience.hit(root, "same-root-cause", now=T0)

            merged = experience.add(
                root,
                "same-root-cause",
                "新标题",
                "## 现象\n第一次内容\n\n## 处置\n第二次内容",
                "新摘要",
                now=T0,
            )
            self.assertEqual(merged["slug"], "same-root-cause")
            self.assertEqual(merged["title"], "新标题")
            self.assertEqual(merged["summary"], "新摘要")
            self.assertEqual(merged["lookups"], 2)
            self.assertEqual(merged["hits"], 1)
            self.assertEqual(merged["resolved"], 1)
            self.assertEqual(merged["status"], first["status"])
            self.assertAlmostEqual(merged["weight"], 2.5, places=3)

            doc = experience._doc_path(root, "same-root-cause")  # noqa: SLF001
            body = doc.read_text(encoding="utf-8").split("---", 2)[2]
            self.assertEqual(body.count("第一次内容"), 1, "同一根因不应重复追加已有章节")
            self.assertEqual(body.count("第二次内容"), 1)

            # 再次提交相同正文：不重复追加
            experience.add(
                root, "same-root-cause", "旧标题", "## 处置\n第二次内容", "新摘要", now=T0
            )
            body2 = doc.read_text(encoding="utf-8").split("---", 2)[2]
            self.assertEqual(body2.count("第一次内容"), 1)
            self.assertEqual(body2.count("第二次内容"), 1)
            # 同 slug 只保留一行索引
            self.assertEqual(len(slug_rows(read_index(root), "same-root-cause")), 1)

    def test_add_rejects_unsafe_slug_and_allows_chinese(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            for bad in ("../evil", "a/b", "a\\b", "", ".hidden"):
                with self.assertRaises(ValueError):
                    experience.add(root, bad, "坏", "正文", "摘要", now=T0)
            # 保留名 INDEX（大小写不敏感）与 Windows 设备名（大小写不敏感）拒绝
            for reserved in (
                "INDEX",
                "index",
                "Index",
                "CON",
                "con",
                "PRN",
                "prn",
                "AUX",
                "aux",
                "NUL",
                "nul",
                "COM1",
                "com9",
                "LPT1",
                "lpt9",
            ):
                with self.assertRaises(ValueError, msg=reserved):
                    experience.add(root, reserved, "坏", "正文", "摘要", now=T0)
            self.assertFalse((root / EXP_REL / "INDEX.md").exists())
            # 仅包含保留名作为子串的普通 slug 不受影响
            rec = experience.add(root, "构建-超时", "构建超时", "## 现象\n细节", "摘要", now=T0)
            self.assertEqual(rec["slug"], "构建-超时")
            self.assertTrue((root / EXP_REL / "构建-超时.md").is_file())

    def test_index_shows_one_line_summary_without_body_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            experience.add(
                root,
                "index-exp",
                "索引经验",
                "## 现象\nBODYDETAIL-xyz\n## 处置\n更多正文",
                "第一行摘要\n第二行摘要",
                now=T0,
            )
            seed(root, "other-exp", lookups=2)
            index_text = read_index(root)
            self.assertNotIn("BODYDETAIL-xyz", index_text, "INDEX 不应泄露正文详情")
            self.assertNotIn("更多正文", index_text)
            rows = slug_rows(index_text, "index-exp")
            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertNotIn("\n", row)
            self.assertIn("第一行摘要 第二行摘要", row)
            self.assertIn("[详情](index-exp.md)", row)
            # 按 weight 降序：other-exp(2.0) 在 index-exp(0.0) 之前
            self.assertLess(index_text.index("other-exp"), index_text.index("index-exp"))


class PromoteDemoteTest(unittest.TestCase):
    def test_promote_at_threshold_and_has_backlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed(root, "hot-exp", lookups=2, hits=2, resolved=True)  # 2 + 1 = 3.0
            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], ["hot-exp"])
            self.assertEqual(result["capped"], [])

            rules_path = root / RULES_REL
            self.assertTrue(rules_path.is_file())
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)
            self.assertIn("（详情：.harness/experience/hot-exp.md）", rules_text)
            self.assertIn("主题-hot-exp", rules_text)
            self.assertIn("摘要-hot-exp", rules_text)

            entry = experience._load_one(root, "hot-exp", T0)  # noqa: SLF001
            self.assertEqual(entry["status"], "hot")
            self.assertGreater(entry["promoted_rule_chars"], 0)
            self.assertIn("hot", read_index(root))

            # 幂等：再次 promote 不重复写规则、promoted 为空
            before = rules_path.read_text(encoding="utf-8")
            again = experience.promote(root, now=T0)
            self.assertEqual(again["promoted"], [])
            self.assertEqual(again["capped"], [])
            self.assertEqual(rules_path.read_text(encoding="utf-8"), before)

    def test_promote_threshold_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root, experience_promote=2)
            seed(root, "two-lookup", lookups=2, resolved=True)
            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], ["two-lookup"])
            self.assertTrue((root / RULES_REL).is_file())

    def test_low_weight_not_promoted_only_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed(root, "low-exp", lookups=2)  # weight 2.0 < 3
            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], [])
            self.assertEqual(result["capped"], [])
            self.assertFalse((root / RULES_REL).exists(), "无达阈经验时不应生成常驻规则")
            index_text = read_index(root)
            row = slug_rows(index_text, "low-exp")
            self.assertEqual(len(row), 1)
            self.assertIn("cold", row[0])
            self.assertIn("摘要-low-exp", row[0])
            self.assertIn("[详情](low-exp.md)", row[0])
            self.assertNotIn("细节-low-exp", index_text)
            entry = experience._load_one(root, "low-exp", T0)  # noqa: SLF001
            self.assertEqual(entry["status"], "cold")
            self.assertEqual(entry["promoted_rule_chars"], 0)

    def test_promote_respects_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 13 条，权重 3..15，默认 cap=12：最低权重的 exp-01 应被截断
            for i in range(1, 14):
                seed(root, "exp-{:02d}".format(i), lookups=2 + i, resolved=True)
            result = experience.promote(root, now=T0)
            self.assertEqual(len(result["promoted"]), 12)
            self.assertEqual(result["capped"], ["exp-01"])
            entry_low = experience._load_one(root, "exp-01", T0)  # noqa: SLF001
            self.assertEqual(entry_low["status"], "cold", "超限候选保持原状态")
            self.assertEqual(entry_low["promoted_rule_chars"], 0)
            rules_lines = [
                line
                for line in (root / RULES_REL).read_text(encoding="utf-8").splitlines()
                if line.startswith("- ")
            ]
            self.assertEqual(len(rules_lines), 12)
            self.assertFalse(any(".harness/experience/exp-01.md" in line for line in rules_lines))
            # 索引仍保留全部 13 条
            index_text = read_index(root)
            self.assertEqual(len([l for l in index_text.splitlines() if l.startswith("| exp-")]), 13)

        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            # 字符上限：每条约 39 字符，上限 110 → 只容纳 2 条（3 条 117 > 110）
            write_config(root, experience_rule_chars_cap=110)
            for i in range(1, 5):
                seed(
                    root,
                    "e{}".format(i),
                    lookups=8 - i,
                    title="标题{}".format(i),
                    summary="摘要{}".format(i),
                    body="## 现象\nx",
                )
            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], ["e1", "e2"])
            self.assertEqual(sorted(result["capped"]), ["e3", "e4"])
            total_chars = 0
            for slug in result["promoted"]:
                entry = experience._load_one(root, slug, T0)  # noqa: SLF001
                self.assertGreater(entry["promoted_rule_chars"], 0)
                total_chars += entry["promoted_rule_chars"]
            self.assertLessEqual(total_chars, 110)
            self.assertEqual(
                experience._load_one(root, "e3", T0)["status"], "cold"  # noqa: SLF001
            )

    def test_demote_removes_rule_keeps_index_and_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed(root, "stale-exp", lookups=3, resolved=True)  # weight 3.0
            seed(root, "fresh-exp", lookups=4, resolved=True)  # weight 4.0
            experience.promote(root, now=T0)
            rules_path = root / RULES_REL
            self.assertIn("stale-exp", rules_path.read_text(encoding="utf-8"))

            # 31 天后：stale-exp 超期（>30 天），fresh-exp 因 T0 同样超期；先只让一条超期：
            # 在 30 天整给 fresh-exp 做一次 lookup 续期，然后 +1 天 demote
            later = T0 + timedelta(days=31)
            experience.lookup(root, "fresh-exp", resolved=True, now=T0 + timedelta(days=30))
            result = experience.demote(root, now=later)
            demoted = {item["slug"]: item for item in result["demoted"]}
            self.assertIn("stale-exp", demoted)
            self.assertNotIn("fresh-exp", demoted)
            self.assertEqual(demoted["stale-exp"]["status"], "cold")
            self.assertTrue(demoted["stale-exp"]["reason"])

            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertNotIn("stale-exp", rules_text)
            self.assertIn("fresh-exp", rules_text)
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)

            index_text = read_index(root)
            row = slug_rows(index_text, "stale-exp")
            self.assertEqual(len(row), 1, "降级后索引仍保留")
            self.assertIn("cold", row[0])
            doc_path = root / EXP_REL / "stale-exp.md"
            self.assertTrue(doc_path.is_file(), "降级后详情文档仍保留")
            entry = experience._load_one(root, "stale-exp", later)  # noqa: SLF001
            self.assertEqual(entry["status"], "cold")
            self.assertEqual(entry["promoted_rule_chars"], 0)

            # 幂等：再次 demote 不重复降级
            again = experience.demote(root, now=later)
            self.assertEqual(again["demoted"], [])

    def test_demote_archives_when_weight_very_low(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            write_config(root, experience_cold_days=1000)
            seed(root, "archive-exp", lookups=3, resolved=True)  # weight 3.0
            experience.promote(root, now=T0)
            far = T0 + timedelta(days=250)
            result = experience.demote(root, now=far)
            self.assertEqual(len(result["demoted"]), 1)
            item = result["demoted"][0]
            self.assertEqual(item["slug"], "archive-exp")
            self.assertIn("weight", item["reason"])
            # 3 * 0.985^250 ≈ 0.069 < 0.5 → archived
            self.assertEqual(item["status"], "archived")
            entry = experience._load_one(root, "archive-exp", far)  # noqa: SLF001
            self.assertEqual(entry["status"], "archived")
            self.assertNotIn("archive-exp", (root / RULES_REL).read_text(encoding="utf-8"))
            self.assertTrue((root / EXP_REL / "archive-exp.md").is_file())
            self.assertEqual(len(slug_rows(read_index(root), "archive-exp")), 1)

    def test_demote_only_touches_hot_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            seed(root, "cold-exp", lookups=1)
            result = experience.demote(root, now=T0 + timedelta(days=100))
            self.assertEqual(result["demoted"], [])
            entry = experience._load_one(root, "cold-exp", T0 + timedelta(days=100))  # noqa: SLF001
            self.assertEqual(entry["status"], "cold")

    def test_lookup_missing_slug_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            with self.assertRaises(FileNotFoundError):
                experience.lookup(root, "no-such", now=T0)
            with self.assertRaises(FileNotFoundError):
                experience.hit(root, "no-such", now=T0)

    def test_rules_preserves_user_content_around_marker_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rules_path = root / RULES_REL
            rules_path.parent.mkdir(parents=True, exist_ok=True)
            before = "# 用户自定义规则\n\n禁止改动这里。\n\n"
            after = "\n## 用户补充\n\n区块之后的内容。\n"
            rules_path.write_text(
                before
                + BLOCK_BEGIN
                + "\n- 旧条目（详情：.harness/experience/old.md）\n"
                + BLOCK_END
                + "\n"
                + after,
                encoding="utf-8",
                newline="\n",
            )
            seed(root, "user-exp", lookups=3, resolved=True)
            experience.promote(root, now=T0)

            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertIn("禁止改动这里。", rules_text)
            self.assertIn("区块之后的内容。", rules_text)
            self.assertLess(rules_text.index("禁止改动这里。"), rules_text.index(BLOCK_BEGIN))
            self.assertGreater(rules_text.index("区块之后的内容。"), rules_text.index(BLOCK_END))
            self.assertIn("user-exp", rules_text)
            self.assertNotIn("old.md", rules_text)
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)
            self.assertNotIn("ahac 常驻经验（自动整理）", rules_text, "已有文件不应重写固定说明头")

            # demote 只清空区块，区块外用户内容仍保留
            experience.demote(root, now=T0 + timedelta(days=31))
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertIn("禁止改动这里。", rules_text)
            self.assertIn("区块之后的内容。", rules_text)
            self.assertNotIn("user-exp", rules_text)
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)

    def test_rules_appends_block_to_unmarked_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            rules_path = root / RULES_REL
            rules_path.parent.mkdir(parents=True, exist_ok=True)
            original = "# 团队规则\n\n- 原有条目不可覆盖\n"
            rules_path.write_text(original, encoding="utf-8", newline="\n")

            seed(root, "append-exp", lookups=3, resolved=True)
            experience.promote(root, now=T0)

            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertTrue(rules_text.startswith(original), "已有无标记文件内容应原样保留")
            self.assertIn("- 原有条目不可覆盖", rules_text)
            self.assertIn("append-exp", rules_text)
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)
            self.assertNotIn("ahac 常驻经验（自动整理）", rules_text)
            self.assertLess(rules_text.index("- 原有条目不可覆盖"), rules_text.index(BLOCK_BEGIN))

            # 再次操作只替换追加区块，原有内容不重复
            experience.lookup(root, "append-exp", now=T0)
            experience.promote(root, now=T0)
            experience.demote(root, now=T0 + timedelta(days=31))
            rules_text = rules_path.read_text(encoding="utf-8")
            self.assertEqual(rules_text.count("- 原有条目不可覆盖"), 1)
            self.assertEqual(rules_text.count(BLOCK_BEGIN), 1)
            self.assertEqual(rules_text.count(BLOCK_END), 1)


class SlugAuthorityTest(unittest.TestCase):
    def _write_raw_doc(self, root: Path, filename: str, frontmatter: str, body: str) -> Path:
        doc = root / EXP_REL / filename
        doc.parent.mkdir(parents=True, exist_ok=True)
        doc.write_text(
            "---\n" + frontmatter + "\n---\n\n" + body,
            encoding="utf-8",
            newline="\n",
        )
        return doc

    def test_frontmatter_slug_mismatch_uses_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")
            self._write_raw_doc(
                root,
                "real-slug.md",
                "slug: other-slug\n"
                "title: 错配经验\n"
                "summary: 摘要\n"
                "lookups: 4\n"
                "hits: 0\n"
                "resolved: 4\n"
                "status: cold\n"
                "created: 2026-12-30T12:00:00\n",
                "## 现象\n细节",
            )
            entries = experience.list(root, now=T0)
            self.assertEqual([e["slug"] for e in entries], ["real-slug"])
            self.assertEqual(entries[0]["path"], EXP_REL + "/real-slug.md")

            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], ["real-slug"])
            index_text = read_index(root)
            self.assertNotIn("other-slug", index_text)
            self.assertEqual(len(slug_rows(index_text, "real-slug")), 1)
            self.assertIn("[详情](real-slug.md)", index_text)
            rules_text = (root / RULES_REL).read_text(encoding="utf-8")
            self.assertIn("（详情：.harness/experience/real-slug.md）", rules_text)
            self.assertNotIn("other-slug", rules_text)
            self.assertFalse((root / EXP_REL / "other-slug.md").exists(), "不应生成重复文档")

            # 后续 lookup 仍写回文件名对应的文档
            rec = experience.lookup(root, "real-slug", resolved=True, now=T0)
            self.assertEqual(rec["slug"], "real-slug")
            self.assertEqual(rec["lookups"], 5)
            self.assertEqual(
                sorted(p.name for p in (root / EXP_REL).iterdir()),
                ["INDEX.md", "real-slug.md"],
            )

    def test_hostile_frontmatter_slug_cannot_escape_experience_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / "proj-parent"
            root = make_project(parent / "proj")
            doc = self._write_raw_doc(
                root,
                "safe-slug.md",
                "slug: ../../../evil\n"
                "title: 恶意经验\n"
                "summary: 摘要\n"
                "lookups: 5\n"
                "hits: 0\n"
                "resolved: 5\n"
                "status: cold\n"
                "created: 2026-12-30T12:00:00\n",
                "## 现象\n细节",
            )
            before_exists = {
                p: p.exists()
                for p in (
                    root.parent / "evil.md",
                    root / "evil.md",
                    parent / "evil.md",
                    root / EXP_REL / ".." / "evil.md",
                )
            }

            result = experience.promote(root, now=T0)
            self.assertEqual(result["promoted"], ["safe-slug"])
            entry = experience._load_one(root, "safe-slug", T0)  # noqa: SLF001
            self.assertEqual(entry["status"], "hot")
            self.assertEqual(
                sorted(p.name for p in (root / EXP_REL).iterdir()),
                ["INDEX.md", "safe-slug.md"],
            )
            rules_text = (root / RULES_REL).read_text(encoding="utf-8")
            self.assertIn("（详情：.harness/experience/safe-slug.md）", rules_text)
            self.assertNotIn("evil", rules_text)
            self.assertNotIn("evil", read_index(root))
            self.assertTrue(doc.is_file())

            # demote 同样不能借 frontmatter slug 越界写入
            experience.demote(root, now=T0 + timedelta(days=31))
            self.assertEqual(
                sorted(p.name for p in (root / EXP_REL).iterdir()),
                ["INDEX.md", "safe-slug.md"],
            )
            self.assertEqual(
                experience._load_one(root, "safe-slug", T0 + timedelta(days=31))["status"],  # noqa: SLF001
                "cold",
            )
            for path, existed in before_exists.items():
                if not existed:
                    self.assertFalse(path.exists(), "不应在经验目录之外写出文件: {}".format(path))
            self.assertFalse((root.parent / "evil.md").exists())
            self.assertFalse((parent / "evil.md").exists())


class ExperienceCliTest(unittest.TestCase):
    def test_cli_add_lookup_hit_list_promote_demote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_project(Path(tmp) / "proj")

            rc, out, err = run_cli(
                [
                    "experience",
                    "add",
                    "--slug",
                    "cli-exp",
                    "--title",
                    "CLI 经验",
                    "--summary",
                    "CLI 摘要",
                    "--body",
                    "## 现象\nCLI 正文",
                    "--json",
                ],
                cwd=root,
            )
            self.assertEqual(rc, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["slug"], "cli-exp")
            self.assertEqual(payload["lookups"], 0)

            for _ in range(3):
                rc, out, err = run_cli(
                    ["experience", "lookup", "cli-exp", "--resolved", "--json"], cwd=root
                )
                self.assertEqual(rc, 0, err)
                payload = json.loads(out)
            self.assertEqual(payload["lookups"], 3)
            self.assertEqual(payload["resolved"], 3)
            self.assertAlmostEqual(payload["weight"], 3.0, places=3)

            rc, out, err = run_cli(["experience", "hit", "cli-exp", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["hits"], 1)
            self.assertAlmostEqual(json.loads(out)["weight"], 3.5, places=3)

            rc, out, err = run_cli(["experience", "list", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            entries = json.loads(out)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["slug"], "cli-exp")

            rc, out, err = run_cli(["experience", "promote", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["promoted"], ["cli-exp"])
            self.assertTrue((root / RULES_REL).is_file())

            rc, out, err = run_cli(["experience", "demote", "--json"], cwd=root)
            self.assertEqual(rc, 0, err)
            self.assertEqual(json.loads(out)["demoted"], [])

            rc, out, err = run_cli(["experience", "lookup", "missing-exp"], cwd=root)
            self.assertNotEqual(rc, 0)
            self.assertIn("missing-exp", err)


if __name__ == "__main__":
    unittest.main()
