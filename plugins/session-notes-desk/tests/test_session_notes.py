"""Comprehensive unit and subprocess JSON-RPC integration tests for `herlive.session-notes-desk`."""

from __future__ import annotations

import importlib.util
import json
import os
import select
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import tomllib

PLUGIN_DIR = Path(__file__).resolve().parents[1]
WORKER_PATH = PLUGIN_DIR / "worker.py"
STORE_PATH = PLUGIN_DIR / "store.py"
MANIFEST_PATH = PLUGIN_DIR / "herlive-plugin.toml"


def _load_store_module() -> Any:
    spec = importlib.util.spec_from_file_location("session_notes_desk_store", STORE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WorkerHarness:
    """Drives the real `worker.py` subprocess over stdio JSON-RPC 2.0 with simulated host RPCs."""

    def __init__(
        self,
        *,
        host_handler: Callable[[str, dict[str, Any]], tuple[bool, Any]] | None = None,
        interleave_on_host_call: Callable[[WorkerHarness], None] | None = None,
    ) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, str(WORKER_PATH)],
            cwd=str(PLUGIN_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        self._buf = bytearray()
        self._seq = 0
        self.notifications: list[dict[str, Any]] = []
        self.host_calls: list[dict[str, Any]] = []
        self._host_handler = host_handler
        self._interleave_on_host_call = interleave_on_host_call
        self._interleaved_once = False

    def send_raw(self, msg: dict[str, Any]) -> None:
        assert self._proc.stdin is not None
        wire = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(wire)
        self._proc.stdin.flush()

    def _read_line(self, *, timeout_s: float = 5.0) -> dict[str, Any]:
        assert self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        deadline = time.monotonic() + timeout_s
        while True:
            nl = self._buf.find(b"\n")
            if nl != -1:
                raw = bytes(self._buf[: nl + 1])
                del self._buf[: nl + 1]
                parsed = json.loads(raw.decode("utf-8"))
                assert isinstance(parsed, dict)
                return parsed
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stderr_tail = ""
                if self._proc.stderr is not None:
                    r, _, _ = select.select([self._proc.stderr.fileno()], [], [], 0.05)
                    if r:
                        stderr_tail = os.read(self._proc.stderr.fileno(), 2048).decode(
                            "utf-8", errors="replace"
                        )
                raise TimeoutError(f"Timed out waiting for worker JSON-RPC line ({stderr_tail})")
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                raise TimeoutError("Timed out waiting for worker stdout")
            chunk = os.read(fd, 65_536)
            if not chunk:
                raise RuntimeError("Worker closed stdout unexpectedly")
            self._buf.extend(chunk)

    def _handle_worker_inbound(self, msg: dict[str, Any]) -> None:
        method = str(msg["method"])
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "id" not in msg:
            self.notifications.append(msg)
            return

        self.host_calls.append(msg)
        if self._interleave_on_host_call is not None and not self._interleaved_once:
            self._interleaved_once = True
            self._interleave_on_host_call(self)

        req_id = msg["id"]
        if self._host_handler is None:
            self.send_raw(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"No host handler for {method}"},
                }
            )
            return
        ok, payload = self._host_handler(method, params)
        if ok:
            self.send_raw({"jsonrpc": "2.0", "id": req_id, "result": payload})
        else:
            self.send_raw(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32000, "message": str(payload)},
                }
            )

    def call(
        self, method: str, params: dict[str, Any], *, timeout_s: float = 5.0
    ) -> dict[str, Any]:
        self._seq += 1
        req_id = self._seq
        self.send_raw({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        return self.await_reply(req_id, timeout_s=timeout_s)

    def send_request_async(self, method: str, params: dict[str, Any]) -> int:
        self._seq += 1
        req_id = self._seq
        self.send_raw({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        return req_id

    def await_reply(self, req_id: int, *, timeout_s: float = 5.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        stashed: dict[int, dict[str, Any]] = getattr(self, "_stashed_replies", {})
        if req_id in stashed:
            msg = stashed.pop(req_id)
            if msg.get("error") is not None:
                raise RuntimeError(f"Worker RPC error: {msg['error']}")
            result = msg.get("result")
            assert isinstance(result, dict)
            return result
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for reply id={req_id}")
            msg = self._read_line(timeout_s=remaining)
            if "method" in msg:
                self._handle_worker_inbound(msg)
                continue
            reply_id = msg.get("id")
            if reply_id != req_id:
                stashed[reply_id] = msg
                self._stashed_replies = stashed
                continue
            if msg.get("error") is not None:
                raise RuntimeError(f"Worker RPC error: {msg['error']}")
            result = msg.get("result")
            assert isinstance(result, dict)
            return result

    def shutdown_and_close(self) -> int:
        try:
            if self._proc.poll() is None:
                res = self.call("shutdown", {})
                assert res == {"ok": True}
                if self._proc.stdin is not None and not self._proc.stdin.closed:
                    self._proc.stdin.close()
                return self._proc.wait(timeout=3.0)
            return self._proc.returncode or 0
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


def test_manifest_matches_official_contract() -> None:
    manifest = tomllib.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["id"] == "herlive.session-notes-desk"
    assert manifest["name"] == "Notes & Tasks"
    assert manifest["version"] == "1.0.2"
    assert manifest["author"] == "HerLive Team"
    assert manifest["min_core_protocol"] == 1
    assert set(manifest["permissions"]) == {
        "ui:header_action",
        "ui:stage",
        "context:meta",
        "context:transcript",
        "context:notes",
        "tool:register",
        "session:inject_event",
        "hook:observe",
    }
    assert manifest["artwork"] == {
        "cover": "assets/cover.svg",
        "cover_dark": "assets/cover-dark.svg",
        "tone": "#397366",
        "tint": "#bbd9d0",
    }
    assert manifest["i18n"]["zh-CN"]["name"] == "会议纪要与待办"
    assert manifest["i18n"]["zh-CN"]["ui_actions"]["notes_desk"] == {
        "label": "纪要与待办",
        "title": "会议纪要与待办",
    }
    assert manifest["settings"]["mount_section"] == "general"
    field_keys = [field["key"] for field in manifest["settings"]["fields"]]
    assert field_keys == ["default_template", "auto_capture_notes", "default_owner"]

    ui_action = manifest["contributes"]["ui_actions"][0]
    assert ui_action["id"] == "notes_desk"
    assert ui_action["mode"] == "stage"
    assert ui_action["renderer"] == "iframe"
    assert ui_action["entry"] == "ui/index.html"
    assert ui_action["default_badge"] == ""

    tools = {t["name"]: t for t in manifest["contributes"]["external_tools"]}
    assert set(tools) == {"append_session_note", "add_action_item", "toggle_action_item"}
    for tool in tools.values():
        assert tool["is_read_only"] is False
        assert tool["focus_impact"] == "unaffected"
        assert tool["freshness_policy"] == "always"
        assert tool["visual_freshness_policy"] == "always"
        assert tool["counts_toward_budget"] is False
        assert tool["parks_pointer"] is False
        assert tool["timeout_ms"] == 5000

    assert manifest["contributes"]["hooks"] == {"observe": ["onTranscriptUpdate"]}
    assert manifest["contributes"]["runtime"] == {
        "command": ["python3", "worker.py"],
        "timeout_ms": 10000,
    }


def test_store_templates_persistence_and_panel_size_cap(tmp_path: Path) -> None:
    store_mod = _load_store_module()

    en_store = store_mod.NotesDeskStore(data_dir=tmp_path / "en", locale="en")
    en_data = en_store.snapshot_data()
    assert len(en_data["notes"]) == 1
    assert "Welcome" in en_data["notes"][0]["title"]
    assert en_store.badge() == ""

    for template_id in ("meeting_minutes", "research_log", "standup_brief", "blank"):
        created = en_store.create_note(template=template_id)
        assert created["id"].startswith("note_")

    zh_store = store_mod.NotesDeskStore(
        data_dir=tmp_path / "zh", locale="zh-CN", default_owner="Lin"
    )
    zh_data = zh_store.snapshot_data()
    assert "欢迎" in zh_data["notes"][0]["title"]
    zh_note = zh_store.create_note(template="standup_brief")
    assert zh_note["title"] == "站会简报"
    assert "## 已完成" in zh_note["body"]

    # Panel payload size stays strictly below HerLive's 256 KB ceiling even with huge notes.
    for i in range(18):
        n = en_store.create_note(title=f"Large Note {i}", template="blank")
        en_store.save_note(note_id=n["id"], body=("Line of dense meeting notes.\n" * 800))
    snapshot = en_store.snapshot_data()
    encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(encoded) < 256 * 1024


def test_worker_note_crud_actions_badge_and_persistence_across_restart(tmp_path: Path) -> None:
    data_dir = tmp_path / "desk_data"
    harness = WorkerHarness()
    try:
        init_res = harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": {
                    "default_template": "meeting_minutes",
                    "auto_capture_notes": True,
                    "default_owner": "Alex",
                },
            },
        )
        assert init_res["ok"] is True
        assert set(init_res["tools"]) == {
            "append_session_note",
            "add_action_item",
            "toggle_action_item",
        }
        assert any(n["method"] == "ui.update_panel" for n in harness.notifications)

        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "open", "payload": {}}
        )
        assert panel["badge"] == ""
        starter_id = panel["data"]["active_note_id"]
        assert len(panel["data"]["notes"]) == 1

        # Create, save, pin, tag, and select notes.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "create_note",
                "payload": {"title": "Q4 Launch Sync", "template": "research_log"},
            },
        )
        q4_id = panel["data"]["active_note_id"]
        assert q4_id != starter_id
        q4_note = next(n for n in panel["data"]["notes"] if n["id"] == q4_id)
        assert q4_note["title"] == "Q4 Launch Sync"
        assert "## Question & Scope" in q4_note["body"]

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "save_note",
                "payload": {
                    "note_id": q4_id,
                    "title": "Q4 Launch Sync Final",
                    "body": "## Decisions\n\n- Ship plugin registry v1.",
                    "tags": ["launch", "q4", "launch"],
                    "pinned": True,
                },
            },
        )
        q4_note = next(n for n in panel["data"]["notes"] if n["id"] == q4_id)
        assert q4_note["title"] == "Q4 Launch Sync Final"
        assert q4_note["tags"] == ["launch", "q4"]
        assert q4_note["pinned"] is True
        assert panel["data"]["notes"][0]["id"] == q4_id

        # Action item lifecycle + default_owner + badge counter updates.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "add_action",
                "payload": {
                    "note_id": q4_id,
                    "title": "Verify macOS build checksum",
                    "priority": "high",
                    "due": "2026-01-12",
                },
            },
        )
        assert panel["badge"] == "1"
        act1 = panel["data"]["actions"][0]
        assert act1["owner"] == "Alex"
        assert act1["priority"] == "high"
        assert act1["done"] is False
        assert act1["completed_at_ms"] is None

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "add_action",
                "payload": {"title": "Draft changelog", "owner": "Sam", "priority": "low"},
            },
        )
        assert panel["badge"] == "2"
        act2 = panel["data"]["actions"][1]

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "update_action",
                "payload": {"item_id": act2["id"], "priority": "medium", "due": "Friday"},
            },
        )
        updated_act2 = next(a for a in panel["data"]["actions"] if a["id"] == act2["id"])
        assert updated_act2["priority"] == "medium"
        assert updated_act2["due"] == "Friday"

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "toggle_action",
                "payload": {"item_id": act1["id"]},
            },
        )
        assert panel["badge"] == "1"
        toggled_act1 = next(a for a in panel["data"]["actions"] if a["id"] == act1["id"])
        assert toggled_act1["done"] is True
        assert isinstance(toggled_act1["completed_at_ms"], int)

        # Export Markdown with YAML frontmatter and checklist.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "export_markdown",
                "payload": {"note_id": q4_id},
            },
        )
        export_doc = panel["data"]["last_export"]
        assert export_doc is not None
        assert export_doc["note_id"] == q4_id
        assert export_doc["filename"] == "q4-launch-sync-final.md"
        assert 'title: "Q4 Launch Sync Final"' in export_doc["markdown"]
        assert "- [x] Verify macOS build checksum" in export_doc["markdown"]
        assert "- [ ] Draft changelog (@Sam · medium · due Friday)" in export_doc["markdown"]

        # Clear completed + delete action + select & delete starter note.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "clear_completed",
                "payload": {"note_id": q4_id},
            },
        )
        assert [a["id"] for a in panel["data"]["actions"]] == [act2["id"]]
        assert panel["badge"] == "1"

        panel = harness.call(
            "ui.action",
            {"action_id": "notes_desk", "event": "select_note", "payload": {"note_id": starter_id}},
        )
        assert panel["data"]["active_note_id"] == starter_id

        panel = harness.call(
            "ui.action",
            {"action_id": "notes_desk", "event": "delete_note", "payload": {"note_id": starter_id}},
        )
        assert panel["data"]["active_note_id"] == q4_id
        assert len(panel["data"]["notes"]) == 1

        rc = harness.shutdown_and_close()
        assert rc == 0
    finally:
        harness.shutdown_and_close()

    # Restart a fresh worker process against the same data_dir and verify atomic persistence.
    assert (data_dir / "notes_desk.json").is_file()
    restarted = WorkerHarness()
    try:
        restarted.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": {},
            },
        )
        panel = restarted.call(
            "ui.action", {"action_id": "notes_desk", "event": "refresh", "payload": {}}
        )
        assert panel["data"]["active_note_id"] == q4_id
        assert len(panel["data"]["notes"]) == 1
        assert panel["data"]["notes"][0]["title"] == "Q4 Launch Sync Final"
        assert panel["badge"] == "1"
        assert len(panel["data"]["actions"]) == 1
        assert panel["data"]["actions"][0]["title"] == "Draft changelog"

        # Delete final action item and verify badge returns to empty string.
        panel = restarted.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "delete_action",
                "payload": {"item_id": panel["data"]["actions"][0]["id"]},
            },
        )
        assert panel["badge"] == ""
        assert panel["data"]["actions"] == []
        assert restarted.shutdown_and_close() == 0
    finally:
        restarted.shutdown_and_close()


