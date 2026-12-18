"""Session/day pro budget accounting, manual override, and reset handling."""

from __future__ import annotations

import math
import threading
import time
from typing import Any

import config
import ledger
import policy


def _empty_daily() -> dict[str, Any]:
    return {
        "flash_calls": 0,
        "pro_calls": 0,
        "pro_input_tokens": 0,
        "pro_output_tokens": 0,
        "pro_tokens_estimated": False,
        "images_dropped": 0,
        "image_bytes_saved": 0,
        "rewrites": 0,
        "rejects": 0,
    }


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


class Budget:
    def __init__(self, cfg: dict[str, Any], state: dict[str, Any]):
        self.cfg = cfg
        self.state = state
        self.lock = threading.RLock()
        self.day = config.local_date()
        self.daily = _empty_daily()
        self.sessions: dict[str, dict[str, int]] = {}
        self.last: dict[str, Any] | None = None
        self.last_by_session: dict[str, dict[str, Any]] = {}
        self.last_session_id: str | None = None
        self._replay()

    # ---------- state ----------
    @property
    def pro_cfg(self) -> dict[str, Any]:
        return self.cfg.get("pro", {})

    def _session(self, sid: str) -> dict[str, int]:
        return self.sessions.setdefault(sid or "unknown", {"auto_calls": 0})

    def _roll_day(self) -> None:
        today = config.local_date()
        if today == self.day:
            return
        self.day = today
        self.daily = _empty_daily()
        self.sessions = {}
        self.last = None
        self.last_by_session = {}
        self.last_session_id = None
        self._replay()

    def _replay(self) -> None:
        entries = ledger.read_day(self.day)
        day_reset = (self.state.get("resets") or {}).get("day")
        session_resets = ((self.state.get("resets") or {}).get("sessions") or {})
        for entry in entries:
            ts = str(entry.get("ts") or "")
            if day_reset and ts and ts < str(day_reset):
                continue
            path = str(entry.get("path") or "")
            requested = str(entry.get("requested_model") or "")
            real_api = bool(requested) and (
                path.startswith("/v1/") or path.startswith("/__proguard/action/")
            )
            if not entry.get("forwarded"):
                if entry.get("decision") == "reject":
                    self.daily["rejects"] += 1
                continue
            if not real_api:
                # Browser/health probes or malformed non-API requests are not model calls.
                continue
            if entry.get("pro_allowed"):
                self.daily["pro_calls"] += 1
                self.daily["pro_input_tokens"] += _int(entry.get("input_tokens"))
                self.daily["pro_output_tokens"] += _int(entry.get("output_tokens"))
                if entry.get("tokens_estimated"):
                    self.daily["pro_tokens_estimated"] = True
            else:
                self.daily["flash_calls"] += 1
            if entry.get("decision") in {"rewrite", "downgrade"}:
                self.daily["rewrites"] += 1
            self.daily["images_dropped"] += _int(entry.get("images_dropped"))
            self.daily["image_bytes_saved"] += _int(entry.get("image_bytes_saved"))
            sid = str(entry.get("session_id") or "unknown")
            if (
                entry.get("pro_allowed")
                and entry.get("pro_mode") == "advisor_auto"
                and (not session_resets.get(sid) or ts >= str(session_resets[sid]))
            ):
                self._session(sid)["auto_calls"] += 1
            if not path.startswith("/v1/messages/count_tokens"):
                self.last = entry
                self.last_by_session[sid] = entry
            self.last_session_id = sid

    # ---------- manual mode ----------
    def _manual_entry(self, sid: str) -> tuple[str, dict[str, Any]] | None:
        manual = self.state.get("manual") or {}
        now = time.time()
        for key in (sid, "*"):
            entry = manual.get(key)
            if not isinstance(entry, dict):
                continue
            if float(entry.get("until") or 0) > now and _int(entry.get("calls_remaining")) > 0:
                return key, entry
        return None

    def _manual_info(self, sid: str) -> dict[str, Any]:
        found = self._manual_entry(sid)
        if not found:
            return {"active": False, "calls_remaining": 0, "calls_total": 0, "minutes_remaining": 0}
        key, entry = found
        return {
            "active": True,
            "scope": key,
            "calls_remaining": _int(entry.get("calls_remaining")),
            "calls_total": _int(entry.get("calls_total")),
            "minutes_remaining": int(math.ceil((float(entry.get("until") or 0) - time.time()) / 60.0)),
        }

    def _consume_manual(self, key: str, entry: dict[str, Any]) -> None:
        entry["calls_remaining"] = max(0, _int(entry.get("calls_remaining")) - 1)
        self.state.setdefault("manual", {})[key] = entry
        config.save_state(self.state)

    def _refund_manual(self, key: str) -> None:
        entry = (self.state.get("manual") or {}).get(key)
        if isinstance(entry, dict):
            entry["calls_remaining"] = _int(entry.get("calls_remaining")) + 1
            config.save_state(self.state)

    def pro_on(self, sid: str | None, minutes: int | None, calls: int | None) -> dict[str, Any]:
        manual_cfg = self.cfg.get("manual", {})
        minutes = int(minutes or manual_cfg.get("default_minutes", 30))
        calls = int(calls or manual_cfg.get("default_calls", 6))
        minutes = max(1, min(minutes, int(manual_cfg.get("max_minutes", 1440))))
        calls = max(1, min(calls, int(manual_cfg.get("max_calls", 100))))
        key = sid or "*"
        with self.lock:
            self.state.setdefault("manual", {})[key] = {
                "until": time.time() + minutes * 60,
                "calls_remaining": calls,
                "calls_total": calls,
                "created_at": config.iso_now(),
            }
            config.save_state(self.state)
            return self._manual_info(sid or "*")

    def pro_off(self, sid: str | None, all_sessions: bool = False) -> None:
        with self.lock:
            manual = self.state.setdefault("manual", {})
            if all_sessions:
                manual.clear()
            else:
                manual.pop(sid or "*", None)
                if sid:
                    manual.pop("*", None)
            config.save_state(self.state)

    # ---------- decisions ----------
    def _daily_available(self, estimated_input_tokens: int = 0) -> tuple[bool, str]:
        pro = self.pro_cfg
        if self.daily["pro_calls"] >= _int(pro.get("calls_per_day", 12)):
            return False, "daily_calls_exhausted"
        token_limit = _int(pro.get("input_tokens_per_day", 500000))
        if self.daily["pro_input_tokens"] + max(0, int(estimated_input_tokens)) > token_limit:
            return False, "daily_tokens_exhausted"
        return True, ""

    def decide(
        self,
        *,
        sid: str,
        request_class: str,
        agent_id: str,
        is_pro: bool,
        advisor: bool,
        text_bytes: int,
        estimated_input_tokens: int = 0,
    ) -> dict[str, Any]:
        with self.lock:
            self._roll_day()
            if not is_pro:
                return {"action": "pass", "pro_allowed": False, "pro_mode": "flash", "reason": "flash"}
            if request_class in {"auxiliary", "compaction", "side_reply"} and self.cfg.get("aux", {}).get(
                "force_flash", True
            ):
                return {
                    "action": "rewrite",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "aux_force_flash",
                }
            if advisor and text_bytes > _int(self.pro_cfg.get("max_text_bytes_per_request", 204800)):
                return {
                    "action": "reject",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "pro_context_too_large",
                    "status": 400,
                }
            daily_ok, daily_reason = self._daily_available(estimated_input_tokens)
            if not daily_ok:
                note = (
                    "ProGuard: pro budget exhausted; answer with flash and flag uncertainty."
                    if advisor
                    else ""
                )
                return {
                    "action": "downgrade" if advisor else "rewrite",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": daily_reason,
                    "note": note,
                }
            if request_class == "main":
                manual = self._manual_entry(sid)
                if manual:
                    key, entry = manual
                    self._consume_manual(key, entry)
                    self.daily["pro_calls"] += 1
                    return {
                        "action": "allow",
                        "pro_allowed": True,
                        "pro_mode": "manual",
                        "reason": "manual_pro_mode",
                        "manual_key": key,
                    }
                return {
                    "action": "rewrite",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "main_loop_pro_blocked",
                }
            if request_class == "subagent":
                if advisor:
                    auto_limit = _int(self.pro_cfg.get("auto_calls_per_session", 2))
                    session = self._session(sid)
                    if session["auto_calls"] < auto_limit:
                        session["auto_calls"] += 1
                        self.daily["pro_calls"] += 1
                        return {
                            "action": "allow",
                            "pro_allowed": True,
                            "pro_mode": "advisor_auto",
                            "reason": "advisor_budget",
                        }
                    manual = self._manual_entry(sid)
                    if manual:
                        key, entry = manual
                        self._consume_manual(key, entry)
                        self.daily["pro_calls"] += 1
                        return {
                            "action": "allow",
                            "pro_allowed": True,
                            "pro_mode": "advisor_manual",
                            "reason": "advisor_manual",
                            "manual_key": key,
                        }
                    return {
                        "action": "downgrade",
                        "pro_allowed": False,
                        "pro_mode": "flash",
                        "reason": "advisor_budget_exhausted",
                        "note": "ProGuard: pro budget exhausted; answer with flash and flag uncertainty.",
                    }
                return {
                    "action": "rewrite",
                    "pro_allowed": False,
                    "pro_mode": "flash",
                    "reason": "subagent_pro_blocked",
                }
            return {
                "action": "rewrite",
                "pro_allowed": False,
                "pro_mode": "flash",
                "reason": "unknown_request_class_pro_blocked",
            }

    def refund_pro(self, *, sid: str, pro_mode: str, manual_key: str | None = None) -> None:
        with self.lock:
            self.daily["pro_calls"] = max(0, self.daily["pro_calls"] - 1)
            if pro_mode == "advisor_auto":
                session = self._session(sid)
                session["auto_calls"] = max(0, session["auto_calls"] - 1)
            elif pro_mode in {"manual", "advisor_manual"}:
                key = manual_key or sid
                self._refund_manual(key)
                if key != "*" and key != sid:
                    self._refund_manual("*")

    # ---------- results ----------
    def finalize(self, entry: dict[str, Any]) -> None:
        """Update in-memory stats and remember the last decision."""
        with self.lock:
            self._roll_day()
            path = str(entry.get("path") or "")
            requested = str(entry.get("requested_model") or "")
            real_api = bool(requested) and (
                path.startswith("/v1/") or path.startswith("/__proguard/action/")
            )
            if entry.get("forwarded") and real_api:
                if entry.get("pro_allowed"):
                    self.daily["pro_input_tokens"] += _int(entry.get("input_tokens"))
                    self.daily["pro_output_tokens"] += _int(entry.get("output_tokens"))
                    if entry.get("tokens_estimated"):
                        self.daily["pro_tokens_estimated"] = True
                else:
                    self.daily["flash_calls"] += 1
                if entry.get("decision") in {"rewrite", "downgrade"}:
                    self.daily["rewrites"] += 1
                self.daily["images_dropped"] += _int(entry.get("images_dropped"))
                self.daily["image_bytes_saved"] += _int(entry.get("image_bytes_saved"))
            elif entry.get("decision") == "reject":
                self.daily["rejects"] += 1
            if real_api:
                sid = str(entry.get("session_id") or "unknown")
                if not path.startswith("/v1/messages/count_tokens"):
                    self.last = entry
                    self.last_by_session[sid] = entry
                    if len(self.last_by_session) > 64:
                        for key in list(self.last_by_session)[:16]:
                            self.last_by_session.pop(key, None)
                self.last_session_id = sid

    # ---------- reporting ----------
    @staticmethod
    def _compact_last(entry: dict[str, Any] | None) -> dict[str, Any] | None:
        if not entry:
            return None
        keys = (
            "ts",
            "session_id",
            "request_class",
            "agent_id",
            "requested_model",
            "actual_model",
            "decision",
            "reason",
            "status",
            "pro_allowed",
            "pro_mode",
            "input_tokens",
            "output_tokens",
            "tokens_estimated",
            "images_dropped",
            "image_bytes_saved",
        )
        return {key: entry.get(key) for key in keys}

    def status(self, sid: str | None = None) -> dict[str, Any]:
        with self.lock:
            self._roll_day()
            sid = sid or self.last_session_id or "unknown"
            session = self.sessions.get(sid, {"auto_calls": 0})
            last = self.last_by_session.get(sid)
            return {
                "day": self.day,
                "daily": dict(self.daily),
                "session_id": sid,
                "session": {
                    "auto_used": _int(session.get("auto_calls")),
                    "auto_limit": _int(self.pro_cfg.get("auto_calls_per_session", 2)),
                    "manual": self._manual_info(sid),
                },
                "last": self._compact_last(last),
                "last_session_id": self.last_session_id,
            }

    def reset(self, scope: str, sid: str | None = None) -> None:
        with self.lock:
            resets = self.state.setdefault("resets", {"day": None, "sessions": {}})
            if scope == "day":
                resets["day"] = config.iso_now()
                self.daily = _empty_daily()
                self.sessions = {}
                self.last = None
                self.last_by_session = {}
                self.last_session_id = None
            elif scope == "session":
                key = sid or self.last_session_id or "unknown"
                resets.setdefault("sessions", {})[key] = config.iso_now()
                self.sessions[key] = {"auto_calls": 0}
                (self.state.get("manual") or {}).pop(key, None)
                self.last_by_session.pop(key, None)
                if self.last_session_id == key:
                    self.last = None
            config.save_state(self.state)
