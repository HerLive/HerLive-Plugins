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
    assert data["name"] == "ACP Agent Workbench"
    assert data["version"] == "1.0.0"
    assert data["author"] == "HerLive Team"
    assert data["min_core_protocol"] == 1
    assert set(data["permissions"]) == {
        "tool:register",
        "session:inject_event",
        "ui:header_action",
        "ui:sidebar",
        "ui:stage",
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
    assert zh["name"] == "后台研发工兵 (ACP)"
    assert zh["ui_actions"]["workbench_sidebar"] == {"label": "研发工兵", "title": "后台研发工兵"}
    assert zh["ui_actions"]["workbench_stage"] == {"label": "研发工作台", "title": "后台研发工作台"}

    field_keys = [f["key"] for f in data["settings"]["fields"]]
    assert field_keys == [
        "default_harness",
        "default_cwd",
        "custom_acp_command",
        "auto_report_voice",
        "max_history_threads",
    ]

    ui_actions = {a["id"]: a for a in data["contributes"]["ui_actions"]}
    assert set(ui_actions.keys()) == {"workbench_sidebar", "workbench_stage"}
    assert ui_actions["workbench_sidebar"]["mode"] == "sidebar"
    assert ui_actions["workbench_stage"]["mode"] == "stage"
    assert ui_actions["workbench_sidebar"]["entry"] == "ui/index.html"
    assert ui_actions["workbench_stage"]["entry"] == "ui/index.html"

    tools = {t["name"]: t for t in data["contributes"]["external_tools"]}
    assert set(tools.keys()) == {"delegate_agent_task", "check_agent_task", "cancel_agent_task"}
    assert tools["delegate_agent_task"]["is_read_only"] is False
    assert tools["check_agent_task"]["is_read_only"] is True
    assert tools["cancel_agent_task"]["is_read_only"] is False
    assert tools["delegate_agent_task"]["parameters"]["required"] == ["prompt"]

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

        done_panel = worker.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_stage"
            and any(
                t["id"] == thread_id and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        sidebar_done = worker.wait_for_panel(
            lambda p: p.get("action_id") == "workbench_sidebar"
            and any(
                t["id"] == thread_id and t["status"] == "done"
                for t in (p.get("data") or {}).get("threads", [])
            )
        )
        assert sidebar_done["data"]["active_thread_id"] == thread_id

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
        {
            "optionId": "a1",
            "option_id": "a1",
            "name": "Allow once",
            "label": "Allow once",
            "kind": "allow_once",
        },
        {
            "optionId": "a2",
            "option_id": "a2",
            "name": "Allow always",
            "label": "Allow always",
            "kind": "allow_always",
        },
        {
            "optionId": "r1",
            "option_id": "r1",
            "name": "Reject",
            "label": "Reject",
            "kind": "reject_once",
        },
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