def test_worker_external_tools_and_localized_zh_cn(tmp_path: Path) -> None:
    harness = WorkerHarness()
    try:
        harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "zh-CN",
                "data_dir": str(tmp_path / "zh_data"),
                "settings": {"default_template": "meeting_minutes", "default_owner": "陈默"},
            },
        )
        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "open", "payload": {}}
        )
        assert panel["title"] == "会议纪要与待办"
        assert "欢迎" in panel["data"]["notes"][0]["title"]

        # Create a Chinese meeting note and append under an existing heading via tool.execute.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "create_note",
                "payload": {"template": "meeting_minutes"},
            },
        )
        note_id = panel["data"]["active_note_id"]

        res_append = harness.call(
            "tool.execute",
            {
                "tool": "append_session_note",
                "action_id": "T1",
                "generation": 1,
                "args": {
                    "content": "- 确认周五发布插件市场 v1。",
                    "heading": "关键结论",
                    "note_id": note_id,
                },
            },
        )
        assert res_append["status"] == "verified"
        assert res_append["delivery"] == "delivered"

        res_add = harness.call(
            "tool.execute",
            {
                "tool": "add_action_item",
                "action_id": "T2",
                "generation": 1,
                "args": {
                    "title": "补充 CI 校验脚本",
                    "priority": "high",
                    "due": "周五前",
                    "note_id": note_id,
                },
            },
        )
        assert res_add["status"] == "verified"

        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "refresh", "payload": {}}
        )
        note = next(n for n in panel["data"]["notes"] if n["id"] == note_id)
        assert "- 确认周五发布插件市场 v1。" in note["body"]
        assert panel["badge"] == "1"
        item = panel["data"]["actions"][0]
        assert item["owner"] == "陈默"

        res_toggle = harness.call(
            "tool.execute",
            {
                "tool": "toggle_action_item",
                "action_id": "T3",
                "generation": 2,
                "args": {"item_id": item["id"], "done": True},
            },
        )
        assert res_toggle["status"] == "verified"

        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "refresh", "payload": {}}
        )
        assert panel["badge"] == ""
        assert panel["data"]["actions"][0]["done"] is True

        # Unknown item / unknown note / missing required args return structured error receipts.
        err_note = harness.call(
            "tool.execute",
            {
                "tool": "append_session_note",
                "action_id": "T4",
                "generation": 2,
                "args": {"content": "orphan", "note_id": "note_missing"},
            },
        )
        assert err_note["status"] == "error"
        assert err_note["error_code"] == "note_not_found"

        err_item = harness.call(
            "tool.execute",
            {
                "tool": "toggle_action_item",
                "action_id": "T5",
                "generation": 2,
                "args": {"item_id": "act_missing"},
            },
        )
        assert err_item["status"] == "error"
        assert err_item["error_code"] == "action_not_found"

        assert harness.shutdown_and_close() == 0
    finally:
        harness.shutdown_and_close()


