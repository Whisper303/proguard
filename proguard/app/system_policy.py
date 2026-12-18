"""Pure helpers for the optional system-proxy MITM addon (stdlib only)."""

from __future__ import annotations

import json
from typing import Any, Mapping

import policy


def provider_domains(cfg: dict[str, Any]) -> set[str]:
    providers = cfg.get("system_proxy", {}).get("providers") or {}
    return {str(host).lower() for host in providers if host}


def mode(cfg: dict[str, Any]) -> str:
    return str(cfg.get("system_proxy", {}).get("mode") or "observe").lower()


def detect_provider(cfg: dict[str, Any], host: str, path: str) -> dict[str, str] | None:
    providers = cfg.get("system_proxy", {}).get("providers") or {}
    entry = providers.get(host) or providers.get(host.lower())
    if not isinstance(entry, dict):
        return None
    protocols = {str(item).lower() for item in (entry.get("protocols") or [])}
    if path.startswith("/anthropic/v1/messages"):
        protocol = "anthropic"
    elif path.startswith("/v1/messages"):
        protocol = "anthropic"
    elif path.startswith("/v1/chat/completions"):
        protocol = "openai"
    else:
        return None
    if protocol not in protocols:
        return None
    flash = str(entry.get("flash") or "").strip()
    if not flash:
        return None
    return {
        "host": host,
        "path": path,
        "protocol": protocol,
        "flash": flash,
        "pro": str(entry.get("pro") or "").strip(),
    }


def extract_model(body: Mapping[str, Any]) -> str:
    return str(body.get("model") or "").strip()


def is_pro_model(provider: Mapping[str, str], model: str) -> bool:
    # Conservative: anything that is not the configured cheap model is treated as pro.
    return bool(model) and model != provider.get("flash")


def text_bytes(body: Mapping[str, Any]) -> int:
    return len(json.dumps(body, ensure_ascii=False).encode("utf-8"))


def session_id(headers: Mapping[str, Any] | None, host: str) -> str:
    supplied = policy.hget(headers, "X-ProGuard-Session", "").strip()
    return supplied or f"system:{host}"


def rewrite_body(body: Mapping[str, Any], model: str) -> bytes:
    changed = dict(body)
    changed["model"] = model
    return json.dumps(changed, ensure_ascii=False).encode("utf-8")


def usage_from_response(data: bytes, protocol: str) -> dict[str, int] | None:
    try:
        obj = json.loads(data)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("usage"), dict):
        return None
    usage = obj["usage"]
    if protocol == "anthropic":
        try:
            return {
                "input_tokens": max(0, int(usage.get("input_tokens") or 0))
                + max(0, int(usage.get("cache_creation_input_tokens") or 0))
                + max(0, int(usage.get("cache_read_input_tokens") or 0)),
                "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
            }
        except (TypeError, ValueError):
            return None
    try:
        return {
            "input_tokens": max(
                0, int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
            ),
            "output_tokens": max(
                0, int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
            ),
        }
    except (TypeError, ValueError):
        return None


def estimate_usage(text_bytes_value: int, output_bytes: int) -> dict[str, int]:
    return {
        "input_tokens": max(1, int(text_bytes_value) // 4),
        "output_tokens": max(0, int(output_bytes) // 4),
    }
