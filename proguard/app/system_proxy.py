"""Optional Windows system-proxy capture: mitmdump + local CA + AI-domain allowlist.

This module performs high-impact system changes (user proxy + trusted root CA +
user environment). It is never called automatically; the user must run
`proguard system-proxy enable --yes`.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

import config  # noqa: E402

IS_WINDOWS = os.name == "nt"
BACKUP_PATH = config.HOME / "system_proxy_backup.json"
PID_PATH = config.HOME / "mitmdump.pid"
CONF_DIR = config.HOME / "mitmproxy"
CERT_PATH = CONF_DIR / "mitmproxy-ca-cert.cer"
CA_BUNDLE_PATH = CONF_DIR / "ca-bundle.pem"
MITM_LOG = config.LOG_DIR / "mitmproxy.log"
ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "NODE_EXTRA_CA_CERTS",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
)
PROXY_OVERRIDE = "127.0.0.1;localhost;<local>"


def _print(message: str) -> None:
    print(message)


def _load_backup() -> dict[str, Any]:
    try:
        data = json.loads(BACKUP_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_backup(data: dict[str, Any]) -> None:
    config.save_json_atomic(BACKUP_PATH, data)


def _winreg():
    if not IS_WINDOWS:
        raise RuntimeError("system proxy capture is currently Windows-only")
    import winreg  # type: ignore

    return winreg


def _refresh_wininet() -> None:
    if not IS_WINDOWS:
        return
    try:
        wininet = ctypes.windll.wininet
        wininet.InternetSetOptionW(0, 39, None, 0)
        wininet.InternetSetOptionW(0, 37, None, 0)
    except Exception:
        pass


def _read_proxy_values() -> dict[str, Any]:
    winreg = _winreg()
    path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    values: dict[str, Any] = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_READ) as key:
        for name in ("ProxyEnable", "ProxyServer", "ProxyOverride"):
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                continue
            values[name] = value
    return values


def _write_proxy(port: int) -> None:
    winreg = _winreg()
    path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, f"127.0.0.1:{port}")
        winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, PROXY_OVERRIDE)
    _refresh_wininet()


def _restore_proxy(values: dict[str, Any]) -> None:
    winreg = _winreg()
    path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
        if "ProxyEnable" in values:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, int(values["ProxyEnable"]))
        else:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)
        if "ProxyServer" in values:
            winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, str(values["ProxyServer"]))
        if "ProxyOverride" in values:
            winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, str(values["ProxyOverride"]))
    _refresh_wininet()


def _read_env_values() -> dict[str, str]:
    winreg = _winreg()
    values: dict[str, str] = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
        for name in ENV_KEYS:
            try:
                value, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                continue
            values[name] = str(value)
    return values


def _write_env(values: dict[str, str]) -> None:
    winreg = _winreg()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        for name, value in values.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    try:
        ctypes.windll.user32.SendMessageTimeoutW(
            0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None
        )
    except Exception:
        pass


def _delete_env(names: list[str]) -> None:
    winreg = _winreg()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        for name in names:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def _build_ca_bundle() -> Path:
    cert = CERT_PATH.read_bytes()
    bundle = b""
    try:
        import certifi  # type: ignore

        bundle = Path(certifi.where()).read_bytes()
    except Exception:
        pass
    if bundle and not bundle.endswith(b"\n"):
        bundle += b"\n"
    bundle += cert
    CA_BUNDLE_PATH.write_bytes(bundle)
    return CA_BUNDLE_PATH


def _install_ca() -> bool:
    if not CERT_PATH.exists():
        return False
    proc = subprocess.run(
        ["certutil", "-user", "-addstore", "-f", "Root", str(CERT_PATH)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    return proc.returncode == 0


def _remove_ca() -> None:
    script = (
        "Get-ChildItem Cert:\\CurrentUser\\Root | "
        "Where-Object { $_.Subject -like '*mitmproxy*' } | "
        "Remove-Item -Force -ErrorAction SilentlyContinue"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _ca_installed() -> bool:
    script = (
        "Get-ChildItem Cert:\\CurrentUser\\Root | "
        "Where-Object { $_.Subject -like '*mitmproxy*' } | "
        "Select-Object -First 1 -ExpandProperty Subject"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return bool((proc.stdout or "").strip())


def _mitmdump_path() -> Path | None:
    found = shutil.which("mitmdump")
    if found:
        return Path(found)
    candidates = (
        Path(sys.executable).parent / "Scripts" / "mitmdump.exe",
        Path(sys.executable).parent / "Scripts" / "mitmdump",
        Path(sys.executable).parent / "mitmdump.exe",
        Path(sys.executable).parent / "mitmdump",
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _ensure_mitmproxy(install_deps: bool) -> bool:
    try:
        import mitmproxy  # type: ignore  # noqa: F401

        return True
    except Exception:
        pass
    if install_deps:
        _print("installing mitmproxy with pip...")
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "mitmproxy"],
            capture_output=True,
            text=True,
            timeout=900,
        )
        _print(((proc.stdout or "") + (proc.stderr or "")).strip()[-1200:])
        try:
            import mitmproxy  # type: ignore  # noqa: F401

            return True
        except Exception:
            return False
    _print("mitmproxy is missing. Run: python -m pip install mitmproxy, or add --install-deps.")
    return False


def _pid() -> int | None:
    try:
        value = int(PID_PATH.read_text(encoding="utf-8").strip())
        return value if value > 0 else None
    except (OSError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    if not IS_WINDOWS:
        return False
    proc = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return str(pid) in (proc.stdout or "")


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _start_mitmdump(port: int) -> bool:
    pid = _pid()
    if pid and _pid_alive(pid) and _port_open(port):
        return True
    mitmdump = _mitmdump_path()
    if not mitmdump:
        _print("mitmdump not found; install mitmproxy first.")
        return False
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = MITM_LOG.open("a", encoding="utf-8")
    flags = 0
    if IS_WINDOWS:
        flags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    proc = subprocess.Popen(
        [
            str(mitmdump),
            "-s",
            str(APP_DIR / "mitm_addon.py"),
            "--listen-host",
            "127.0.0.1",
            "--listen-port",
            str(port),
            "--set",
            f"confdir={CONF_DIR}",
        ],
        cwd=str(config.PLUGIN_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=log,
        close_fds=True,
        creationflags=flags,
    )
    PID_PATH.write_text(str(proc.pid), encoding="utf-8")
    deadline = time.time() + 20
    while time.time() < deadline:
        if _port_open(port) and CERT_PATH.exists():
            return True
        if proc.poll() is not None:
            _print(f"mitmdump exited with {proc.returncode}; see {MITM_LOG}")
            return False
        time.sleep(0.3)
    _print(f"mitmdump did not become ready; see {MITM_LOG}")
    return False


def _stop_mitmdump() -> None:
    pid = _pid()
    if pid and _pid_alive(pid):
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=30)
    try:
        PID_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _set_config(enabled: bool, mode: str, port: int) -> None:
    cfg = config.load_config()
    sp = cfg.setdefault("system_proxy", {})
    sp["enabled"] = bool(enabled)
    sp["mode"] = mode if mode in {"observe", "enforce"} else "observe"
    sp["listen_port"] = int(port)
    config.save_config(cfg)


def _start_main_proxy() -> bool:
    import cli  # lazy: cli imports budget/ledger, no system changes

    if cli.ping(0.8):
        return True
    return cli.start_proxy()


def enable(mode: str, port: int | None, yes: bool, install_deps: bool) -> int:
    if not IS_WINDOWS:
        _print("system proxy capture is currently Windows-only.")
        return 1
    cfg = config.load_config()
    sp = cfg.get("system_proxy", {})
    port = int(port or sp.get("listen_port", 8081))
    mode = mode if mode in {"observe", "enforce"} else "observe"
    if not yes:
        _print(
            "This will install a local root CA, set the Windows user proxy, and modify "
            "user proxy/CA environment variables. Re-run with --yes to apply."
        )
        return 1
    if bool(sp.get("enabled")) and _pid() and _port_open(port):
        _set_config(True, mode, port)
        _print(f"already enabled; mode={mode}, port={port}")
        return 0
    if not _ensure_mitmproxy(install_deps):
        return 1
    if not _start_main_proxy():
        _print("ProGuard main proxy did not start.")
        return 1
    backup = _load_backup()
    if not backup:
        backup = {
            "created": config.iso_now(),
            "proxy": _read_proxy_values(),
            "env": _read_env_values(),
        }
        _save_backup(backup)
    try:
        if not _start_mitmdump(port):
            return 1
        if not _install_ca():
            _print(f"failed to install CA from {CERT_PATH}")
            _stop_mitmdump()
            return 1
        bundle = _build_ca_bundle()
        _write_proxy(port)
        _write_env(
            {
                "HTTP_PROXY": f"http://127.0.0.1:{port}",
                "HTTPS_PROXY": f"http://127.0.0.1:{port}",
                "NO_PROXY": "127.0.0.1,localhost",
                "NODE_EXTRA_CA_CERTS": str(CERT_PATH),
                "SSL_CERT_FILE": str(bundle),
                "REQUESTS_CA_BUNDLE": str(bundle),
                "CURL_CA_BUNDLE": str(bundle),
            }
        )
        _set_config(True, mode, port)
        _print(f"system proxy enabled: 127.0.0.1:{port}, mode={mode}")
        _print("Only configured AI API domains are TLS-decrypted. Restart apps to pick up proxy/CA env.")
        _print("Use `proguard system-proxy disable` to restore proxy, env, and remove the CA.")
        return 0
    except Exception as exc:  # noqa: BLE001
        _print(f"enable failed: {exc}")
        _stop_mitmdump()
        try:
            _restore_proxy(backup.get("proxy") or {})
            _restore_env(backup.get("env") or {})
            _remove_ca()
        except Exception:
            pass
        return 1


def _restore_env(values: dict[str, str]) -> None:
    current = _read_env_values()
    _delete_env(list(current.keys()))
    if values:
        _write_env(values)


def disable(yes: bool) -> int:
    if not IS_WINDOWS:
        _print("system proxy capture is currently Windows-only.")
        return 1
    if not yes:
        _print("This will stop mitmdump and restore the previous proxy/env/CA. Re-run with --yes.")
        return 1
    backup = _load_backup()
    _stop_mitmdump()
    _restore_proxy(backup.get("proxy") or {})
    _restore_env(backup.get("env") or {})
    _remove_ca()
    _set_config(False, str((config.load_config().get("system_proxy") or {}).get("mode") or "observe"), int((config.load_config().get("system_proxy") or {}).get("listen_port") or 8081))
    _print("system proxy disabled; proxy/env restored and mitmproxy CA removed.")
    return 0


def set_mode(mode: str) -> int:
    if mode not in {"observe", "enforce"}:
        _print("mode must be observe or enforce")
        return 1
    cfg = config.load_config()
    sp = cfg.setdefault("system_proxy", {})
    sp["mode"] = mode
    config.save_config(cfg)
    _print(f"system proxy mode={mode}")
    return 0


def status() -> int:
    cfg = config.load_config()
    sp = cfg.get("system_proxy", {})
    pid = _pid()
    running = bool(pid and _pid_alive(pid))
    proxy = _read_proxy_values() if IS_WINDOWS else {}
    _print("ProGuard system proxy")
    _print(f"  enabled: {bool(sp.get('enabled'))}")
    _print(f"  mode: {sp.get('mode', 'observe')}")
    _print(f"  listen port: {sp.get('listen_port', 8081)}")
    _print(f"  mitmdump: {'running pid=' + str(pid) if running else 'down'}")
    _print(f"  CA installed: {_ca_installed() if IS_WINDOWS else False}")
    _print(f"  Windows proxy: {proxy.get('ProxyServer', '')} enable={proxy.get('ProxyEnable', '')}")
    _print(f"  providers: {', '.join(sorted((sp.get('providers') or {}).keys()))}")
    return 0
