"""ProGuard local proxy: enforce flash for the main loop, budget the pro advisor."""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import logging.handlers
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Mapping

import aiohttp
from aiohttp import web

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402
import image_policy  # noqa: E402
import ledger  # noqa: E402
import policy  # noqa: E402
from budget import Budget  # noqa: E402

VERSION = "0.3.0"
LOG = logging.getLogger("proguard")

LANDING_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ProGuard</title>
<style>
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.55 ui-sans-serif,-apple-system,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif}
main{max-width:900px;margin:0 auto;padding:42px 20px 60px}
h1{font-size:26px;margin:0 0 4px;letter-spacing:-.02em}
.sub{color:#8b949e;margin-bottom:24px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.card{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:14px 16px}
.label{color:#8b949e;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.value{font-size:21px;font-weight:600;margin-top:3px;font-variant-numeric:tabular-nums}
.ok{color:#3fb950}.warn{color:#d29922}.bad{color:#f85149}.pro{color:#bc8cff}
.last{margin-top:16px}
table{width:100%;border-collapse:collapse;margin-top:8px}
th,td{text-align:left;padding:5px 6px;border-bottom:1px solid #21262d;font-size:12px;color:#c9d1d9}
th{color:#8b949e;font-weight:500}
.note{color:#8b949e;font-size:12px;margin-top:22px;line-height:1.8}
code{background:#21262d;border:1px solid #30363d;border-radius:4px;padding:1px 5px;font-size:12px}
a{color:#58a6ff;text-decoration:none}
a:hover{text-decoration:underline}
</style>
</head>
<body>
<main>
<h1>ProGuard</h1>
<div class="sub">本地 pro 额度守卫 · <span id="health" class="warn">连接中…</span></div>
<div class="grid">
  <div class="card"><div class="label">今日 flash 请求</div><div class="value" id="flash">—</div></div>
  <div class="card"><div class="label">今日 pro 请求</div><div class="value" id="pro">—</div></div>
  <div class="card"><div class="label">本会话顾问额度</div><div class="value" id="sess">—</div></div>
  <div class="card"><div class="label">今日 pro 输入 token</div><div class="value" id="tok">—</div></div>
  <div class="card"><div class="label">图片去重/裁剪</div><div class="value" id="imgs">—</div></div>
</div>
<div class="card last">
  <div class="label">最近一次 API 请求</div>
  <div id="last" style="margin-top:6px;color:#c9d1d9">—</div>
</div>
<div class="card last">
  <div class="label">最近系统代理请求</div>
  <table id="recent">
    <thead><tr><th>时间</th><th>主机</th><th>模型</th><th>决策</th><th>状态</th></tr></thead>
    <tbody><tr><td colspan="5">加载中…</td></tr></tbody>
  </table>
</div>
<div class="note">
  这是本地代理状态页，不是 DeepSeek API 页面。Claude Code 的 API 路径是 <code>/v1/messages</code>。<br>
  JSON：<a href="/__proguard/status">/__proguard/status</a> ·
  手动 pro：<code>proguard.cmd pro on --minutes 30 --calls 6</code> ·
  状态：<code>proguard.cmd status</code>
</div>
</main>
<script>
const $ = (id) => document.getElementById(id);
function fmt(n){ if(n==null) return '—'; n=Number(n); if(n>=1e6) return (n/1e6).toFixed(1)+'M'; if(n>=1e3) return Math.round(n/1e3)+'k'; return String(n); }
function esc(s){ return String(s??'').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])); }
async function tick(){
  try{
    const r = await fetch('/__proguard/status', {cache:'no-store'});
    const d = await r.json();
    $('health').textContent = '运行中 · pid ' + (d.pid ?? '?') + ' · ' + (d.uptime_s ?? 0) + 's';
    $('health').className = 'ok';
    $('flash').textContent = d.daily?.flash_calls ?? 0;
    $('pro').textContent = (d.daily?.pro_calls ?? 0) + ' / ' + (d.limits?.calls_per_day ?? '?');
    const s = d.session || {};
    $('sess').textContent = (s.auto_used ?? 0) + ' / ' + (s.auto_limit ?? 0) + (s.manual?.active ? ' · PRO ' + s.manual.calls_remaining : '');
    $('tok').textContent = (d.daily?.pro_tokens_estimated ? '~' : '') + fmt(d.daily?.pro_input_tokens ?? 0) + ' / ' + fmt(d.limits?.input_tokens_per_day ?? 0);
    $('imgs').textContent = (d.daily?.images_dropped ?? 0) + ' 张';
    const l = d.last;
    $('last').innerHTML = l ? '<span class="' + (l.pro_allowed ? 'pro' : 'ok') + '">' + esc(l.actual_model || l.requested_model || '?') + '</span> · ' + esc(l.request_class || '') + ' · ' + esc(l.decision || '') + '/' + esc(l.reason || '') + ' · HTTP ' + esc(l.status ?? '') : '还没有 API 请求记录';
    try{
      const rr = await fetch('/__proguard/recent?source=system_proxy&limit=8', {cache:'no-store'});
      const rd = await rr.json();
      const rows = (rd.items || []).map(x => '<tr><td>' + esc((x.ts || '').slice(11,19)) + '</td><td>' + esc(x.host || '') + '</td><td>' + esc(x.actual_model || x.requested_model || '') + '</td><td>' + esc(x.decision || '') + (x.pro_allowed ? ' / pro' : '') + '</td><td>' + esc(x.status ?? '') + '</td></tr>').join('');
      document.querySelector('#recent tbody').innerHTML = rows || '<tr><td colspan="5">暂无系统代理请求</td></tr>';
    }catch(e){
      document.querySelector('#recent tbody').innerHTML = '<tr><td colspan="5">暂无系统代理请求</td></tr>';
    }
  }catch(e){
    $('health').textContent = '代理未响应';
    $('health').className = 'bad';
  }
}
tick(); setInterval(tick, 3000);
</script>
</body>
</html>"""

HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
    "accept-encoding",
    "content-encoding",
}
SKIP_RESPONSE_HEADERS = {
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "content-encoding",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "upgrade",
}


class UsageParser:
    """Tolerant SSE usage parser. DeepSeek may omit usage entirely."""

    def __init__(self) -> None:
        self.buffer = b""
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache_creation_input_tokens = 0
        self.cache_read_input_tokens = 0
        self.seen = False

    def feed(self, chunk: bytes) -> None:
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            self._line(line)

    def finish(self) -> None:
        if self.buffer:
            self._line(self.buffer)
            self.buffer = b""

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        try:
            obj = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict):
            return
        usages = []
        if isinstance(obj.get("usage"), dict):
            usages.append(obj["usage"])
        message = obj.get("message")
        if isinstance(message, dict) and isinstance(message.get("usage"), dict):
            usages.append(message["usage"])
        for usage in usages:
            self._absorb(usage)

    def _absorb(self, usage: Mapping[str, Any]) -> None:
        changed = False
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        ):
            if key not in usage:
                continue
            try:
                value = max(0, int(usage.get(key) or 0))
            except (TypeError, ValueError):
                continue
            setattr(self, key, value)
            changed = True
        if changed:
            self.seen = True

    def result(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens,
            "output_tokens": self.output_tokens,
        }


def parse_json_usage(data: bytes) -> dict[str, int] | None:
    try:
        obj = json.loads(data)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("usage"), dict):
        return None
    usage = obj["usage"]
    try:
        return {
            "input_tokens": max(0, int(usage.get("input_tokens") or 0))
            + max(0, int(usage.get("cache_creation_input_tokens") or 0))
            + max(0, int(usage.get("cache_read_input_tokens") or 0)),
            "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
        }
    except (TypeError, ValueError):
        return None


class OpenAIUsageParser:
    def __init__(self) -> None:
        self.buffer = b""
        self.input_tokens = 0
        self.output_tokens = 0
        self.seen = False

    def feed(self, chunk: bytes) -> None:
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            self._line(line)

    def finish(self) -> None:
        if self.buffer:
            self._line(self.buffer)
            self.buffer = b""

    def _line(self, line: bytes) -> None:
        line = line.strip()
        if not line.startswith(b"data:"):
            return
        payload = line[5:].strip()
        if not payload or payload == b"[DONE]":
            return
        try:
            obj = json.loads(payload)
        except (ValueError, TypeError):
            return
        if not isinstance(obj, dict) or not isinstance(obj.get("usage"), dict):
            return
        usage = obj["usage"]
        try:
            self.input_tokens = max(
                0, int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
            )
            self.output_tokens = max(
                0, int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
            )
        except (TypeError, ValueError):
            return
        self.seen = True

    def result(self) -> dict[str, int]:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


def parse_openai_usage(data: bytes) -> dict[str, int] | None:
    try:
        obj = json.loads(data)
    except (ValueError, TypeError):
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("usage"), dict):
        return None
    usage = obj["usage"]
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


def estimate_usage(text_bytes: int, images_kept: int, output_bytes: int) -> dict[str, int]:
    # Deliberately conservative: 4 bytes/token for text, 1500 tokens per image.
    return {
        "input_tokens": max(1, int(text_bytes) // 4) + max(0, int(images_kept)) * 1500,
        "output_tokens": max(1, int(output_bytes) // 4),
    }


def forward_headers(headers: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in headers.items():
        if str(key).lower() in HOP_HEADERS:
            continue
        out[str(key)] = str(value)
    out["Accept-Encoding"] = "identity"
    return out


def response_headers(headers: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in headers.items():
        if str(key).lower() in SKIP_RESPONSE_HEADERS:
            continue
        out[str(key)] = str(value)
    return out


class ProGuard:
    def __init__(self, cfg: dict[str, Any], state: dict[str, Any]):
        self.cfg = cfg
        self.state = state
        self.budget = Budget(cfg, state)
        self.started = time.time()
        self.session: aiohttp.ClientSession | None = None
        self.stop_event = asyncio.Event()
        self.app = web.Application(client_max_size=64 * 1024 * 1024)
        self.app["service"] = self
        self.app.on_startup.append(self._on_startup)
        self.app.on_cleanup.append(self._on_cleanup)
        self._routes()

    async def _on_startup(self, app: web.Application) -> None:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=600)
        connector = aiohttp.TCPConnector(limit=64, ttl_dns_cache=300)
        self.session = aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            trust_env=False,
            auto_decompress=True,
        )

    async def _on_cleanup(self, app: web.Application) -> None:
        if self.session is not None:
            await self.session.close()
            self.session = None

    def _routes(self) -> None:
        self.app.router.add_get("/", self.handle_home)
        self.app.router.add_get("/__proguard/", self.handle_home)
        self.app.router.add_get("/favicon.ico", self.handle_favicon)
        self.app.router.add_get("/__proguard/ping", self.handle_ping)
        self.app.router.add_get("/__proguard/status", self.handle_status)
        self.app.router.add_get("/__proguard/openapi.json", self.handle_openapi)
        self.app.router.add_get("/__proguard/action/status", self.handle_action_status)
        self.app.router.add_post("/__proguard/action/advisor", self.handle_action_advisor)
        self.app.router.add_post("/__proguard/action/review", self.handle_action_review)
        self.app.router.add_post("/__proguard/decide", self.handle_decide)
        self.app.router.add_post("/__proguard/settle", self.handle_settle)
        self.app.router.add_get("/__proguard/recent", self.handle_recent)
        self.app.router.add_post("/__proguard/pro", self.handle_pro)
        self.app.router.add_post("/__proguard/reset", self.handle_reset)
        self.app.router.add_post("/__proguard/shutdown", self.handle_shutdown)
        # OpenAI-compatible gateway and the Anthropic-compatible Claude Code API.
        self.app.router.add_get("/v1/models", self.handle_openai_models)
        self.app.router.add_post("/v1/chat/completions", self.handle_openai_chat)
        self.app.router.add_route("*", "/anthropic/{tail:.*}", self.handle_proxy)
        # Only API paths are proxied. A browser hitting "/" must never be forwarded
        # upstream (that produced a confusing 401 and ledger noise).
        self.app.router.add_route("*", "/v1/{tail:.*}", self.handle_proxy)

    async def handle_home(self, request: web.Request) -> web.Response:
        return web.Response(
            text=LANDING_HTML,
            content_type="text/html",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def handle_favicon(self, request: web.Request) -> web.Response:
        return web.Response(status=204)

    # ---------- control ----------
    def _token_ok(self, request: web.Request) -> bool:
        expected = str(self.state.get("control_token") or "")
        supplied = request.headers.get("X-ProGuard-Token", "")
        return bool(expected) and hmac.compare_digest(supplied, expected)

    async def handle_ping(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "version": VERSION,
                "pid": os.getpid(),
                "uptime_s": int(time.time() - self.started),
            }
        )

    async def handle_status(self, request: web.Request) -> web.Response:
        sid = request.query.get("session_id") or None
        data = self.budget.status(sid)
        data.update(
            {
                "ok": True,
                "version": VERSION,
                "pid": os.getpid(),
                "uptime_s": int(time.time() - self.started),
                "port": int(self.cfg.get("port", 8787)),
                "bind": self.cfg.get("bind", "127.0.0.1"),
                "upstream": self.cfg.get("upstream", ""),
                "flash_model": self.cfg.get("flash_model", ""),
                "pro_model": self.cfg.get("pro_model", ""),
                "limits": {
                    "auto_calls_per_session": int(
                        self.cfg.get("pro", {}).get("auto_calls_per_session", 2)
                    ),
                    "calls_per_day": int(self.cfg.get("pro", {}).get("calls_per_day", 12)),
                    "input_tokens_per_day": int(
                        self.cfg.get("pro", {}).get("input_tokens_per_day", 500000)
                    ),
                },
                "compat": {
                    "anthropic_paths": ["/v1/messages", "/anthropic/v1/messages"],
                    "openai_models": "/v1/models",
                    "openai_chat": "/v1/chat/completions",
                    "action_openapi": "/__proguard/openapi.json",
                    "action_status": "/__proguard/action/status",
                    "mcp": "app/mcp_server.py",
                    "public_base_url": str(self.cfg.get("public_base_url") or ""),
                    "upstream_key_mode": "action_token" if self._upstream_key() else "client_key",
                    "system_proxy": {
                        "enabled": bool(self.cfg.get("system_proxy", {}).get("enabled", False)),
                        "mode": str(self.cfg.get("system_proxy", {}).get("mode") or "observe"),
                        "listen_port": int(
                            self.cfg.get("system_proxy", {}).get("listen_port", 8081)
                        ),
                        "providers": sorted(
                            (self.cfg.get("system_proxy", {}).get("providers") or {}).keys()
                        ),
                    },
                },
            }
        )
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def handle_pro(self, request: web.Request) -> web.Response:
        if not self._token_ok(request):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        action = str(body.get("action") or "").lower()
        sid = body.get("session_id") or self.budget.last_session_id or "*"
        if action == "on":
            info = self.budget.pro_on(sid, body.get("minutes"), body.get("calls"))
            return web.json_response({"ok": True, "manual": info, "status": self.budget.status(sid)})
        if action == "off":
            self.budget.pro_off(sid, all_sessions=bool(body.get("all")))
            return web.json_response(
                {"ok": True, "manual": self.budget._manual_info(sid), "status": self.budget.status(sid)}
            )
        return web.json_response({"ok": False, "error": "action must be on/off"}, status=400)

    async def handle_reset(self, request: web.Request) -> web.Response:
        if not self._token_ok(request):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        scope = str(body.get("scope") or "").lower()
        if scope not in {"day", "session"}:
            return web.json_response({"ok": False, "error": "scope must be day/session"}, status=400)
        sid = body.get("session_id") or self.budget.last_session_id
        self.budget.reset(scope, sid)
        return web.json_response({"ok": True, "status": self.budget.status(sid)})

    async def handle_shutdown(self, request: web.Request) -> web.Response:
        if not self._token_ok(request):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        asyncio.get_running_loop().call_later(0.05, self.stop_event.set)
        return web.json_response({"ok": True, "message": "shutting down"})

    # ---------- system proxy (MITM addon) integration ----------
    async def handle_decide(self, request: web.Request) -> web.Response:
        if not self._token_ok(request):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        decision = self.budget.decide(
            sid=str(body.get("session_id") or "system"),
            request_class=str(body.get("request_class") or "main"),
            agent_id=str(body.get("agent_id") or ""),
            is_pro=bool(body.get("is_pro")),
            advisor=bool(body.get("advisor")),
            text_bytes=int(body.get("text_bytes") or 0),
            estimated_input_tokens=int(body.get("estimated_input_tokens") or 0),
        )
        return web.json_response({"ok": True, **decision})

    async def handle_settle(self, request: web.Request) -> web.Response:
        if not self._token_ok(request):
            return web.json_response({"ok": False, "error": "forbidden"}, status=403)
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        entry = {
            "session_id": str(body.get("session_id") or "system"),
            "request_session_id": str(body.get("session_id") or "system"),
            "parent_session_id": "",
            "request_class": str(body.get("request_class") or "main"),
            "agent_id": str(body.get("agent_id") or ""),
            "agent_type": "system_proxy",
            "source": "system_proxy",
            "host": str(body.get("host") or ""),
            "requested_model": str(body.get("requested_model") or ""),
            "actual_model": str(body.get("actual_model") or ""),
            "decision": str(body.get("decision") or "observe"),
            "reason": str(body.get("reason") or ""),
            "pro_allowed": bool(body.get("pro_allowed")),
            "pro_mode": str(body.get("pro_mode") or "flash"),
            "forwarded": True,
            "method": "POST",
            "path": str(body.get("path") or "/v1/messages"),
            "status": int(body.get("status") or 0),
            "latency_ms": int(body.get("latency_ms") or 0),
            "stream": bool(body.get("stream")),
            "input_bytes": int(body.get("input_bytes") or 0),
            "output_bytes": int(body.get("output_bytes") or 0),
            "images_in": 0,
            "images_kept": 0,
            "images_dropped": 0,
            "image_bytes_saved": 0,
            "duplicates": 0,
            "resized": 0,
            "input_tokens": int(body.get("input_tokens") or 0),
            "output_tokens": int(body.get("output_tokens") or 0),
            "tokens_estimated": bool(body.get("tokens_estimated")),
        }
        self._finish(entry)
        return web.json_response({"ok": True})

    async def handle_recent(self, request: web.Request) -> web.Response:
        try:
            limit = max(1, min(100, int(request.query.get("limit", "20"))))
        except ValueError:
            limit = 20
        source = request.query.get("source")
        entries = ledger.read_day()
        if source:
            entries = [entry for entry in entries if str(entry.get("source") or "") == source]
        items = []
        for entry in entries[-limit:]:
            items.append(
                {
                    "ts": entry.get("ts"),
                    "source": entry.get("source"),
                    "host": entry.get("host"),
                    "request_class": entry.get("request_class"),
                    "agent_type": entry.get("agent_type"),
                    "requested_model": entry.get("requested_model"),
                    "actual_model": entry.get("actual_model"),
                    "decision": entry.get("decision"),
                    "reason": entry.get("reason"),
                    "status": entry.get("status"),
                    "pro_allowed": entry.get("pro_allowed"),
                    "input_tokens": entry.get("input_tokens"),
                    "output_tokens": entry.get("output_tokens"),
                }
            )
        return web.json_response({"ok": True, "items": items}, headers={"Cache-Control": "no-store"})

    # ---------- GPT / OpenAI compatibility ----------
    def _upstream_key(self) -> str:
        return str(
            self.cfg.get("upstream_api_key")
            or os.environ.get("PROGUARD_UPSTREAM_API_KEY", "")
        ).strip()

    def _request_token(self, request: web.Request) -> str:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return request.headers.get("X-ProGuard-Token", "").strip()

    def _action_auth(
        self, request: web.Request
    ) -> tuple[dict[str, str] | None, web.Response | None]:
        upstream_key = self._upstream_key()
        if upstream_key:
            expected = str(self.state.get("action_token") or "")
            supplied = self._request_token(request)
            if not expected or not hmac.compare_digest(supplied, expected):
                return None, web.json_response(
                    {
                        "error": {
                            "message": "ProGuard: invalid action token",
                            "type": "authentication_error",
                            "code": "invalid_token",
                        }
                    },
                    status=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            return {"Authorization": f"Bearer {upstream_key}"}, None
        auth = request.headers.get("Authorization", "").strip()
        api_key = request.headers.get("x-api-key", "").strip()
        if not auth and not api_key:
            return None, web.json_response(
                {
                    "error": {
                        "message": "ProGuard: missing Authorization or x-api-key",
                        "type": "authentication_error",
                        "code": "missing_key",
                    }
                },
                status=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        headers: dict[str, str] = {}
        if auth:
            headers["Authorization"] = auth
        if api_key:
            headers["x-api-key"] = api_key
        return headers, None

    def _openai_error(
        self,
        status: int,
        message: str,
        error_type: str = "invalid_request_error",
        code: str | None = None,
    ) -> web.Response:
        payload: dict[str, Any] = {"error": {"message": message, "type": error_type}}
        if code:
            payload["error"]["code"] = code
        return web.json_response(payload, status=status)

    def _gateway_entry(
        self,
        request: web.Request,
        *,
        path: str,
        session_id: str,
        requested_model: str,
        actual_model: str,
        decision: Mapping[str, Any],
        requested_pro: bool,
        input_bytes: int,
        agent_type: str,
    ) -> dict[str, Any]:
        return {
            "session_id": session_id or "unknown",
            "request_session_id": session_id or "",
            "parent_session_id": "",
            "request_class": "subagent" if requested_pro else "main",
            "agent_id": "proguard:advisor" if requested_pro else "",
            "agent_type": agent_type,
            "requested_model": requested_model,
            "actual_model": actual_model,
            "decision": str(decision.get("action") or ""),
            "reason": str(decision.get("reason") or ""),
            "pro_allowed": bool(decision.get("pro_allowed")),
            "pro_mode": str(decision.get("pro_mode") or "flash"),
            "forwarded": True,
            "method": request.method,
            "path": path,
            "status": 0,
            "latency_ms": 0,
            "stream": False,
            "input_bytes": int(input_bytes),
            "output_bytes": 0,
            "images_in": 0,
            "images_kept": 0,
            "images_dropped": 0,
            "image_bytes_saved": 0,
            "duplicates": 0,
            "resized": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens_estimated": False,
        }

    async def handle_openai_models(self, request: web.Request) -> web.Response:
        cfg = self.cfg.get("openai", {})
        if not cfg.get("enabled", True):
            return web.Response(status=404)
        models = cfg.get("models", {})
        flash = str(models.get("flash") or "proguard-flash")
        pro = str(models.get("pro") or "proguard-pro")
        created = int(self.started)
        return web.json_response(
            {
                "object": "list",
                "data": [
                    {"id": flash, "object": "model", "created": created, "owned_by": "proguard"},
                    {"id": pro, "object": "model", "created": created, "owned_by": "proguard"},
                ],
            }
        )

    async def handle_openai_chat(self, request: web.Request) -> web.StreamResponse:
        openai_cfg = self.cfg.get("openai", {})
        if not openai_cfg.get("enabled", True):
            return self._openai_error(404, "ProGuard: OpenAI compatibility is disabled", "not_found_error")
        start = time.monotonic()
        raw = await request.read()
        try:
            body = json.loads(raw)
        except (ValueError, TypeError):
            return self._openai_error(400, "invalid JSON body")
        if not isinstance(body, dict):
            return self._openai_error(400, "body must be a JSON object")
        auth_headers, auth_error = self._action_auth(request)
        if auth_error is not None:
            return auth_error

        models = openai_cfg.get("models", {})
        flash_alias = str(models.get("flash") or "proguard-flash")
        pro_alias = str(models.get("pro") or "proguard-pro")
        requested_model = str(body.get("model") or "")
        use_header = str(openai_cfg.get("use_header") or "X-ProGuard-Use")
        use_value = policy.hget(request.headers, use_header).strip().lower()
        advisor_values = {
            str(item).lower() for item in (openai_cfg.get("advisor_values") or ["advisor", "pro"])
        }
        explicit_pro = requested_model == pro_alias
        is_pro_like = explicit_pro or policy.is_pro_model(requested_model, self.cfg)
        want_pro = explicit_pro or (is_pro_like and use_value in advisor_values)
        session_id = (
            policy.hget(request.headers, str(openai_cfg.get("session_header") or "X-ProGuard-Session"))
            or str(body.get("user") or "openai")
        )
        text_bytes = len(raw)
        if want_pro:
            decision = self.budget.decide(
                sid=session_id,
                request_class="subagent",
                agent_id="proguard:advisor",
                is_pro=True,
                advisor=True,
                text_bytes=text_bytes,
                estimated_input_tokens=max(1, text_bytes // 4),
            )
        else:
            decision = {
                "action": "pass" if not is_pro_like else "rewrite",
                "pro_allowed": False,
                "pro_mode": "flash",
                "reason": "openai_flash" if not is_pro_like else "openai_pro_requires_explicit_use",
            }
        if decision.get("action") == "reject":
            entry = self._gateway_entry(
                request,
                path="/v1/chat/completions",
                session_id=session_id,
                requested_model=requested_model,
                actual_model="",
                decision=decision,
                requested_pro=want_pro,
                input_bytes=len(raw),
                agent_type="openai",
            )
            entry["forwarded"] = False
            entry["status"] = 400
            entry["text_bytes"] = text_bytes
            self._finish(entry)
            return self._openai_error(
                400,
                "ProGuard: request context too large; send a smaller conversation or a concise summary",
            )

        actual_pro = bool(decision.get("pro_allowed"))
        if actual_pro:
            body["model"] = str(self.cfg.get("pro_model"))
        else:
            body["model"] = str(self.cfg.get("flash_model"))
            note = str(decision.get("note") or "")
            if note:
                messages = body.get("messages")
                if isinstance(messages, list):
                    messages.insert(0, {"role": "system", "content": note})
        cap = int(openai_cfg.get("max_output_tokens", 4096) or 4096)
        for key in ("max_tokens", "max_completion_tokens"):
            try:
                value = int(body.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > cap:
                body[key] = cap
        actual_model = str(body.get("model"))
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")

        out_headers = forward_headers(request.headers)
        for key in list(out_headers):
            if key.lower() in {
                "authorization",
                "x-api-key",
                "x-proguard-use",
                "x-proguard-session",
                "x-proguard-token",
            }:
                out_headers.pop(key, None)
        out_headers.update(auth_headers)
        out_headers["Content-Type"] = "application/json"

        entry = self._gateway_entry(
            request,
            path="/v1/chat/completions",
            session_id=session_id,
            requested_model=requested_model,
            actual_model=actual_model,
            decision=decision,
            requested_pro=want_pro,
            input_bytes=len(body_bytes),
            agent_type="openai",
        )
        entry["text_bytes"] = text_bytes
        upstream_url = str(
            openai_cfg.get("upstream") or "https://api.deepseek.com/v1/chat/completions"
        )
        upstream: aiohttp.ClientResponse | None = None
        stream_response: web.StreamResponse | None = None
        response_started = False
        output_bytes = 0
        try:
            upstream = await self._open_upstream(
                "POST", upstream_url, out_headers, body_bytes
            )
            status = upstream.status
            entry["status"] = status
            entry["stream"] = "text/event-stream" in upstream.headers.get("Content-Type", "")
            resp_headers = response_headers(upstream.headers)
            resp_headers["x-proguard-requested-model"] = requested_model
            resp_headers["x-proguard-actual-model"] = actual_model
            resp_headers["x-proguard-decision"] = str(decision.get("action") or "")
            resp_headers["x-proguard-session"] = session_id
            if status >= 400:
                data = await upstream.read()
                output_bytes = len(data)
                entry["output_bytes"] = output_bytes
                entry["latency_ms"] = int((time.monotonic() - start) * 1000)
                return web.Response(status=status, body=data, headers=resp_headers)
            if entry["stream"]:
                stream_response = web.StreamResponse(status=status, headers=resp_headers)
                await stream_response.prepare(request)
                response_started = True
                parser = OpenAIUsageParser()
                try:
                    async for chunk in upstream.content.iter_any():
                        if not chunk:
                            continue
                        output_bytes += len(chunk)
                        parser.feed(chunk)
                        await stream_response.write(chunk)
                    parser.finish()
                    await stream_response.write_eof()
                finally:
                    usage = parser.result() if parser.seen else None
                    estimated = estimate_usage(entry["text_bytes"], 0, output_bytes)
                    if usage and (usage["input_tokens"] or usage["output_tokens"]):
                        entry["input_tokens"] = usage["input_tokens"] or estimated["input_tokens"]
                        entry["output_tokens"] = usage["output_tokens"] or estimated["output_tokens"]
                        entry["tokens_estimated"] = not (
                            usage["input_tokens"] and usage["output_tokens"]
                        )
                    else:
                        entry.update(estimated)
                        entry["tokens_estimated"] = True
                    entry["output_bytes"] = output_bytes
                    entry["latency_ms"] = int((time.monotonic() - start) * 1000)
                return stream_response

            data = await upstream.read()
            output_bytes = len(data)
            parsed = parse_openai_usage(data)
            estimated = estimate_usage(entry["text_bytes"], 0, output_bytes)
            if parsed and (parsed["input_tokens"] or parsed["output_tokens"]):
                entry["input_tokens"] = parsed["input_tokens"] or estimated["input_tokens"]
                entry["output_tokens"] = parsed["output_tokens"] or estimated["output_tokens"]
                entry["tokens_estimated"] = not (
                    parsed["input_tokens"] and parsed["output_tokens"]
                )
            else:
                entry.update(estimated)
                entry["tokens_estimated"] = True
            entry["output_bytes"] = output_bytes
            entry["latency_ms"] = int((time.monotonic() - start) * 1000)
            return web.Response(status=status, body=data, headers=resp_headers)
        except asyncio.CancelledError:
            entry["status"] = 499
            entry["error"] = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("OpenAI gateway request failed")
            entry["status"] = entry.get("status") or 502
            entry["error"] = str(exc)[:300]
            entry["latency_ms"] = int((time.monotonic() - start) * 1000)
            if response_started and stream_response is not None:
                return stream_response
            return self._openai_error(
                502, f"ProGuard: upstream request failed: {exc}", "api_error"
            )
        finally:
            if upstream is not None:
                upstream.close()
            self._finish(entry)

    async def handle_openapi(self, request: web.Request) -> web.Response:
        base = str(
            self.cfg.get("public_base_url")
            or f"http://127.0.0.1:{int(self.cfg.get('port', 8787))}"
        ).rstrip("/")
        advisor_schema = {
            "type": "object",
            "required": ["prompt"],
            "properties": {
                "prompt": {"type": "string", "description": "Review request or question."},
                "context": {"type": "string", "description": "Diff, plan, or relevant code."},
                "mode": {"type": "string", "enum": ["plan", "diff", "ui"]},
                "session_id": {"type": "string"},
            },
        }
        review_schema = {
            "type": "object",
            "properties": {
                "task": {"type": "string"},
                "diff": {"type": "string", "description": "Changed hunks or file excerpts."},
                "mode": {"type": "string", "enum": ["plan", "diff", "ui"]},
                "session_id": {"type": "string"},
            },
        }
        spec = {
            "openapi": "3.1.0",
            "info": {
                "title": "ProGuard Advisor",
                "version": VERSION,
                "description": "Budgeted pro advisor and status for Custom GPT Actions.",
            },
            "servers": [{"url": base}],
            "security": [{"bearerAuth": []}],
            "paths": {
                "/__proguard/action/status": {
                    "get": {
                        "operationId": "proguardStatus",
                        "summary": "Show ProGuard session/day budget and last decision.",
                        "responses": {"200": {"description": "Budget status"}},
                    }
                },
                "/__proguard/action/advisor": {
                    "post": {
                        "operationId": "proguardAdvisor",
                        "summary": "Ask the read-only pro advisor under the configured budget.",
                        "requestBody": {
                            "required": True,
                            "content": {"application/json": {"schema": advisor_schema}},
                        },
                        "responses": {
                            "200": {"description": "Advisor text"},
                            "429": {"description": "Pro budget exhausted"},
                        },
                    }
                },
                "/__proguard/action/review": {
                    "post": {
                        "operationId": "proguardReview",
                        "summary": "Review a diff or plan with the read-only pro advisor.",
                        "requestBody": {
                            "required": True,
                            "content": {"application/json": {"schema": review_schema}},
                        },
                        "responses": {
                            "200": {"description": "Review text"},
                            "429": {"description": "Pro budget exhausted"},
                        },
                    }
                },
            },
            "components": {
                "securitySchemes": {
                    "bearerAuth": {"type": "http", "scheme": "bearer"}
                }
            },
        }
        return web.json_response(spec, headers={"Cache-Control": "no-store"})

    async def handle_action_status(self, request: web.Request) -> web.Response:
        if not self.cfg.get("action", {}).get("enabled", True):
            return web.Response(status=404)
        _, auth_error = self._action_auth(request)
        if auth_error is not None:
            return auth_error
        sid = policy.hget(request.headers, "X-ProGuard-Session") or "action"
        data = self.budget.status(sid)
        data["ok"] = True
        data["version"] = VERSION
        data["limits"] = {
            "auto_calls_per_session": int(
                self.cfg.get("pro", {}).get("auto_calls_per_session", 2)
            ),
            "calls_per_day": int(self.cfg.get("pro", {}).get("calls_per_day", 12)),
            "input_tokens_per_day": int(
                self.cfg.get("pro", {}).get("input_tokens_per_day", 500000)
            ),
        }
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def handle_action_advisor(self, request: web.Request) -> web.Response:
        if not self.cfg.get("action", {}).get("enabled", True):
            return web.Response(status=404)
        auth_headers, auth_error = self._action_auth(request)
        if auth_error is not None:
            return auth_error
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response(
                {"error": {"message": "invalid JSON body", "type": "invalid_request_error"}},
                status=400,
            )
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return web.json_response(
                {"error": {"message": "prompt is required", "type": "invalid_request_error"}},
                status=400,
            )
        return await self._run_action_advisor(
            request,
            auth_headers=auth_headers or {},
            task=prompt,
            context=str(body.get("context") or ""),
            mode=str(body.get("mode") or "diff"),
            session_id=str(
                body.get("session_id")
                or policy.hget(request.headers, "X-ProGuard-Session")
                or "action"
            ),
            path="/__proguard/action/advisor",
        )

    async def handle_action_review(self, request: web.Request) -> web.Response:
        if not self.cfg.get("action", {}).get("enabled", True):
            return web.Response(status=404)
        auth_headers, auth_error = self._action_auth(request)
        if auth_error is not None:
            return auth_error
        try:
            body = await request.json()
        except (ValueError, TypeError):
            return web.json_response(
                {"error": {"message": "invalid JSON body", "type": "invalid_request_error"}},
                status=400,
            )
        task = str(body.get("task") or "Review this change for correctness and regressions.").strip()
        diff = str(body.get("diff") or "").strip()
        if not diff:
            return web.json_response(
                {"error": {"message": "diff is required", "type": "invalid_request_error"}},
                status=400,
            )
        return await self._run_action_advisor(
            request,
            auth_headers=auth_headers or {},
            task=task,
            context=diff,
            mode=str(body.get("mode") or "diff"),
            session_id=str(
                body.get("session_id")
                or policy.hget(request.headers, "X-ProGuard-Session")
                or "action"
            ),
            path="/__proguard/action/review",
        )

    async def _run_action_advisor(
        self,
        request: web.Request,
        *,
        auth_headers: Mapping[str, str],
        task: str,
        context: str,
        mode: str,
        session_id: str,
        path: str,
    ) -> web.Response:
        max_tokens = int(self.cfg.get("action", {}).get("max_output_tokens", 2048) or 2048)
        system = (
            "[[PROGUARD_ADVISOR]]\n"
            "You are ProGuard's read-only senior reviewer. Review only; do not edit. "
            f"Mode: {mode}. Return at most five findings ordered by severity with evidence "
            "and a concrete fix. If there are no blocking findings, say so and list residual risks."
        )
        user = task + (f"\n\nCONTEXT:\n{context}" if context else "")
        body = {
            "model": str(self.cfg.get("pro_model")),
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        text_bytes = len(body_bytes)
        decision = self.budget.decide(
            sid=session_id,
            request_class="subagent",
            agent_id="proguard:advisor",
            is_pro=True,
            advisor=True,
            text_bytes=text_bytes,
            estimated_input_tokens=max(1, text_bytes // 4),
        )
        if decision.get("action") == "reject":
            return web.json_response(
                {
                    "error": {
                        "message": "ProGuard: advisor context too large; send a concise diff or summary",
                        "type": "invalid_request_error",
                    }
                },
                status=400,
            )
        if not decision.get("pro_allowed"):
            return web.json_response(
                {
                    "error": {
                        "message": "ProGuard: pro budget exhausted for this session/day",
                        "type": "rate_limit_error",
                        "reason": decision.get("reason"),
                    }
                },
                status=429,
            )
        entry = self._gateway_entry(
            request,
            path=path,
            session_id=session_id,
            requested_model=str(self.cfg.get("pro_model")),
            actual_model=str(self.cfg.get("pro_model")),
            decision=decision,
            requested_pro=True,
            input_bytes=len(body_bytes),
            agent_type="action",
        )
        entry["text_bytes"] = text_bytes
        upstream: aiohttp.ClientResponse | None = None
        try:
            headers = dict(auth_headers)
            headers.update(
                {
                    "Content-Type": "application/json",
                    "anthropic-version": "2023-06-01",
                    "Accept-Encoding": "identity",
                }
            )
            upstream = await self._open_upstream(
                "POST",
                str(self.cfg.get("upstream")).rstrip("/") + "/v1/messages",
                headers,
                body_bytes,
            )
            status = upstream.status
            entry["status"] = status
            data = await upstream.read()
            entry["output_bytes"] = len(data)
            entry["latency_ms"] = 0
            if status >= 400:
                return web.Response(
                    status=status, body=data, headers={"Content-Type": "application/json"}
                )
            try:
                obj = json.loads(data)
            except (ValueError, TypeError):
                obj = {}
            texts: list[str] = []
            content = obj.get("content") if isinstance(obj, dict) else None
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if isinstance(block.get("text"), str):
                        texts.append(block["text"])
                    elif isinstance(block.get("thinking"), str):
                        texts.append(block["thinking"])
            usage = parse_json_usage(data)
            if usage and (usage["input_tokens"] or usage["output_tokens"]):
                entry.update(usage)
            else:
                entry.update(estimate_usage(text_bytes, 0, len(data)))
                entry["tokens_estimated"] = True
            if isinstance(obj, dict) and obj.get("model"):
                entry["actual_model"] = str(obj["model"])
            return web.json_response(
                {
                    "ok": True,
                    "text": "\n".join(texts).strip(),
                    "model": entry["actual_model"],
                    "usage": {
                        "input_tokens": entry["input_tokens"],
                        "output_tokens": entry["output_tokens"],
                    },
                }
            )
        except asyncio.CancelledError:
            entry["status"] = 499
            entry["error"] = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("action advisor request failed")
            entry["status"] = entry.get("status") or 502
            entry["error"] = str(exc)[:300]
            return web.json_response(
                {"error": {"message": f"ProGuard: upstream request failed: {exc}", "type": "api_error"}},
                status=502,
            )
        finally:
            if upstream is not None:
                upstream.close()
            self._finish(entry)

    # ---------- proxy ----------
    def _error(self, status: int, message: str, error_type: str = "api_error") -> web.Response:
        return web.json_response(policy.error_body(message, error_type), status=status)

    async def _open_upstream(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        data: bytes,
    ) -> aiohttp.ClientResponse:
        if self.session is None:
            raise RuntimeError("proxy not started")
        configured = str(self.cfg.get("upstream_proxy") or "").strip() or None
        fallback = bool(self.cfg.get("upstream_proxy_fallback_direct", True))
        attempts: list[str | None] = [configured]
        if configured and fallback:
            attempts.append(None)
        if not configured:
            attempts = [None]
        last_error: Exception | None = None
        for proxy in attempts:
            try:
                return await self.session.request(
                    method,
                    url,
                    headers=headers,
                    data=data,
                    proxy=proxy,
                    allow_redirects=False,
                )
            except (aiohttp.ClientConnectionError, aiohttp.ClientConnectorError, OSError) as exc:
                last_error = exc
                LOG.warning("upstream connection failed via proxy=%r: %s", proxy, exc)
                continue
        assert last_error is not None
        raise last_error

    def _finish(self, entry: dict[str, Any]) -> None:
        entry.setdefault("day", config.local_date())
        entry.setdefault("ts", config.iso_now())
        self.budget.finalize(entry)
        try:
            ledger.append(entry)
        except OSError:
            LOG.exception("could not append ledger entry")
        LOG.info(
            "req class=%s agent=%s sid=%s requested=%s actual=%s decision=%s reason=%s status=%s pro=%s tokens=%s/%s imgs=%s/%s",
            entry.get("request_class"),
            entry.get("agent_id"),
            entry.get("session_id"),
            entry.get("requested_model"),
            entry.get("actual_model"),
            entry.get("decision"),
            entry.get("reason"),
            entry.get("status"),
            entry.get("pro_allowed"),
            entry.get("input_tokens"),
            entry.get("output_tokens"),
            entry.get("images_kept"),
            entry.get("images_in"),
        )

    async def handle_proxy(self, request: web.Request) -> web.StreamResponse:
        if request.path.startswith("/__proguard/"):
            return web.Response(status=404)
        # Some clients set BASE_URL to the guard root and call /anthropic/v1/messages
        # (the provider's path prefix). Normalize it to the canonical /v1/... form.
        request_path = request.path
        if request_path.startswith("/anthropic/"):
            request_path = request_path[len("/anthropic"):]
        start = time.monotonic()
        raw = await request.read()
        body: dict[str, Any] | None = None
        content_type = request.headers.get("Content-Type", "")
        if raw and ("json" in content_type or request_path.startswith("/v1/messages")):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    body = parsed
            except (ValueError, TypeError):
                body = None

        requested_model = str(body.get("model") or "") if body is not None else ""
        meta = (
            policy.request_meta(request.headers, body)
            if body is not None
            else {
                "request_class": "main",
                "agent_id": "",
                "agent_type": "",
                "session_id": "unknown",
                "request_session_id": "unknown",
                "parent_session_id": "",
                "header_session_id": "",
            }
        )
        sid = meta["session_id"]
        req_class = meta["request_class"]
        agent_id = meta["agent_id"]
        is_pro = policy.is_pro_model(requested_model, self.cfg)
        advisor = policy.is_advisor(agent_id, body, self.cfg) if body is not None else False
        if advisor and req_class == "main":
            # Some CLI/SDK paths omit x-claude-code-request-class for subagents.
            # The advisor marker is only present in the plugin agent system prompt.
            req_class = "subagent"
            meta["request_class"] = "subagent"
        is_count_tokens = request_path.startswith("/v1/messages/count_tokens")
        is_batches = request_path.startswith("/v1/messages/batches")
        is_messages = request_path.rstrip("/") == "/v1/messages"

        text_before = image_policy.text_bytes(body) if body is not None else 0
        istats = {
            "images_in": 0,
            "images_kept": 0,
            "images_dropped": 0,
            "duplicates": 0,
            "bytes_saved": 0,
            "resized": 0,
        }
        decision: dict[str, Any] = {
            "action": "pass",
            "pro_allowed": False,
            "pro_mode": "flash",
            "reason": "forward",
        }
        actual_pro = False

        if body is None:
            decision = {
                "action": "forward_raw",
                "pro_allowed": False,
                "pro_mode": "flash",
                "reason": "unparsed_body",
            }
        elif is_count_tokens:
            if is_pro:
                body["model"] = str(self.cfg.get("flash_model"))
            decision = {
                "action": "count_tokens_flash" if is_pro else "count_tokens",
                "pro_allowed": False,
                "pro_mode": "flash",
                "reason": "count_tokens",
            }
        elif is_batches or not is_messages:
            if is_pro:
                body["model"] = str(self.cfg.get("flash_model"))
                decision = {
                    "action": "non_message_pro_blocked",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "non_message_endpoint",
                }
            else:
                decision = {
                    "action": "forward",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "non_message_endpoint",
                }
        else:
            images_in = len(image_policy.find_images(body)) if body is not None else 0
            pro_max_images = int(self.cfg.get("pro", {}).get("max_images_per_request", 2))
            estimated_input = max(1, text_before // 4) + min(images_in, pro_max_images) * 1500
            decision = self.budget.decide(
                sid=sid,
                request_class=req_class,
                agent_id=agent_id,
                is_pro=is_pro,
                advisor=advisor,
                text_bytes=text_before,
                estimated_input_tokens=estimated_input if is_pro else 0,
            )
            if decision.get("action") == "reject":
                entry = self._entry(
                    request,
                    meta,
                    requested_model,
                    "",
                    decision,
                    istats=istats,
                    status=400,
                    forwarded=False,
                    latency_ms=(time.monotonic() - start) * 1000,
                    stream=False,
                    input_bytes=len(raw),
                    output_bytes=0,
                    path=request_path,
                )
                self._finish(entry)
                return self._error(
                    400,
                    "ProGuard: advisor context too large "
                    f"({text_before} bytes > "
                    f"{int(self.cfg.get('pro', {}).get('max_text_bytes_per_request', 204800))} bytes). "
                    "Send a concise summary plus changed hunks, not the full conversation.",
                    "invalid_request_error",
                )
            actual_pro = bool(decision.get("pro_allowed"))
            keep_last = int(
                self.cfg.get("images", {}).get(
                    "keep_last_pro" if actual_pro else "keep_last_flash", 2 if actual_pro else 3
                )
            )
            max_images = int(
                self.cfg.get("pro", {}).get("max_images_per_request", 2)
                if actual_pro
                else self.cfg.get("images", {}).get("max_per_request", 8)
            )
            if body is not None:
                body, istats = image_policy.apply_images(
                    body,
                    keep_last=keep_last,
                    max_images=max_images,
                    dedupe=bool(self.cfg.get("images", {}).get("dedupe", True)),
                    downscale=bool(self.cfg.get("images", {}).get("downscale", False)),
                    max_dimension=int(self.cfg.get("images", {}).get("max_dimension", 1568)),
                )
            if actual_pro and advisor:
                text_after = image_policy.text_bytes(body) if body is not None else text_before
                cap = int(self.cfg.get("pro", {}).get("max_text_bytes_per_request", 204800))
                if text_after > cap:
                    self.budget.refund_pro(
                        sid=sid,
                        pro_mode=str(decision.get("pro_mode") or ""),
                        manual_key=decision.get("manual_key"),
                    )
                    entry = self._entry(
                        request,
                        meta,
                        requested_model,
                        "",
                        {
                            **decision,
                            "action": "reject",
                            "pro_allowed": False,
                            "reason": "pro_context_too_large",
                        },
                        istats=istats,
                        status=400,
                        forwarded=False,
                        latency_ms=(time.monotonic() - start) * 1000,
                        stream=False,
                        input_bytes=len(raw),
                        output_bytes=0,
                        path=request_path,
                    )
                    self._finish(entry)
                    return self._error(
                        400,
                        "ProGuard: advisor context too large after image policy "
                        f"({text_after} bytes > {cap} bytes). "
                        "Send a concise summary plus changed hunks, not the full conversation.",
                        "invalid_request_error",
                    )
            if body is not None:
                if decision.get("action") == "allow":
                    body["model"] = str(self.cfg.get("pro_model"))
                elif decision.get("action") in {"rewrite", "downgrade", "pass"}:
                    body["model"] = str(self.cfg.get("flash_model"))
                    if decision.get("note"):
                        policy.append_system_note(body, str(decision["note"]))

        body_bytes = (
            json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else raw
        )
        actual_model = str(body.get("model") or "") if body is not None else requested_model
        upstream_url = str(self.cfg.get("upstream", "")).rstrip("/") + request_path
        if request.query_string:
            upstream_url += "?" + request.query_string

        entry = self._entry(
            request,
            meta,
            requested_model,
            actual_model,
            decision,
            istats=istats,
            status=0,
            forwarded=True,
            latency_ms=0,
            stream=False,
            input_bytes=len(body_bytes),
            output_bytes=0,
            path=request_path,
        )
        entry["text_bytes"] = image_policy.text_bytes(body) if body is not None else 0
        response_started = False
        stream_response: web.StreamResponse | None = None
        upstream: aiohttp.ClientResponse | None = None
        parser: UsageParser | None = None
        output_bytes = 0
        try:
            upstream = await self._open_upstream(
                request.method,
                upstream_url,
                forward_headers(request.headers),
                body_bytes,
            )
            status = upstream.status
            entry["status"] = status
            entry["stream"] = "text/event-stream" in upstream.headers.get("Content-Type", "")
            out_headers = response_headers(upstream.headers)
            out_headers["x-proguard-requested-model"] = requested_model
            out_headers["x-proguard-actual-model"] = actual_model
            out_headers["x-proguard-decision"] = str(decision.get("action") or "")
            out_headers["x-proguard-session"] = sid

            if status >= 400:
                data = await upstream.read()
                output_bytes = len(data)
                parsed = parse_json_usage(data)
                if parsed:
                    entry.update(parsed)
                else:
                    entry.update(estimate_usage(entry["text_bytes"], istats["images_kept"], output_bytes))
                    entry["tokens_estimated"] = True
                entry["output_bytes"] = output_bytes
                entry["latency_ms"] = int((time.monotonic() - start) * 1000)
                return web.Response(status=status, body=data, headers=out_headers)

            if entry["stream"]:
                stream_response = web.StreamResponse(status=status, headers=out_headers)
                await stream_response.prepare(request)
                response_started = True
                parser = UsageParser()
                try:
                    async for chunk in upstream.content.iter_any():
                        if not chunk:
                            continue
                        output_bytes += len(chunk)
                        parser.feed(chunk)
                        await stream_response.write(chunk)
                    parser.finish()
                    await stream_response.write_eof()
                except (ConnectionResetError, asyncio.CancelledError):
                    entry["status"] = 499
                    entry["error"] = "client_disconnect"
                    raise
                finally:
                    usage = parser.result() if parser.seen else None
                    estimated = estimate_usage(
                        entry["text_bytes"], istats["images_kept"], output_bytes
                    )
                    if usage and (usage["input_tokens"] or usage["output_tokens"]):
                        entry["input_tokens"] = usage["input_tokens"] or estimated["input_tokens"]
                        entry["output_tokens"] = usage["output_tokens"] or estimated["output_tokens"]
                        entry["tokens_estimated"] = not (
                            usage["input_tokens"] and usage["output_tokens"]
                        )
                    else:
                        entry.update(estimated)
                        entry["tokens_estimated"] = True
                    entry["output_bytes"] = output_bytes
                    entry["latency_ms"] = int((time.monotonic() - start) * 1000)
                return stream_response

            data = await upstream.read()
            output_bytes = len(data)
            parsed = parse_json_usage(data)
            estimated = estimate_usage(entry["text_bytes"], istats["images_kept"], output_bytes)
            if parsed and (parsed["input_tokens"] or parsed["output_tokens"]):
                entry["input_tokens"] = parsed["input_tokens"] or estimated["input_tokens"]
                entry["output_tokens"] = parsed["output_tokens"] or estimated["output_tokens"]
                entry["tokens_estimated"] = not (
                    parsed["input_tokens"] and parsed["output_tokens"]
                )
            else:
                entry.update(estimated)
                entry["tokens_estimated"] = True
            entry["output_bytes"] = output_bytes
            entry["latency_ms"] = int((time.monotonic() - start) * 1000)
            return web.Response(status=status, body=data, headers=out_headers)
        except asyncio.CancelledError:
            entry["status"] = 499
            entry["error"] = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001
            LOG.exception("upstream request failed")
            entry["status"] = entry.get("status") or 502
            entry["error"] = str(exc)[:300]
            entry["latency_ms"] = int((time.monotonic() - start) * 1000)
            if response_started and stream_response is not None:
                return stream_response
            return self._error(502, f"ProGuard: upstream request failed: {exc}", "api_error")
        finally:
            if upstream is not None:
                upstream.close()
            if entry.get("status") in (0, None):
                entry["status"] = 500 if not response_started else entry.get("status")
            self._finish(entry)

    def _entry(
        self,
        request: web.Request,
        meta: Mapping[str, str],
        requested_model: str,
        actual_model: str,
        decision: Mapping[str, Any],
        *,
        istats: Mapping[str, int],
        status: int,
        forwarded: bool,
        latency_ms: float,
        stream: bool,
        input_bytes: int,
        output_bytes: int,
        path: str | None = None,
    ) -> dict[str, Any]:
        return {
            "session_id": meta.get("session_id") or "unknown",
            "request_session_id": meta.get("request_session_id") or "",
            "parent_session_id": meta.get("parent_session_id") or "",
            "request_class": meta.get("request_class") or "main",
            "agent_id": meta.get("agent_id") or "",
            "agent_type": meta.get("agent_type") or "",
            "requested_model": requested_model,
            "actual_model": actual_model,
            "decision": str(decision.get("action") or ""),
            "reason": str(decision.get("reason") or ""),
            "pro_allowed": bool(decision.get("pro_allowed")),
            "pro_mode": str(decision.get("pro_mode") or "flash"),
            "forwarded": forwarded,
            "method": request.method,
            "path": path or request.path,
            "status": status,
            "latency_ms": int(latency_ms),
            "stream": bool(stream),
            "input_bytes": int(input_bytes),
            "output_bytes": int(output_bytes),
            "images_in": int(istats.get("images_in", 0)),
            "images_kept": int(istats.get("images_kept", 0)),
            "images_dropped": int(istats.get("images_dropped", 0)),
            "image_bytes_saved": int(istats.get("bytes_saved", 0)),
            "duplicates": int(istats.get("duplicates", 0)),
            "resized": int(istats.get("resized", 0)),
            "input_tokens": 0,
            "output_tokens": 0,
            "tokens_estimated": False,
        }


def setup_logging(cfg: dict[str, Any]) -> None:
    config.ensure_dirs()
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    if LOG.handlers:
        return
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(
        config.LOG_DIR / "proguard.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    LOG.addHandler(file_handler)
    if sys.stderr is not None:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        LOG.addHandler(stream_handler)


def create_app(
    cfg: dict[str, Any] | None = None, state: dict[str, Any] | None = None
) -> web.Application:
    cfg = cfg or config.load_config()
    state = state or config.load_state()
    return ProGuard(cfg, state).app


async def serve(cfg: dict[str, Any]) -> None:
    state = config.load_state()
    service = ProGuard(cfg, state)
    runner = web.AppRunner(service.app)
    await runner.setup()
    bind = str(cfg.get("bind", "127.0.0.1"))
    port = int(cfg.get("port", 8787))
    site = web.TCPSite(runner, bind, port)
    try:
        await site.start()
    except OSError as exc:
        LOG.error("cannot bind %s:%s: %s", bind, port, exc)
        await runner.cleanup()
        raise SystemExit(1) from exc
    config.PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    LOG.info("ProGuard %s listening on http://%s:%s -> %s", VERSION, bind, port, cfg.get("upstream"))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, service.stop_event.set)
        except (NotImplementedError, RuntimeError, ValueError):
            pass
    try:
        await service.stop_event.wait()
    except KeyboardInterrupt:
        pass
    finally:
        await runner.cleanup()
        try:
            if config.PID_PATH.exists() and config.PID_PATH.read_text(encoding="utf-8").strip() == str(
                os.getpid()
            ):
                config.PID_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        LOG.info("ProGuard stopped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="proguard-proxy")
    parser.add_argument("command", nargs="?", default="serve", choices=["serve"])
    parser.add_argument("--config", default=None, help="path to config.json")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--host", default=None)
    args = parser.parse_args(argv)
    cfg = config.load_config(args.config)
    if args.port is not None:
        cfg["port"] = args.port
    if args.host is not None:
        cfg["bind"] = args.host
    setup_logging(cfg)
    try:
        asyncio.run(serve(cfg))
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
