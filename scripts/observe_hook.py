#!/usr/bin/env python3
"""ahac 观测 hook 独立入口（被 Claude Code Stop/SessionEnd hook 调用）。

从 stdin 读取 Claude Code hook 事件 JSON，调用 ``lib.observe`` 增量解析 transcript：
- 失败静默：任何异常都吞掉并退出 0，不向 stdout/stderr 输出（避免干扰宿主会话）；
- 仅在 SessionStart 且 ``config.reminders.enabled=true`` 且满足阈值时输出 ≤1 行提醒；
- 与 ``.harness/scripts/`` 布局自洽：脚本目录加到 sys.path，从同级 ``lib`` 导入。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _read_payload() -> dict:
    stream = sys.stdin
    if stream is None or stream.isatty():
        return {}
    # 必须按二进制读取后显式 UTF-8 解码：Windows 管道下文本模式的 sys.stdin
    # 默认使用本地代码页（如 cp936），而 Claude Code 写入的是 UTF-8 JSON，
    # 含中文 cwd/transcript_path 时会解码失败或乱码。
    buf = getattr(stream, "buffer", None)
    if buf is not None:
        raw_bytes = buf.read()
    else:
        data = stream.read()
        raw_bytes = data if isinstance(data, bytes) else data.encode("utf-8", errors="replace")
    raw = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, bytes) else raw_bytes
    if not raw or not raw.strip():
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def main() -> int:
    try:
        payload = _read_payload()
        if not payload:
            return 0
        from lib import paths, observe  # noqa: WPS433 (延迟导入以最大化静默)

        paths.setup_stdout()
        event = payload.get("hook_event_name")
        if isinstance(event, str) and event.strip().lower() == "sessionstart":
            text = observe.session_start(None, payload)
            if text:
                # Claude Code SessionStart hook 输出格式：仅注入 additionalContext；
                # 无提醒时保持静默（零打扰）。
                print(
                    json.dumps(
                        {
                            "hookSpecificOutput": {
                                "hookEventName": "SessionStart",
                                "additionalContext": text,
                            }
                        },
                        ensure_ascii=False,
                    )
                )
        else:
            observe.process_event(payload)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
