"""Claude Code status line: flash/pro budget, last rewrite, image savings, context."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402


def _color(code: str) -> str:
    return "" if os.environ.get("NO_COLOR") else code


GREEN = _color("\033[32m")
PRO = _color("\033[35m")
YELLOW = _color("\033[33m")
RED = _color("\033[31m")
DIM = _color("\033[2m")
RESET = _color("\033[0m")


def _short_model(model: str) -> str:
    lowered = (model or "").lower()
    if "pro" in lowered or "opus" in lowered:
        return "PRO"
    if "flash" in lowered or "haiku" in lowered or "sonnet" in lowered:
        return "flash"
    return (model or "?").split("/")[-1][:18]


def _status(session_id: str | None) -> dict | None:
    cfg = config.load_config()
    host = str(cfg.get("bind") or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    url = f"http://{host}:{int(cfg.get('port', 8787))}/__proguard/status"
    if session_id:
        url += "?session_id=" + urllib.parse.quote(str(session_id))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=0.35) as response:
            data = json.loads(response.read().decode("utf-8"))
            return data if isinstance(data, dict) else None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def _human(value: int | float | None) -> str:
    return config.human_tokens(value)


def render(payload: dict, status: dict | None) -> str:
    if not status or not status.get("ok"):
        return f"{RED}PG off{RESET} {DIM}· proguard start{RESET}"

    last = status.get("last") or {}
    requested = str(last.get("requested_model") or "")
    actual = str(last.get("actual_model") or "")
    client_model = str((payload.get("model") or {}).get("id") or "")
    shown = actual or client_model
    label = _short_model(shown)
    color = PRO if label == "PRO" else GREEN
    parts: list[str] = [f"{color}PG {label}{RESET}"]
    if requested and actual and requested != actual:
        parts.append(f"{DIM}({_short_model(requested)}→{label}){RESET}")

    session = status.get("session") or {}
    auto_used = int(session.get("auto_used") or 0)
    auto_limit = int(session.get("auto_limit") or 0)
    if auto_limit:
        parts.append(f"pro {auto_used}/{auto_limit} sess")

    manual = session.get("manual") or {}
    if manual.get("active"):
        parts.append(
            f"{YELLOW}PRO {int(manual.get('minutes_remaining') or 0)}m "
            f"{int(manual.get('calls_remaining') or 0)}/{int(manual.get('calls_total') or 0)}{RESET}"
        )

    daily = status.get("daily") or {}
    limits = status.get("limits") or {}
    pro_calls = int(daily.get("pro_calls") or 0)
    call_limit = int(limits.get("calls_per_day") or 0)
    if call_limit:
        parts.append(f"day {pro_calls}/{call_limit}")
    tokens = int(daily.get("pro_input_tokens") or 0)
    token_limit = int(limits.get("input_tokens_per_day") or 0)
    if token_limit:
        prefix = "~" if daily.get("pro_tokens_estimated") else ""
        parts.append(f"{prefix}{_human(tokens)}/{_human(token_limit)} tok")

    dropped = int(daily.get("images_dropped") or 0)
    if dropped:
        parts.append(f"imgs {dropped} saved")

    context = payload.get("context_window") or {}
    used = context.get("used_percentage")
    if isinstance(used, (int, float)):
        parts.append(f"ctx {int(used)}%")

    return f" {DIM}·{RESET} ".join(parts)


def main() -> int:
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except (ValueError, OSError):
        payload = {}
    session_id = payload.get("session_id") if isinstance(payload, dict) else None
    status = _status(session_id)
    try:
        print(render(payload if isinstance(payload, dict) else {}, status))
    except Exception:  # noqa: BLE001
        print(f"{RED}PG error{RESET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
