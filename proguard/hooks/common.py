"""Shared helpers for ProGuard Claude Code hooks (stdlib only)."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

HOOK_DIR = Path(__file__).resolve().parent
APP_DIR = HOOK_DIR.parent / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402


def read_input() -> dict[str, Any]:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def log(message: str) -> None:
    try:
        config.ensure_dirs()
        with (config.LOG_DIR / "hooks.log").open("a", encoding="utf-8") as handle:
            handle.write(config.iso_now() + " " + message + "\n")
    except OSError:
        pass


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def deny(reason: str) -> None:
    emit(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason[:2000],
            }
        }
    )
    raise SystemExit(0)


def session_id(inp: dict[str, Any]) -> str:
    return str(inp.get("session_id") or "unknown")


def agent_key(inp: dict[str, Any]) -> str:
    return str(inp.get("agent_id") or "main")


def is_advisor(inp: dict[str, Any]) -> bool:
    # Custom plugin agents expose an opaque agent_id rather than the agent name,
    # so treat any subagent as an advisor for the stricter image-read limit.
    agent = agent_key(inp).strip().lower()
    return bool(agent) and agent != "main"


def open_db() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(str(config.HOOKS_DB), timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS image_reads (
            session_id TEXT NOT NULL,
            agent_key TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            path TEXT,
            size INTEGER,
            mtime REAL,
            first_seen TEXT,
            PRIMARY KEY (session_id, agent_key, sha256)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS counters (
            session_id TEXT NOT NULL,
            agent_key TEXT NOT NULL,
            kind TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (session_id, agent_key, kind)
        )
        """
    )
    return conn


def increase_counter(conn: sqlite3.Connection, sid: str, agent: str, kind: str) -> int:
    row = conn.execute(
        "SELECT count FROM counters WHERE session_id=? AND agent_key=? AND kind=?",
        (sid, agent, kind),
    ).fetchone()
    count = int(row[0]) + 1 if row else 1
    conn.execute(
        "INSERT OR REPLACE INTO counters(session_id, agent_key, kind, count) VALUES(?,?,?,?)",
        (sid, agent, kind, count),
    )
    return count


def temp_shots() -> Path:
    return config.shots_dir(config.load_config())


def hook_name(inp: dict[str, Any]) -> str:
    return str(inp.get("hook_event_name") or "")
