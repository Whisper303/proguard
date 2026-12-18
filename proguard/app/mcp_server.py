"""Minimal stdio MCP server for ProGuard status/advisor/review tools.

MCP transport: newline-delimited JSON-RPC 2.0 on stdin/stdout (no Content-Length
framing). It calls the local ProGuard proxy; the proxy enforces the pro budget.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import cli  # noqa: E402
import config  # noqa: E402

VERSION = "0.3.0"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _base_url() -> str:
    cfg = config.load_config()
    host = str(cfg.get("bind") or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    return f"http://{host}:{int(cfg.get('port', 8787))}"


def _auth_token() -> str:
    cfg = config.load_config()
    if str(
        cfg.get("upstream_api_key") or os.environ.get("PROGUARD_UPSTREAM_API_KEY", "")
    ).strip():
        return str(config.load_state().get("action_token") or "")
    for name in ("PROGUARD_UPSTREAM_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
        value = os.environ.get(name)
        if value:
            return value
    try:
        settings = json.loads(config.settings_path().read_text(encoding="utf-8"))
        env = settings.get("env") or {}
        for name in ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
            if env.get(name):
                return str(env[name])
    except (OSError, json.JSONDecodeError):
        pass
    return ""


def _http_json(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    token: str | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        _base_url() + path, data=data, method=method, headers=headers
    )
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _ensure_proxy() -> None:
    if cli.ping(0.8):
        return
    if not cli.start_proxy():
        raise RuntimeError("ProGuard proxy is not running; run proguard start")


def _tool_status(_: dict[str, Any]) -> str:
    _ensure_proxy()
    data = _http_json("GET", "/__proguard/status", timeout=5.0)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _tool_advisor(args: dict[str, Any]) -> str:
    _ensure_proxy()
    token = _auth_token()
    if not token:
        raise RuntimeError(
            "No upstream key: set upstream_api_key/PROGUARD_UPSTREAM_API_KEY in ProGuard, "
            "or ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY."
        )
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt is required")
    body = {
        "prompt": prompt,
        "context": str(args.get("context") or ""),
        "mode": str(args.get("mode") or "diff"),
        "session_id": str(args.get("session_id") or "mcp"),
    }
    data = _http_json("POST", "/__proguard/action/advisor", body, token=token)
    return str(data.get("text") or json.dumps(data, ensure_ascii=False))


def _tool_review(args: dict[str, Any]) -> str:
    _ensure_proxy()
    token = _auth_token()
    if not token:
        raise RuntimeError(
            "No upstream key: set upstream_api_key/PROGUARD_UPSTREAM_API_KEY in ProGuard, "
            "or ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY."
        )
    diff = str(args.get("diff") or "").strip()
    if not diff:
        raise ValueError("diff is required")
    body = {
        "task": str(args.get("task") or "Review this change for correctness and regressions."),
        "diff": diff,
        "mode": str(args.get("mode") or "diff"),
        "session_id": str(args.get("session_id") or "mcp"),
    }
    data = _http_json("POST", "/__proguard/action/review", body, token=token)
    return str(data.get("text") or json.dumps(data, ensure_ascii=False))


TOOLS = [
    {
        "name": "proguard_status",
        "description": "Show ProGuard session/day pro budget, model usage, and the last decision.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "proguard_advisor",
        "description": "Ask the budgeted read-only pro advisor. Use for non-trivial plans, diffs, or UI reviews.",
        "inputSchema": {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string"},
                "context": {"type": "string", "description": "Diff, plan, or relevant code."},
                "mode": {"type": "string", "enum": ["plan", "diff", "ui"]},
                "session_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "proguard_review",
        "description": "Review a diff or plan with the budgeted read-only pro advisor.",
        "inputSchema": {
            "type": "object",
            "required": ["diff"],
            "properties": {
                "task": {"type": "string"},
                "diff": {"type": "string"},
                "mode": {"type": "string", "enum": ["plan", "diff", "ui"]},
                "session_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
]

TOOL_HANDLERS = {
    "proguard_status": _tool_status,
    "proguard_advisor": _tool_advisor,
    "proguard_review": _tool_review,
}


def _respond(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(message: str, request_id: Any = None, code: int = -32603) -> None:
    _respond({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def _handle(message: dict[str, Any]) -> bool:
    method = str(message.get("method") or "")
    request_id = message.get("id")
    params = message.get("params") or {}
    if method == "initialize":
        _respond(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "proguard", "version": VERSION},
                    "instructions": "ProGuard tools. Advisor/review use a budgeted remote pro model; status is local.",
                },
            }
        )
        return True
    if method.startswith("notifications/"):
        return True
    if method == "ping":
        _respond({"jsonrpc": "2.0", "id": request_id, "result": {}})
        return True
    if method == "tools/list":
        _respond({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
        return True
    if method == "tools/call":
        name = str((params or {}).get("name") or "")
        args = (params or {}).get("arguments") or {}
        handler = TOOL_HANDLERS.get(name)
        if handler is None:
            _error(f"unknown tool: {name}", request_id, -32602)
            return True
        try:
            text = handler(args if isinstance(args, dict) else {})
            _respond(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": text}],
                        "isError": False,
                    },
                }
            )
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", "replace")
            _respond(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": f"HTTP {exc.code}: {body}"}
                        ],
                        "isError": True,
                    },
                }
            )
        except Exception as exc:  # noqa: BLE001
            _respond(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                        "isError": True,
                    },
                }
            )
        return True
    if method in {"shutdown", "exit"}:
        if request_id is not None:
            _respond({"jsonrpc": "2.0", "id": request_id, "result": None})
        return method != "exit"
    _error(f"method not found: {method}", request_id, -32601)
    return True


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            _error(f"parse error: {exc}", None, -32700)
            continue
        if not isinstance(message, dict):
            _error("invalid request", None, -32600)
            continue
        if not _handle(message):
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