def test_worker_bidirectional_pull_transcript_interleaved_hook_and_send_to_call(
    tmp_path: Path,
) -> None:
    live_state = {"live": True}
    sent_events: list[dict[str, Any]] = []

    def host_handler(method: str, params: dict[str, Any]) -> tuple[bool, Any]:
        if method == "context.read":
            scope = params.get("scope")
            if scope == "context:meta":
                return (
                    True,
                    {
                        "live": live_state["live"],
                        "session_id": "sess_live_42" if live_state["live"] else None,
                        "active_surface": "cua_driver",
                    },
                )
            if scope == "context:transcript":
                return (
                    True,
                    {
                        "items": [
                            {
                                "role": "user",
                                "text": "Let's finalize the release checklist.",
                                "ts_ms": 1000,
                            },
                            {
                                "role": "assistant",
                                "text": "I can track the open owners now.",
                                "ts_ms": 2000,
                            },
                        ]
                    },
                )
            if scope == "context:notes":
                return (
                    True,
                    {
                        "notes": [{"text": "Remember to sign macOS bundle.", "ts_ms": 1500}],
                        "summary": None,
                    },
                )
            return False, f"Unknown scope {scope}"

        if method == "session.external_event":
            sent_events.append(params)
            return True, {"ok": live_state["live"]}

        return False, f"Unsupported host method {method}"

    interleaved_reply_ids: list[int] = []

    def interleave_hook(h: WorkerHarness) -> None:
        # While worker is mid-flight waiting on `context.read`, send an interleaved hook!
        rid = h.send_request_async(
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {"role": "user", "text": "Interleaved live utterance", "ts_ms": 2500},
            },
        )
        interleaved_reply_ids.append(rid)

    harness = WorkerHarness(
        host_handler=host_handler,
        interleave_on_host_call=interleave_hook,
    )
    try:
        harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "en",
                "data_dir": str(tmp_path / "live_data"),
                "settings": {"auto_capture_notes": True},
            },
        )

        # Bidirectional worker->host `context.read` survives interleaved hook without deadlock.
        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "pull_transcript", "payload": {}}
        )
        assert interleaved_reply_ids
        hook_reply = harness.await_reply(interleaved_reply_ids[0])
        assert hook_reply == {"ok": True}

        assert panel["data"]["session_meta"] == {
            "live": True,
            "session_id": "sess_live_42",
            "active_surface": "cua_driver",
        }
        texts = [item["text"] for item in panel["data"]["transcript_feed"]]
        assert "Let's finalize the release checklist." in texts
        assert "I can track the open owners now." in texts
        assert "Interleaved live utterance" in texts
        assert panel["data"]["host_notes"] == [
            {"text": "Remember to sign macOS bundle.", "ts_ms": 1500}
        ]
        assert "Synced" in panel["data"]["notice"]

        # Append both transcript excerpt and host note excerpt into active note.
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "append_excerpt",
                "payload": {
                    "role": "user",
                    "text": "Let's finalize the release checklist.",
                },
            },
        )
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "append_excerpt",
                "payload": {
                    "role": "host",
                    "text": "Remember to sign macOS bundle.",
                },
            },
        )
        active_note = next(
            n for n in panel["data"]["notes"] if n["id"] == panel["data"]["active_note_id"]
        )
        assert "> **User**: Let's finalize the release checklist." in active_note["body"]
        assert "> **Host note**: Remember to sign macOS bundle." in active_note["body"]

        # Add an action and send summary + open_actions back via `session.external_event`.
        harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "add_action",
                "payload": {
                    "title": "Publish registry archive",
                    "owner": "Kai",
                    "priority": "high",
                },
            },
        )

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "send_to_call",
                "payload": {"mode": "summary"},
            },
        )
        assert "Sent note summary" in panel["data"]["notice"]
        assert len(sent_events) == 1
        assert sent_events[0]["wake_policy"] == "idle_only"
        assert "Publish registry archive" in sent_events[0]["content"]
        assert len(sent_events[0]["content"]) <= 2000

        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "send_to_call",
                "payload": {"mode": "open_actions"},
            },
        )
        assert "Sent open actions" in panel["data"]["notice"]
        assert len(sent_events) == 2
        assert sent_events[1]["wake_policy"] == "idle_only"
        assert "@Kai" in sent_events[1]["content"]

        # Simulate offline / no active call: `send_to_call` reports gracefully.
        live_state["live"] = False
        panel = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "send_to_call",
                "payload": {"mode": "summary"},
            },
        )
        assert "No active call" in panel["data"]["notice"]

        assert harness.shutdown_and_close() == 0
    finally:
        harness.shutdown_and_close()


