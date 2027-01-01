#!/usr/bin/env python3
"""JSON-RPC 2.0 runtime worker for `herlive.persona-studio` (pure stdlib).

Responsibilities:
- Inject the active compiled behavioral profile via `onSessionStart` (`custom_instructions`).
- Serve interactive modal UI actions (`open`, `refresh`, `select_preset`, `update_profile`,
  `reset_defaults`) and push live `ui.update_panel` updates.
- Persist modal selections in `<data_dir>/persona_state.json` while reconciling Settings
  changes cleanly via a deterministic `settings_fingerprint` + per-field diff.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from presets import (
    DEFAULT_HOOK_MAX_CHARS,
    DEFAULT_PRESET_ID,
    MAX_L1_CUSTOM_INSTRUCTIONS_CHARS,
    VALID_PRESET_IDS,
    VALID_PROACTIVITY_SETTINGS,
    VALID_VERBOSITY_SETTINGS,
    compile_persona_instructions,
    get_preset,
    sanitize_text,
    serialize_presets,
)

PLUGIN_ID = "herlive.persona-studio"
ACTION_ID = "persona_modal"
STATE_FILENAME = "persona_state.json"

PROFILE_KEYS: tuple[str, ...] = (
    "preset",
    "user_name",
    "proactivity",
    "verbosity",
    "custom_prompt",
)

DEFAULT_PROFILE: dict[str, str] = {
    "preset": DEFAULT_PRESET_ID,
    "user_name": "",
    "proactivity": "preset_default",
    "verbosity": "preset_default",
    "custom_prompt": "",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def normalize_profile(raw: dict[str, Any] | None) -> dict[str, str]:
    """Validate and coerce profile fields to canonical schema values."""
    src = raw if isinstance(raw, dict) else {}
    raw_preset = str(src.get("preset") or src.get("active_preset") or DEFAULT_PRESET_ID).strip()
    preset = raw_preset if raw_preset in VALID_PRESET_IDS else DEFAULT_PRESET_ID

    raw_proactivity = str(src.get("proactivity") or "preset_default").strip()
    proactivity = (
        raw_proactivity if raw_proactivity in VALID_PROACTIVITY_SETTINGS else "preset_default"
    )

    raw_verbosity = str(src.get("verbosity") or "preset_default").strip()
    verbosity = (
        raw_verbosity if raw_verbosity in VALID_VERBOSITY_SETTINGS else "preset_default"
    )

    user_name = sanitize_text(str(src.get("user_name") or ""), max_chars=80)
    custom_prompt = sanitize_text(str(src.get("custom_prompt") or ""), max_chars=1_500)
    return {
        "preset": preset,
        "user_name": user_name,
        "proactivity": proactivity,
        "verbosity": verbosity,
        "custom_prompt": custom_prompt,
    }


def compute_settings_fingerprint(settings_profile: dict[str, str]) -> str:
    """Compute a deterministic fingerprint over normalized plugin settings."""
    encoded = json.dumps(settings_profile, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


class PersonaStudioWorker:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._locale = "en"
        self._data_dir: Path | None = None
        self._profile: dict[str, str] = dict(DEFAULT_PROFILE)
        self._last_settings: dict[str, str] = dict(DEFAULT_PROFILE)
        self._settings_fingerprint = compute_settings_fingerprint(self._last_settings)
        self._presets_payload = serialize_presets()

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def _state_path(self) -> Path | None:
        if self._data_dir is None:
            return None
        return self._data_dir / STATE_FILENAME

    def _load_persisted_state_locked(self) -> dict[str, Any] | None:
        path = self._state_path()
        if path is None or not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return raw if isinstance(raw, dict) else None

    def _save_state_locked(self) -> None:
        path = self._state_path()
        if path is None:
            return
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            payload = {
                "schema_version": 1,
                "profile": dict(self._profile),
                "last_settings": dict(self._last_settings),
                "settings_fingerprint": self._settings_fingerprint,
                "updated_at_ms": _now_ms(),
            }
            tmp_path = path.parent / f".{STATE_FILENAME}.tmp"
            tmp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_path, path)
        except OSError as exc:
            sys.stderr.write(f"persona-studio: failed to persist state: {exc}\n")
            sys.stderr.flush()

    def _reconcile_settings_locked(self, settings: dict[str, Any]) -> None:
        incoming = normalize_profile(settings)
        incoming_fp = compute_settings_fingerprint(incoming)
        saved = self._load_persisted_state_locked()

        if saved is None:
            self._profile = dict(incoming)
            self._last_settings = dict(incoming)
            self._settings_fingerprint = incoming_fp
            self._save_state_locked()
            return

        saved_profile = normalize_profile(saved.get("profile"))
        saved_fp = str(saved.get("settings_fingerprint") or "")
        saved_last_raw = saved.get("last_settings")

        if saved_fp == incoming_fp:
            # Settings -> General did not change; preserve interactive modal selection.
            self._profile = saved_profile
            self._last_settings = dict(incoming)
            self._settings_fingerprint = incoming_fp
            return

        # Settings changed in HerLive Settings -> General: apply changed fields cleanly
        # while keeping untouched modal overrides intact when baseline settings exist.
        if isinstance(saved_last_raw, dict):
            prev_settings = normalize_profile(saved_last_raw)
            reconciled = dict(saved_profile)
            for key in PROFILE_KEYS:
                if incoming[key] != prev_settings[key]:
                    reconciled[key] = incoming[key]
            self._profile = reconciled
        else:
            self._profile = dict(incoming)

        self._last_settings = dict(incoming)
        self._settings_fingerprint = incoming_fp
        self._save_state_locked()

    def _compile_profile(self, profile: dict[str, str]) -> str:
        return compile_persona_instructions(
            profile["preset"],
            user_name=profile["user_name"],
            proactivity=profile["proactivity"],
            verbosity=profile["verbosity"],
            custom_prompt=profile["custom_prompt"],
            max_chars=DEFAULT_HOOK_MAX_CHARS,
        )

    def _build_panel_locked(self, *, preview: dict[str, Any] | None = None) -> dict[str, Any]:
        preset = get_preset(self._profile["preset"])
        compiled = self._compile_profile(self._profile)
        is_zh = self._locale.lower().startswith("zh")
        preset_label = preset.name_zh if is_zh else preset.name
        title = (
            f"助手人设 · {preset_label}"
            if is_zh
            else f"Assistant Personas · {preset_label}"
        )
        data: dict[str, Any] = {
            "active_preset": self._profile["preset"],
            "user_name": self._profile["user_name"],
            "proactivity": self._profile["proactivity"],
            "verbosity": self._profile["verbosity"],
            "custom_prompt": self._profile["custom_prompt"],
            "compiled_prompt": compiled,
            "compiled_chars": len(compiled),
            "max_chars": MAX_L1_CUSTOM_INSTRUCTIONS_CHARS,
            "presets": self._presets_payload,
        }
        if preview is not None:
            data["preview"] = preview

        return {
            "plugin_id": PLUGIN_ID,
            "action_id": ACTION_ID,
            "title": title,
            "badge": "",
            "updated_at_ms": _now_ms(),
            "data": data,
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
            raw_settings = params.get("settings")
            settings = raw_settings if isinstance(raw_settings, dict) else {}
            self._reconcile_settings_locked(settings)
            panel = self._build_panel_locked()

        self.notify("ui.update_panel", panel)
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "active_preset": panel["data"]["active_preset"],
            "ui_actions": [ACTION_ID],
        }

    def handle_settings_updated(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_settings = params.get("settings")
        if not isinstance(raw_settings, dict):
            return {"ok": True}
        with self._lock:
            merged_raw = {**self._last_settings, **raw_settings}
            incoming = normalize_profile(merged_raw)
            incoming_fp = compute_settings_fingerprint(incoming)
            for key in PROFILE_KEYS:
                if incoming[key] != self._last_settings[key]:
                    self._profile[key] = incoming[key]
            self._last_settings = dict(incoming)
            self._settings_fingerprint = incoming_fp
            self._save_state_locked()
            panel = self._build_panel_locked()
        self.notify("ui.update_panel", panel)
        return {"ok": True}

    def handle_hook(self, params: dict[str, Any]) -> dict[str, Any]:
        hook = str(params.get("hook") or "")
        if hook == "onSessionStart":
            with self._lock:
                compiled = self._compile_profile(self._profile)
            return {"custom_instructions": compiled}
        return {"ok": True}

    def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        event = str(params.get("event") or "refresh").strip()
        raw_payload = params.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}

        with self._lock:
            if event == "preview_profile":
                draft = normalize_profile({**self._profile, **payload})
                compiled = self._compile_profile(draft)
                raw_user = sanitize_text(str(payload.get("user_name") or ""), max_chars=200)
                raw_custom = sanitize_text(str(payload.get("custom_prompt") or ""), max_chars=3_000)
                unbounded = compile_persona_instructions(
                    draft["preset"],
                    user_name=draft["user_name"],
                    proactivity=draft["proactivity"],
                    verbosity=draft["verbosity"],
                    custom_prompt=draft["custom_prompt"],
                    max_chars=MAX_L1_CUSTOM_INSTRUCTIONS_CHARS,
                )
                clipped = (
                    len(raw_user) > 80
                    or len(raw_custom) > 1_500
                    or len(unbounded) > DEFAULT_HOOK_MAX_CHARS
                )
                return self._build_panel_locked(
                    preview={
                        "compiled_prompt": compiled,
                        "compiled_chars": len(compiled),
                        "clipped": clipped,
                    }
                )

            changed = False
            if event == "select_preset":
                candidate = str(
                    payload.get("preset")
                    or payload.get("id")
                    or payload.get("preset_id")
                    or ""
                ).strip()
                if candidate in VALID_PRESET_IDS:
                    self._profile["preset"] = candidate
                    changed = True
            elif event == "update_profile":
                if "preset" in payload or "active_preset" in payload:
                    cand = str(
                        payload.get("preset") or payload.get("active_preset") or ""
                    ).strip()
                    if cand in VALID_PRESET_IDS:
                        self._profile["preset"] = cand
                        changed = True
                if "user_name" in payload and payload["user_name"] is not None:
                    self._profile["user_name"] = sanitize_text(
                        str(payload["user_name"]), max_chars=80
                    )
                    changed = True
                if "proactivity" in payload:
                    cand_p = str(payload.get("proactivity") or "").strip()
                    if cand_p in VALID_PROACTIVITY_SETTINGS:
                        self._profile["proactivity"] = cand_p
                        changed = True
                if "verbosity" in payload:
                    cand_v = str(payload.get("verbosity") or "").strip()
                    if cand_v in VALID_VERBOSITY_SETTINGS:
                        self._profile["verbosity"] = cand_v
                        changed = True
                if "custom_prompt" in payload and payload["custom_prompt"] is not None:
                    self._profile["custom_prompt"] = sanitize_text(
                        str(payload["custom_prompt"]), max_chars=1_500
                    )
                    changed = True
            elif event == "reset_defaults":
                self._profile = dict(DEFAULT_PROFILE)
                changed = True

            if changed:
                self._save_state_locked()
            return self._build_panel_locked()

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
                sys.stderr.write(f"persona-studio: RPC {method} error: {exc}\n")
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
    return PersonaStudioWorker().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
