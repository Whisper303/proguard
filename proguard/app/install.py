"""Install/register ProGuard and patch ~/.claude/settings.json with a backup."""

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

import cli  # noqa: E402
import config  # noqa: E402

VERSION = "0.3.0"
MARKETPLACE_ROOT = config.PLUGIN_ROOT.parent
PLUGIN_KEY = "proguard@proguard-marketplace"
MARKETPLACE_KEY = "proguard-marketplace"


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default
    except (OSError, json.JSONDecodeError):
        return default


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


def cli_argv(claude: Path, args: list[str]) -> list[str]:
    if claude.suffix.lower() in {".cmd", ".bat"}:
        return ["cmd", "/c", str(claude), *args]
    return [str(claude), *args]


def check_python(install_deps: bool = False) -> bool:
    try:
        import aiohttp  # type: ignore

        print(f"python: {sys.version.split()[0]} ({sys.executable}) aiohttp {aiohttp.__version__}")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"aiohttp is missing: {exc}")
        if install_deps:
            print("installing aiohttp with pip...")
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "aiohttp"],
                capture_output=True,
                text=True,
                timeout=600,
            )
            print(((proc.stdout or "") + (proc.stderr or "")).strip()[-1200:])
            try:
                import aiohttp  # type: ignore

                print(f"aiohttp {aiohttp.__version__} installed")
                return True
            except Exception as retry_exc:  # noqa: BLE001
                print(f"FATAL: aiohttp still unavailable: {retry_exc}")
        print("Use a Python that has aiohttp (Anaconda/venv), or rerun with --install-deps.")
        return False


def validate_plugin() -> bool:
    claude = find_claude_exe()
    if not claude:
        print("WARN: bundled claude.exe not found; skipping plugin validation")
        return True
    print(f"validating plugin with {claude}")
    try:
        proc = subprocess.run(
            cli_argv(claude, ["plugin", "validate", str(config.PLUGIN_ROOT), "--strict"]),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"WARN: plugin validation failed to run: {exc}")
        return True
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    print(output[:3000] or "(no output)")
    return proc.returncode == 0


def write_hooks_json() -> None:
    python = str(Path(sys.executable))
    hooks_dir = config.PLUGIN_ROOT / "hooks"
    data = {
        "description": "ProGuard: start the local guard, keep screenshots in temp, block duplicate image reads.",
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": python,
                            "args": [str(hooks_dir / "session_start.py")],
                            "timeout": 10,
                        }
                    ]
                }
            ],
            "PreToolUse": [
                {
                    "matcher": "Read",
                    "hooks": [
                        {
                            "type": "command",
                            "command": python,
                            "args": [str(hooks_dir / "read_guard.py")],
                            "timeout": 5,
                        }
                    ],
                },
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": python,
                            "args": [str(hooks_dir / "bash_guard.py")],
                            "timeout": 5,
                        }
                    ],
                },
            ],
            "SessionEnd": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": python,
                            "args": [str(hooks_dir / "session_end.py")],
                            "timeout": 5,
                        }
                    ]
                }
            ],
        },
    }
    config.save_json_atomic(hooks_dir / "hooks.json", data)


def install_plugin() -> bool:
    claude = find_claude_exe()
    if not claude:
        print("WARN: claude.exe not found; skipping plugin install")
        return False
    marketplace = str(MARKETPLACE_ROOT).replace("\\", "/")
    print("registering marketplace and installing plugin...")
    try:
        proc = subprocess.run(
            cli_argv(
                claude,
                [
                    "plugin",
                    "install",
                    "proguard",
                    "--marketplace",
                    marketplace,
                    "-s",
                    "user",
                    "-y",
                ],
            ),
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"WARN: plugin install failed to run: {exc}")
        return False
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    print(output[-2000:] or "(no output)")
    return proc.returncode == 0


def write_wrapper() -> Path:
    python = Path(sys.executable)
    cli = APP_DIR / "cli.py"
    if os.name == "nt":
        path = config.PLUGIN_ROOT / "proguard.cmd"
        content = (
            "@echo off\r\n"
            f'"{python}" "{cli}" %*\r\n'
        )
        path.write_text(content, encoding="utf-8", newline="")
        return path
    path = config.PLUGIN_ROOT / "proguard"
    path.write_text(
        f'#!/bin/sh\nexec "{python}" "{cli}" "$@"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def ping_port(port: int, timeout: float = 0.5) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/__proguard/ping", timeout=timeout) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def shutdown_port(port: int) -> None:
    state = config.load_state()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/__proguard/shutdown",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json", "X-ProGuard-Token": str(state.get("control_token") or "")},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(request, timeout=2)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return
    deadline = time.time() + 4
    while time.time() < deadline:
        if not ping_port(port, 0.3):
            return
        time.sleep(0.1)


def choose_port(requested: int | None) -> tuple[dict[str, Any], int, int]:
    cfg = config.load_config()
    old_port = int(cfg.get("port", 8787))
    if requested is not None:
        if ping_port(requested):
            if requested == old_port:
                return cfg, old_port, int(requested)
            raise SystemExit(f"port {requested} is already used by another ProGuard instance")
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", requested))
        except OSError as exc:
            raise SystemExit(f"port {requested} is not free: {exc}")
        return cfg, old_port, int(requested)
    if ping_port(old_port):
        return cfg, old_port, old_port
    new_port = config.find_free_port(old_port)
    return cfg, old_port, new_port


