"""Append-only JSONL ledger. No prompt/response content is ever written."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Iterable

import config

_LOCK = threading.Lock()


def append(entry: dict[str, Any]) -> None:
    config.ensure_dirs()
    day = entry.get("day") or config.local_date()
    entry.setdefault("day", day)
    entry.setdefault("ts", config.iso_now())
    path = config.ledger_path(day)
    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
    with _LOCK:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()


def read_day(day: str | None = None) -> list[dict[str, Any]]:
    path = config.ledger_path(day)
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    entries.append(item)
    except OSError:
        return []
    return entries


def recent(limit: int = 20, day: str | None = None) -> list[dict[str, Any]]:
    return read_day(day)[-max(1, int(limit)) :]


def prune_old(keep_days: int = 30) -> None:
    cutoff = time.time() - max(1, int(keep_days)) * 86400
    for path in config.LEDGER_DIR.glob("*.jsonl"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def iter_entries(days: Iterable[str] | None = None) -> Iterable[dict[str, Any]]:
    if days is None:
        days = [config.local_date()]
    for day in days:
        yield from read_day(day)
