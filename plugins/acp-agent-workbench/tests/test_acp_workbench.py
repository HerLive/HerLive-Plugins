"""Comprehensive unit & integration test suite for `herlive.acp-agent-workbench`.

Exercises:
- Real local Mock ACP Server over stdio (`initialize` -> `session/new` -> `session/prompt`),
  streaming `agent_thought_chunk`, `agent_message_chunk`, `plan`, `tool_call`, `tool_call_update`.
- Interactive non-blocking `session/request_permission` approval & rejection paths.
- `session/cancel` on long-running turns with zero orphan subprocesses.
- Parallel multi-thread execution (one thread paused on approval while another completes).
- Native CLI NDJSON stream parsing & subprocess execution for `claude`, `codex`, and `gemini`.
- External tools (`delegate_agent_task`, `check_agent_task`, `cancel_agent_task`),
  `auto_report_voice` `session.external_event`, persistence reload, and `<= 180 KB` bounding.
- Manifest schema validation via `herlive-plugin-dev/scripts/verify_plugin.py`.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

tomllib = importlib.import_module("tomllib")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

_acp_client = importlib.import_module("acp_client")
_cli_adapters = importlib.import_module("cli_adapters")
_worker_mod = importlib.import_module("worker")

build_acp_permission_outcome = _acp_client.build_acp_permission_outcome
parse_acp_session_update = _acp_client.parse_acp_session_update
ClaudeStreamParser = _cli_adapters.ClaudeStreamParser
CliStreamRunner = _cli_adapters.CliStreamRunner
CodexStreamParser = _cli_adapters.CodexStreamParser
GeminiStreamParser = _cli_adapters.GeminiStreamParser
build_harness_argv = _cli_adapters.build_harness_argv
detect_harnesses = _cli_adapters.detect_harnesses
MAX_PANEL_DATA_BYTES = _worker_mod.MAX_PANEL_DATA_BYTES
bound_panel_data = _worker_mod.bound_panel_data

MOCK_ACP_SERVER_SCRIPT = textwrap.dedent(
    """\
    #!/usr/bin/env python3
    import json
    import os
    import queue
    import sys
    import threading
    import time

    trace_path = sys.argv[1]
    write_lock = threading.Lock()
    in_queue: "queue.Queue[dict | None]" = queue.Queue()
    perm_replies: dict[int, dict] = {}
    perm_events: dict[int, threading.Event] = {}
    cancel_event = threading.Event()


    def trace(entry: dict) -> None:
        with open(trace_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\\n")


    def send(payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\\n"
        with write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()


    def emit_update(session_id: str, update: dict) -> None:
        send(
            {
                "jsonrpc": "2.0",
                "method": "session/update",
                "params": {"sessionId": session_id, "update": update},
            }
        )


    def stdin_loop() -> None:
        try:
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                msg = json.loads(line)
                trace({"dir": "in", "msg": msg})
                if msg.get("method") == "session/cancel":
                    cancel_event.set()
                    trace({"event": "cancel_received", "pid": os.getpid()})
                    continue
                if "method" not in msg and "id" in msg:
                    rid = msg["id"]
                    perm_replies[rid] = msg
                    ev = perm_events.get(rid)
                    if ev is not None:
                        ev.set()
                    continue
                in_queue.put(msg)
        finally:
            cancel_event.set()
            for ev in list(perm_events.values()):
                ev.set()
            in_queue.put(None)


    trace({"event": "started", "pid": os.getpid()})
    threading.Thread(target=stdin_loop, daemon=True).start()

    session_counter = 0
    perm_req_id = 900

    while True:
        msg = in_queue.get()
        if msg is None:
            break
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": 1,
                        "agentInfo": {"name": "mock-acp-agent", "version": "1.0.0"},
                        "agentCapabilities": {"loadSession": False},
                    },
                }
            )
            continue

        if method == "session/new":
            session_counter += 1
            sid = f"mock-sess-{session_counter}"
            send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": sid}})
            continue

        if method == "session/prompt":
            cancel_event.clear()
            sid = str(params.get("sessionId") or "mock-sess-1")
            prompt_blocks = params.get("prompt") or []
            prompt_text = "".join(
                b.get("text", "") for b in prompt_blocks if isinstance(b, dict)
            )

            if "long_running" in prompt_text:
                emit_update(
                    sid,
                    {
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": "Starting long running build..."},
                    },
                )
                emit_update(
                    sid,
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc-slow",
                        "title": "Run full benchmark",
                        "kind": "execute",
                        "status": "in_progress",
                        "rawInput": {"command": "pytest --benchmark"},
                    },
                )
                cancelled = cancel_event.wait(timeout=10.0)
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"stopReason": "cancelled" if cancelled else "end_turn"},
                    }
                )
                continue

            if "need_permission" in prompt_text:
                emit_update(
                    sid,
                    {
                        "sessionUpdate": "agent_thought_chunk",
                        "content": {"type": "text", "text": "Need approval before running."},
                    },
                )
                emit_update(
                    sid,
                    {
                        "sessionUpdate": "tool_call",
                        "toolCallId": "tc-perm",
                        "title": "Run migration script",
                        "kind": "execute",
                        "status": "pending",
                        "rawInput": {"command": "python3 migrate.py --apply"},
                    },
                )
                perm_req_id += 1
                pid_req = perm_req_id
                ev = threading.Event()
                perm_events[pid_req] = ev
                options = [
                    {"optionId": "allow-once", "name": "Allow once", "kind": "allow_once"},
                    {"optionId": "allow-always", "name": "Always allow", "kind": "allow_always"},
                ]
                if "no_reject_opt" not in prompt_text:
                    options.append(
                        {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}
                    )
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": pid_req,
                        "method": "session/request_permission",
                        "params": {
                            "sessionId": sid,
                            "toolCall": {
                                "toolCallId": "tc-perm",
                                "title": "Run migration script",
                                "kind": "execute",
                                "status": "pending",
                                "rawInput": {"command": "python3 migrate.py --apply"},
                            },
                            "options": options,
                        },
                    }
                )
                ev.wait(timeout=10.0)
                reply = perm_replies.pop(pid_req, {})
                perm_events.pop(pid_req, None)
                outcome_obj = ((reply.get("result") or {}).get("outcome") or {})
                trace({"event": "permission_resolved", "outcome": outcome_obj})
                selected_id = str(outcome_obj.get("optionId") or "")
                if outcome_obj.get("outcome") == "selected" and selected_id.startswith("allow"):
                    emit_update(
                        sid,
                        {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "tc-perm",
                            "status": "completed",
                            "content": [{"type": "text", "text": "Migration applied cleanly."}],
                        },
                    )
                    emit_update(
                        sid,
                        {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "Approved and executed!"},
                        },
                    )
                else:
                    emit_update(
                        sid,
                        {
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": "tc-perm",
                            "status": "failed",
                            "content": [{"type": "text", "text": "Denied by user."}],
                        },
                    )
                    emit_update(
                        sid,
                        {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": "Action rejected by user."},
                        },
                    )
                send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
                continue

            # Default full streaming scenario.
            emit_update(
                sid,
                {
                    "sessionUpdate": "plan",
                    "entries": [
                        {
                            "content": "Inspect codebase",
                            "status": "in_progress",
                            "priority": "high",
                        },
                        {"content": "Run test suite", "status": "pending", "priority": "medium"},
                    ],
                },
            )
            emit_update(
                sid,
                {
                    "sessionUpdate": "agent_thought_chunk",
                    "content": {"type": "text", "text": "Checking tests and preparing patch."},
                },
            )
            emit_update(
                sid,
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": "tc-1",
                    "title": "Run pytest",
                    "kind": "execute",
                    "status": "in_progress",
                    "rawInput": {"command": "pytest -q"},
                },
            )
            time.sleep(0.03)
            emit_update(
                sid,
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "tc-1",
                    "status": "completed",
                    "content": [
                        {
                            "type": "content",
                            "content": {"type": "text", "text": "12 passed in 0.4s"},
                        },
                        {
                            "type": "diff",
                            "path": "src/app.py",
                            "oldText": "def answer():\\n    return 41\\n",
                            "newText": "def answer():\\n    return 42\\n",
                        },
                    ],
                },
            )
            emit_update(
                sid,
                {
                    "sessionUpdate": "plan",
                    "entries": [
                        {"content": "Inspect codebase", "status": "completed", "priority": "high"},
                        {"content": "Run test suite", "status": "completed", "priority": "medium"},
                    ],
                },
            )
            emit_update(
                sid,
                {
                    "sessionUpdate": "agent_message_chunk",
                    "content": {"type": "text", "text": "All 12 tests pass. "},
                },
            )
            # Also exercise flat params.type fallback notification.
            send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/update",
                    "params": {
                        "sessionId": sid,
                        "type": "agent_message_chunk",
                        "delta": "Patch applied cleanly.",
                    },
                }
            )
            send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
    """
)


def _write_mock_acp_server(tmp_path: Path) -> tuple[str, Path]:
    script = tmp_path / "mock_acp_server.py"
    trace_file = tmp_path / "acp_trace.jsonl"
    script.write_text(MOCK_ACP_SERVER_SCRIPT, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    cmd = f"{sys.executable} {script} {trace_file}"
    return cmd, trace_file


def _read_trace(trace_file: Path) -> list[dict[str, Any]]:
    if not trace_file.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in trace_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_pid_dead(pid: int, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


class WorkerHarness:
    """Real stdio JSON-RPC 2.0 test driver for `worker.py`."""

    def __init__(self, *, env: dict[str, str] | None = None) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, str(PLUGIN_DIR / "worker.py")],
            cwd=str(PLUGIN_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            bufsize=0,
        )
        self._req_seq = 0
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._responses: dict[int, dict[str, Any]] = {}
        self.panel_updates: list[dict[str, Any]] = []
        self.activity_updates: list[dict[str, Any]] = []
        self.external_events: list[dict[str, Any]] = []
        self.stderr_lines: list[str] = []
        self._closed = False

        self._stdout_thread = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        assert self._proc.stdout is not None
        for raw in self._proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            msg = json.loads(line)
            with self._cond:
                if "method" in msg and "id" not in msg:
                    method = msg["method"]
                    params = msg.get("params") or {}
                    if method == "ui.update_panel":
                        self.panel_updates.append(params)
                    elif method == "ui.update_activities":
                        self.activity_updates.append(params)
                    elif method == "session.external_event":
                        self.external_events.append(params)
                elif "id" in msg:
                    self._responses[int(msg["id"])] = msg
                self._cond.notify_all()
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _read_stderr(self) -> None:
        assert self._proc.stderr is not None
        for raw in self._proc.stderr:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                self.stderr_lines.append(line)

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

    def call(
        self, method: str, params: dict[str, Any], *, timeout_s: float = 8.0
    ) -> dict[str, Any]:
        assert self._proc.stdin is not None
        with self._lock:
            self._req_seq += 1
            req_id = self._req_seq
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
        with self._cond:
            while req_id not in self._responses:
                if self._closed:
                    raise RuntimeError(
                        f"Worker closed stdout before replying to {method!r}; "
                        f"stderr={self.stderr_lines}"
                    )
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for {method!r} reply")
                self._cond.wait(timeout=remaining)
            reply = self._responses.pop(req_id)

        if reply.get("error") is not None:
            raise RuntimeError(f"Worker RPC error for {method!r}: {reply['error']}")
        return reply["result"]

    def wait_for_panel(
        self, predicate: Any, *, timeout_s: float = 8.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                for panel in reversed(self.panel_updates):
                    if predicate(panel):
                        return panel
                if self._closed:
                    raise RuntimeError("Worker exited while waiting for panel update")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for panel condition; last={self.panel_updates[-2:]}"
                    )
                self._cond.wait(timeout=remaining)

    def wait_for_activities(
        self, predicate: Any, *, timeout_s: float = 8.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                for update in reversed(self.activity_updates):
                    if predicate(update):
                        return update
                if self._closed:
                    raise RuntimeError("Worker exited while waiting for activity update")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        "Timed out waiting for activity condition; "
                        f"last={self.activity_updates[-2:]}"
                    )
                self._cond.wait(timeout=remaining)

    def wait_for_event(
        self, predicate: Any, *, timeout_s: float = 8.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                for ev in reversed(self.external_events):
                    if predicate(ev):
                        return ev
                if self._closed:
                    raise RuntimeError("Worker exited while waiting for external event")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for external event; seen={self.external_events}"
                    )
                self._cond.wait(timeout=remaining)

    def shutdown(self) -> int:
        try:
            res = self.call("shutdown", {}, timeout_s=5.0)
            assert res == {"ok": True}
            if self._proc.stdin is not None and not self._proc.stdin.closed:
                self._proc.stdin.close()
            code = self._proc.wait(timeout=5.0)
            return code
        finally:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
            for stream in (self._proc.stdin, self._proc.stdout, self._proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()


# --- 1. Manifest & verify_plugin.py validation ---


def test_manifest_schema_and_contract() -> None:
    manifest_path = PLUGIN_DIR / "herlive-plugin.toml"
    data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))

    assert data["schema_version"] == 1
    assert data["id"] == "herlive.acp-agent-workbench"
    assert data["name"] == "Background Agents"
    assert data["version"] == "1.1.2"
    assert data["author"] == "HerLive Team"
    assert data["readme"] == "README.md"
    assert data["min_core_protocol"] == 1
    assert set(data["permissions"]) == {
        "tool:register",
        "session:inject_event",
        "ui:header_action",
        "ui:sidebar",
        "ui:stage",
        "ui:activity_tray",
        "context:meta",
        "context:transcript",
        "network:outbound",
    }

    assert data["artwork"] == {
        "cover": "assets/cover.svg",
        "cover_dark": "assets/cover-dark.svg",
        "tone": "#4b6a8a",
        "tint": "#c5d7e9",
    }

    zh = data["i18n"]["zh-CN"]
    assert zh["name"] == "后台 Agent 委派"
    assert zh["readme"] == "README.zh-CN.md"
    assert zh["settings"]["allow_voice_approval"]["label"] == "允许语音确认权限审批"
    assert zh["ui_actions"]["workbench_sidebar"] == {
        "label": "后台委派",
        "title": "后台 Agent 委派",
    }
    assert zh["ui_actions"]["workbench_stage"] == {
        "label": "后台委派",
        "title": "后台 Agent 委派",
    }

    field_keys = [f["key"] for f in data["settings"]["fields"]]
    assert field_keys == [
        "default_harness",
        "default_cwd",
        "custom_acp_command",
        "auto_report_voice",
        "allow_voice_approval",
        "max_history_threads",
    ]
    fields_by_key = {f["key"]: f for f in data["settings"]["fields"]}
    assert fields_by_key["allow_voice_approval"]["type"] == "boolean"
    assert fields_by_key["allow_voice_approval"]["default"] is False

    ui_actions = {a["id"]: a for a in data["contributes"]["ui_actions"]}
    assert set(ui_actions.keys()) == {"workbench_sidebar", "workbench_stage"}
    assert ui_actions["workbench_sidebar"]["label"] == "Agents"
    assert ui_actions["workbench_sidebar"]["title"] == "Background Agents"
    assert ui_actions["workbench_stage"]["label"] == "Background Agents"
    assert ui_actions["workbench_stage"]["title"] == "Background Agents"
    assert ui_actions["workbench_sidebar"]["mode"] == "sidebar"
    assert ui_actions["workbench_stage"]["mode"] == "stage"
    assert ui_actions["workbench_sidebar"]["entry"] == "ui/index.html"
    assert ui_actions["workbench_stage"]["entry"] == "ui/index.html"

    tools = {t["name"]: t for t in data["contributes"]["external_tools"]}
    assert set(tools.keys()) == {
        "delegate_agent_task",
        "check_agent_task",
        "cancel_agent_task",
        "approve_agent_permission",
    }
    assert tools["delegate_agent_task"]["is_read_only"] is False
    assert "thread_id" in tools["delegate_agent_task"]["description"]
    assert tools["check_agent_task"]["is_read_only"] is True
    assert tools["cancel_agent_task"]["is_read_only"] is False
    assert tools["delegate_agent_task"]["parameters"]["required"] == ["prompt"]

    approve_tool = tools["approve_agent_permission"]
    assert approve_tool["is_read_only"] is False
    assert approve_tool["focus_impact"] == "unaffected"
    assert approve_tool["freshness_policy"] == "always"
    assert approve_tool["visual_freshness_policy"] == "always"
    assert approve_tool["counts_toward_budget"] is False
    assert approve_tool["parks_pointer"] is False
    assert approve_tool["timeout_ms"] == 5000
    assert approve_tool["parameters"]["required"] == ["decision"]
    assert approve_tool["parameters"]["additionalProperties"] is False
    assert approve_tool["parameters"]["properties"]["decision"]["enum"] == [
        "allow_once",
        "allow_always",
        "reject",
    ]

    # Cross-check with the official HerLive verify_plugin.py if present in repo.
    verifier = (
        PLUGIN_DIR.parents[1] / "skills" / "herlive-plugin-dev" / "scripts" / "verify_plugin.py"
    )
    if verifier.is_file():
        proc = subprocess.run(
            [sys.executable, str(verifier), str(PLUGIN_DIR), "--smoke-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        # If sibling cover/ui files exist, full verify_plugin + smoke-test must pass cleanly.
        if (PLUGIN_DIR / "ui" / "index.html").is_file() and (
            PLUGIN_DIR / "assets" / "cover.svg"
        ).is_file():
            assert proc.returncode == 0, proc.stderr or proc.stdout


# --- 2. Full ACP handshake, streaming, dual-panel sync & zero orphans ---


def test_acp_full_handshake_and_streaming(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    data_dir = tmp_path / "data"
    worker = WorkerHarness()
    try:
        init_res = worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "locale": "en",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": True,
                    "max_history_threads": 15,
                },
                "permissions": [
                    "tool:register",
                    "session:inject_event",
                    "ui:header_action",
                    "ui:sidebar",
                    "ui:stage",
                ],
            },
        )
        assert init_res["ok"] is True

        worker.panel_updates.clear()
        panel = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "Run full_stream checks", "harness": "custom_acp"},
            },
        )
        thread_id = panel["data"]["active_thread_id"]
        assert thread_id is not None

        # Streaming ticks push once to the active UI surface (`workbench_sidebar`),
        # avoiding duplicate 180 KB panel broadcasts to `workbench_stage`.
        done_panel = worker.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_sidebar"
            and any(
                t["id"] == thread_id and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert done_panel["data"]["active_thread_id"] == thread_id
        assert all(p.get("action_id") == "workbench_sidebar" for p in worker.panel_updates)

        # Switching to `workbench_stage` immediately receives the latest state and
        # makes `workbench_stage` the active push target.
        stage_panel = worker.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "open", "payload": {}},
        )
        assert stage_panel["action_id"] == "workbench_stage"
        assert stage_panel["data"]["active_thread_id"] == thread_id

        thread = next(t for t in done_panel["data"]["threads"] if t["id"] == thread_id)
        assert thread["harness"] == "custom_acp"
        assert thread["protocol"] == "acp"
        assert thread["error"] is None
        assert len(thread["plan"]) == 2
        assert all(step["status"] == "completed" for step in thread["plan"])

        assistant_msg = next(m for m in thread["messages"] if m["role"] == "assistant")
        assert assistant_msg["streaming"] is False
        assert "Checking tests" in assistant_msg["thought"]
        assert "All 12 tests pass." in assistant_msg["text"]
        assert "Patch applied cleanly." in assistant_msg["text"]

        assert len(assistant_msg["tool_calls"]) == 1
        tc = assistant_msg["tool_calls"][0]
        assert tc["id"] == "tc-1"
        assert tc["title"] == "Run pytest"
        assert tc["kind"] == "execute"
        assert tc["status"] == "completed"
        assert "pytest -q" in tc["args_summary"]
        assert "12 passed" in tc["output"]
        assert "-    return 41" in tc["diff"]
        assert "+    return 42" in tc["diff"]

        voice_ev = worker.wait_for_event(
            lambda ev: ev.get("event_type") == "agent_task_completed"
        )
        assert voice_ev["wake_policy"] == "idle_only"
        assert "All 12 tests pass." in voice_ev["content"]

        # Verify exact ACP wire handshake sequence in server trace.
        trace_entries = _read_trace(trace_file)
        in_methods = [
            e["msg"].get("method")
            for e in trace_entries
            if e.get("dir") == "in" and isinstance(e.get("msg"), dict)
        ]
        assert in_methods[:3] == ["initialize", "session/new", "session/prompt"]
        init_msg = next(
            e["msg"]
            for e in trace_entries
            if e.get("dir") == "in" and e["msg"].get("method") == "initialize"
        )
        assert init_msg["params"]["protocolVersion"] == 1
        assert init_msg["params"]["clientInfo"]["name"] == "herlive-acp-workbench"
        assert init_msg["params"]["clientCapabilities"]["terminal"] is False

        server_pid = next(e["pid"] for e in trace_entries if e.get("event") == "started")
        assert worker.shutdown() == 0
        assert _wait_pid_dead(server_pid), f"Mock ACP server PID {server_pid} leaked!"
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()


# --- 3. Interactive session/request_permission (allow + reject + cancelled fallback) ---


def test_acp_permission_allow_and_reject_paths(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    worker = WorkerHarness()
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": True,
                },
            },
        )

        # (a) Allow once path
        panel = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "Please run need_permission allow flow"},
            },
        )
        tid1 = panel["data"]["active_thread_id"]

        waiting_panel = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid1 and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert waiting_panel["badge"] == "!1"
        t1 = next(t for t in waiting_panel["data"]["threads"] if t["id"] == tid1)
        perm_card = t1["pending_permissions"][0]
        assert perm_card["title"] == "Run migration script"
        assert perm_card["kind"] == "execute"
        assert "migrate.py" in perm_card["detail"]

        # Verify worker stays responsive while approval is pending.
        check_res = worker.call(
            "tool.execute",
            {"tool": "check_agent_task", "args": {"thread_id": tid1}},
        )
        assert check_res["status"] == "verified"
        assert "waiting_approval" in check_res["evidence"]

        # Voice notification should have fired for approval request.
        worker.wait_for_event(lambda ev: ev.get("event_type") == "agent_permission_required")

        # Approve via ui.action resolve_permission.
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "resolve_permission",
                "payload": {
                    "thread_id": tid1,
                    "request_id": perm_card["request_id"],
                    "outcome": "allow_once",
                },
            },
        )
        done_panel = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid1 and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t1_done = next(t for t in done_panel["data"]["threads"] if t["id"] == tid1)
        assert t1_done["pending_permissions"] == []
        a1 = next(m for m in t1_done["messages"] if m["role"] == "assistant")
        assert "Approved and executed!" in a1["text"]

        # (b) Reject path when options include a reject_once option -> selected reject optionId.
        p2 = worker.call(
            "ui.action",
            {"action_id": "workbench_sidebar", "event": "create_thread", "payload": {}},
        )
        tid2 = p2["data"]["active_thread_id"]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"thread_id": tid2, "prompt": "need_permission reject flow"},
            },
        )
        w2 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid2 and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        req2 = next(t for t in w2["data"]["threads"] if t["id"] == tid2)["pending_permissions"][0]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "resolve_permission",
                "payload": {
                    "thread_id": tid2,
                    "request_id": req2["request_id"],
                    "outcome": "reject",
                },
            },
        )
        d2 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid2 and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        a2 = next(
            m
            for m in next(t for t in d2["data"]["threads"] if t["id"] == tid2)["messages"]
            if m["role"] == "assistant"
        )
        assert "Action rejected by user." in a2["text"]

        # (c) Reject path when server options omit reject kind -> ACP cancelled outcome.
        p3 = worker.call(
            "ui.action",
            {"action_id": "workbench_sidebar", "event": "create_thread", "payload": {}},
        )
        tid3 = p3["data"]["active_thread_id"]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {
                    "thread_id": tid3,
                    "prompt": "need_permission no_reject_opt flow",
                },
            },
        )
        w3 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid3 and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        req3 = next(t for t in w3["data"]["threads"] if t["id"] == tid3)["pending_permissions"][0]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "resolve_permission",
                "payload": {
                    "thread_id": tid3,
                    "request_id": req3["request_id"],
                    "outcome": "reject",
                },
            },
        )
        worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid3 and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )

        resolved = [
            e["outcome"] for e in _read_trace(trace_file) if e.get("event") == "permission_resolved"
        ]
        assert resolved == [
            {"outcome": "selected", "optionId": "allow-once"},
            {"outcome": "selected", "optionId": "reject-once"},
            {"outcome": "cancelled"},
        ]

        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()


# --- 4. Parallel execution across threads ---


def test_parallel_acp_threads_do_not_block_each_other(tmp_path: Path) -> None:
    acp_cmd, _ = _write_mock_acp_server(tmp_path)
    worker = WorkerHarness()
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        # Start Thread A (blocks waiting for permission).
        pa = worker.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "send_prompt",
                "payload": {"prompt": "need_permission thread A"},
            },
        )
        tid_a = pa["data"]["active_thread_id"]
        wa = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid_a and t["status"] == "waiting_approval"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        req_a = next(t for t in wa["data"]["threads"] if t["id"] == tid_a)["pending_permissions"][0]

        # Start Thread B while Thread A is paused -> Thread B must complete independently.
        pb = worker.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "create_thread", "payload": {}},
        )
        tid_b = pb["data"]["active_thread_id"]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "send_prompt",
                "payload": {"thread_id": tid_b, "prompt": "full_stream thread B"},
            },
        )
        pb_done = worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid_b and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        ta_still_waiting = next(t for t in pb_done["data"]["threads"] if t["id"] == tid_a)
        assert ta_still_waiting["status"] == "waiting_approval"

        # Now approve Thread A and verify it completes too.
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "resolve_permission",
                "payload": {
                    "thread_id": tid_a,
                    "request_id": req_a["request_id"],
                    "outcome": "allow_once",
                },
            },
        )
        worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid_a and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()


# --- 5. session/cancel on long-running ACP turn & zero orphan processes ---


def test_acp_cancel_turn_and_zero_orphans(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    worker = WorkerHarness()
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        p = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "Start long_running benchmark"},
            },
        )
        tid = p["data"]["active_thread_id"]
        worker.wait_for_panel(
            lambda pan: any(
                t["id"] == tid
                and t["status"] == "running"
                and any(
                    tc["id"] == "tc-slow"
                    for m in t["messages"]
                    for tc in m.get("tool_calls", [])
                )
                for t in (pan.get("data") or {}).get("threads", [])
            )
        )

        # Cancel turn via ui.action.
        cancelled_panel = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "cancel_turn",
                "payload": {"thread_id": tid},
            },
        )
        t_cancelled = next(t for t in cancelled_panel["data"]["threads"] if t["id"] == tid)
        assert t_cancelled["status"] == "cancelled"
        assert all(not m["streaming"] for m in t_cancelled["messages"])

        trace_entries = _read_trace(trace_file)
        assert any(e.get("event") == "cancel_received" for e in trace_entries)
        child_pid = next(e["pid"] for e in trace_entries if e.get("event") == "started")
        assert _wait_pid_dead(child_pid), f"Cancelled ACP child PID {child_pid} still alive!"

        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()


# --- 6. CLI NDJSON stream adapters (unit + real subprocess scripts) ---


def test_cli_stream_parsers_claude_codex_gemini() -> None:
    # Claude Code stream-json (including `--include-partial-messages` `stream_event` envelopes)
    claude = ClaudeStreamParser()
    events: list[dict[str, Any]] = []
    for line in (
        {"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_1"}}},
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "thinking_delta", "thinking": "Inspecting module..."},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "signature_delta", "signature": "sig-ignored"},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "Running tests. "},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_start",
                "content_block": {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {}},
            },
        },
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "input_json_delta", "partial_json": '{"command":"pytest -q"}'},
            },
        },
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "thinking", "thinking": "Inspecting module..."},
                    {"type": "text", "text": "Running tests. "},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Bash",
                        "input": {"command": "pytest -q"},
                    },
                ]
            },
        },
        {
            "type": "user",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": "5 passed",
                        "is_error": False,
                    }
                ]
            },
        },
        {"type": "result", "subtype": "success", "is_error": False, "result": "Done!"},
    ):
        events.extend(claude.feed(line))

    # Delta deduplication ensures thinking & text streamed via `stream_event` are emitted once.
    msg_chunks = [e["text"] for e in events if e["kind"] == "message_chunk"]
    thought_chunks = [e["text"] for e in events if e["kind"] == "thought_chunk"]
    assert msg_chunks == ["Running tests. "]
    assert thought_chunks == ["Inspecting module..."]
    assert any(
        e["kind"] == "tool_call"
        and e["tool_call"]["id"] == "toolu_1"
        and e["tool_call"]["kind"] == "execute"
        and "pytest -q" in e["tool_call"]["args_summary"]
        for e in events
    )
    assert any(
        e["kind"] == "tool_call_update"
        and e["tool_call"]["id"] == "toolu_1"
        and e["tool_call"]["status"] == "completed"
        and "5 passed" in e["tool_call"]["output"]
        for e in events
    )

    # Codex CLI JSONL
    codex = CodexStreamParser()
    c_events: list[dict[str, Any]] = []
    for line in (
        {"type": "item.completed", "item": {"id": "r1", "type": "reasoning", "text": "Check diff"}},
        {
            "type": "item.started",
            "item": {
                "id": "cmd1",
                "type": "command_execution",
                "command": "git status",
                "status": "in_progress",
            },
        },
        {
            "type": "item.completed",
            "item": {
                "id": "cmd1",
                "type": "command_execution",
                "command": "git status",
                "status": "completed",
                "exit_code": 0,
                "aggregated_output": "nothing to commit",
            },
        },
        {
            "type": "item.completed",
            "item": {
                "id": "fc1",
                "type": "file_change",
                "status": "completed",
                "changes": [{"path": "foo.py", "kind": "update", "diff": "+x = 1\n"}],
            },
        },
        {
            "type": "item.completed",
            "item": {
                "id": "td1",
                "type": "todo_list",
                "items": [{"text": "Verify build", "completed": True}],
            },
        },
        {
            "type": "item.completed",
            "item": {"id": "m1", "type": "agent_message", "text": "Clean working tree."},
        },
        {"type": "turn.completed"},
    ):
        c_events.extend(codex.feed(line))

    assert any(e["kind"] == "thought_chunk" and "Check diff" in e["text"] for e in c_events)
    assert any(e["kind"] == "tool_call" and e["tool_call"]["id"] == "cmd1" for e in c_events)
    assert any(
        e["kind"] == "tool_call_update"
        and e["tool_call"]["id"] == "cmd1"
        and e["tool_call"]["status"] == "completed"
        for e in c_events
    )
    assert any(
        e["kind"] == "tool_call_update"
        and e["tool_call"]["kind"] == "edit"
        and "+x = 1" in e["tool_call"]["diff"]
        for e in c_events
    )
    assert any(
        e["kind"] == "plan" and e["entries"][0]["content"] == "Verify build" for e in c_events
    )
    assert any(
        e["kind"] == "message_chunk" and "Clean working tree." in e["text"] for e in c_events
    )

    # Gemini CLI stream-json
    gemini = GeminiStreamParser()
    g_events: list[dict[str, Any]] = []
    for line in (
        {"type": "init", "session_id": "g-1"},
        {"type": "message", "role": "user", "content": "ignored echo"},
        {"type": "thought", "content": "Searching files"},
        {
            "type": "tool_use",
            "tool_id": "g-tc-1",
            "tool_name": "grep_search",
            "parameters": {"query": "AcpClient"},
        },
        {
            "type": "tool_result",
            "tool_id": "g-tc-1",
            "status": "success",
            "output": "acp_client.py",
        },
        {"type": "message", "role": "assistant", "content": "Found AcpClient.", "delta": True},
        {"type": "result", "status": "success"},
    ):
        g_events.extend(gemini.feed(line))

    assert not any(
        e["kind"] == "message_chunk" and "ignored echo" in e["text"] for e in g_events
    )
    assert any(e["kind"] == "thought_chunk" and "Searching" in e["text"] for e in g_events)
    assert any(
        e["kind"] == "tool_call"
        and e["tool_call"]["id"] == "g-tc-1"
        and e["tool_call"]["kind"] == "search"
        for e in g_events
    )
    assert any(
        e["kind"] == "tool_call_update"
        and e["tool_call"]["id"] == "g-tc-1"
        and e["tool_call"]["status"] == "completed"
        for e in g_events
    )
    assert any(e["kind"] == "message_chunk" and "Found AcpClient." in e["text"] for e in g_events)
    assert any(e == {"kind": "session_id", "session_id": "g-1"} for e in g_events)


def test_cli_session_id_extraction_and_resume_argv(tmp_path: Path) -> None:
    # ClaudeStreamParser emits session_id once per distinct valid ID.
    claude = ClaudeStreamParser()
    c1 = claude.feed({"type": "system", "subtype": "init", "session_id": "claude-uuid-1"})
    c2 = claude.feed(
        {
            "type": "stream_event",
            "session_id": "claude-uuid-1",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "hi"},
            },
        }
    )
    c3 = claude.feed({"type": "result", "session_id": "claude-uuid-2", "result": "ok"})
    assert c1 == [{"kind": "session_id", "session_id": "claude-uuid-1"}]
    assert c2 == [{"kind": "message_chunk", "text": "hi"}]
    assert c3 == [
        {"kind": "session_id", "session_id": "claude-uuid-2"},
        {"kind": "result", "text": "ok", "is_error": False},
    ]

    # CodexStreamParser captures thread_id (thread.started), session_id, and conversation_id.
    codex = CodexStreamParser()
    x1 = codex.feed({"type": "thread.started", "thread_id": "0194f3a2-codex"})
    x2 = codex.feed({"type": "turn.started", "thread_id": "0194f3a2-codex"})
    x3 = codex.feed({"type": "turn.completed", "conversation_id": "conv-alt-2"})
    assert x1 == [{"kind": "session_id", "session_id": "0194f3a2-codex"}]
    assert x2 == []
    assert x3 == [
        {"kind": "session_id", "session_id": "conv-alt-2"},
        {"kind": "result", "text": "", "is_error": False},
    ]

    # build_harness_argv with valid and unsafe resume_session_id values.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex", "gemini"):
        exe = bin_dir / name
        exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    fake_path = str(bin_dir)

    assert build_harness_argv(
        "claude",
        prompt="follow up",
        resume_session_id="550e8400-e29b-41d4-a716-446655440000",
        path=fake_path,
    ) == [
        str(bin_dir / "claude"),
        "--resume",
        "550e8400-e29b-41d4-a716-446655440000",
        "-p",
        "follow up",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
    ]
    assert build_harness_argv(
        "codex",
        prompt="follow up",
        resume_session_id="0194f3a2_thr:1",
        path=fake_path,
    ) == [
        str(bin_dir / "codex"),
        "exec",
        "resume",
        "--json",
        "--skip-git-repo-check",
        "0194f3a2_thr:1",
        "follow up",
    ]
    assert build_harness_argv(
        "gemini",
        prompt="follow up",
        resume_session_id="g-sess-1",
        path=fake_path,
    ) == [
        str(bin_dir / "gemini"),
        "--output-format",
        "stream-json",
        "-p",
        "follow up",
    ]

    for bad_id in (
        "--dangerously-skip-permissions",
        "-p",
        "sess with space",
        "sess;rm -rf /",
        "../escape",
        "..",
        ".",
        "a" * 129,
    ):
        for hid in ("claude", "codex", "gemini"):
            with pytest.raises(ValueError, match="resume_session_id"):
                build_harness_argv(hid, prompt="hi", resume_session_id=bad_id, path=fake_path)


def test_cli_stream_runner_with_mock_cli_binaries(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def _make_cli(name: str, lines: list[dict[str, Any]]) -> None:
        script = bin_dir / name
        payload = "\n".join(json.dumps(item) for item in lines)
        script.write_text(
            f"#!{sys.executable}\nimport sys\nsys.stdout.write({payload!r} + '\\n')\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    _make_cli(
        "claude",
        [
            {"type": "tool_use", "id": "c1", "name": "Read", "input": {"file_path": "README.md"}},
            {"type": "tool_result", "tool_use_id": "c1", "content": "ok", "is_error": False},
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "Claude ok"},
                },
            },
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Claude ok"}]}},
        ],
    )
    _make_cli(
        "codex",
        [
            {
                "type": "item.completed",
                "item": {"id": "m1", "type": "agent_message", "text": "Codex ok"},
            },
            {"type": "turn.completed"},
        ],
    )
    _make_cli(
        "gemini",
        [
            {"type": "message", "role": "assistant", "content": "Gemini ok", "delta": True},
            {"type": "result", "status": "success"},
        ],
    )

    fake_path = str(bin_dir)
    detected = {h["id"]: h for h in detect_harnesses(path=fake_path)}
    assert detected["claude"]["available"] is True
    assert detected["codex"]["available"] is True
    assert detected["gemini"]["available"] is True
    assert detected["opencode"]["available"] is False

    assert build_harness_argv("claude", prompt="hello", path=fake_path) == [
        str(bin_dir / "claude"),
        "-p",
        "hello",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
    ]
    assert build_harness_argv("codex", prompt="hello", path=fake_path) == [
        str(bin_dir / "codex"),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "hello",
    ]

    async def _run_all() -> dict[str, list[dict[str, Any]]]:
        collected: dict[str, list[dict[str, Any]]] = {}
        for hid in ("claude", "codex", "gemini"):
            evts: list[dict[str, Any]] = []
            argv = build_harness_argv(hid, prompt="hello", path=fake_path)
            runner = CliStreamRunner(hid, argv, cwd=str(tmp_path), on_event=evts.append)
            rc = await runner.run()
            assert rc == 0
            collected[hid] = evts
        return collected

    results = asyncio.run(_run_all())
    assert [e["text"] for e in results["claude"] if e["kind"] == "message_chunk"] == ["Claude ok"]
    assert any(e.get("text") == "Codex ok" for e in results["codex"])
    assert any(e.get("text") == "Gemini ok" for e in results["gemini"])


# --- 7. External tools, voice updates, persistence reload & payload bounding ---


def test_external_tools_voice_persistence_and_payload_cap(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    data_dir = tmp_path / "persisted"

    # First worker session: delegate_agent_task -> check -> cancel, then delegate full_stream.
    worker1 = WorkerHarness()
    try:
        worker1.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": True,
                },
            },
        )

        # (a) Non-blocking delegate_agent_task on long_running -> check -> cancel_agent_task
        t0 = time.monotonic()
        del_res = worker1.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"prompt": "long_running background audit", "cwd": str(tmp_path)},
            },
        )
        assert time.monotonic() - t0 < 2.0
        assert del_res["status"] == "verified"
        assert del_res["delivery"] == "delivered"
        match = re.search(r"thread (thr-[0-9-]+)", del_res["evidence"])
        assert match is not None
        slow_tid = match.group(1)

        worker1.wait_for_panel(
            lambda p: any(
                t["id"] == slow_tid
                and any(tc["id"] == "tc-slow" for m in t["messages"] for tc in m["tool_calls"])
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        chk = worker1.call(
            "tool.execute",
            {"tool": "check_agent_task", "args": {"thread_id": slow_tid}},
        )
        assert chk["status"] == "verified"
        assert "status=running" in chk["evidence"]
        assert "Run full benchmark" in chk["evidence"]

        canc = worker1.call(
            "tool.execute",
            {"tool": "cancel_agent_task", "args": {"thread_id": slow_tid}},
        )
        assert canc["status"] == "verified"
        assert slow_tid in canc["evidence"]

        # (b) Delegate full_stream task -> completes and emits auto_report_voice event.
        del2 = worker1.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"prompt": "full_stream feature check", "harness": "custom_acp"},
            },
        )
        match2 = re.search(r"thread (thr-[0-9-]+)", del2["evidence"])
        assert match2 is not None
        fast_tid = match2.group(1)

        worker1.wait_for_panel(
            lambda p: any(
                t["id"] == fast_tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        chk_all = worker1.call("tool.execute", {"tool": "check_agent_task", "args": {}})
        assert fast_tid in chk_all["evidence"]
        assert slow_tid in chk_all["evidence"]

        # Manual report_to_call action also injects an ExternalEvent.
        worker1.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "report_to_call",
                "payload": {"thread_id": fast_tid},
            },
        )
        rep_ev = worker1.wait_for_event(lambda ev: ev.get("event_type") == "agent_report")
        assert fast_tid in rep_ev["content"]
        assert worker1.shutdown() == 0
    finally:
        if worker1._proc.poll() is None:
            worker1.shutdown()

    # Verify threads.json was written atomically and is under the 180 KB cap.
    persisted_file = data_dir / "threads.json"
    assert persisted_file.is_file()
    assert persisted_file.stat().st_size <= MAX_PANEL_DATA_BYTES

    # Inject a simulated crashed "running" thread to verify startup recovery resets it.
    saved = json.loads(persisted_file.read_text(encoding="utf-8"))
    saved["threads"].append(
        {
            "id": "thr-crashed-1",
            "title": "Interrupted run",
            "harness": "custom_acp",
            "protocol": "acp",
            "cwd": str(tmp_path),
            "status": "running",
            "created_at_ms": 1,
            "updated_at_ms": 2,
            "error": None,
            "plan": [],
            "pending_permissions": [{"request_id": "stale-1"}],
            "messages": [
                {
                    "id": "m-stale",
                    "role": "assistant",
                    "text": "partial...",
                    "thought": "",
                    "ts_ms": 2,
                    "streaming": True,
                    "tool_calls": [],
                }
            ],
        }
    )
    persisted_file.write_text(json.dumps(saved), encoding="utf-8")

    # Second worker session: reload persisted threads from data_dir!
    worker2 = WorkerHarness()
    try:
        worker2.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {"custom_acp_command": acp_cmd},
            },
        )
        reloaded = worker2.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "open", "payload": {}},
        )
        threads_by_id = {t["id"]: t for t in reloaded["data"]["threads"]}
        assert fast_tid in threads_by_id
        assert threads_by_id[fast_tid]["status"] == "done"
        assert "All 12 tests pass." in threads_by_id[fast_tid]["messages"][-1]["text"]

        # Stale running thread must recover cleanly to cancelled with streaming=False.
        assert threads_by_id["thr-crashed-1"]["status"] == "cancelled"
        assert threads_by_id["thr-crashed-1"]["pending_permissions"] == []
        assert threads_by_id["thr-crashed-1"]["messages"][0]["streaming"] is False
        assert worker2.shutdown() == 0
    finally:
        if worker2._proc.poll() is None:
            worker2.shutdown()

    # Verify all spawned mock ACP server processes were reaped cleanly.
    for entry in _read_trace(trace_file):
        if entry.get("event") == "started":
            assert _wait_pid_dead(entry["pid"])


def test_bound_panel_data_never_exceeds_180kb_cap() -> None:
    huge_threads = []
    for idx in range(25):
        huge_threads.append(
            {
                "id": f"thr-{idx}",
                "title": f"Thread {idx}",
                "harness": "claude",
                "protocol": "stream-json",
                "cwd": "/tmp/workspace",
                "status": "done",
                "created_at_ms": 1000 + idx,
                "updated_at_ms": 2000 + idx,
                "error": None,
                "plan": [],
                "pending_permissions": [],
                "messages": [
                    {
                        "id": f"m-{idx}-{m_i}",
                        "role": "assistant",
                        "text": ("response line " * 400),
                        "thought": ("reasoning line " * 250),
                        "ts_ms": 2000 + m_i,
                        "streaming": False,
                        "tool_calls": [
                            {
                                "id": f"tc-{m_i}",
                                "title": "Bash",
                                "kind": "execute",
                                "status": "completed",
                                "args_summary": "pytest",
                                "output": ("output log " * 300),
                                "diff": ("+added line\n" * 300),
                            }
                        ],
                    }
                    for m_i in range(6)
                ],
            }
        )
    raw = {
        "harnesses": [],
        "default_cwd": "/tmp/workspace",
        "auto_report_voice": True,
        "active_thread_id": "thr-0",
        "threads": huge_threads,
    }
    raw_size = len(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert raw_size > 600_000

    bounded = bound_panel_data(raw, max_bytes=MAX_PANEL_DATA_BYTES)
    encoded_size = len(
        json.dumps(bounded, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    assert encoded_size <= MAX_PANEL_DATA_BYTES
    assert encoded_size < 256 * 1024
    assert any(t["id"] == "thr-0" for t in bounded["threads"])


def test_acp_unit_helpers() -> None:
    # Verify flat fallback parsing & permission outcome builder directly.
    flat_evts = parse_acp_session_update({"type": "agent_thought_chunk", "delta": "thinking..."})
    assert flat_evts == [{"kind": "thought_chunk", "text": "thinking..."}]

    opts = [
        {"id": "a1", "label": "Allow once", "kind": "allow_once"},
        {"id": "a2", "label": "Allow always", "kind": "allow_always"},
        {"id": "r1", "label": "Reject", "kind": "reject_once"},
    ]
    assert build_acp_permission_outcome(opts, "allow_always") == {
        "outcome": "selected",
        "optionId": "a2",
    }
    assert build_acp_permission_outcome(opts, "reject") == {
        "outcome": "selected",
        "optionId": "r1",
    }
    assert build_acp_permission_outcome(opts[:2], "reject") == {"outcome": "cancelled"}
    assert build_acp_permission_outcome(opts, "cancelled") == {"outcome": "cancelled"}

    # Verify tool_call_update enforces the per-message tool call cap cleanly.
    store_mod = importlib.import_module("store")
    store = store_mod.ThreadStore()
    thr = store.create_thread(harness="claude", protocol="stream-json", cwd="/tmp")
    msg = store.append_turn_messages(thr, "stress tool updates")
    for idx in range(store_mod.MAX_TOOL_CALLS_PER_MESSAGE + 12):
        store.apply_agent_event(
            thr,
            msg,
            {
                "kind": "tool_call_update",
                "tool_call": {"id": f"u-{idx}", "title": f"Step {idx}", "status": "completed"},
            },
        )
    assert len(msg["tool_calls"]) == store_mod.MAX_TOOL_CALLS_PER_MESSAGE
    assert msg["tool_calls"][0]["id"] == "u-12"
    assert msg["tool_calls"][-1]["id"] == f"u-{store_mod.MAX_TOOL_CALLS_PER_MESSAGE + 11}"


def test_smart_default_cwd_persistence_and_voice_inheritance(tmp_path: Path) -> None:
    acp_cmd, _ = _write_mock_acp_server(tmp_path)
    data_dir = tmp_path / "cwd-state"
    proj_a = tmp_path / "proj-a"
    proj_b = tmp_path / "proj-b"
    proj_c = tmp_path / "proj-c"
    proj_d = tmp_path / "proj-d"
    proj_setting = tmp_path / "proj-setting"
    for folder in (proj_a, proj_b, proj_c, proj_d, proj_setting):
        folder.mkdir()

    # 1. Fresh worker without default_cwd setting falls back to home and marks cwd_is_home=True.
    worker1 = WorkerHarness()
    try:
        worker1.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": "",
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        home_panel = worker1.call(
            "ui.action",
            {"action_id": "workbench_sidebar", "event": "open", "payload": {}},
        )
        assert home_panel["data"]["default_cwd"] == os.path.expanduser("~")
        assert home_panel["data"]["cwd_is_home"] is True

        # Setting cwd via create_thread persists last_used_cwd and flips cwd_is_home to False.
        created = worker1.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "create_thread",
                "payload": {"cwd": str(proj_a)},
            },
        )
        tid = created["data"]["active_thread_id"]
        assert created["data"]["default_cwd"] == str(proj_a)
        assert created["data"]["cwd_is_home"] is False

        # Updating thread to a valid directory updates last_used_cwd; invalid path does not.
        updated = worker1.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "update_thread",
                "payload": {"thread_id": tid, "cwd": str(proj_b)},
            },
        )
        assert updated["data"]["default_cwd"] == str(proj_b)
        assert updated["data"]["cwd_is_home"] is False

        invalid_upd = worker1.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "update_thread",
                "payload": {"thread_id": tid, "cwd": str(tmp_path / "does-not-exist")},
            },
        )
        assert invalid_upd["data"]["default_cwd"] == str(proj_b)

        # Explicit cwd on send_prompt updates last_used_cwd as well.
        worker1.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {
                    "thread_id": tid,
                    "prompt": "full_stream check cwd",
                    "cwd": str(proj_c),
                },
            },
        )
        worker1.wait_for_panel(
            lambda p: any(
                t["id"] == tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert worker1.shutdown() == 0
    finally:
        if worker1._proc.poll() is None:
            worker1.shutdown()

    persisted = json.loads((data_dir / "threads.json").read_text(encoding="utf-8"))
    assert persisted["last_used_cwd"] == str(proj_c)

    # 2. Restart worker: voice delegate_agent_task without cwd inherits persisted last_used_cwd
    # even when no threads remain, and explicit cwd on delegate_agent_task updates last_used_cwd.
    worker2 = WorkerHarness()
    try:
        worker2.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": "",
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        reloaded = worker2.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "open", "payload": {}},
        )
        assert reloaded["data"]["default_cwd"] == str(proj_c)
        assert reloaded["data"]["cwd_is_home"] is False

        # Delete prior thread so active_thread is None -> voice delegation uses last_used_cwd.
        worker2.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "delete_thread",
                "payload": {"thread_id": tid},
            },
        )
        voice_res = worker2.call(
            "tool.execute",
            {"tool": "delegate_agent_task", "args": {"prompt": "full_stream voice task"}},
        )
        assert voice_res["status"] == "verified"
        assert f"cwd={proj_c}" in voice_res["evidence"]
        m_voice = re.search(r"thread (thr-[0-9-]+)", voice_res["evidence"])
        assert m_voice is not None
        voice_tid = m_voice.group(1)
        worker2.wait_for_panel(
            lambda p: any(
                t["id"] == voice_tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )

        # Explicit cwd passed to delegate_agent_task updates last_used_cwd.
        explicit_res = worker2.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"prompt": "full_stream explicit cwd", "cwd": str(proj_d)},
            },
        )
        assert f"cwd={proj_d}" in explicit_res["evidence"]
        m_exp = re.search(r"thread (thr-[0-9-]+)", explicit_res["evidence"])
        assert m_exp is not None
        exp_tid = m_exp.group(1)
        exp_done = worker2.wait_for_panel(
            lambda p: any(
                t["id"] == exp_tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert exp_done["data"]["default_cwd"] == str(proj_d)
        assert exp_done["data"]["cwd_is_home"] is False
        assert worker2.shutdown() == 0
    finally:
        if worker2._proc.poll() is None:
            worker2.shutdown()

    # 3. Stale last_used_cwd falls back to active_thread["cwd"]; explicit setting beats both.
    saved = json.loads((data_dir / "threads.json").read_text(encoding="utf-8"))
    saved["last_used_cwd"] = str(tmp_path / "removed-dir")
    (data_dir / "threads.json").write_text(json.dumps(saved), encoding="utf-8")

    worker3 = WorkerHarness()
    try:
        worker3.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": "",
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        fallback_res = worker3.call(
            "tool.execute",
            {"tool": "delegate_agent_task", "args": {"prompt": "full_stream active fallback"}},
        )
        assert f"cwd={proj_d}" in fallback_res["evidence"]
        m_fb = re.search(r"thread (thr-[0-9-]+)", fallback_res["evidence"])
        assert m_fb is not None
        fb_tid = m_fb.group(1)
        worker3.wait_for_panel(
            lambda p: any(
                t["id"] == fb_tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert worker3.shutdown() == 0
    finally:
        if worker3._proc.poll() is None:
            worker3.shutdown()

    worker4 = WorkerHarness()
    try:
        worker4.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(proj_setting),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
            },
        )
        setting_res = worker4.call(
            "tool.execute",
            {"tool": "delegate_agent_task", "args": {"prompt": "full_stream setting priority"}},
        )
        assert f"cwd={proj_setting}" in setting_res["evidence"]
        m_set = re.search(r"thread (thr-[0-9-]+)", setting_res["evidence"])
        assert m_set is not None
        set_tid = m_set.group(1)
        worker4.wait_for_panel(
            lambda p: any(
                t["id"] == set_tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert worker4.shutdown() == 0
    finally:
        if worker4._proc.poll() is None:
            worker4.shutdown()


# --- 8. Multi-turn CLI --resume continuity, reset on cwd/harness change & stale recovery ---


def test_cli_multi_turn_resume_reset_and_stale_recovery(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    trace_file = tmp_path / "cli_trace.jsonl"
    data_dir = tmp_path / "data"
    proj_a = tmp_path / "proj-a"
    proj_b = tmp_path / "proj-b"
    proj_a.mkdir()
    proj_b.mkdir()

    mock_claude = bin_dir / "claude"
    mock_claude.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json
            import sys

            argv = sys.argv[1:]
            with open({str(trace_file)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{"bin": "claude", "argv": argv}}) + "\\n")

            resumed = "--resume" in argv
            prompt = argv[argv.index("-p") + 1] if "-p" in argv else ""

            if resumed and "stale_session" in prompt:
                sys.stderr.write("No conversation found with session ID\\n")
                sys.exit(1)

            if resumed:
                sid = argv[argv.index("--resume") + 1]
                reply = f"Claude resumed({{sid}}): {{prompt}}"
            elif "stale_session" in prompt:
                sid = "claude-sess-fresh"
                reply = f"Claude recovered fresh: {{prompt}}"
            else:
                sid = "claude-sess-1"
                reply = f"Claude fresh: {{prompt}}"

            for evt in (
                {{"type": "system", "subtype": "init", "session_id": sid}},
                {{
                    "type": "stream_event",
                    "session_id": sid,
                    "event": {{
                        "type": "content_block_delta",
                        "delta": {{"type": "text_delta", "text": reply}},
                    }},
                }},
                {{"type": "result", "subtype": "success", "is_error": False, "result": reply}},
            ):
                sys.stdout.write(json.dumps(evt) + "\\n")
            """
        ),
        encoding="utf-8",
    )
    mock_claude.chmod(mock_claude.stat().st_mode | stat.S_IXUSR)

    mock_codex = bin_dir / "codex"
    mock_codex.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json
            import sys

            argv = sys.argv[1:]
            with open({str(trace_file)!r}, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({{"bin": "codex", "argv": argv}}) + "\\n")

            resumed = len(argv) >= 2 and argv[0] == "exec" and argv[1] == "resume"
            prompt = argv[-1] if argv else ""

            if resumed and "stale_session" in prompt:
                err_evt = {{"type": "error", "message": "Thread expired"}}
                sys.stdout.write(json.dumps(err_evt) + "\\n")
                sys.exit(1)

            if resumed:
                sid = argv[-2]
                reply = f"Codex resumed({{sid}}): {{prompt}}"
            elif "stale_session" in prompt:
                sid = "codex-thr-fresh"
                reply = f"Codex recovered fresh: {{prompt}}"
            else:
                sid = "codex-thr-42"
                reply = f"Codex fresh: {{prompt}}"

            for evt in (
                {{"type": "thread.started", "thread_id": sid}},
                {{
                    "type": "item.completed",
                    "item": {{"id": "m1", "type": "agent_message", "text": reply}},
                }},
                {{"type": "turn.completed"}},
            ):
                sys.stdout.write(json.dumps(evt) + "\\n")
            """
        ),
        encoding="utf-8",
    )
    mock_codex.chmod(mock_codex.stat().st_mode | stat.S_IXUSR)

    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

    worker = WorkerHarness(env=env)
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "data_dir": str(data_dir),
                "settings": {
                    "default_harness": "claude",
                    "default_cwd": str(proj_a),
                    "auto_report_voice": False,
                },
            },
        )

        # --- Claude Turn 1: fresh turn captures session_id ---
        res1 = worker.call(
            "tool.execute",
            {"tool": "delegate_agent_task", "args": {"prompt": "turn one", "harness": "claude"}},
        )
        m1 = re.search(r"thread (thr-[0-9-]+)", res1["evidence"])
        assert m1 is not None
        claude_tid = m1.group(1)

        p1 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == claude_tid and t["status"] == "done" and len(t["messages"]) == 2
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_c1 = next(t for t in p1["data"]["threads"] if t["id"] == claude_tid)
        assert t_c1["upstream_session_id"] == "claude-sess-1"
        assert t_c1["has_session_context"] is True
        assert "Claude fresh: turn one" in t_c1["messages"][-1]["text"]

        # Verify persisted to threads.json.
        persisted = json.loads((data_dir / "threads.json").read_text(encoding="utf-8"))
        saved_c1 = next(t for t in persisted["threads"] if t["id"] == claude_tid)
        assert saved_c1["upstream_session_id"] == "claude-sess-1"

        # --- Claude Turn 2: passes --resume claude-sess-1 ---
        res2 = worker.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"thread_id": claude_tid, "prompt": "turn two"},
            },
        )
        assert res2["status"] == "verified"
        p2 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == claude_tid and t["status"] == "done" and len(t["messages"]) == 4
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_c2 = next(t for t in p2["data"]["threads"] if t["id"] == claude_tid)
        assert "Claude resumed(claude-sess-1): turn two" in t_c2["messages"][-1]["text"]

        # --- Claude Turn 3: stale-session failure auto-recovers ONCE cleanly ---
        worker.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"thread_id": claude_tid, "prompt": "stale_session check"},
            },
        )
        p3 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == claude_tid and t["status"] == "done" and len(t["messages"]) == 6
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_c3 = next(t for t in p3["data"]["threads"] if t["id"] == claude_tid)
        assert t_c3["error"] is None
        assert t_c3["upstream_session_id"] == "claude-sess-fresh"
        assert "Claude recovered fresh: stale_session check" in t_c3["messages"][-1]["text"]

        # --- Changing cwd clears upstream_session_id ---
        upd_cwd = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "update_thread",
                "payload": {"thread_id": claude_tid, "cwd": str(proj_b)},
            },
        )
        t_after_cwd = next(t for t in upd_cwd["data"]["threads"] if t["id"] == claude_tid)
        assert t_after_cwd["upstream_session_id"] == ""
        assert t_after_cwd["has_session_context"] is False

        # --- Codex Turn 1 -> Turn 2 (`exec resume`) -> stale-session auto-recovery ---
        x_res1 = worker.call(
            "tool.execute",
            {"tool": "delegate_agent_task", "args": {"prompt": "codex one", "harness": "codex"}},
        )
        mx = re.search(r"thread (thr-[0-9-]+)", x_res1["evidence"])
        assert mx is not None
        codex_tid = mx.group(1)

        xp1 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == codex_tid and t["status"] == "done" and len(t["messages"]) == 2
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_x1 = next(t for t in xp1["data"]["threads"] if t["id"] == codex_tid)
        assert t_x1["upstream_session_id"] == "codex-thr-42"
        assert t_x1["has_session_context"] is True

        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"thread_id": codex_tid, "prompt": "codex two"},
            },
        )
        xp2 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == codex_tid and t["status"] == "done" and len(t["messages"]) == 4
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_x2 = next(t for t in xp2["data"]["threads"] if t["id"] == codex_tid)
        assert "Codex resumed(codex-thr-42): codex two" in t_x2["messages"][-1]["text"]

        worker.call(
            "tool.execute",
            {
                "tool": "delegate_agent_task",
                "args": {"thread_id": codex_tid, "prompt": "stale_session codex"},
            },
        )
        xp3 = worker.wait_for_panel(
            lambda p: any(
                t["id"] == codex_tid and t["status"] == "done" and len(t["messages"]) == 6
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t_x3 = next(t for t in xp3["data"]["threads"] if t["id"] == codex_tid)
        assert t_x3["error"] is None
        assert t_x3["upstream_session_id"] == "codex-thr-fresh"
        assert "Codex recovered fresh: stale_session codex" in t_x3["messages"][-1]["text"]

        # Changing harness clears upstream_session_id.
        upd_h = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "update_thread",
                "payload": {"thread_id": codex_tid, "harness": "claude"},
            },
        )
        t_after_h = next(t for t in upd_h["data"]["threads"] if t["id"] == codex_tid)
        assert t_after_h["harness"] == "claude"
        assert t_after_h["upstream_session_id"] == ""
        assert t_after_h["has_session_context"] is False

        # Verify exact CLI invocation trace across Claude and Codex runs.
        trace = _read_trace(trace_file)
        claude_calls = [e["argv"] for e in trace if e["bin"] == "claude"]
        assert claude_calls == [
            [
                "-p",
                "turn one",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
            ],
            [
                "--resume",
                "claude-sess-1",
                "-p",
                "turn two",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
            ],
            [
                "--resume",
                "claude-sess-1",
                "-p",
                "stale_session check",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
            ],
            [
                "-p",
                "stale_session check",
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
            ],
        ]

        codex_calls = [e["argv"] for e in trace if e["bin"] == "codex"]
        assert codex_calls == [
            ["exec", "--json", "--skip-git-repo-check", "codex one"],
            ["exec", "resume", "--json", "--skip-git-repo-check", "codex-thr-42", "codex two"],
            [
                "exec",
                "resume",
                "--json",
                "--skip-git-repo-check",
                "codex-thr-42",
                "stale_session codex",
            ],
            ["exec", "--json", "--skip-git-repo-check", "stale_session codex"],
        ]

        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()


# --- 9. Toggleable Voice Permission Approval (setting + approve_agent_permission) ---


def test_approve_agent_permission_disabled_enabled_and_ambiguous(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)

    # (a) Default setting (`allow_voice_approval=False`) blocks voice approval cleanly.
    worker_off = WorkerHarness()
    try:
        init_off = worker_off.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": True,
                },
            },
        )
        assert "approve_agent_permission" in init_off["tools"]

        p_off = worker_off.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "need_permission voice off test"},
            },
        )
        tid_off = p_off["data"]["active_thread_id"]
        w_off = worker_off.wait_for_panel(
            lambda p: any(
                t["id"] == tid_off
                and t["status"] == "waiting_approval"
                and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert w_off["data"]["allow_voice_approval"] is False

        ev_off = worker_off.wait_for_event(
            lambda ev: ev.get("event_type") == "agent_permission_required"
        )
        assert "disabled" in ev_off["content"].lower()
        assert "click" in ev_off["content"].lower()

        blocked = worker_off.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert blocked["status"] == "not_sent"
        assert blocked["delivery"] == "not_sent"
        assert blocked["error_code"] == "voice_approval_disabled"
        assert "Allow Voice Permission Approval" in blocked["evidence"]
        assert worker_off.shutdown() == 0
    finally:
        if worker_off._proc.poll() is None:
            worker_off.shutdown()

    # (b) `allow_voice_approval=True`: allow_once, reject, no_pending, and ambiguous -> targeted.
    worker_on = WorkerHarness()
    try:
        worker_on.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(tmp_path),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": True,
                    "allow_voice_approval": True,
                },
            },
        )

        # No pending permission yet.
        none_res = worker_on.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert none_res["status"] == "error"
        assert none_res["error_code"] == "no_pending_permission"

        # Invalid decision rejected.
        bad_res = worker_on.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "maybe"}},
        )
        assert bad_res["status"] == "error"
        assert bad_res["error_code"] == "invalid_args"

        # 1) Single pending permission -> allow_once without explicit thread_id/request_id.
        p1 = worker_on.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "need_permission voice allow"},
            },
        )
        tid1 = p1["data"]["active_thread_id"]
        w1 = worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid1 and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert w1["data"]["allow_voice_approval"] is True

        ev_on = worker_on.wait_for_event(
            lambda ev: ev.get("event_type") == "agent_permission_required"
        )
        assert "approve_agent_permission" in ev_on["content"]

        allow_res = worker_on.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert allow_res["status"] == "verified"
        assert allow_res["delivery"] == "delivered"
        assert tid1 in allow_res["evidence"]
        assert "decision=allow_once" in allow_res["evidence"]

        d1_sidebar = worker_on.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_sidebar"
            and any(
                t["id"] == tid1 and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t1_done = next(t for t in d1_sidebar["data"]["threads"] if t["id"] == tid1)
        assert "Approved and executed!" in t1_done["messages"][-1]["text"]

        # 2) Reject path via approve_agent_permission.
        p2 = worker_on.call(
            "ui.action",
            {"action_id": "workbench_sidebar", "event": "create_thread", "payload": {}},
        )
        tid2 = p2["data"]["active_thread_id"]
        worker_on.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"thread_id": tid2, "prompt": "need_permission voice reject"},
            },
        )
        worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid2 and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        rej_res = worker_on.call(
            "tool.execute",
            {
                "tool": "approve_agent_permission",
                "args": {"decision": "reject", "thread_id": tid2},
            },
        )
        assert rej_res["status"] == "verified"
        assert "decision=reject" in rej_res["evidence"]

        d2 = worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid2 and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t2_done = next(t for t in d2["data"]["threads"] if t["id"] == tid2)
        assert "Action rejected by user." in t2_done["messages"][-1]["text"]

        # 3) Two threads simultaneously waiting -> ambiguous_permission, then resolve by thread_id.
        pa = worker_on.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "create_thread", "payload": {}},
        )
        tid_a = pa["data"]["active_thread_id"]
        worker_on.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "send_prompt",
                "payload": {"thread_id": tid_a, "prompt": "need_permission ambig A"},
            },
        )
        worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid_a and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )

        pb = worker_on.call(
            "ui.action",
            {"action_id": "workbench_stage", "event": "create_thread", "payload": {}},
        )
        tid_b = pb["data"]["active_thread_id"]
        worker_on.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "send_prompt",
                "payload": {"thread_id": tid_b, "prompt": "need_permission ambig B"},
            },
        )
        both_waiting = worker_on.wait_for_panel(
            lambda p: p.get("badge") == "!2"
            and any(
                t["id"] == tid_a and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
            and any(
                t["id"] == tid_b and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        req_a = next(
            t for t in both_waiting["data"]["threads"] if t["id"] == tid_a
        )["pending_permissions"][0]["request_id"]
        req_b = next(
            t for t in both_waiting["data"]["threads"] if t["id"] == tid_b
        )["pending_permissions"][0]["request_id"]

        ambig = worker_on.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert ambig["status"] == "error"
        assert ambig["delivery"] == "not_sent"
        assert ambig["error_code"] == "ambiguous_permission"
        assert tid_a in ambig["evidence"]
        assert tid_b in ambig["evidence"]
        assert req_a in ambig["evidence"]
        assert req_b in ambig["evidence"]

        # Targeted resolution by thread_id unblocks Thread A only.
        res_a = worker_on.call(
            "tool.execute",
            {
                "tool": "approve_agent_permission",
                "args": {"decision": "allow_once", "thread_id": tid_a},
            },
        )
        assert res_a["status"] == "verified"
        after_a = worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid_a and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        tb_still = next(t for t in after_a["data"]["threads"] if t["id"] == tid_b)
        assert tb_still["status"] == "waiting_approval"

        # Resolve Thread B by exact request_id.
        res_b = worker_on.call(
            "tool.execute",
            {
                "tool": "approve_agent_permission",
                "args": {"decision": "reject", "request_id": req_b},
            },
        )
        assert res_b["status"] == "verified"
        after_b = worker_on.wait_for_panel(
            lambda p: any(
                t["id"] == tid_b and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        tb_done = next(t for t in after_b["data"]["threads"] if t["id"] == tid_b)
        assert "Action rejected by user." in tb_done["messages"][-1]["text"]

        assert worker_on.shutdown() == 0
    finally:
        if worker_on._proc.poll() is None:
            worker_on.shutdown()

    for entry in _read_trace(trace_file):
        if entry.get("event") == "started":
            assert _wait_pid_dead(entry["pid"])


# --- 10. LiveActivity projection (`ui:activity_tray`) & `activity.action` ---


def test_build_live_activities_projection() -> None:
    worker = _worker_mod.AcpWorkbenchWorker()
    now_ms = 1_700_000_000_000

    # Completely empty -> [] so header & floating dock remain invisible at rest.
    assert worker._build_live_activities(now_ms=now_ms) == []

    # Idle, cancelled, and stale (>10 min old) terminal threads still yield [].
    worker._threads = [
        {
            "id": "thr-idle",
            "title": "Idle thread",
            "harness": "claude",
            "cwd": "/tmp/alpha",
            "status": "idle",
            "updated_at_ms": now_ms - 1_000,
            "pending_permissions": [],
            "messages": [],
        },
        {
            "id": "thr-cancelled",
            "title": "Cancelled thread",
            "harness": "codex",
            "cwd": "/tmp/beta",
            "status": "cancelled",
            "updated_at_ms": now_ms - 1_000,
            "pending_permissions": [],
            "messages": [],
        },
        {
            "id": "thr-stale-done",
            "title": "Old completed thread",
            "harness": "gemini",
            "cwd": "/tmp/gamma",
            "status": "done",
            "updated_at_ms": now_ms - (11 * 60 * 1000),
            "pending_permissions": [],
            "messages": [],
        },
    ]
    assert worker._build_live_activities(now_ms=now_ms) == []

    # Mix waiting_approval, running, 3 recent done/error threads, and 1 stale error thread.
    manifest = tomllib.loads((PLUGIN_DIR / "herlive-plugin.toml").read_text(encoding="utf-8"))
    stage_icon_path = next(
        a["icon_path"]
        for a in manifest["contributes"]["ui_actions"]
        if a["id"] == "workbench_stage"
    )

    worker._threads = [
        {
            "id": "thr-run",
            "title": "Refactor parser",
            "harness": "codex",
            "cwd": "/Users/dev/work/herlive-core",
            "status": "running",
            "updated_at_ms": now_ms - 2_000,
            "pending_permissions": [],
            "messages": [
                {"id": "m1", "role": "user", "text": "Refactor parser", "ts_ms": now_ms - 5_000},
                {
                    "id": "m2",
                    "role": "assistant",
                    "text": "Updating token stream...",
                    "ts_ms": now_ms - 2_000,
                    "tool_calls": [
                        {"id": "tc1", "title": "Read lexer.py", "status": "completed"},
                        {"id": "tc2", "title": "Run pytest", "status": "in_progress"},
                    ],
                },
            ],
        },
        {
            "id": "thr-wait",
            "title": "Apply DB migration",
            "harness": "claude",
            "cwd": "/Users/dev/work/billing-api",
            "status": "running",  # pending_permissions forces waiting_approval priority!
            "updated_at_ms": now_ms - 8_000,
            "pending_permissions": [
                {
                    "request_id": "perm-7",
                    "title": "Run migration script",
                    "detail": "python3 migrate.py --apply",
                }
            ],
            "messages": [
                {
                    "id": "w1",
                    "role": "user",
                    "text": "Apply migration safely",
                    "ts_ms": now_ms - 9_000,
                },
                {
                    "id": "w2",
                    "role": "assistant",
                    "text": "",
                    "ts_ms": now_ms - 8_000,
                    "tool_calls": [
                        {"id": "wtc1", "title": "Run migration script", "status": "pending"}
                    ],
                },
            ],
        },
        {
            "id": "thr-done-newest",
            "title": "Fix lint",
            "harness": "opencode",
            "cwd": "/Users/dev/work/web-app",
            "status": "done",
            "updated_at_ms": now_ms - 30_000,
            "pending_permissions": [],
            "messages": [
                {"id": "d1", "role": "user", "text": "Fix lint", "ts_ms": now_ms - 40_000},
                {"id": "d2", "role": "assistant", "text": "Clean!", "ts_ms": now_ms - 30_000},
            ],
        },
        {
            "id": "thr-fail-second",
            "title": "Deploy preview",
            "harness": "custom_acp",
            "cwd": "/Users/dev/work/infra",
            "status": "error",
            "error": "Remote host unreachable",
            "updated_at_ms": now_ms - 60_000,
            "pending_permissions": [],
            "messages": [],
        },
        {
            "id": "thr-done-third-dropped",
            "title": "Older done task",
            "harness": "gemini",
            "cwd": "/Users/dev/work/docs",
            "status": "done",
            "updated_at_ms": now_ms - 120_000,
            "pending_permissions": [],
            "messages": [],
        },
    ]

    items = worker._build_live_activities(now_ms=now_ms)
    assert [item["id"] for item in items] == [
        "thr-wait",
        "thr-run",
        "thr-done-newest",
        "thr-fail-second",
    ]

    wait_item = items[0]
    assert wait_item["plugin_id"] == "herlive.acp-agent-workbench"
    assert wait_item["status"] == "waiting_approval"
    assert wait_item["badge"] == "Claude"
    assert "agent" not in wait_item
    assert wait_item["subtitle"] == "billing-api"
    assert wait_item["icon"] == "agents"
    assert wait_item["icon_path"] == stage_icon_path
    assert wait_item["stage_action_id"] == "workbench_stage"
    assert wait_item["can_reply"] is True
    assert wait_item["pending_approval"] == {
        "id": "perm-7",
        "title": "Run migration script",
        "detail": "python3 migrate.py --apply",
    }
    assert [e["role"] for e in wait_item["entries"]] == ["user", "tool_summary"]
    assert wait_item["entries"][1]["meta"] == "Completed 1 tool steps"
    assert wait_item["entries"][1]["steps"] == ["Run migration script [pending]"]

    run_item = items[1]
    assert run_item["status"] == "running"
    assert run_item["badge"] == "Codex"
    assert run_item["subtitle"] == "herlive-core"
    assert run_item["pending_approval"] is None
    assert [e["role"] for e in run_item["entries"]] == ["user", "tool_summary", "assistant"]
    assert run_item["entries"][1]["meta"] == "Completed 2 tool steps"
    assert run_item["entries"][1]["steps"] == [
        "Read lexer.py [completed]",
        "Run pytest [in_progress]",
    ]
    assert run_item["entries"][2]["text"] == "Updating token stream..."

    done_item = items[2]
    assert done_item["status"] == "done"
    assert done_item["badge"] == "OpenCode"

    fail_item = items[3]
    assert fail_item["status"] == "failed"
    assert fail_item["badge"] == "ACP"
    assert fail_item["entries"][-1]["role"] == "system"
    assert "Remote host unreachable" in fail_item["entries"][-1]["text"]

    # Localized zh-CN tool-step meta copy lives inside the plugin projector.
    worker._locale = "zh-CN"
    zh_items = worker._build_live_activities(now_ms=now_ms)
    assert zh_items[0]["entries"][1]["meta"] == "已完成 1 步工具调用"
    assert zh_items[1]["entries"][1]["meta"] == "已完成 2 步工具调用"
    worker._locale = "en"

    # Validate every emitted dict against HerLive's canonical LiveActivityItem if available.
    try:
        contracts_plugins = importlib.import_module("contracts.plugins")
    except ImportError:
        contracts_plugins = None
    if contracts_plugins is not None:
        for item in items:
            validated = contracts_plugins.LiveActivityItem.model_validate(item)
            assert validated.id == item["id"]


def test_live_activity_actions_approve_deny_reply_and_focus(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    proj_dir = tmp_path / "demo-repo"
    proj_dir.mkdir()

    worker = WorkerHarness()
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "locale": "en",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(proj_dir),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                },
                "permissions": [
                    "tool:register",
                    "session:inject_event",
                    "ui:header_action",
                    "ui:sidebar",
                    "ui:stage",
                    "ui:activity_tray",
                ],
            },
        )

        # Idle on startup -> empty activity list pushed.
        init_act = worker.wait_for_activities(lambda upd: upd.get("items") == [])
        assert init_act["items"] == []

        # 1) Start thread 1 needing permission -> approve via `activity.action`.
        p1 = worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"prompt": "need_permission activity approve"},
            },
        )
        tid1 = p1["data"]["active_thread_id"]
        assert tid1 is not None

        wait_act1 = worker.wait_for_activities(
            lambda upd: any(
                item["id"] == tid1
                and item["status"] == "waiting_approval"
                and item.get("pending_approval")
                for item in upd.get("items", [])
            )
        )
        item1 = next(item for item in wait_act1["items"] if item["id"] == tid1)
        assert item1["badge"] == "ACP"
        assert "agent" not in item1
        assert item1["subtitle"] == "demo-repo"
        assert item1["stage_action_id"] == "workbench_stage"
        approval_id_1 = item1["pending_approval"]["id"]
        assert item1["pending_approval"]["title"] == "Run migration script"

        approve_res = worker.call(
            "activity.action",
            {
                "activity_id": tid1,
                "action": "approve",
                "approval_id": approval_id_1,
            },
        )
        assert approve_res["ok"] is True
        assert any(
            item["id"] == tid1 and item.get("pending_approval") is None
            for item in approve_res["items"]
        )

        done_act1 = worker.wait_for_activities(
            lambda upd: any(
                item["id"] == tid1 and item["status"] == "done"
                for item in upd.get("items", [])
            )
        )
        done_item1 = next(item for item in done_act1["items"] if item["id"] == tid1)
        assert any(
            e["role"] == "assistant" and "Approved and executed!" in e["text"]
            for e in done_item1["entries"]
        )

        # 2) Start thread 2 needing permission -> deny via `activity.action`.
        p2 = worker.call(
            "ui.action",
            {"action_id": "workbench_sidebar", "event": "create_thread", "payload": {}},
        )
        tid2 = p2["data"]["active_thread_id"]
        worker.call(
            "ui.action",
            {
                "action_id": "workbench_sidebar",
                "event": "send_prompt",
                "payload": {"thread_id": tid2, "prompt": "need_permission activity deny"},
            },
        )
        wait_act2 = worker.wait_for_activities(
            lambda upd: any(
                item["id"] == tid2
                and item["status"] == "waiting_approval"
                and item.get("pending_approval")
                for item in upd.get("items", [])
            )
        )
        item2 = next(item for item in wait_act2["items"] if item["id"] == tid2)
        deny_res = worker.call(
            "activity.action",
            {
                "activity_id": tid2,
                "action": "deny",
                "approval_id": item2["pending_approval"]["id"],
            },
        )
        assert deny_res["ok"] is True

        done_act2 = worker.wait_for_activities(
            lambda upd: any(
                item["id"] == tid2 and item["status"] == "done"
                for item in upd.get("items", [])
            )
        )
        done_item2 = next(item for item in done_act2["items"] if item["id"] == tid2)
        assert any(
            e["role"] == "assistant" and "Action rejected by user." in e["text"]
            for e in done_item2["entries"]
        )

        # 3) `focus` on thread 1 selects it and broadcasts stage panel immediately.
        worker.panel_updates.clear()
        focus_res = worker.call(
            "activity.action",
            {"activity_id": tid1, "action": "focus"},
        )
        assert focus_res["ok"] is True
        focused_stage = worker.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_stage"
            and (p.get("data") or {}).get("active_thread_id") == tid1
        )
        assert focused_stage["data"]["active_thread_id"] == tid1

        # 4) `reply` on thread 1 submits a follow-up turn and streams to completion.
        reply_res = worker.call(
            "activity.action",
            {
                "activity_id": tid1,
                "action": "reply",
                "text": "follow up from activity tray",
            },
        )
        assert reply_res["ok"] is True
        replied_item = next(item for item in reply_res["items"] if item["id"] == tid1)
        assert replied_item["status"] == "running"
        assert any(
            e["role"] == "user" and e["text"] == "follow up from activity tray"
            for e in replied_item["entries"]
        )

        done_turn2 = worker.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_stage"
            and any(
                t["id"] == tid1 and t["status"] == "done" and len(t["messages"]) == 4
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        t1_final = next(t for t in done_turn2["data"]["threads"] if t["id"] == tid1)
        assert "All 12 tests pass." in t1_final["messages"][-1]["text"]

        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()

    for entry in _read_trace(trace_file):
        if entry.get("event") == "started":
            assert _wait_pid_dead(entry["pid"])


def test_settings_updated_hot_reloads_without_killing_active_agent(tmp_path: Path) -> None:
    acp_cmd, trace_file = _write_mock_acp_server(tmp_path)
    dir_a = tmp_path / "repo-a"
    dir_b = tmp_path / "repo-b"
    dir_a.mkdir()
    dir_b.mkdir()

    worker = WorkerHarness()
    try:
        worker.call(
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.acp-agent-workbench",
                "locale": "en",
                "settings": {
                    "default_harness": "custom_acp",
                    "default_cwd": str(dir_a),
                    "custom_acp_command": acp_cmd,
                    "auto_report_voice": False,
                    "allow_voice_approval": False,
                    "max_history_threads": 20,
                },
                "permissions": [
                    "tool:register",
                    "session:inject_event",
                    "ui:header_action",
                    "ui:sidebar",
                    "ui:stage",
                    "ui:activity_tray",
                ],
            },
        )

        # Start an active ACP turn that blocks awaiting permission so a subprocess is live.
        p1 = worker.call(
            "ui.action",
            {
                "action_id": "workbench_stage",
                "event": "send_prompt",
                "payload": {"prompt": "need_permission live reload"},
            },
        )
        tid = p1["data"]["active_thread_id"]
        assert tid is not None
        worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid and t["status"] == "waiting_approval" and t["pending_permissions"]
                for t in (p.get("data") or {}).get("threads", [])
            )
        )

        started_pids = [
            e["pid"] for e in _read_trace(trace_file) if e.get("event") == "started"
        ]
        assert len(started_pids) == 1
        assert _pid_alive(started_pids[0])

        # Voice approval is initially disabled.
        blocked = worker.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert blocked["error_code"] == "voice_approval_disabled"

        # Push JSON-RPC notification `settings.updated` live without restarting worker!
        worker.panel_updates.clear()
        worker.send_notification(
            "settings.updated",
            {
                "settings": {
                    "allow_voice_approval": True,
                    "auto_report_voice": True,
                    "default_cwd": str(dir_b),
                    "max_history_threads": 10,
                }
            },
        )
        updated_panel = worker.wait_for_panel(
            lambda p: (p.get("data") or {}).get("allow_voice_approval") is True
            and (p.get("data") or {}).get("auto_report_voice") is True
            and (p.get("data") or {}).get("default_cwd") == str(dir_b)
        )
        assert updated_panel["action_id"] == "workbench_stage"

        # The active ACP subprocess MUST remain alive with the same PID!
        assert _pid_alive(started_pids[0])
        assert [
            e["pid"] for e in _read_trace(trace_file) if e.get("event") == "started"
        ] == started_pids

        # Newly enabled `allow_voice_approval` immediately permits approving the waiting turn.
        allowed = worker.call(
            "tool.execute",
            {"tool": "approve_agent_permission", "args": {"decision": "allow_once"}},
        )
        assert allowed["status"] == "verified"

        worker.wait_for_panel(
            lambda p: any(
                t["id"] == tid and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        voice_ev = worker.wait_for_event(
            lambda ev: ev.get("event_type") == "agent_task_completed"
        )
        assert "Approved and executed!" in voice_ev["content"]

        assert worker.shutdown() == 0
    finally:
        if worker._proc.poll() is None:
            worker.shutdown()

    for pid in [e["pid"] for e in _read_trace(trace_file) if e.get("event") == "started"]:
        assert _wait_pid_dead(pid)