def backup_settings() -> Path:
    settings_file = config.settings_path()
    config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = config.BACKUP_DIR / f"settings.install-{stamp}.json"
    if settings_file.exists():
        shutil.copy2(settings_file, target)
    else:
        target.write_text("{}\n", encoding="utf-8")
    return target


def patch_settings(
    settings: dict[str, Any], port: int, *, no_statusline: bool, force: bool
) -> dict[str, Any]:
    env = settings.get("env")
    if not isinstance(env, dict):
        env = {}
        settings["env"] = env
    cfg = config.load_config()
    flash = str(cfg.get("flash_model", "deepseek-v4-flash"))
    pro = str(cfg.get("pro_model", "deepseek-v4-pro"))
    env.update(
        {
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
            "ANTHROPIC_MODEL": flash,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": pro,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": flash,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": flash,
            "ANTHROPIC_SMALL_FAST_MODEL": flash,
        }
    )
    settings["model"] = "haiku"
    settings["fallbackModel"] = [flash]
    if not no_statusline:
        existing = settings.get("statusLine")
        if existing and "statusline.py" not in str((existing or {}).get("command") or "") and not force:
            raise SystemExit(
                "refusing to overwrite an existing statusLine; rerun with --force or --no-statusline"
            )
        py = str(Path(sys.executable)).replace("\\", "/")
        script = str((APP_DIR / "statusline.py")).replace("\\", "/")
        settings["statusLine"] = {
            "type": "command",
            "command": f'"{py}" "{script}"',
            "refreshInterval": 2,
        }
    marketplaces = settings.get("extraKnownMarketplaces")
    if not isinstance(marketplaces, dict):
        marketplaces = {}
        settings["extraKnownMarketplaces"] = marketplaces
    marketplaces[MARKETPLACE_KEY] = {
        "source": {"source": "directory", "path": str(MARKETPLACE_ROOT)}
    }
    enabled = settings.get("enabledPlugins")
    if not isinstance(enabled, dict):
        enabled = {}
        settings["enabledPlugins"] = enabled
    enabled[PLUGIN_KEY] = True
    return settings


def print_plan(settings: dict[str, Any], port: int) -> None:
    env = settings.get("env") or {}
    print("planned settings:")
    for key in (
        "ANTHROPIC_BASE_URL",
        "NO_PROXY",
        "ANTHROPIC_MODEL",
        "ANTHROPIC_DEFAULT_OPUS_MODEL",
        "ANTHROPIC_DEFAULT_SONNET_MODEL",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL",
        "ANTHROPIC_SMALL_FAST_MODEL",
    ):
        print(f"  env.{key} = {env.get(key)!r}")
    print(f"  model = {settings.get('model')!r}")
    print(f"  fallbackModel = {settings.get('fallbackModel')!r}")
    print(f"  statusLine = {settings.get('statusLine')!r}")
    print(f"  extraKnownMarketplaces[{MARKETPLACE_KEY!r}] = {settings.get('extraKnownMarketplaces', {}).get(MARKETPLACE_KEY)!r}")
    print(f"  enabledPlugins[{PLUGIN_KEY!r}] = {settings.get('enabledPlugins', {}).get(PLUGIN_KEY)!r}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="proguard-install")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-statusline", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-validate", action="store_true")
    parser.add_argument("--install-deps", action="store_true", help="pip install aiohttp if missing")
    args = parser.parse_args(argv)

    print(f"ProGuard installer {VERSION}")
    print(f"plugin: {config.PLUGIN_ROOT}")
    print(f"marketplace: {MARKETPLACE_ROOT}")
    if not check_python(args.install_deps):
        return 1
    if not validate_plugin() and not args.skip_validate:
        print("plugin validation failed; fix the manifest before installing")
        return 1
    write_hooks_json()
    wrapper = write_wrapper()
    print(f"wrapper: {wrapper}")

    cfg, old_port, new_port = choose_port(args.port)
    if old_port != new_port and ping_port(old_port):
        print(f"stopping old proxy on port {old_port}")
        shutdown_port(old_port)
    cfg["port"] = new_port
    config.save_config(cfg)
    config.ensure_dirs()
    config.shots_dir(cfg).mkdir(parents=True, exist_ok=True)

    settings_file = config.settings_path()
    current = load_json(settings_file, {})
    patched = patch_settings(current, new_port, no_statusline=args.no_statusline, force=args.force)
    print_plan(patched, new_port)
    if args.dry_run:
        print("dry-run: settings not written, proxy not started")
        return 0
    state = config.load_state()
    existing = state.get("install_backup")
    if existing and Path(existing).exists():
        backup = Path(existing)
        print(f"using existing install backup: {backup}")
    else:
        backup = backup_settings()
        state["install_backup"] = str(backup)
    state["install_version"] = VERSION
    config.save_state(state)
    config.save_json_atomic(settings_file, patched)
    print(f"settings backup: {backup}")
    if not install_plugin():
        print("WARN: plugin was not installed by the CLI; run `claude plugin install` manually if needed")

    if not cli.start_proxy():
        print("proxy did not start; see ~/.proguard/logs/proguard.log")
        return 1
    print(f"proxy: http://127.0.0.1:{new_port} -> {cfg.get('upstream')}")
    cli.main(["status"])
    print("")
    print("NEXT: restart the Claude Code session / VS Code window so the new env and plugin load.")
    print(f"toggle pro: \"{wrapper}\" pro on --minutes 30 --calls 6")
    print(f"status:     \"{wrapper}\" status")
    print(f"doctor:     \"{wrapper}\" doctor")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
