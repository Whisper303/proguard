"""ProGuard configuration and filesystem paths (stdlib only)."""

from __future__ import annotations

import copy
import json
import os
import secrets
import socket
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any


APP_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = APP_DIR.parent
HOME = Path(os.environ.get("PROGUARD_HOME", str(Path.home() / ".proguard"))).expanduser()

CONFIG_PATH = HOME / "config.json"
STATE_PATH = HOME / "state.json"
LEDGER_DIR = HOME / "ledger"
LOG_DIR = HOME / "logs"
BACKUP_DIR = HOME / "backups"
HOOKS_DB = HOME / "hooks.db"
PID_PATH = HOME / "proxy.pid"


DEFAULTS: dict[str, Any] = {
    "version": 1,
    "port": 8787,
    "bind": "127.0.0.1",
    "upstream": "https://api.deepseek.com/anthropic",
    "upstream_proxy": "http://127.0.0.1:7897",
    "upstream_proxy_fallback_direct": True,
    "upstream_api_key": "",
    "public_base_url": "",
    "flash_model": "deepseek-v4-flash",
    "pro_model": "deepseek-v4-pro",
    "pro_patterns": ["*pro*", "claude-opus*", "claude-3-opus*"],
    "flash_patterns": ["*flash*", "claude-sonnet*", "claude-haiku*"],
    "advisor_agent_ids": ["proguard:advisor"],
    "advisor_marker": "[[PROGUARD_ADVISOR]]",
    "pro": {
        "auto_calls_per_session": 2,
        "calls_per_day": 12,
        "input_tokens_per_day": 500000,
        "max_text_bytes_per_request": 204800,
        "max_images_per_request": 2,
    },
    "manual": {
        "default_minutes": 30,
        "default_calls": 6,
        "max_calls": 100,
        "max_minutes": 1440,
    },
    "images": {
        "dedupe": True,
        "keep_last_flash": 3,
        "keep_last_pro": 2,
        "max_per_request": 8,
        "downscale": False,
        "max_dimension": 1568,
    },
    "aux": {
        "force_flash": True,
    },
    "openai": {
        "enabled": True,
        "upstream": "https://api.deepseek.com/v1/chat/completions",
        "models": {"flash": "proguard-flash", "pro": "proguard-pro"},
        "use_header": "X-ProGuard-Use",
        "advisor_values": ["advisor", "pro"],
        "session_header": "X-ProGuard-Session",
        "max_output_tokens": 4096,
    },
    "action": {
        "enabled": True,
        "max_output_tokens": 2048,
    },
    "system_proxy": {
        "enabled": False,
        "listen_port": 8081,
        "mode": "observe",
        "providers": {
            "api.deepseek.com": {
                "protocols": ["anthropic", "openai"],
                "flash": "deepseek-v4-flash",
                "pro": "deepseek-v4-pro",
            },
            "api.openai.com": {
                "protocols": ["openai"],
                "flash": "gpt-4o-mini",
                "pro": "gpt-4o",
            },
            "api.anthropic.com": {
                "protocols": ["anthropic"],
                "flash": "claude-3-5-haiku-latest",
                "pro": "claude-sonnet-4-5",
            },
        },
    },
    "hooks": {
        "max_image_reads_per_session": 30,
        "max_advisor_image_reads": 2,
        "max_image_mb": 8,
        "max_screenshots_per_session": 30,
        "shots_dir": "%TEMP%/claude-shots",
    },
    "prices": {
        "deepseek-v4-flash": {"in": 0.0, "out": 0.0},
        "deepseek-v4-pro": {"in": 0.0, "out": 0.0},
    },
    "logging": {
        "keep_days": 30,
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def default_config() -> dict[str, Any]:
    return copy.deepcopy(DEFAULTS)


def ensure_dirs() -> None:
    for path in (HOME, LEDGER_DIR, LOG_DIR, BACKUP_DIR):
        path.mkdir(parents=True, exist_ok=True)


def save_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_config(path: Path | str | None = None) -> dict[str, Any]:
    ensure_dirs()
    p = Path(path) if path else CONFIG_PATH
    if not p.exists():
        save_json_atomic(p, DEFAULTS)
        return default_config()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    return _deep_merge(DEFAULTS, raw if isinstance(raw, dict) else {})


def save_config(cfg: dict[str, Any], path: Path | str | None = None) -> None:
    save_json_atomic(Path(path) if path else CONFIG_PATH, cfg)


def fresh_state() -> dict[str, Any]:
    return {
        "control_token": secrets.token_urlsafe(24),
        "action_token": secrets.token_urlsafe(24),
        "manual": {},
        "resets": {"day": None, "sessions": {}},
    }


def load_state() -> dict[str, Any]:
    ensure_dirs()
    if not STATE_PATH.exists():
        state = fresh_state()
        save_json_atomic(STATE_PATH, state)
        return state
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    base = fresh_state()
    base.update(state)
    base.setdefault("manual", {})
    base.setdefault("resets", {"day": None, "sessions": {}})
    base["resets"].setdefault("sessions", {})
    changed = False
    if not state.get("control_token"):
        base["control_token"] = secrets.token_urlsafe(24)
        changed = True
    if not state.get("action_token"):
        base["action_token"] = secrets.token_urlsafe(24)
        changed = True
    if changed:
        save_json_atomic(STATE_PATH, base)
    return base


def save_state(state: dict[str, Any]) -> None:
    save_json_atomic(STATE_PATH, state)


def local_date() -> str:
    return time.strftime("%Y-%m-%d", time.localtime())


def iso_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ledger_path(day: str | None = None) -> Path:
    return LEDGER_DIR / f"{day or local_date()}.jsonl"


def settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def expand_path(value: str) -> Path:
    return Path(os.path.expandvars(value)).expanduser()


def shots_dir(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("hooks", {}).get("shots_dir") or "%TEMP%/claude-shots")
    expanded = os.path.expandvars(raw)
    # %TEMP% only expands on Windows; on macOS/Linux fall back to the system temp dir.
    if "%" in expanded:
        expanded = str(Path(tempfile.gettempdir()) / "claude-shots")
    return Path(expanded).expanduser()


def find_free_port(preferred: int = 8787, host: str = "127.0.0.1", attempts: int = 20) -> int:
    for port in range(int(preferred), int(preferred) + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"no free port in {preferred}..{preferred + attempts - 1}")


def human_tokens(value: int | float | None) -> str:
    if value is None:
        return "?"
    value = float(value)
    if value >= 1_000_000:
        return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
    if value >= 1_000:
        return f"{value / 1_000:.0f}k"
    return str(int(value))


def human_bytes(value: int | float | None) -> str:
    if value is None:
        return "?"
    value = float(value)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1024 or unit == "GB":
            return f"{value:.1f}{unit}".replace(".0B", "B")
        value /= 1024
    return f"{value:.1f}GB"
