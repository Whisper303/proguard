"""PreToolUse Bash hook: force screenshots into the temp shots directory and cap them."""

from __future__ import annotations

import os
import re
from pathlib import Path

import common

SCREENSHOT_RE = re.compile(
    r"--screenshot(?:=|\s+)(\"[^\"]*\"|'[^']*'|[^\s\"']+)?", re.IGNORECASE
)


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return value


def main() -> int:
    inp = common.read_input()
    if str(inp.get("tool_name") or "") != "Bash":
        return 0
    tool_input = inp.get("tool_input") or {}
    command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
    if "--screenshot" not in command.lower():
        return 0

    cfg = common.config.load_config()
    shots = common.temp_shots().resolve()
    example = str(shots / "shot.png")
    matches = list(SCREENSHOT_RE.finditer(command))
    if not matches:
        common.deny(
            "ProGuard: 检测到截图命令但无法解析输出路径。请显式写 --screenshot=\""
            + example
            + "\"，不要用默认的 screenshot.png。"
        )
    for match in matches:
        raw = _strip_quotes(match.group(1) or "")
        if not raw:
            common.deny(
                "ProGuard: Chrome --screenshot 必须显式指定临时目录里的绝对路径，例如 --screenshot=\""
                + example
                + "\"。"
            )
        expanded = os.path.expandvars(os.path.expanduser(raw))
        candidate = Path(expanded)
        if not candidate.is_absolute():
            common.deny(
                "ProGuard: 截图路径必须是绝对路径且位于 "
                + str(shots)
                + "；当前是相对路径 "
                + raw
                + "。例如 --screenshot=\""
                + example
                + "\"。"
            )
        resolved = candidate.resolve()
        try:
            relative = resolved.relative_to(shots)
        except ValueError:
            common.deny(
                "ProGuard: 截图只能写到 "
                + str(shots)
                + "，不要写项目根目录或其他目录。例如 --screenshot=\""
                + example
                + "\"。"
            )
        if relative == Path("."):
            common.deny("ProGuard: --screenshot 需要文件名，不能只给目录。")

    sid = common.session_id(inp)
    agent = common.agent_key(inp)
    limit = int(cfg.get("hooks", {}).get("max_screenshots_per_session", 30))
    try:
        conn = common.open_db()
        try:
            count = common.increase_counter(conn, sid, agent, "screenshot")
            conn.commit()
        finally:
            conn.close()
        if count > limit:
            common.deny(
                f"ProGuard: 本会话截图命令已达 {count - 1} 次（上限 {limit}）。"
                "尽量复用已有截图，或只截当前需要检查的区域。"
            )
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        common.log(f"bash_guard: fail-open: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
