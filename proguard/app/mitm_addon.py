"""mitmproxy addon: capture AI API calls, optionally rewrite pro models to flash.

Loaded by mitmdump:
  mitmdump -s app/mitm_addon.py --listen-host 127.0.0.1 --listen-port 8081 \
           --set confdir=<~/.proguard/mitmproxy>

Only configured AI API domains are TLS-decrypted; other hosts are tunneled.
Policy decisions are delegated to the running ProGuard proxy.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
import sys

if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402
import system_policy  # noqa: E402

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_LOG = config.LOG_DIR / "system_proxy.log"


def _log(message: str) -> None:
    try:
        config.ensure_dirs()
        with _LOG.open("a", encoding="utf-8") as handle:
            handle.write(config.iso_now() + " " + message + "\n")
    except OSError:
        pass


class ProGuardAddon:
    def __init__(self) -> None:
        self._started = time.time()

    def _config(self) -> dict[str, Any]:
        return config.load_config()

    def _base_url(self, cfg: dict[str, Any]) -> str:
        host = str(cfg.get("bind") or "127.0.0.1")
        if host in {"0.0.0.0", "::"}:
            host = "127.0.0.1"
        return f"http://{host}:{int(cfg.get('port', 8787))}"

    def _post(self, cfg: dict[str, Any], path: str, body: dict[str, Any]) -> dict[str, Any]:
        state = config.load_state()
        request = urllib.request.Request(
            self._base_url(cfg) + path,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-ProGuard-Token": str(state.get("control_token") or ""),
            },
        )
        with _OPENER.open(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def tls_clienthello(self, data: Any) -> None:
        try:
            cfg = self._config()
            if not bool(cfg.get("system_proxy", {}).get("enabled", False)):
                data.ignore_connection = True
                return
            domains = system_policy.provider_domains(cfg)
            sni = str(getattr(data.client_hello, "sni", "") or "").lower()
            if sni not in domains:
                data.ignore_connection = True
        except Exception as exc:  # noqa: BLE001
            data.ignore_connection = True
            _log(f"tls_clienthello failed: {exc}")

    def request(self, flow: Any) -> None:
        try:
            cfg = self._config()
            sp = cfg.get("system_proxy", {})
            if not bool(sp.get("enabled", False)):
                return
            provider = system_policy.detect_provider(cfg, flow.request.host, flow.request.path)
            if provider is None:
                return
            try:
                body = json.loads(flow.request.content or b"{}")
            except (ValueError, TypeError):
                return
            if not isinstance(body, dict):
                return
            model = system_policy.extract_model(body)
            if not model:
                return
            text = system_policy.text_bytes(body)
            session = system_policy.session_id(flow.request.headers, provider["host"])
            is_pro = system_policy.is_pro_model(provider, model)
            current_mode = system_policy.mode(cfg)
            info: dict[str, Any] = {
                "session": session,
                "host": provider["host"],
                "path": provider["path"],
                "protocol": provider["protocol"],
                "requested": model,
                "actual": model,
                "decision": "observe",
                "reason": "system_proxy_observe",
                "pro_allowed": False,
                "pro_mode": "flash",
                "text_bytes": text,
                "input_bytes": len(flow.request.content or b""),
                "started": time.monotonic(),
                "settled": False,
            }
            if current_mode == "enforce" and is_pro:
                try:
                    decision = self._post(
                        cfg,
                        "/__proguard/decide",
                        {
                            "session_id": session,
                            "request_class": "main",
                            "agent_id": "",
                            "is_pro": True,
                            "advisor": False,
                            "text_bytes": text,
                            "estimated_input_tokens": max(1, text // 4),
                            "source": "system_proxy",
                            "host": provider["host"],
                            "path": provider["path"],
                            "model": model,
                        },
                    )
                    info["decision"] = str(decision.get("action") or "rewrite")
                    info["reason"] = str(decision.get("reason") or "")
                    info["pro_allowed"] = bool(decision.get("pro_allowed"))
                    info["pro_mode"] = str(decision.get("pro_mode") or "flash")
                    if info["pro_allowed"]:
                        info["actual"] = model
                    else:
                        info["actual"] = provider["flash"]
                        flow.request.content = system_policy.rewrite_body(
                            body, provider["flash"]
                        )
                except Exception as exc:  # noqa: BLE001
                    _log(f"decide failed for {provider['host']}: {exc}")
                    info["decision"] = "error"
                    info["reason"] = "decide_failed"
            flow.metadata["proguard"] = info
        except Exception as exc:  # noqa: BLE001
            _log(f"request hook failed: {exc}")

    def responseheaders(self, flow: Any) -> None:
        info = getattr(flow, "metadata", {}).get("proguard")
        if not info:
            return
        content_type = flow.response.headers.get("content-type", "")
        if "text/event-stream" in content_type.lower():
            flow.response.stream = True
            self._settle(flow, info, stream=True, status=flow.response.status_code, output_bytes=0)

    def response(self, flow: Any) -> None:
        info = getattr(flow, "metadata", {}).get("proguard")
        if not info:
            return
        data = flow.response.content or b""
        usage = system_policy.usage_from_response(data, info["protocol"])
        self._settle(
            flow,
            info,
            stream=False,
            status=flow.response.status_code,
            output_bytes=len(data),
            usage=usage,
        )

    def error(self, flow: Any) -> None:
        info = getattr(flow, "metadata", {}).get("proguard")
        if info:
            self._settle(flow, info, stream=False, status=0, output_bytes=0)

    def _settle(
        self,
        flow: Any,
        info: dict[str, Any],
        *,
        stream: bool,
        status: int,
        output_bytes: int,
        usage: dict[str, int] | None = None,
    ) -> None:
        if info.get("settled"):
            return
        info["settled"] = True
        estimated = system_policy.estimate_usage(info["text_bytes"], output_bytes)
        if usage and (usage.get("input_tokens") or usage.get("output_tokens")):
            input_tokens = usage.get("input_tokens") or estimated["input_tokens"]
            output_tokens = usage.get("output_tokens") or estimated["output_tokens"]
            tokens_estimated = not (usage.get("input_tokens") and usage.get("output_tokens"))
        else:
            input_tokens = estimated["input_tokens"]
            output_tokens = estimated["output_tokens"]
            tokens_estimated = True
        try:
            cfg = self._config()
            self._post(
                cfg,
                "/__proguard/settle",
                {
                    "session_id": info["session"],
                    "request_class": "main",
                    "agent_id": "",
                    "host": info["host"],
                    "path": info["path"],
                    "requested_model": info["requested"],
                    "actual_model": info["actual"],
                    "decision": info["decision"],
                    "reason": info["reason"],
                    "pro_allowed": info["pro_allowed"],
                    "pro_mode": info["pro_mode"],
                    "status": status,
                    "stream": stream,
                    "input_bytes": info["input_bytes"],
                    "output_bytes": output_bytes,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "tokens_estimated": tokens_estimated,
                    "latency_ms": int((time.monotonic() - info["started"]) * 1000),
                },
            )
        except Exception as exc:  # noqa: BLE001
            _log(f"settle failed for {info['host']}: {exc}")


addons = [ProGuardAddon()]
