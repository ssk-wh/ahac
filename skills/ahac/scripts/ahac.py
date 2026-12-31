#!/usr/bin/env python3
"""ahac CLI 入口（骨架）。

全局选项 --root 指定项目根，默认从当前目录向上查找 .harness/ 或 .git/。
各子命令当前为占位实现，后续任务在 HANDLERS 中注册真实处理函数。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from lib import (  # noqa: E402
    paths,
    scan as scan_mod,
    setup_cmd,
    observe as observe_mod,
    capabilities as capabilities_mod,
    evidence as evidence_mod,
    plans_cmd,
    experience as experience_mod,
    metrics as metrics_mod,
    value as value_mod,
    improve as improve_mod,
    report as report_mod,
    transcript_extract as transcript_extract_mod,
    lint as lint_mod,
)

COMMANDS = [
    "scan",
    "setup",
    "uninstall",
    "capabilities",
    "evidence",
    "plans",
    "experience",
    "context",
    "value",
    "apply",
    "verify",
    "revert",
    "report",
    "status",
    "hook",
    "transcript",
    "lint",
]

# 子命令 -> 处理函数；签名 (args: argparse.Namespace) -> int。
# 后续任务在此注册，例如 HANDLERS["scan"] = scan_cmd.run。
HANDLERS: dict[str, object] = {}
HANDLERS["scan"] = scan_mod.run
HANDLERS["setup"] = setup_cmd.run
HANDLERS["uninstall"] = setup_cmd.run_uninstall_cli
HANDLERS["capabilities"] = capabilities_mod.run
HANDLERS["evidence"] = evidence_mod.run
HANDLERS["plans"] = plans_cmd.run
HANDLERS["experience"] = experience_mod.run
HANDLERS["context"] = metrics_mod.run_context
HANDLERS["value"] = value_mod.run
HANDLERS["apply"] = improve_mod.run_apply
HANDLERS["verify"] = improve_mod.run_verify
HANDLERS["revert"] = improve_mod.run_revert
HANDLERS["report"] = report_mod.run
HANDLERS["status"] = metrics_mod.run_status
HANDLERS["hook"] = observe_mod.run_hook_cli
HANDLERS["transcript"] = transcript_extract_mod.run_cli
HANDLERS["lint"] = lint_mod.run


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ahac", description="ahac 命令行工具")
    parser.add_argument("--root", default=None, help="项目根目录（默认自动向上查找 .harness/ 或 .git/）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    sub = parser.add_subparsers(dest="command", metavar="<cmd>")
    sub.required = True
    for name in COMMANDS:
        sp = sub.add_parser(name, help=f"{name} 子命令")
        # 允许 --root 写在子命令之后，如 `ahac status --root D:/proj`
        sp.add_argument("--root", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        sp.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
        if name == "setup":
            sp.add_argument("--goal", default=None, help="工作目标文本或包含目标的文件路径")
            sp.add_argument("--dry-run", action="store_true", help="只展示计划写入，不落盘")
            sp.add_argument("--print", dest="dry_run", action="store_true", help="--dry-run 的别名")
            sp.add_argument("--force", action="store_true", help="已有同名 .harness 文件时先备份再覆盖")
            sp.add_argument(
                "--reminders",
                action="store_true",
                help="启用可选 SessionStart 提醒（注册 SessionStart hook 并同步 config.reminders.enabled=true，已有配置仅更新该键；默认关闭）",
            )
        elif name == "uninstall":
            sp.add_argument("--revert-all", action="store_true", help="先按快照回滚全部 applied 改进再拆底座")
            sp.add_argument("--purge", action="store_true", help="同时删除 .harness/（丢失审计/回滚数据）")
        elif name == "capabilities":
            sp.add_argument("--verify", action="store_true", help="实际执行候选命令并写验证证据")
        elif name == "evidence":
            sp.add_argument(
                "action",
                nargs="?",
                default=None,
                choices=["add"],
                help="证据动作（仅 add：真实执行命令并落盘证据；缺省打印用法）",
            )
            sp.add_argument("--cmd", default=None, help="要真实执行的命令字符串")
            sp.add_argument("--tag", default="cmd", help="证据标签（用于证据 id）")
            sp.add_argument(
                "--artifact",
                dest="artifacts",
                action="append",
                default=None,
                help="构建/验证产物路径（可重复指定；相对路径相对项目根，记录 exists/kind/size/sha256）",
            )
            sp.add_argument("--timeout", type=int, default=60, help="命令超时秒数（默认 60）")
        elif name == "plans":
            sp.add_argument(
                "action",
                nargs="?",
                default=None,
                choices=["check", "archive"],
                help="check：校验待办格式（含任务项/验收标准表格与材料证明、进展行）/完成态固化校验证据；archive：归档 completed/aborted 待办（need-manual-verify 等留在 plans/；缺省打印用法）",
            )
            sp.add_argument("path", nargs="?", default=None, help="待办文档路径（plans check）")
            sp.add_argument(
                "--dry-run",
                action="store_true",
                help="plans archive 只展示归档计划，不移动文件",
            )
        elif name == "experience":
            sp.add_argument(
                "action",
                nargs="?",
                default=None,
                choices=["add", "lookup", "hit", "promote", "demote", "list"],
                help="经验动作：add/lookup/hit/promote/demote/list（缺省打印用法）",
            )
            sp.add_argument(
                "target",
                nargs="?",
                default=None,
                help="lookup/hit 的 slug（也可用 --slug）",
            )
            sp.add_argument("--slug", dest="add_slug", default=None, help="经验 slug")
            sp.add_argument("--title", default=None, help="经验标题（add）")
            sp.add_argument("--summary", default=None, help="≤1 行摘要（add，写入 INDEX）")
            sp.add_argument("--body", default=None, help="经验正文 Markdown（add）")
            sp.add_argument("--body-file", default=None, help="从文件读取经验正文（add）")
            resolved_group = sp.add_mutually_exclusive_group()
            resolved_group.add_argument(
                "--resolved", action="store_true", help="lookup 时记 resolved+1"
            )
            resolved_group.add_argument(
                "--unresolved",
                action="store_true",
                help="lookup 时记未解决（默认；与 --resolved 互斥）",
            )
            sp.add_argument(
                "--sort",
                default=None,
                help="list 排序字段：weight（默认）/lookups/hits/slug/title",
            )
        elif name == "context":
            sp.add_argument(
                "--sessions",
                type=int,
                default=5,
                help="最近会话摘要条数（默认 5）",
            )
        elif name == "value":
            sp.add_argument(
                "action",
                nargs="?",
                default=None,
                choices=["list", "recheck"],
                help="价值动作：list（按 net value 排序的价值表）/recheck（周期复检+预算裁剪建议）（缺省打印用法）",
            )
        elif name == "apply":
            sp.add_argument(
                "--candidate",
                default=None,
                help="候选改进 JSON 文件路径，或 - 从 stdin 读取",
            )
        elif name == "verify":
            sp.add_argument("imp_id", nargs="?", default=None, help="要验证的改进 id")
        elif name == "revert":
            sp.add_argument("imp_id", nargs="?", default=None, help="要回滚的改进 id")
            sp.add_argument(
                "--force",
                action="store_true",
                help="检测到文件漂移时仍强制按快照覆盖",
            )
        elif name == "report":
            sp.add_argument(
                "--out",
                default=None,
                help="将 Markdown 报告写入指定文件（缺省打印到标准输出）",
            )
        elif name == "hook":
            sp.add_argument(
                "event",
                nargs="?",
                default="stop",
                choices=["stop", "session-end", "session-start"],
                help="hook 事件（默认 stop；session-start 仅用于可选提醒）",
            )
            sp.add_argument("--event-file", default=None, help="从文件读取 hook JSON payload（默认读 stdin）")
        elif name == "transcript":
            sp.add_argument(
                "action",
                nargs="?",
                default=None,
                choices=["extract"],
                help="transcript 动作（仅 extract：可选抽取最近会话中的纠正/返工摘录草稿；缺省打印用法）",
            )
            sp.add_argument(
                "--max-sessions",
                dest="max_sessions",
                type=int,
                default=None,
                help="最多读取的最近会话数（缺省取 config.evolve.transcript_extract.max_sessions）",
            )
        elif name == "lint":
            sp.add_argument(
                "--strict",
                action="store_true",
                help="把警告也视为失败（默认仅错误返回非 0；警告返回 0）",
            )
    return parser


def resolve_root(args: argparse.Namespace) -> Path:
    if getattr(args, "root", None):
        return Path(args.root)
    return paths.find_project_root(Path.cwd())


def placeholder(args: argparse.Namespace) -> int:
    root = resolve_root(args)
    print(f"ahac {args.command}: 占位命令，将在后续任务实现")
    print(f"项目根: {root}")
    return 0


def main(argv: list[str] | None = None) -> int:
    paths.setup_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    args.root_path = resolve_root(args)
    handler = HANDLERS.get(args.command, placeholder)
    return int(handler(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