def test_observe_hook_respects_auto_capture_notes_setting() -> None:
    harness = WorkerHarness()
    try:
        harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "en",
                "settings": {"auto_capture_notes": False},
            },
        )
        res = harness.call(
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {"role": "user", "text": "Should not be captured"},
            },
        )
        assert res == {"ok": True}
        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "refresh", "payload": {}}
        )
        assert panel["data"]["transcript_feed"] == []

        # Also test graceful offline handling when host returns RPC errors for `pull_transcript`.
        panel = harness.call(
            "ui.action", {"action_id": "notes_desk", "event": "pull_transcript", "payload": {}}
        )
        assert "Could not pull session context" in panel["data"]["notice"]
        assert harness.shutdown_and_close() == 0
    finally:
        harness.shutdown_and_close()


def test_settings_updated_hot_reloads_store_config_without_restart(tmp_path: Path) -> None:
    harness = WorkerHarness()
    try:
        harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.session-notes-desk",
                "locale": "en",
                "data_dir": str(tmp_path / "notes-live"),
                "settings": {
                    "default_template": "meeting_minutes",
                    "auto_capture_notes": False,
                    "default_owner": "Alex",
                },
            },
        )
        # Before settings.updated, transcript auto-capture is off.
        harness.call(
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {"role": "user", "text": "Ignored before live reload"},
            },
        )
        harness.notifications.clear()

        # Push `settings.updated` notification (no id) live!
        harness.send_raw(
            {
                "jsonrpc": "2.0",
                "method": "settings.updated",
                "params": {
                    "settings": {
                        "auto_capture_notes": True,
                        "default_template": "standup_brief",
                        "default_owner": "Taylor",
                    }
                },
            }
        )

        # Follow up with hook & UI actions: all three new settings must apply live!
        harness.call(
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {"role": "user", "text": "Captured after live reload"},
            },
        )
        assert any(n.get("method") == "ui.update_panel" for n in harness.notifications)

        created = harness.call(
            "ui.action",
            {"action_id": "notes_desk", "event": "create_note", "payload": {}},
        )
        active = next(
            n for n in created["data"]["notes"] if n["id"] == created["data"]["active_note_id"]
        )
        assert active["title"] == "Standup Brief"
        assert "## Today's Focus" in active["body"]

        added = harness.call(
            "ui.action",
            {
                "action_id": "notes_desk",
                "event": "add_action",
                "payload": {"title": "Verify live owner"},
            },
        )
        assert added["data"]["actions"][-1]["owner"] == "Taylor"
        texts = [item["text"] for item in added["data"]["transcript_feed"]]
        assert "Ignored before live reload" not in texts
        assert "Captured after live reload" in texts
        assert harness.shutdown_and_close() == 0
    finally:
        harness.shutdown_and_close()
