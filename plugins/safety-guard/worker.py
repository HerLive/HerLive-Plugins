#!/usr/bin/env python3
"""JSON-RPC 2.0 runtime worker for `herlive.safety-guard` (pure stdlib).

Implements:
- Sub-80ms `onBeforeToolCall` Deny-Overrides execution gate (never rewrites `op` or
  weakens risk tier).
- `onViewChanged` foreground window tracking for sensitive window protection.
- Bounded persistent audit trail (`<data_dir>/audit.jsonl`, max 200 entries in RAM/UI)
  and runtime override state (`<data_dir>/safety_guard.json`) with settings reconciliation.
- Interactive modal UI actions (`open`, `refresh`, `set_level`, `toggle_paused`,
  `test_rule`, `clear_audit`) plus unsolicited `ui.update_panel` pushes on flagged calls.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from rules import (
    DEFAULT_LEVEL,
    DEFAULT_PROTECTED_KEYWORDS,
    VALID_LEVELS,
    GuardConfig,
    build_guard_config,
    evaluate_action,
    infer_risk_tier,
    match_protected_window,
    summarize_action_args,
)

PLUGIN_ID = "herlive.safety-guard"
ACTION_ID = "guard_modal"
STATE_FILENAME = "safety_guard.json"
AUDIT_FILENAME = "audit.jsonl"
MAX_AUDIT_ENTRIES = 200
COMPACT_JSONL_THRESHOLD = 400


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    raw_level = str(src.get("level") or DEFAULT_LEVEL).strip()
    level = raw_level if raw_level in VALID_LEVELS else DEFAULT_LEVEL

    block_shell = src.get("block_destructive_shell")
    if not isinstance(block_shell, bool):
        block_shell = True

    protect_win = src.get("protect_sensitive_windows")
    if not isinstance(protect_win, bool):
        protect_win = True

    custom_patterns = str(src.get("custom_blocked_patterns") or "")
    raw_keywords = src.get("protected_window_keywords")
    keywords = (
        str(raw_keywords)
        if isinstance(raw_keywords, str) and raw_keywords.strip()
        else DEFAULT_PROTECTED_KEYWORDS
    )
    return {
        "level": level,
        "block_destructive_shell": block_shell,
        "protect_sensitive_windows": protect_win,
        "custom_blocked_patterns": custom_patterns,
        "protected_window_keywords": keywords,
    }


def _settings_fingerprint(settings: dict[str, Any]) -> str:
    encoded = json.dumps(settings, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class SafetyGuardWorker:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._locale = "en"
        self._data_dir: Path | None = None

        self._settings: dict[str, Any] = _normalize_settings({})
        self._settings_fp = _settings_fingerprint(self._settings)
        self._level: str = DEFAULT_LEVEL
        self._paused = False
        self._config: GuardConfig = self._compile_config_locked()

        self._foreground = ""
        self._stats: dict[str, int] = {
            "allowed": 0,
            "approval_required": 0,
            "denied": 0,
        }
        self._audit: deque[dict[str, Any]] = deque(maxlen=MAX_AUDIT_ENTRIES)
        self._audit_seq = 0
        self._jsonl_line_count = 0
        self._last_dry_run: dict[str, Any] | None = None

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def _compile_config_locked(self) -> GuardConfig:
        return build_guard_config(
            level=self._level,
            block_destructive_shell=bool(self._settings["block_destructive_shell"]),
            protect_sensitive_windows=bool(self._settings["protect_sensitive_windows"]),
            protected_window_keywords=str(self._settings["protected_window_keywords"]),
            custom_blocked_patterns=str(self._settings["custom_blocked_patterns"]),
        )

    def _state_path(self) -> Path | None:
        return self._data_dir / STATE_FILENAME if self._data_dir is not None else None

    def _audit_path(self) -> Path | None:
        return self._data_dir / AUDIT_FILENAME if self._data_dir is not None else None

    def _save_state_locked(self) -> None:
        path = self._state_path()
        if path is None:
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            payload = {
                "schema_version": 1,
                "level": self._level,
                "paused": self._paused,
                "last_settings": dict(self._settings),
                "settings_fingerprint": self._settings_fp,
                "stats": dict(self._stats),
                "audit_seq": self._audit_seq,
                "updated_at_ms": _now_ms(),
            }
            tmp_path = path.parent / f".{STATE_FILENAME}.tmp"
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
        except OSError as exc:
            sys.stderr.write(f"safety-guard: failed to persist state: {exc}\n")
            sys.stderr.flush()

    def _rewrite_audit_jsonl_locked(self) -> None:
        path = self._audit_path()
        if path is None:
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp_path = path.parent / f".{AUDIT_FILENAME}.tmp"
            with tmp_path.open("w", encoding="utf-8") as fh:
                for entry in self._audit:
                    fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            os.replace(tmp_path, path)
            self._jsonl_line_count = len(self._audit)
        except OSError as exc:
            sys.stderr.write(f"safety-guard: failed to compact audit.jsonl: {exc}\n")
            sys.stderr.flush()

    def _append_audit_jsonl_locked(self, entry: dict[str, Any]) -> None:
        path = self._audit_path()
        if path is None:
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._jsonl_line_count += 1
            if self._jsonl_line_count >= COMPACT_JSONL_THRESHOLD:
                self._rewrite_audit_jsonl_locked()
        except OSError as exc:
            sys.stderr.write(f"safety-guard: failed to append audit entry: {exc}\n")
            sys.stderr.flush()

    def _load_persisted_locked(self, incoming_settings: dict[str, Any]) -> None:
        incoming_fp = _settings_fingerprint(incoming_settings)
        self._settings = dict(incoming_settings)
        self._settings_fp = incoming_fp
        self._level = str(incoming_settings["level"])
        self._paused = False
        self._stats = {"allowed": 0, "approval_required": 0, "denied": 0}
        self._audit.clear()
        self._audit_seq = 0
        self._jsonl_line_count = 0

        # Load persisted audit ring from bounded tail of `audit.jsonl`.
        audit_path = self._audit_path()
        if audit_path is not None and audit_path.is_file():
            try:
                loaded: deque[dict[str, Any]] = deque(maxlen=MAX_AUDIT_ENTRIES)
                line_count = 0
                with audit_path.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line:
                            continue
                        line_count += 1
                        try:
                            item = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(item, dict) and isinstance(item.get("op"), str):
                            loaded.append(item)
                self._audit = loaded
                self._jsonl_line_count = line_count
                self._audit_seq = len(loaded)
                if line_count > COMPACT_JSONL_THRESHOLD:
                    self._rewrite_audit_jsonl_locked()
            except OSError:
                pass

        # Load runtime overrides (`level`, `paused`, `stats`) and reconcile Settings edits.
        state_path = self._state_path()
        saved: dict[str, Any] | None = None
        if state_path is not None and state_path.is_file():
            try:
                parsed = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    saved = parsed
            except (OSError, ValueError):
                saved = None

        if saved is not None:
            saved_fp = str(saved.get("settings_fingerprint") or "")
            saved_level = str(saved.get("level") or "")
            saved_last = saved.get("last_settings")
            if saved_fp == incoming_fp and saved_level in VALID_LEVELS:
                self._level = saved_level
            elif isinstance(saved_last, dict):
                prev_level = str(saved_last.get("level") or DEFAULT_LEVEL)
                if incoming_settings["level"] == prev_level and saved_level in VALID_LEVELS:
                    self._level = saved_level
            if isinstance(saved.get("paused"), bool):
                self._paused = saved["paused"]
            raw_stats = saved.get("stats")
            if isinstance(raw_stats, dict):
                for key in ("allowed", "approval_required", "denied"):
                    val = raw_stats.get(key)
                    if isinstance(val, int) and val >= 0:
                        self._stats[key] = val
            else:
                self._recount_stats_from_audit_locked()
            raw_seq = saved.get("audit_seq")
            if isinstance(raw_seq, int) and raw_seq >= self._audit_seq:
                self._audit_seq = raw_seq
        elif self._audit:
            self._recount_stats_from_audit_locked()

        self._config = self._compile_config_locked()
        self._save_state_locked()

    def _recount_stats_from_audit_locked(self) -> None:
        counts = {"allowed": 0, "approval_required": 0, "denied": 0}
        for entry in self._audit:
            dec = entry.get("decision")
            if dec == "deny":
                counts["denied"] += 1
            elif dec == "require_approval":
                counts["approval_required"] += 1
            else:
                counts["allowed"] += 1
        self._stats = counts

    def _badge_locked(self) -> str:
        if self._paused:
            return "PAUSED"
        flagged = self._stats["denied"] + self._stats["approval_required"]
        if flagged <= 0:
            return ""
        return "999+" if flagged > 999 else str(flagged)

    def _build_panel_locked(self) -> dict[str, Any]:
        is_zh = self._locale.lower().startswith("zh")
        title = "操作安全保护" if is_zh else "Safety Guard"
        protected_active = (
            match_protected_window(self._foreground, self._config) is not None
        )
        badge = self._badge_locked()
        return {
            "plugin_id": PLUGIN_ID,
            "action_id": ACTION_ID,
            "title": title,
            "badge": badge,
            "updated_at_ms": _now_ms(),
            "data": {
                "level": self._level,
                "paused": self._paused,
                "foreground": self._foreground,
                "protected_window_active": protected_active,
                "stats": {
                    "allowed": self._stats["allowed"],
                    "approval_required": self._stats["approval_required"],
                    "denied": self._stats["denied"],
                },
                "rules": {
                    "block_destructive_shell": self._config.block_destructive_shell,
                    "protect_sensitive_windows": self._config.protect_sensitive_windows,
                    "protected_keywords": list(self._config.protected_keywords),
                    "custom_patterns": list(self._config.custom_patterns_raw),
                },
                "dry_run": self._last_dry_run,
                "audit": list(reversed(self._audit)),
            },
            "blocks": [],
        }

    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            raw_locale = str(params.get("locale") or "").strip()
            if raw_locale:
                self._locale = raw_locale
            raw_data_dir = params.get("data_dir")
            if isinstance(raw_data_dir, str) and raw_data_dir.strip():
                self._data_dir = Path(raw_data_dir.strip())
            else:
                self._data_dir = None
            incoming = _normalize_settings(
                params.get("settings") if isinstance(params.get("settings"), dict) else {}
            )
            self._load_persisted_locked(incoming)
            panel = self._build_panel_locked()

        self.notify("ui.update_panel", panel)
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "level": panel["data"]["level"],
            "paused": panel["data"]["paused"],
            "ui_actions": [ACTION_ID],
        }

    def handle_settings_updated(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_settings = params.get("settings")
        if not isinstance(raw_settings, dict):
            return {"ok": True}
        with self._lock:
            prev_level = str(self._settings.get("level") or DEFAULT_LEVEL)
            merged_raw = {**self._settings, **raw_settings}
            incoming = _normalize_settings(merged_raw)
            if incoming["level"] != prev_level:
                self._level = str(incoming["level"])
            self._settings = dict(incoming)
            self._settings_fp = _settings_fingerprint(incoming)
            self._config = self._compile_config_locked()
            self._last_dry_run = None
            self._save_state_locked()
            panel = self._build_panel_locked()
        self.notify("ui.update_panel", panel)
        return {"ok": True}

    def handle_hook(self, params: dict[str, Any]) -> dict[str, Any]:
        hook = str(params.get("hook") or "")
        raw_payload = params.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}

        if hook == "onViewChanged":
            raw_fg = payload.get("foreground")
            new_fg = raw_fg.strip() if isinstance(raw_fg, str) else ""
            panel_to_push: dict[str, Any] | None = None
            with self._lock:
                if new_fg != self._foreground:
                    self._foreground = new_fg
                    panel_to_push = self._build_panel_locked()
            if panel_to_push is not None:
                self.notify("ui.update_panel", panel_to_push)
            return {"ok": True}

        if hook == "onBeforeToolCall":
            t0 = time.perf_counter()
            op = str(payload.get("op") or payload.get("tool") or "").strip()
            raw_args = payload.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            is_read_only = bool(payload.get("is_read_only", False))
            raw_tier = payload.get("risk_tier")
            risk_tier = (
                raw_tier
                if isinstance(raw_tier, int) and not isinstance(raw_tier, bool)
                else infer_risk_tier(op, is_read_only=is_read_only)
            )
            action_id = payload.get("action_id")

            panel_to_push = None
            with self._lock:
                result = evaluate_action(
                    op,
                    args,
                    is_read_only=is_read_only,
                    risk_tier=risk_tier,
                    foreground=self._foreground,
                    config=self._config,
                    paused=self._paused,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                if result.decision == "deny":
                    self._stats["denied"] += 1
                elif result.decision == "require_approval":
                    self._stats["approval_required"] += 1
                else:
                    self._stats["allowed"] += 1

                self._audit_seq += 1
                entry = {
                    "id": f"aud-{self._audit_seq}",
                    "ts_ms": _now_ms(),
                    "op": op,
                    "summary": summarize_action_args(op, args),
                    "foreground": self._foreground,
                    "decision": result.decision,
                    "rule": result.rule,
                    "subrule": result.subrule,
                    "reason": result.reason,
                    "matched": result.matched,
                    "risk_tier": risk_tier,
                    "latency_ms": round(elapsed_ms, 3),
                    "action_id": str(action_id) if action_id is not None else None,
                }
                self._audit.append(entry)
                self._append_audit_jsonl_locked(entry)

                if result.decision != "allow":
                    self._save_state_locked()
                    panel_to_push = self._build_panel_locked()

            if panel_to_push is not None:
                self.notify("ui.update_panel", panel_to_push)

            # Never emit `op` or `args` rewrites; strictly return gate decision + reason.
            if result.decision == "allow":
                return {"decision": "allow"}
            return {"decision": result.decision, "reason": result.reason}

        return {"ok": True}

    def _run_dry_run_locked(self, payload: dict[str, Any]) -> dict[str, Any]:
        op = str(payload.get("op") or "type").strip() or "type"
        text = str(payload.get("text") or "")
        raw_fg = payload.get("foreground")
        effective_fg = raw_fg.strip() if isinstance(raw_fg, str) else self._foreground
        is_read_only = bool(payload.get("is_read_only", False))

        synth_args: dict[str, Any]
        if op == "press":
            synth_args = {"keys": text}
        elif op == "open_app":
            synth_args = {"app": text}
        elif op == "external_tool":
            synth_args = {"input": text}
        elif op == "click":
            synth_args = {"target": text, "at": [500, 500]}
        else:
            synth_args = {"text": text}
        extra_args = payload.get("args")
        if isinstance(extra_args, dict):
            synth_args.update(extra_args)

        risk_tier = infer_risk_tier(op, is_read_only=is_read_only)
        t0 = time.perf_counter()
        result = evaluate_action(
            op,
            synth_args,
            is_read_only=is_read_only,
            risk_tier=risk_tier,
            foreground=effective_fg,
            config=self._config,
            paused=self._paused,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return {
            "op": op,
            "text": text,
            "foreground": effective_fg,
            "decision": result.decision,
            "rule": result.rule,
            "subrule": result.subrule,
            "reason": result.reason,
            "matched": result.matched,
            "latency_ms": round(elapsed_ms, 3),
            "evaluated_at_ms": _now_ms(),
        }

    def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        event = str(params.get("event") or "refresh").strip()
        raw_payload = params.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}

        with self._lock:
            if event == "set_level":
                candidate = str(payload.get("level") or "").strip()
                if candidate in VALID_LEVELS:
                    self._level = candidate
                    self._config = self._compile_config_locked()
                    self._save_state_locked()
            elif event == "toggle_paused":
                if isinstance(payload.get("paused"), bool):
                    self._paused = payload["paused"]
                else:
                    self._paused = not self._paused
                self._save_state_locked()
            elif event == "test_rule":
                self._last_dry_run = self._run_dry_run_locked(payload)
            elif event == "clear_audit":
                self._audit.clear()
                self._stats = {"allowed": 0, "approval_required": 0, "denied": 0}
                self._last_dry_run = None
                self._rewrite_audit_jsonl_locked()
                self._save_state_locked()

            panel = self._build_panel_locked()

        return panel

    def shutdown(self) -> dict[str, Any]:
        with self._lock:
            self._save_state_locked()
        return {"ok": True}

    def run_forever(self) -> int:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError as exc:
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Invalid JSON: {exc}"},
                    }
                )
                continue
            if not isinstance(req, dict):
                continue

            req_id = req.get("id")
            method = str(req.get("method") or "")
            raw_params = req.get("params")
            params = raw_params if isinstance(raw_params, dict) else {}

            try:
                if method == "initialize":
                    result: Any = self.handle_initialize(params)
                elif method == "settings.updated":
                    result = self.handle_settings_updated(params)
                elif method == "hook.invoke":
                    result = self.handle_hook(params)
                elif method == "ui.action":
                    result = self.handle_ui_action(params)
                elif method == "shutdown":
                    result = self.shutdown()
                    if req_id is not None:
                        self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
                    break
                else:
                    if req_id is not None:
                        self.send(
                            {
                                "jsonrpc": "2.0",
                                "id": req_id,
                                "error": {"code": -32601, "message": f"Unknown method: {method}"},
                            }
                        )
                    continue
            except Exception as exc:
                sys.stderr.write(f"safety-guard: RPC {method} error: {exc}\n")
                sys.stderr.flush()
                if req_id is not None:
                    self.send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32000, "message": str(exc)},
                        }
                    )
                continue

            if req_id is not None:
                self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
        return 0


def main() -> int:
    return SafetyGuardWorker().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
