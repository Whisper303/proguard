"""SessionStart hook: ensure the proxy is alive, create the temp screenshot dir, inject policy."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
APP_DIR = HOOK_DIR.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import common  # noqa: E402
import config  # noqa: E402

POLICY_TEMPLATE = """ProGuard 策略：
- 主循环只用 flash。不要把主模型切到 Opus/Sonnet；主循环的 pro 请求会被代理改写为 flash。
- 非平凡改动（多文件、UI/布局、算法、高风险重构）完成后，调用一次只读子代理 proguard:advisor：给它任务摘要、改动 hunk 或文件路径；UI 任务再加最终截图绝对路径。不要贴整段对话。
- 普通编辑/问答不要调用顾问。每会话自动额度 2 次 pro 请求；如果被降级，不要重试。
- 截图只能写到 {SHOTS} 的绝对路径；不要写项目根目录。不要重复读未变化的截图；优先用 --dump-dom/JS 断言验证。
- 修完高严重度发现并做实际验证后再宣布完成；报告是否用了顾问以及发现了什么。"""


def _ping() -> bool:
    cfg = config.load_config()
    host = str(cfg.get("bind") or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    url = f"http://{host}:{int(cfg.get('port', 8787))}/__proguard/ping"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=0.6) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def _start() -> bool:
    if _ping():
        return True
    python = Path(sys.executable)
    if os.name == "nt":
        pythonw = python.with_name("pythonw.exe")
        exe = pythonw if pythonw.exists() else python
        kwargs = {
            "creationflags": int(getattr(subprocess, "DETACHED_PROCESS", 0))
            | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        }
    else:
        exe = python
        kwargs = {"start_new_session": True}
    try:
        subprocess.Popen(
            [str(exe), str(APP_DIR / "proxy.py"), "serve"],
            cwd=str(config.PLUGIN_ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            **kwargs,
        )
    except OSError as exc:
        common.log(f"session_start: spawn failed: {exc}")
        return False
    deadline = time.time() + 2.5
    while time.time() < deadline:
        if _ping():
            return True
        time.sleep(0.1)
    return False


def main() -> int:
    inp = common.read_input()
    try:
        config.ensure_dirs()
        common.temp_shots().mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        common.log(f"session_start: dirs failed: {exc}")
    running = _start()
    try:
        shots = common.temp_shots()
        policy = POLICY_TEMPLATE.replace("{SHOTS}", str(shots))
    except Exception:
        policy = POLICY_TEMPLATE.replace("{SHOTS}", "系统临时目录下的 claude-shots")
    payload: dict[str, object] = {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": policy,
        }
    }
    if not running:
        payload["systemMessage"] = (
            "ProGuard: 本地代理未启动，Claude Code 的 API 请求会失败。"
            "请运行 proguard start，或检查 ~/.proguard/logs/proguard.log。"
        )
        common.log("session_start: proxy not reachable")
    common.emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
