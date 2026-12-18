"""ProGuard command line interface (stdlib only)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402
import ledger  # noqa: E402
from budget import Budget  # noqa: E402

VERSION = "0.3.0"
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def base_url() -> str:
    cfg = config.load_config()
    host = str(cfg.get("bind") or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    return f"http://{host}:{int(cfg.get('port', 8787))}"


def http_json(
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    token: bool = False,
    timeout: float = 3.0,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        base_url() + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    if token:
        state = config.load_state()
        request.add_header("X-ProGuard-Token", str(state.get("control_token") or ""))
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def ping(timeout: float = 0.8) -> bool:
    try:
        data = http_json("GET", "/__proguard/ping", timeout=timeout)
        return bool(data.get("ok"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def start_proxy(wait: float = 6.0) -> bool:
    if ping():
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
    subprocess.Popen(
        [str(exe), str(APP_DIR / "proxy.py"), "serve"],
        cwd=str(config.PLUGIN_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **kwargs,
    )
    deadline = time.time() + max(0.5, wait)
    while time.time() < deadline:
        if ping(0.4):
            return True
        time.sleep(0.15)
    return False


def stop_proxy(wait: float = 5.0) -> bool:
    if not ping():
        return True
    try:
        http_json("POST", "/__proguard/shutdown", {}, token=True, timeout=2.0)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False
    deadline = time.time() + max(0.5, wait)
    while time.time() < deadline:
        if not ping(0.3):
            return True
        time.sleep(0.1)
    return False


def _manual_text(manual: dict[str, Any]) -> str:
    if not manual or not manual.get("active"):
        return "off"
    return (
        f"on {manual.get('minutes_remaining', 0)}m "
        f"{manual.get('calls_remaining', 0)}/{manual.get('calls_total', 0)} calls"
    )


def _last_text(last: dict[str, Any] | None) -> str:
    if not last:
        return "none"
    requested = str(last.get("requested_model") or "")
    actual = str(last.get("actual_model") or "")
    decision = str(last.get("decision") or "")
    changed = " (rewritten)" if requested and actual and requested != actual else ""
    return (
        f"{last.get('request_class') or '?'} {actual or requested}{changed} "
        f"{decision}/{last.get('reason') or ''} status={last.get('status')}"
    )


def print_status(data: dict[str, Any]) -> None:
    daily = data.get("daily") or {}
    session = data.get("session") or {}
    manual = session.get("manual") or {}
    tokens_est = "~" if daily.get("pro_tokens_estimated") else ""
    print(f"ProGuard {data.get('version', VERSION)}")
    if data.get("pid"):
        uptime = int(data.get("uptime_s") or 0)
        print(f"proxy: running pid={data.get('pid')} uptime={uptime // 3600}h{(uptime % 3600) // 60}m")
    else:
        print("proxy: down (read from ledger)")
    print(
        f"today {data.get('day')}: flash={daily.get('flash_calls', 0)} "
        f"pro={daily.get('pro_calls', 0)}/{data.get('limits', {}).get('calls_per_day', 12)} "
        f"tokens={tokens_est}{config.human_tokens(daily.get('pro_input_tokens', 0))}/"
        f"{config.human_tokens(data.get('limits', {}).get('input_tokens_per_day', 500000))} "
        f"images_dropped={daily.get('images_dropped', 0)} "
        f"saved={config.human_bytes(daily.get('image_bytes_saved', 0))}"
    )
    print(
        f"session {data.get('session_id')}: "
        f"auto pro {session.get('auto_used', 0)}/{session.get('auto_limit', 0)} "
        f"manual={_manual_text(manual)}"
    )
    print(f"last: {_last_text(data.get('last'))}")


def cmd_status(args: argparse.Namespace) -> int:
    try:
        data = http_json("GET", "/__proguard/status", timeout=2.0)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        cfg = config.load_config()
        state = config.load_state()
        data = Budget(cfg, state).status()
        data.update(
            {
                "ok": True,
                "version": VERSION,
                "limits": {
                    "calls_per_day": int(cfg.get("pro", {}).get("calls_per_day", 12)),
                    "input_tokens_per_day": int(
                        cfg.get("pro", {}).get("input_tokens_per_day", 500000)
                    ),
                },
            }
        )
    print_status(data)
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    ok = start_proxy()
    print("proxy: started" if ok else "proxy: failed to start; see logs/proguard.log")
    return 0 if ok else 1


def cmd_stop(args: argparse.Namespace) -> int:
    ok = stop_proxy()
    print("proxy: stopped" if ok else "proxy: could not stop")
    return 0 if ok else 1


def cmd_restart(args: argparse.Namespace) -> int:
    stop_proxy()
    ok = start_proxy()
    print("proxy: restarted" if ok else "proxy: failed to restart")
    return 0 if ok else 1


def _resolve_session(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    try:
        data = http_json("GET", "/__proguard/status", timeout=2.0)
        return data.get("last_session_id") or data.get("session_id")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def cmd_pro(args: argparse.Namespace) -> int:
    if not start_proxy():
        print("proxy: not running")
        return 1
    sid = _resolve_session(args.session)
    if args.action == "on":
        result = http_json(
            "POST",
            "/__proguard/pro",
            {"action": "on", "session_id": sid, "minutes": args.minutes, "calls": args.calls},
            token=True,
        )
    else:
        result = http_json(
            "POST",
            "/__proguard/pro",
            {"action": "off", "session_id": sid, "all": bool(args.all)},
            token=True,
        )
    print(f"manual pro: {_manual_text(result.get('manual') or {})}")
    if result.get("status"):
        print_status({**result["status"], "limits": _status_limits()})
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    state = config.load_state()
    token = str(state.get("action_token") or "")
    print(token or "missing")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    if not start_proxy():
        print("proxy: not running")
        return 1
    sid = _resolve_session(args.session)
    result = http_json(
        "POST", "/__proguard/reset", {"scope": args.scope, "session_id": sid}, token=True
    )
    print(f"reset {args.scope}: ok")
    if result.get("status"):
        print_status({**result["status"], "limits": _status_limits()})
    return 0


def _status_limits() -> dict[str, int]:
    cfg = config.load_config()
    return {
        "calls_per_day": int(cfg.get("pro", {}).get("calls_per_day", 12)),
        "input_tokens_per_day": int(cfg.get("pro", {}).get("input_tokens_per_day", 500000)),
    }


def find_claude_exe() -> Path | None:
    for name in ("claude", "claude.exe"):
        found = shutil.which(name)
        if found:
            return Path(found)
    for candidate in (
        Path.home() / ".claude" / "local" / "claude.exe",
        Path.home() / ".claude" / "local" / "claude",
        Path.home() / ".local" / "bin" / "claude",
    ):
        if candidate.exists():
            return candidate
    roots = sorted(
        (Path.home() / ".vscode" / "extensions").glob("anthropic.claude-code-*"),
        key=lambda p: p.name,
        reverse=True,
    )
    for root in roots:
        for name in ("claude.exe", "claude"):
            candidate = root / "resources" / "native-binary" / name
            if candidate.exists():
                return candidate
    return None


def _cli_argv(claude: Path, args: list[str]) -> list[str]:
    if claude.suffix.lower() in {".cmd", ".bat"}:
        return ["cmd", "/c", str(claude), *args]
    return [str(claude), *args]


def _proxy_running_port() -> bool:
    cfg = config.load_config()
    host = str(cfg.get("bind") or "127.0.0.1")
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    port = int(cfg.get("port", 8787))
    if ping(0.5):
        return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def _check_upstream(cfg: dict[str, Any]) -> tuple[bool, str]:
    url = str(cfg.get("upstream") or "").rstrip("/") + "/v1/messages"
    proxy = str(cfg.get("upstream_proxy") or "").strip()
    handlers: list[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(
        url,
        data=b'{"model":"proguard-doctor","max_tokens":1,"messages":[{"role":"user","content":"x"}]}',
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request, timeout=12) as response:
            return True, f"reachable (HTTP {response.status})"
    except urllib.error.HTTPError as exc:
        if exc.code in {400, 401, 403, 404, 405, 422}:
            return True, f"reachable (HTTP {exc.code}; auth/path check passed)"
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, str(exc)


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    state = config.load_state()
    fails = 0
    print(f"ProGuard doctor {VERSION}")
    print(f"python: {sys.version.split()[0]} ({sys.executable})")
    try:
        import aiohttp  # type: ignore

        print(f"aiohttp: {aiohttp.__version__} PASS")
    except Exception as exc:  # noqa: BLE001
        print(f"aiohttp: FAIL {exc}")
        fails += 1
    print(f"home: {config.HOME}")
    print(f"config: {config.CONFIG_PATH} ({'exists' if config.CONFIG_PATH.exists() else 'missing'})")
    print(f"control token: {'present' if state.get('control_token') else 'MISSING'}")
    if not state.get("control_token"):
        fails += 1

    running = ping(0.8)
    print(f"proxy: {'PASS running' if running else 'WARN down'}")
    if not running:
        host = str(cfg.get("bind") or "127.0.0.1")
        port = int(cfg.get("port", 8787))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((host, port))
                print(f"port {host}:{port}: PASS bindable")
            except OSError as exc:
                print(f"port {host}:{port}: WARN {exc}")

    settings_file = config.settings_path()
    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        settings = {}
        print(f"settings: FAIL {exc}")
        fails += 1
    else:
        print(f"settings: PASS {settings_file}")
    env = settings.get("env") or {}
    expected = base_url()
    print(
        f"base url: {'PASS' if str(env.get('ANTHROPIC_BASE_URL') or '').rstrip('/') == expected else 'WARN'} "
        f"{env.get('ANTHROPIC_BASE_URL')!r} (expected {expected!r})"
    )
    for key in (
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
    ):
        print(f"  {key}: {env.get(key)!r}")
    plugin_key = "proguard@proguard-marketplace"
    print(
        f"plugin: {'PASS enabled' if (settings.get('enabledPlugins') or {}).get(plugin_key) else 'WARN not enabled'}"
    )
    status_line = settings.get("statusLine") or {}
    print(f"statusLine: {'PASS' if 'statusline.py' in str(status_line.get('command') or '') else 'WARN missing'}")

    for rel in ("hooks/hooks.json", "agents/advisor.md", "app/statusline.py"):
        path = config.PLUGIN_ROOT / rel
        print(f"file {rel}: {'PASS' if path.exists() else 'FAIL missing'}")
        if not path.exists():
            fails += 1

    ok, detail = _check_upstream(cfg)
    print(f"upstream: {'PASS' if ok else 'FAIL'} {detail}")
    if not ok:
        fails += 1

    claude = find_claude_exe()
    if claude and args.validate_plugin:
        print(f"plugin validate: {claude}")
        proc = subprocess.run(
            _cli_argv(claude, ["plugin", "validate", str(config.PLUGIN_ROOT), "--strict"]),
            capture_output=True,
            text=True,
            timeout=90,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        print(output.strip()[:2000] or "(no output)")
        if proc.returncode != 0:
            fails += 1
    print(f"result: {'PASS' if fails == 0 else f'{fails} FAIL(S)'}")
    return 0 if fails == 0 else 1


SCRATCH_PATTERNS = (
    "shot*.png",
    "test_*.html",
    "nebula_*.png",
    "crop_*.png",
    "mob_*.png",
    "det_*.png",
)


def cmd_system_proxy(args: argparse.Namespace) -> int:
    import system_proxy

    if args.action == "enable":
        return system_proxy.enable(
            args.mode or "observe", args.port, args.yes, args.install_deps
        )
    if args.action == "disable":
        return system_proxy.disable(args.yes)
    if args.action == "status":
        return system_proxy.status()
    if args.action == "mode":
        return system_proxy.set_mode(args.mode or "observe")
    return 1


def cmd_cleanup(args: argparse.Namespace) -> int:
    root = Path(args.dir).expanduser().resolve()
    if not root.is_dir():
        print(f"not a directory: {root}")
        return 1
    files: list[Path] = []
    for pattern in SCRATCH_PATTERNS:
        files.extend(path for path in root.glob(pattern) if path.is_file())
    files = sorted(set(files))
    if not files:
        print("no scratch screenshots/HTML found")
        return 0
    print(f"{'would move' if not args.apply else 'moving'} {len(files)} file(s) from {root}:")
    for path in files:
        print(f"  {path.name}  {config.human_bytes(path.stat().st_size)}")
    if not args.apply:
        print("dry-run only; add --apply to move them to %TEMP%\\claude-shots\\archive\\")
        return 0
    archive = config.shots_dir(config.load_config()) / "archive" / time.strftime("%Y%m%d-%H%M%S")
    archive.mkdir(parents=True, exist_ok=True)
    for path in files:
        target = archive / path.name
        if target.exists():
            target = archive / f"{path.stem}-{int(time.time() * 1000)}{path.suffix}"
        shutil.move(str(path), str(target))
    print(f"moved to {archive}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="proguard", description="ProGuard budget guard")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("status", help="show session/day usage")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("start", help="start the local proxy")
    p.set_defaults(func=cmd_start)
    p = sub.add_parser("stop", help="stop the local proxy")
    p.set_defaults(func=cmd_stop)
    p = sub.add_parser("restart", help="restart the local proxy")
    p.set_defaults(func=cmd_restart)

    p = sub.add_parser("pro", help="manual pro mode")
    p.add_argument("action", choices=["on", "off"])
    p.add_argument("--minutes", type=int, default=None)
    p.add_argument("--calls", type=int, default=None)
    p.add_argument("--session", default=None)
    p.add_argument("--all", action="store_true", help="with off: clear all sessions")
    p.set_defaults(func=cmd_pro)

    p = sub.add_parser("reset", help="reset session/day counters")
    p.add_argument("scope", choices=["session", "day"])
    p.add_argument("--session", default=None)
    p.set_defaults(func=cmd_reset)

    p = sub.add_parser("token", help="print the local GPT Action/MCP token")
    p.set_defaults(func=cmd_token)

    p = sub.add_parser("doctor", help="check installation and connectivity")
    p.add_argument("--validate-plugin", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("system-proxy", help="optional Windows system proxy capture")
    p.add_argument("action", choices=["enable", "disable", "status", "mode"])
    p.add_argument("--mode", choices=["observe", "enforce"], default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--yes", action="store_true")
    p.add_argument("--install-deps", action="store_true")
    p.set_defaults(func=cmd_system_proxy)

    p = sub.add_parser("cleanup", help="list/move scratch screenshots and test HTML")
    p.add_argument("--dir", default=".")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_cleanup)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except urllib.error.HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:500]}")
        return 1
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
