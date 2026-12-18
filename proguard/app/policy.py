"""Pure request-policy helpers: headers, session identity, model classification."""

from __future__ import annotations

import fnmatch
import json
from typing import Any, Mapping
from urllib.parse import unquote


def hget(headers: Mapping[str, Any] | None, name: str, default: str = "") -> str:
    if not headers:
        return default
    try:
        value = headers.get(name)  # type: ignore[union-attr]
    except (AttributeError, TypeError):
        value = None
    if value is None:
        lowered = name.lower()
        try:
            items = headers.items()  # type: ignore[union-attr]
        except AttributeError:
            items = []
        for key, candidate in items:
            if str(key).lower() == lowered:
                value = candidate
                break
    if value is None:
        return default
    return str(value)


def _user_id_object(body: dict[str, Any]) -> dict[str, Any]:
    metadata = body.get("metadata")
    if not isinstance(metadata, dict):
        return {}
    user_id = metadata.get("user_id")
    if isinstance(user_id, dict):
        return user_id
    if isinstance(user_id, str):
        try:
            parsed = json.loads(user_id)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def request_meta(headers: Mapping[str, Any] | None, body: dict[str, Any]) -> dict[str, str]:
    request_class = hget(headers, "x-claude-code-request-class", "main").strip().lower() or "main"
    agent_id = unquote(hget(headers, "x-claude-code-agent-id", "")).strip()
    agent_type = hget(headers, "x-claude-code-agent-type", "").strip()
    header_session = hget(headers, "X-Claude-Code-Session-Id", "").strip()
    user = _user_id_object(body)
    body_session = str(user.get("session_id") or "").strip()
    parent_session = str(user.get("parent_session_id") or "").strip()
    raw_session = body_session or header_session
    group_session = parent_session or raw_session or "unknown"
    return {
        "request_class": request_class,
        "agent_id": agent_id,
        "agent_type": agent_type,
        "session_id": group_session,
        "request_session_id": raw_session or group_session,
        "parent_session_id": parent_session,
        "header_session_id": header_session,
    }


def is_pro_model(model: str, cfg: dict[str, Any]) -> bool:
    lowered = (model or "").strip().lower()
    if not lowered:
        return False
    pro_model = str(cfg.get("pro_model", "")).lower()
    flash_model = str(cfg.get("flash_model", "")).lower()
    if pro_model and lowered == pro_model:
        return True
    if flash_model and lowered == flash_model:
        return False
    if lowered.startswith("proguard-"):
        # Gateway aliases: proguard-flash / proguard-pro. Do not treat the
        # "pro" inside the "proguard" prefix as a pro-model signal.
        return "pro" in lowered[len("proguard-") :]
    if "opus" in lowered or "pro" in lowered:
        return True
    if "flash" in lowered or "sonnet" in lowered or "haiku" in lowered:
        return False
    for pattern in cfg.get("pro_patterns", []) or []:
        if fnmatch.fnmatch(lowered, str(pattern).lower()):
            return True
    return False


def _system_text(body: dict[str, Any]) -> str:
    system = body.get("system")
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        parts: list[str] = []
        for block in system:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def is_advisor(agent_id: str, body: dict[str, Any], cfg: dict[str, Any]) -> bool:
    allowed = {str(item).strip().lower() for item in (cfg.get("advisor_agent_ids") or [])}
    normalized = (agent_id or "").strip().lower()
    if normalized and normalized in allowed:
        return True
    marker = str(cfg.get("advisor_marker") or "")
    return bool(marker) and marker in _system_text(body)


def append_system_note(body: dict[str, Any], note: str) -> None:
    system = body.get("system")
    if isinstance(system, list):
        system.append({"type": "text", "text": note})
    elif isinstance(system, str) and system:
        body["system"] = system + "\n\n" + note
    else:
        body["system"] = note


def error_body(message: str, error_type: str = "invalid_request_error") -> dict[str, Any]:
    return {"type": "error", "error": {"type": error_type, "message": message}}
