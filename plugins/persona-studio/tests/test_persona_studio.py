"""Unit and stdio worker integration tests for `herlive.persona-studio`."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
_TOMLLIB = importlib.import_module("tomllib")


def _load_plugin_module(module_name: str, file_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_PRESETS = _load_plugin_module("persona_studio_presets", PLUGIN_DIR / "presets.py")
DEFAULT_HOOK_MAX_CHARS = _PRESETS.DEFAULT_HOOK_MAX_CHARS
MAX_L1_CUSTOM_INSTRUCTIONS_CHARS = _PRESETS.MAX_L1_CUSTOM_INSTRUCTIONS_CHARS
PRESETS = _PRESETS.PRESETS
STATIC_PERSONALIZATION_HEADER = _PRESETS.STATIC_PERSONALIZATION_HEADER
VALID_PRESET_IDS = _PRESETS.VALID_PRESET_IDS
compile_persona_instructions = _PRESETS.compile_persona_instructions


class _StdioWorkerHarness:
    """Thin newline-delimited JSON-RPC 2.0 client for testing `worker.py` over stdio."""

    def __init__(self, script_path: Path) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, str(script_path)],
            cwd=str(script_path.parent),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._buf = bytearray()
        self._seq = 0
        self.notifications: list[dict[str, Any]] = []

    def _read_line(self, timeout_s: float = 4.0) -> dict[str, Any]:
        assert self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        deadline = time.monotonic() + timeout_s
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw = bytes(self._buf[: nl + 1])
                del self._buf[: nl + 1]
                return json.loads(raw.decode("utf-8"))
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("Timed out reading JSON-RPC line from persona-studio worker")
            ready, _, _ = select.select([fd], [], [], rem)
            if not ready:
                raise TimeoutError("Timed out waiting for persona-studio worker stdout")
            chunk = os.read(fd, 65_536)
            if not chunk:
                err = ""
                if self._proc.stderr is not None:
                    err = self._proc.stderr.read(512).decode("utf-8", errors="replace")
                raise RuntimeError(f"Worker exited unexpectedly: {err}")
            self._buf.extend(chunk)

    def send_notification(self, method: str, params: dict[str, Any]) -> None:
        assert self._proc.stdin is not None
        wire = (
            json.dumps(
                {"jsonrpc": "2.0", "method": method, "params": params},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )
        self._proc.stdin.write(wire.encode("utf-8"))
        self._proc.stdin.flush()

    def wait_for_notification(
        self, predicate: Any, *, timeout_s: float = 4.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        while True:
            for item in reversed(self.notifications):
                if predicate(item):
                    return item
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("Timed out waiting for persona-studio notification")
            msg = self._read_line(timeout_s=rem)
            if "id" not in msg:
                self.notifications.append(msg)

    def call(
        self, method: str, params: dict[str, Any], *, timeout_s: float = 4.0
    ) -> dict[str, Any]:
        assert self._proc.stdin is not None
        self._seq += 1
        req_id = self._seq
        wire = (
            json.dumps(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )
        self._proc.stdin.write(wire.encode("utf-8"))
        self._proc.stdin.flush()
        deadline = time.monotonic() + timeout_s
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"Timed out waiting for reply to {method}")
            msg = self._read_line(timeout_s=rem)
            if "id" not in msg:
                self.notifications.append(msg)
                continue
            if msg.get("id") != req_id:
                continue
            if msg.get("error") is not None:
                raise RuntimeError(f"RPC error on {method}: {msg['error']}")
            return msg["result"]

    def close(self) -> int:
        try:
            if self._proc.poll() is None:
                self.call("shutdown", {})
                if self._proc.stdin is not None and not self._proc.stdin.closed:
                    self._proc.stdin.close()
                self._proc.wait(timeout=3.0)
            return int(self._proc.returncode or 0)
        finally:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=1.5)
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


def test_manifest_contract_and_personalization_header_alignment() -> None:
    manifest = _TOMLLIB.loads((PLUGIN_DIR / "herlive-plugin.toml").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["id"] == "herlive.persona-studio"
    assert manifest["name"] == "Assistant Personas"
    assert manifest["version"] == "1.0.2"
    assert manifest["i18n"]["zh-CN"]["name"] == "助手人设"
    assert manifest["settings"]["mount_section"] == "general"
    assert manifest["contributes"]["personalization"]["template"] == STATIC_PERSONALIZATION_HEADER
    assert manifest["contributes"]["hooks"]["lifecycle"] == ["onSessionStart"]

    preset_field = next(
        f for f in manifest["settings"]["fields"] if f["key"] == "preset"
    )
    option_ids = tuple(opt["id"] for opt in preset_field["options"])
    assert option_ids == VALID_PRESET_IDS

    zh_settings = manifest["i18n"]["zh-CN"]["settings"]
    assert set(zh_settings.keys()) == {
        "preset",
        "user_name",
        "proactivity",
        "verbosity",
        "custom_prompt",
    }
    assert set(zh_settings["preset"]["options"].keys()) == set(VALID_PRESET_IDS)


@pytest.mark.parametrize("preset_id", VALID_PRESET_IDS)
def test_all_eight_presets_compile_cleanly_within_l1_budget(preset_id: str) -> None:
    assert len(PRESETS) == 8
    compiled = compile_persona_instructions(
        preset_id,
        user_name="Kermit",
        proactivity="preset_default",
        verbosity="preset_default",
        custom_prompt="Always cite exact filenames when discussing code.",
    )
    assert preset_id in compiled
    assert "Kermit" in compiled
    assert "Always cite exact filenames" in compiled
    assert len(compiled) <= DEFAULT_HOOK_MAX_CHARS

    # Simulate Run.initial_env_fields() merging static personalization + hook output.
    combined = f"{STATIC_PERSONALIZATION_HEADER}\n\n{compiled}"
    assert len(combined) <= MAX_L1_CUSTOM_INSTRUCTIONS_CHARS


def test_compile_enforces_hard_2000_char_cap_with_huge_custom_prompt() -> None:
    huge_prompt = "Rule: stay concise and verify every edit. " * 200
    compiled = compile_persona_instructions(
        "pair_programmer",
        user_name="A" * 120,
        proactivity="high",
        verbosity="detailed",
        custom_prompt=huge_prompt,
    )
    assert len(compiled) <= DEFAULT_HOOK_MAX_CHARS
    combined = f"{STATIC_PERSONALIZATION_HEADER}\n\n{compiled}"
    assert len(combined) <= MAX_L1_CUSTOM_INSTRUCTIONS_CHARS
    assert "Proactivity (high):" in compiled
    assert "Verbosity (detailed):" in compiled

    # Explicit max_chars=2000 is also strictly respected.
    explicit = compile_persona_instructions(
        "custom",
        custom_prompt=huge_prompt,
        max_chars=2_000,
    )
    assert len(explicit) <= 2_000


def test_worker_on_session_start_modal_persistence_and_settings_reconciliation(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "persona-data"
    base_settings = {
        "preset": "careful_copilot",
        "user_name": "",
        "proactivity": "preset_default",
        "verbosity": "preset_default",
        "custom_prompt": "",
    }

    # 1. Start worker, verify initial panel & onSessionStart, then edit via modal actions.
    worker = _StdioWorkerHarness(PLUGIN_DIR / "worker.py")
    try:
        init_res = worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.persona-studio",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": base_settings,
                "permissions": [
                    "personalization:inject",
                    "hook:lifecycle",
                    "ui:header_action",
                    "ui:modal",
                ],
            },
        )
        assert init_res["ok"] is True
        assert init_res["active_preset"] == "careful_copilot"
        init_panels = [
            n["params"] for n in worker.notifications if n.get("method") == "ui.update_panel"
        ]
        assert init_panels
        assert init_panels[-1]["badge"] == ""
        assert init_panels[-1]["title"] == "Assistant Personas · Careful Copilot"

        worker.notifications.clear()
        panel = worker.call(
            "ui.action",
            {
                "action_id": "persona_modal",
                "event": "select_preset",
                "payload": {"preset": "mind_reader"},
            },
        )
        assert not [n for n in worker.notifications if n.get("method") == "ui.update_panel"]
        assert panel["blocks"] == []
        data = panel["data"]
        assert data["active_preset"] == "mind_reader"
        assert data["max_chars"] == 2_000
        assert data["compiled_chars"] == len(data["compiled_prompt"])
        assert len(data["presets"]) == 8
        assert panel["badge"] == ""
        assert panel["title"] == "Assistant Personas · Mind Reader"

        # Zero-persistence preview_profile compiles unsaved draft without mutating state.
        preview_panel = worker.call(
            "ui.action",
            {
                "action_id": "persona_modal",
                "event": "preview_profile",
                "payload": {
                    "user_name": "Temporary",
                    "custom_prompt": "Unsaved preview rule.",
                },
            },
        )
        assert "Temporary" in preview_panel["data"]["preview"]["compiled_prompt"]
        assert "Unsaved preview rule." in preview_panel["data"]["preview"]["compiled_prompt"]
        assert preview_panel["data"]["user_name"] == ""
        assert preview_panel["data"]["custom_prompt"] == ""

        panel = worker.call(
            "ui.action",
            {
                "action_id": "persona_modal",
                "event": "update_profile",
                "payload": {
                    "user_name": "Kermit",
                    "verbosity": "terse",
                    "custom_prompt": "Prefer metric units.",
                },
            },
        )
        assert panel["data"]["user_name"] == "Kermit"
        assert panel["data"]["verbosity"] == "terse"
        assert "Prefer metric units." in panel["data"]["compiled_prompt"]

        hook_res = worker.call(
            "hook.invoke",
            {"hook": "onSessionStart", "payload": {"session_id": "sess-1"}},
        )
        instr = hook_res["custom_instructions"]
        assert "Mind Reader (mind_reader)" in instr
        assert "Kermit" in instr
        assert "Prefer metric units." in instr
        assert len(f"{STATIC_PERSONALIZATION_HEADER}\n\n{instr}") <= 2_000
    finally:
        assert worker.close() == 0

    assert (data_dir / "persona_state.json").is_file()

    # 2. Restart with identical settings -> modal overrides must persist seamlessly.
    worker2 = _StdioWorkerHarness(PLUGIN_DIR / "worker.py")
    try:
        init2 = worker2.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.persona-studio",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": base_settings,
            },
        )
        assert init2["active_preset"] == "mind_reader"
        opened = worker2.call(
            "ui.action",
            {"action_id": "persona_modal", "event": "open", "payload": {}},
        )
        assert opened["data"]["active_preset"] == "mind_reader"
        assert opened["data"]["user_name"] == "Kermit"
        assert opened["data"]["custom_prompt"] == "Prefer metric units."
    finally:
        assert worker2.close() == 0

    # 3. Restart after user edits Settings -> General (`preset` changed to `screen_tutor`).
    updated_settings = {**base_settings, "preset": "screen_tutor"}
    worker3 = _StdioWorkerHarness(PLUGIN_DIR / "worker.py")
    try:
        init3 = worker3.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.persona-studio",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": updated_settings,
            },
        )
        assert init3["active_preset"] == "screen_tutor"
        refreshed = worker3.call(
            "ui.action",
            {"action_id": "persona_modal", "event": "refresh", "payload": {}},
        )
        assert refreshed["data"]["active_preset"] == "screen_tutor"
        # Untouched modal custom fields remain intact during partial settings reconciliation.
        assert refreshed["data"]["user_name"] == "Kermit"

        # Verify reset_defaults clears modal overrides cleanly.
        reset_panel = worker3.call(
            "ui.action",
            {"action_id": "persona_modal", "event": "reset_defaults", "payload": {}},
        )
        assert reset_panel["data"]["active_preset"] == "careful_copilot"
        assert reset_panel["badge"] == ""
        assert reset_panel["title"] == "Assistant Personas · Careful Copilot"
        assert reset_panel["data"]["user_name"] == ""
        assert reset_panel["data"]["proactivity"] == "preset_default"
        assert reset_panel["data"]["verbosity"] == "preset_default"
        assert reset_panel["data"]["custom_prompt"] == ""
    finally:
        assert worker3.close() == 0


def test_worker_zh_locale_in_memory_mode_and_preset_payload_schema() -> None:
    worker = _StdioWorkerHarness(PLUGIN_DIR / "worker.py")
    try:
        init_res = worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.persona-studio",
                "locale": "zh-CN",
                "settings": {"preset": "pair_programmer"},
            },
        )
        assert init_res["ok"] is True
        assert init_res["active_preset"] == "pair_programmer"

        # Invalid preset selection is safely ignored without corrupting state.
        panel = worker.call(
            "ui.action",
            {
                "action_id": "persona_modal",
                "event": "select_preset",
                "payload": {"preset": "nonexistent_persona"},
            },
        )
        assert panel["title"] == "助手人设 · 结对工程师"
        assert panel["badge"] == ""
        assert panel["data"]["active_preset"] == "pair_programmer"

        expected_keys = {
            "id",
            "name",
            "name_zh",
            "tagline",
            "tagline_zh",
            "proactivity",
            "verbosity",
            "traits",
            "traits_zh",
            "instructions",
        }
        presets = panel["data"]["presets"]
        assert len(presets) == 8
        for item in presets:
            assert set(item.keys()) == expected_keys
            assert len(item["traits"]) == 3
            assert len(item["traits_zh"]) == 3
            assert item["proactivity"] in ("low", "balanced", "high")
            assert item["verbosity"] in ("terse", "balanced", "detailed")
    finally:
        assert worker.close() == 0


def test_settings_updated_hot_reloads_profile_and_pushes_panel(tmp_path: Path) -> None:
    worker = _StdioWorkerHarness(PLUGIN_DIR / "worker.py")
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.persona-studio",
                "locale": "en",
                "data_dir": str(tmp_path / "persona-live"),
                "settings": {
                    "preset": "careful_copilot",
                    "user_name": "",
                    "proactivity": "preset_default",
                    "verbosity": "preset_default",
                    "custom_prompt": "",
                },
            },
        )
        # Apply a modal override for `user_name`.
        worker.call(
            "ui.action",
            {
                "action_id": "persona_modal",
                "event": "update_profile",
                "payload": {"user_name": "Kermit"},
            },
        )
        worker.notifications.clear()

        # Hot-update Settings via JSON-RPC notification without restarting worker.
        worker.send_notification(
            "settings.updated",
            {
                "settings": {
                    "preset": "pair_programmer",
                    "verbosity": "terse",
                    "custom_prompt": "Always keep edits concise.",
                }
            },
        )
        notif = worker.wait_for_notification(
            lambda m: m.get("method") == "ui.update_panel"
            and (m.get("params") or {}).get("data", {}).get("active_preset")
            == "pair_programmer"
        )
        panel = notif["params"]
        assert panel["title"] == "Assistant Personas · Pair Programmer"
        assert panel["data"]["user_name"] == "Kermit"
        assert panel["data"]["verbosity"] == "terse"
        assert "Always keep edits concise." in panel["data"]["compiled_prompt"]

        hook_res = worker.call(
            "hook.invoke",
            {"hook": "onSessionStart", "payload": {"session_id": "sess-live"}},
        )
        assert "Pair Programmer (pair_programmer)" in hook_res["custom_instructions"]
        assert "Kermit" in hook_res["custom_instructions"]
        assert "Always keep edits concise." in hook_res["custom_instructions"]
    finally:
        assert worker.close() == 0
