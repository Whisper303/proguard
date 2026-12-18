"""Uninstall ProGuard: stop the proxy, restore settings from the install backup."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import cli  # noqa: E402
import config  # noqa: E402

VERSION = "0.3.0"
PLUGIN_KEY = "proguard@proguard-marketplace"
MARKETPLACE_KEY = "proguard-marketplace"

MANAGED_PATHS: list[tuple[str, ...]] = [
    ("env", "ANTHROPIC_BASE_URL"),
    ("env", "NO_PROXY"),
    ("env", "no_proxy"),
    ("env", "ANTHROPIC_MODEL"),
    ("env", "ANTHROPIC_DEFAULT_OPUS_MODEL"),
    ("env", "ANTHROPIC_DEFAULT_SONNET_MODEL"),
    ("env", "ANTHROPIC_DEFAULT_HAIKU_MODEL"),
    ("env", "ANTHROPIC_SMALL_FAST_MODEL"),
    ("model",),
    ("fallbackModel",),
    ("statusLine",),
    ("extraKnownMarketplaces", MARKETPLACE_KEY),
    ("enabledPlugins", PLUGIN_KEY),
]


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else default
    except (OSError, json.JSONDecodeError):
        return default


def get_path(data: dict[str, Any], keys: tuple[str, ...]) -> tuple[bool, Any]:
    node: Any = data
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return False, None
        node = node[key]
    return True, node


def set_path(data: dict[str, Any], keys: tuple[str, ...], value: Any) -> None:
    node = data
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[keys[-1]] = value


def del_path(data: dict[str, Any], keys: tuple[str, ...]) -> None:
    node: Any = data
    for key in keys[:-1]:
        if not isinstance(node, dict) or key not in node:
            return
        node = node[key]
    if isinstance(node, dict):
        node.pop(keys[-1], None)


def cleanup_empty(data: dict[str, Any], backup: dict[str, Any]) -> None:
    for parent in ("env", "extraKnownMarketplaces", "enabledPlugins"):
        if parent in data and isinstance(data[parent], dict) and not data[parent]:
            had_parent, _ = get_path(backup, (parent,))
            if not had_parent:
                data.pop(parent, None)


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


def remove_plugin() -> None:
    claude = find_claude_exe()
    if not claude:
        return
    for args in (
        ["plugin", "uninstall", "proguard@proguard-marketplace", "-s", "user", "-y"],
        ["plugin", "marketplace", "remove", "proguard-marketplace"],
    ):
        try:
            proc = subprocess.run(cli_argv(claude, args), capture_output=True, text=True, timeout=120)
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            print(output[-800:] or f"ran: {' '.join(args)}")
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"WARN: {' '.join(args)} failed: {exc}")


def find_backup(explicit: str | None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    try:
        state = config.load_state()
        candidate = state.get("install_backup")
        if candidate and Path(candidate).exists():
            return Path(candidate)
    except OSError:
        pass
    backups = sorted(config.BACKUP_DIR.glob("settings.install-*.json"), key=lambda p: p.stat().st_mtime)
    return backups[-1] if backups else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="proguard-uninstall")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--purge", action="store_true", help="also delete ~/.proguard data")
    parser.add_argument("--restore-backup", default=None)
    args = parser.parse_args(argv)

    settings_file = config.settings_path()
    current = load_json(settings_file, {})
    backup_path = find_backup(args.restore_backup)
    backup = load_json(backup_path, {}) if backup_path and backup_path.exists() else {}
    if not backup_path:
        print("WARN: no install backup found; only removing ProGuard-managed keys")
    else:
        print(f"restoring from {backup_path}")

    patched = json.loads(json.dumps(current))
    for keys in MANAGED_PATHS:
        present, value = get_path(backup, keys)
        if present:
            set_path(patched, keys, value)
        else:
            del_path(patched, keys)
    cleanup_empty(patched, backup)

    if not backup_path:
        cfg = config.load_config()
        set_path(patched, ("env", "ANTHROPIC_BASE_URL"), str(cfg.get("upstream")))
        print(f"WARN: base URL restored to {cfg.get('upstream')}; model mappings left as-is")

    print("managed settings diff:")
    for keys in MANAGED_PATHS:
        before_ok, before = get_path(current, keys)
        after_ok, after = get_path(patched, keys)
        if before_ok != after_ok or before != after:
            print(f"  {'.'.join(keys)}: {before!r} -> {after!r}")

    if args.dry_run:
        print("dry-run: settings not written, proxy not stopped")
        return 0

    if backup_path:
        config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = config.BACKUP_DIR / f"settings.pre-uninstall-{stamp}.json"
        if settings_file.exists():
            shutil.copy2(settings_file, target)
            print(f"current settings backup: {target}")

    cli.stop_proxy()
    remove_plugin()
    config.save_json_atomic(settings_file, patched)
    print("settings restored")
    if args.purge:
        if config.HOME.exists():
            shutil.rmtree(config.HOME, ignore_errors=True)
            print(f"deleted data dir {config.HOME}")
    print("NEXT: restart the Claude Code session / VS Code window.")
    print(f"plugin files remain at {config.PLUGIN_ROOT} (delete manually if desired).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
