#!/usr/bin/env python3
"""JSON-RPC 2.0 stdio runtime plugin worker for `herlive.acp-agent-workbench`.

Coordinates parallel coding-agent threads across ACP (`opencode acp`, custom ACP
servers) and native streaming CLIs (`claude`, `codex`, `gemini`) using pure Python
3.9+ stdlib `asyncio`, pushing throttled `ui.update_panel` snapshots to both
`workbench_sidebar` and `workbench_stage`, persisting bounded thread history,
and emitting optional `session.external_event` voice progress updates.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from acp_client import AcpClient, AcpError, build_acp_permission_outcome
from cli_adapters import (
    ACP_HARNESSES,
    RESUMABLE_CLI_HARNESSES,
    CliStreamRunner,
    build_harness_argv,
    detect_harnesses,
    harness_protocol,
    normalize_session_id,
    resolve_harness,
)

PLUGIN_ID = "herlive.acp-agent-workbench"
SIDEBAR_ACTION_ID = "workbench_sidebar"
STAGE_ACTION_ID = "workbench_stage"
ACTION_IDS: tuple[str, str] = (SIDEBAR_ACTION_ID, STAGE_ACTION_ID)
ACTIVITY_ICON = "agents"
ACTIVITY_ICON_PATH = (
    "M10.5 3.5h3a2 2 0 0 1 2 2v1.75a2 2 0 0 1-2 2h-3a2 2 0 0 1-2-2V5.5"
    "a2 2 0 0 1 2-2ZM12 9.25V12.5M6.75 15.25V14a1.5 1.5 0 0 1 1.5-1.5h7.5"
    "a1.5 1.5 0 0 1 1.5 1.5v1.25M5.25 15.25h3a1.75 1.75 0 0 1 1.75 1.75v1.75"
    "a1.75 1.75 0 0 1-1.75 1.75h-3A1.75 1.75 0 0 1 3.5 18.75V17"
    "a1.75 1.75 0 0 1 1.75-1.75ZM15.75 15.25h3A1.75 1.75 0 0 1 20.5 17v1.75"
    "a1.75 1.75 0 0 1-1.75 1.75h-3A1.75 1.75 0 0 1 14 18.75V17"
    "a1.75 1.75 0 0 1 1.75-1.75Z"
)

MAX_EVENT_CHARS = 2_000
MAX_PANEL_DATA_BYTES = 180_000
STREAM_BROADCAST_INTERVAL_S = 0.12
DEFAULT_MAX_HISTORY_THREADS = 20
MIN_HISTORY_THREADS = 5
MAX_HISTORY_THREADS = 50
RECENT_TERMINAL_ACTIVITY_WINDOW_MS = 10 * 60 * 1000
MAX_RECENT_TERMINAL_ACTIVITIES = 2
MAX_LIVE_ACTIVITIES = 16
MAX_LIVE_ACTIVITY_ENTRIES = 8
MAX_LIVE_ACTIVITY_STEPS = 16

_AGENT_SHORT_NAMES: dict[str, str] = {
    "claude": "Claude",
    "codex": "Codex",
    "gemini": "Gemini",
    "opencode": "OpenCode",
    "custom_acp": "ACP",
}

_MAX_MESSAGES_PER_THREAD = 60
_MAX_TOOL_CALLS_PER_MESSAGE = 64
_MAX_TEXT_CHARS = 32_000
_MAX_THOUGHT_CHARS = 16_000
_MAX_TOOL_OUTPUT_CHARS = 8_000
_MAX_TOOL_DIFF_CHARS = 12_000
_MAX_ARGS_SUMMARY_CHARS = 600


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clamp_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "...[truncated]\n"
    keep = max(0, max_chars - len(marker))
    return marker + text[-keep:] if keep else text[:max_chars]


def _clamp_head(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n...[truncated]"
    keep = max(0, max_chars - len(marker))
    return text[:keep] + marker if keep else text[:max_chars]


def _sanitize_event_text(raw: str, *, max_chars: int = MAX_EVENT_CHARS) -> str:
    clean = "".join(ch for ch in raw if ch in ("\n", "\t") or ord(ch) >= 32).strip()
    return clean[:max_chars].strip()


def _derive_thread_title(prompt: str) -> str:
    first_line = " ".join(prompt.strip().splitlines()[:1]).strip()
    if not first_line:
        return "Untitled task"
    if len(first_line) <= 60:
        return first_line
    return f"{first_line[:57].rstrip()}..."


def _expand_cwd(raw: str) -> str:
    return os.path.expanduser(raw)


def _is_home_dir(path_str: str) -> bool:
    if not path_str:
        return True
    home = os.path.realpath(os.path.expanduser("~"))
    target = os.path.realpath(_expand_cwd(path_str))
    return target == home


def _validate_cwd_dir(cwd: str) -> None:
    if not Path(cwd).is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {cwd}")


def _encoded_size(payload: dict[str, Any]) -> int:
    return len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )


def bound_panel_data(
    raw_data: dict[str, Any],
    *,
    max_bytes: int = MAX_PANEL_DATA_BYTES,
) -> dict[str, Any]:
    """Return a deep-copied panel `data` dict strictly bounded to `<= max_bytes` UTF-8 bytes."""
    data = copy.deepcopy(raw_data)
    if _encoded_size(data) <= max_bytes:
        return data

    active_id = data.get("active_thread_id")
    threads: list[dict[str, Any]] = data.get("threads") or []

    def _trim_tool_fields(
        target_threads: list[dict[str, Any]], out_cap: int, diff_cap: int
    ) -> None:
        for thr in target_threads:
            for msg in thr.get("messages") or ():
                for tc in msg.get("tool_calls") or ():
                    if tc.get("output"):
                        tc["output"] = _clamp_tail(str(tc["output"]), out_cap)
                    if tc.get("diff"):
                        tc["diff"] = _clamp_head(str(tc["diff"]), diff_cap)

    def _trim_text_fields(
        target_threads: list[dict[str, Any]], text_cap: int, thought_cap: int
    ) -> None:
        for thr in target_threads:
            for msg in thr.get("messages") or ():
                if msg.get("thought"):
                    msg["thought"] = _clamp_tail(str(msg["thought"]), thought_cap)
                if msg.get("text"):
                    msg["text"] = _clamp_tail(str(msg["text"]), text_cap)

    inactive = [t for t in threads if t.get("id") != active_id]
    active = [t for t in threads if t.get("id") == active_id]

    # Stage 1: compact verbose tool outputs/diffs and reasoning on non-active threads.
    _trim_tool_fields(inactive, 400, 400)
    _trim_text_fields(inactive, 3_000, 300)
    if _encoded_size(data) <= max_bytes:
        return data

    # Stage 2: keep only recent messages on non-active threads.
    for limit in (6, 2):
        for thr in inactive:
            msgs = thr.get("messages") or []
            if len(msgs) > limit:
                thr["messages"] = msgs[-limit:]
        if _encoded_size(data) <= max_bytes:
            return data

    # Stage 3: compact older messages & tool payloads on the active thread.
    _trim_tool_fields(active, 1_500, 2_000)
    _trim_text_fields(active, 12_000, 2_000)
    if _encoded_size(data) <= max_bytes:
        return data

    for msg_limit, text_cap, out_cap in ((20, 6_000, 800), (10, 3_000, 400), (4, 1_500, 200)):
        for thr in active:
            msgs = thr.get("messages") or []
            if len(msgs) > msg_limit:
                thr["messages"] = msgs[-msg_limit:]
        _trim_tool_fields(active, out_cap, out_cap)
        _trim_text_fields(active, text_cap, 400)
        if _encoded_size(data) <= max_bytes:
            return data

    # Stage 4: drop oldest non-active threads until under budget.
    while len(threads) > 1 and _encoded_size(data) > max_bytes:
        drop_idx = next(
            (i for i in range(len(threads) - 1, -1, -1) if threads[i].get("id") != active_id),
            len(threads) - 1,
        )
        threads.pop(drop_idx)

    # Stage 5: hard fallback if a single active thread is still oversized.
    if _encoded_size(data) > max_bytes and threads:
        thr = threads[0]
        thr["messages"] = (thr.get("messages") or [])[-2:]
        for msg in thr["messages"]:
            msg["text"] = _clamp_tail(str(msg.get("text") or ""), 2_000)
            msg["thought"] = ""
            msg["tool_calls"] = (msg.get("tool_calls") or [])[-4:]
            for tc in msg["tool_calls"]:
                tc["output"] = ""
                tc["diff"] = ""

    return data


@dataclass
class _PendingPermission:
    request_id: str
    thread_id: str
    title: str
    options: list[dict[str, str]]
    future: asyncio.Future[dict[str, Any]]


@dataclass
class _ActiveRun:
    thread_id: str
    task: asyncio.Task[None]
    acp_client: AcpClient | None = None
    cli_runner: CliStreamRunner | None = None
    cancelled: bool = False


class AcpWorkbenchWorker:
    """Asyncio HerLive runtime plugin worker managing parallel ACP & CLI coding agents."""

    def __init__(self) -> None:
        self._write_lock = threading.Lock()
        self._locale = "en"
        self._data_dir: Path | None = None
        self._permissions: set[str] | None = None

        self._default_harness = "auto"
        self._default_cwd = ""
        self._last_used_cwd = ""
        self._custom_acp_command = ""
        self._auto_report_voice = True
        self._allow_voice_approval = False
        self._max_history_threads = DEFAULT_MAX_HISTORY_THREADS

        self._harnesses: list[dict[str, Any]] = []
        self._threads: list[dict[str, Any]] = []
        self._active_thread_id: str | None = None

        self._thread_seq = 0
        self._msg_seq = 0
        self._perm_seq = 0
        self._event_seq = 0

        self._active_runs: dict[str, _ActiveRun] = {}
        self._acp_clients: dict[str, AcpClient] = {}
        self._pending_permissions: dict[str, _PendingPermission] = {}

        self._throttle_task: asyncio.Task[None] | None = None
        self._last_broadcast_mono = 0.0
        self._last_panel_ts_ms = 0
        self._shutting_down = False

    # --- JSON-RPC stdio transport ---

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def _can_inject_event(self) -> bool:
        return self._permissions is None or "session:inject_event" in self._permissions

    def _can_update_activities(self) -> bool:
        return self._permissions is None or "ui:activity_tray" in self._permissions

    def _emit_voice_event(
        self,
        *,
        event_type: str,
        content: str,
        wake_policy: str = "idle_only",
        thread_id: str = "",
    ) -> None:
        if not self._can_inject_event():
            return
        clean = _sanitize_event_text(content, max_chars=MAX_EVENT_CHARS)
        if not clean:
            return
        policy = wake_policy if wake_policy in ("idle_only", "next_turn", "urgent") else "idle_only"
        self._event_seq += 1
        ev_id = f"acp-{thread_id or 'global'}-{self._event_seq}"
        self.notify(
            "session.external_event",
            {
                "event_id": ev_id,
                "event_type": event_type,
                "content": clean,
                "wake_policy": policy,
            },
        )

    # --- Settings, detection & persistence ---

    def _apply_settings(self, settings: dict[str, Any]) -> None:
        harness = str(settings.get("default_harness") or "").strip().lower()
        if harness in ("auto", "claude", "codex", "gemini", "opencode", "custom_acp"):
            self._default_harness = harness
        if isinstance(settings.get("default_cwd"), str):
            self._default_cwd = settings["default_cwd"].strip()
        if isinstance(settings.get("custom_acp_command"), str):
            self._custom_acp_command = settings["custom_acp_command"].strip()
        if isinstance(settings.get("auto_report_voice"), bool):
            self._auto_report_voice = settings["auto_report_voice"]
        if isinstance(settings.get("allow_voice_approval"), bool):
            self._allow_voice_approval = settings["allow_voice_approval"]
        raw_max = settings.get("max_history_threads")
        if isinstance(raw_max, (int, float)) and not isinstance(raw_max, bool):
            self._max_history_threads = max(
                MIN_HISTORY_THREADS, min(MAX_HISTORY_THREADS, int(raw_max))
            )

    def _refresh_harnesses(self) -> list[dict[str, Any]]:
        self._harnesses = detect_harnesses(self._custom_acp_command)
        return self._harnesses

    def _remember_cwd(self, raw_cwd: str | None) -> None:
        clean = str(raw_cwd or "").strip()
        if not clean:
            return
        expanded = _expand_cwd(clean)
        if Path(expanded).is_dir():
            self._last_used_cwd = expanded

    def _effective_default_cwd(self) -> str:
        if self._default_cwd:
            return _expand_cwd(self._default_cwd)
        if self._last_used_cwd:
            candidate = _expand_cwd(self._last_used_cwd)
            if Path(candidate).is_dir():
                return candidate
        active = self._find_thread(self._active_thread_id)
        if active is not None:
            active_cwd = str(active.get("cwd") or "").strip()
            if active_cwd:
                candidate = _expand_cwd(active_cwd)
                if Path(candidate).is_dir():
                    return candidate
        return os.path.expanduser("~")

    def _threads_path(self) -> Path | None:
        if self._data_dir is None:
            return None
        return self._data_dir / "threads.json"

    def _trim_threads(self) -> None:
        if len(self._threads) <= self._max_history_threads:
            return
        active_id = self._active_thread_id
        # Prefer keeping active thread and currently running threads when trimming.
        while len(self._threads) > self._max_history_threads:
            drop_idx = next(
                (
                    i
                    for i in range(len(self._threads) - 1, -1, -1)
                    if self._threads[i]["id"] != active_id
                    and self._threads[i]["id"] not in self._active_runs
                ),
                len(self._threads) - 1,
            )
            dropped = self._threads.pop(drop_idx)
            if dropped["id"] == self._active_thread_id:
                self._active_thread_id = self._threads[0]["id"] if self._threads else None

    def _persist_threads(self) -> None:
        target = self._threads_path()
        if target is None:
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            bounded = bound_panel_data(
                {
                    "schema_version": 1,
                    "active_thread_id": self._active_thread_id,
                    "last_used_cwd": self._last_used_cwd,
                    "threads": self._threads,
                },
                max_bytes=MAX_PANEL_DATA_BYTES,
            )
            tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
            raw = json.dumps(bounded, ensure_ascii=False, separators=(",", ":"))
            tmp_path.write_text(raw, encoding="utf-8")
            os.replace(tmp_path, target)
        except OSError as exc:
            print(f"[acp-workbench] failed to persist threads: {exc}", file=sys.stderr, flush=True)

    def _load_threads(self) -> None:
        target = self._threads_path()
        if target is None or not target.is_file():
            return
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[acp-workbench] failed to load threads: {exc}", file=sys.stderr, flush=True)
            return
        if not isinstance(raw, dict):
            return
        saved_last_cwd = raw.get("last_used_cwd")
        if isinstance(saved_last_cwd, str) and saved_last_cwd.strip():
            self._remember_cwd(saved_last_cwd)
        loaded_threads: list[dict[str, Any]] = []
        for item in raw.get("threads") or ():
            if not isinstance(item, dict) or not item.get("id"):
                continue
            status = str(item.get("status") or "idle")
            if status in ("running", "waiting_approval"):
                status = "cancelled"
            messages: list[dict[str, Any]] = []
            for msg in item.get("messages") or ():
                if not isinstance(msg, dict):
                    continue
                messages.append(
                    {
                        "id": str(msg.get("id") or self._next_msg_id()),
                        "role": str(msg.get("role") or "assistant"),
                        "text": str(msg.get("text") or ""),
                        "thought": str(msg.get("thought") or ""),
                        "ts_ms": int(msg.get("ts_ms") or _now_ms()),
                        "streaming": False,
                        "tool_calls": [
                            {
                                "id": str(tc.get("id") or ""),
                                "title": str(tc.get("title") or "Tool call"),
                                "kind": str(tc.get("kind") or "other"),
                                "status": str(tc.get("status") or "completed"),
                                "args_summary": str(tc.get("args_summary") or ""),
                                "output": str(tc.get("output") or ""),
                                "diff": str(tc.get("diff") or ""),
                            }
                            for tc in (msg.get("tool_calls") or ())
                            if isinstance(tc, dict)
                        ],
                    }
                )
            loaded_threads.append(
                {
                    "id": str(item["id"]),
                    "title": str(item.get("title") or "Untitled task"),
                    "harness": str(item.get("harness") or "claude"),
                    "protocol": str(
                        item.get("protocol")
                        or harness_protocol(str(item.get("harness") or "claude"))
                    ),
                    "cwd": str(item.get("cwd") or self._effective_default_cwd()),
                    "upstream_session_id": normalize_session_id(item.get("upstream_session_id")),
                    "status": status,
                    "created_at_ms": int(item.get("created_at_ms") or _now_ms()),
                    "updated_at_ms": int(item.get("updated_at_ms") or _now_ms()),
                    "error": str(item["error"]) if item.get("error") else None,
                    "plan": [
                        {
                            "content": str(entry.get("content") or ""),
                            "status": str(entry.get("status") or "pending"),
                            "priority": str(entry.get("priority") or "medium"),
                        }
                        for entry in (item.get("plan") or ())
                        if isinstance(entry, dict)
                    ],
                    "pending_permissions": [],
                    "messages": messages[-_MAX_MESSAGES_PER_THREAD:],
                }
            )
        self._threads = loaded_threads[: self._max_history_threads]
        saved_active = raw.get("active_thread_id")
        if isinstance(saved_active, str) and self._find_thread(saved_active) is not None:
            self._active_thread_id = saved_active
        elif self._threads:
            self._active_thread_id = self._threads[0]["id"]
        else:
            self._active_thread_id = None

    # --- Thread helpers ---

    def _next_thread_id(self) -> str:
        self._thread_seq += 1
        return f"thr-{_now_ms()}-{self._thread_seq}"

    def _next_msg_id(self) -> str:
        self._msg_seq += 1
        return f"msg-{self._msg_seq}"

    def _next_perm_id(self) -> str:
        self._perm_seq += 1
        return f"perm-{self._perm_seq}"

    def _find_thread(self, thread_id: str | None) -> dict[str, Any] | None:
        if not thread_id:
            return None
        for thread in self._threads:
            if thread["id"] == thread_id:
                return thread
        return None

    def _create_thread(
        self,
        *,
        title: str = "",
        harness: str | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        resolved_harness, protocol = resolve_harness(
            harness,
            default_harness=self._default_harness,
            harnesses=self._harnesses,
        )
        raw_cwd = str(cwd or "").strip()
        if raw_cwd:
            effective_cwd = _expand_cwd(raw_cwd)
            self._remember_cwd(effective_cwd)
        else:
            effective_cwd = self._effective_default_cwd()
        now = _now_ms()
        thread = {
            "id": self._next_thread_id(),
            "title": title.strip()[:80] or "New Thread",
            "harness": resolved_harness,
            "protocol": protocol,
            "cwd": effective_cwd,
            "upstream_session_id": "",
            "status": "idle",
            "created_at_ms": now,
            "updated_at_ms": now,
            "error": None,
            "plan": [],
            "pending_permissions": [],
            "messages": [],
        }
        self._threads.insert(0, thread)
        self._active_thread_id = thread["id"]
        self._trim_threads()
        return thread

    # --- Panel state construction & throttled dual-action broadcasting ---

    def _panel_title(self, action_id: str) -> str:
        _ = action_id
        if self._locale.lower().startswith("zh"):
            return "后台 Agent 委派"
        return "Background Agents"

    def _panel_badge(self) -> str:
        pending_approvals = sum(len(t.get("pending_permissions") or ()) for t in self._threads)
        if pending_approvals > 0:
            return f"!{pending_approvals}"
        running = sum(1 for t in self._threads if t.get("status") == "running")
        if running > 0:
            return str(running)
        return ""

    def _thread_has_session_context(self, thread: dict[str, Any]) -> bool:
        harness_id = str(thread.get("harness") or "")
        if harness_id in ACP_HARNESSES:
            client = self._acp_clients.get(thread["id"])
            return bool(client is not None and client.is_alive() and client.session_id)
        if harness_id in RESUMABLE_CLI_HARNESSES:
            return bool(normalize_session_id(thread.get("upstream_session_id")))
        return False

    async def _apply_thread_target_overrides(
        self,
        thread: dict[str, Any],
        *,
        harness: str | None = None,
        cwd: str | None = None,
    ) -> bool:
        changed = False
        if harness:
            new_h, new_proto = resolve_harness(
                harness,
                default_harness=self._default_harness,
                harnesses=self._harnesses,
            )
            if new_h != thread["harness"]:
                thread["harness"] = new_h
                thread["protocol"] = new_proto
                changed = True
        if cwd:
            new_cwd = _expand_cwd(cwd)
            self._remember_cwd(new_cwd)
            if new_cwd != thread["cwd"]:
                thread["cwd"] = new_cwd
                changed = True
        if changed:
            thread["upstream_session_id"] = ""
            if thread["id"] not in self._active_runs:
                old_client = self._acp_clients.pop(thread["id"], None)
                if old_client is not None:
                    await old_client.close(grace_s=0.25)
        return changed

    def _build_panel_data(self) -> dict[str, Any]:
        effective_cwd = self._effective_default_cwd()
        panel_threads = [
            {**thread, "has_session_context": self._thread_has_session_context(thread)}
            for thread in self._threads
        ]
        raw = {
            "harnesses": self._harnesses,
            "default_cwd": effective_cwd,
            "cwd_is_home": _is_home_dir(effective_cwd),
            "auto_report_voice": self._auto_report_voice,
            "allow_voice_approval": self._allow_voice_approval,
            "active_thread_id": self._active_thread_id,
            "threads": panel_threads,
        }
        return bound_panel_data(raw, max_bytes=MAX_PANEL_DATA_BYTES)

    def _next_panel_ts_ms(self) -> int:
        now = _now_ms()
        if now <= self._last_panel_ts_ms:
            now = self._last_panel_ts_ms + 1
        self._last_panel_ts_ms = now
        return now

    def _build_panel(
        self,
        action_id: str,
        *,
        shared_data: dict[str, Any] | None = None,
        updated_at_ms: int | None = None,
    ) -> dict[str, Any]:
        data = shared_data if shared_data is not None else self._build_panel_data()
        ts_ms = updated_at_ms if updated_at_ms is not None else self._next_panel_ts_ms()
        running = sum(1 for t in self._threads if t.get("status") == "running")
        waiting = sum(len(t.get("pending_permissions") or ()) for t in self._threads)
        status_value = (
            f"{waiting} approval(s) needed"
            if waiting
            else (f"{running} running" if running else f"{len(self._threads)} thread(s)")
        )
        return {
            "plugin_id": PLUGIN_ID,
            "action_id": action_id,
            "title": self._panel_title(action_id),
            "badge": self._panel_badge(),
            "updated_at_ms": ts_ms,
            "blocks": [
                {
                    "kind": "status",
                    "label": "Background Agents",
                    "value": status_value,
                    "tone": "warn" if waiting else ("ok" if running else "neutral"),
                }
            ],
            "data": data,
        }

    def _build_activity_entries(self, thread: dict[str, Any]) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        for idx, msg in enumerate(thread.get("messages") or ()):
            if not isinstance(msg, dict):
                continue
            msg_id = str(msg.get("id") or f"msg-{idx + 1}")[:64]
            role = str(msg.get("role") or "assistant")
            ts_ms = int(msg.get("ts_ms") or 0)
            text = str(msg.get("text") or "").strip()
            if role == "user":
                if text:
                    entries.append(
                        {
                            "id": f"{msg_id}:user",
                            "role": "user",
                            "text": _clamp_tail(text, 1_200),
                            "meta": "",
                            "steps": [],
                            "ts_ms": ts_ms,
                        }
                    )
                continue
            tool_calls = [
                tc for tc in (msg.get("tool_calls") or ()) if isinstance(tc, dict)
            ]
            if tool_calls:
                steps: list[str] = []
                for tc in tool_calls[-MAX_LIVE_ACTIVITY_STEPS:]:
                    tc_title = str(tc.get("title") or "Tool call").strip() or "Tool call"
                    tc_status = str(tc.get("status") or "").strip()
                    step_line = f"{tc_title} [{tc_status}]" if tc_status else tc_title
                    steps.append(step_line[:160])
                if steps:
                    entries.append(
                        {
                            "id": f"{msg_id}:tools",
                            "role": "tool_summary",
                            "text": ", ".join(steps[:3])[:1_200],
                            "meta": "",
                            "steps": steps,
                            "ts_ms": ts_ms,
                        }
                    )
            if text:
                entries.append(
                    {
                        "id": f"{msg_id}:assistant",
                        "role": "assistant",
                        "text": _clamp_tail(text, 1_200),
                        "meta": "",
                        "steps": [],
                        "ts_ms": ts_ms,
                    }
                )
        err = str(thread.get("error") or "").strip()
        if err and str(thread.get("status") or "") in ("error", "failed"):
            entries.append(
                {
                    "id": f"{str(thread.get('id') or 'thr')[:64]}:error",
                    "role": "system",
                    "text": err[:1_200],
                    "meta": "error",
                    "steps": [],
                    "ts_ms": int(thread.get("updated_at_ms") or 0),
                }
            )
        return entries[-MAX_LIVE_ACTIVITY_ENTRIES:]

    def _build_live_activities(self, *, now_ms: int | None = None) -> list[dict[str, Any]]:
        now = now_ms if now_ms is not None else _now_ms()
        active_candidates: list[tuple[int, tuple[int, str], dict[str, Any], str]] = []
        terminal_candidates: list[tuple[tuple[int, int, str], dict[str, Any], str]] = []

        for thread in self._threads:
            pending_perms = [
                p for p in (thread.get("pending_permissions") or ()) if isinstance(p, dict)
            ]
            raw_status = str(thread.get("status") or "idle")
            if pending_perms or raw_status == "waiting_approval":
                status = "waiting_approval"
            elif raw_status == "running":
                status = "running"
            elif raw_status == "done":
                status = "done"
            elif raw_status in ("error", "failed"):
                status = "failed"
            else:
                continue

            created_at_ms = int(thread.get("created_at_ms") or 0)
            updated_at_ms = int(thread.get("updated_at_ms") or 0)
            # Active threads keep immutable creation order so concurrent streaming tasks never
            # swap pill slots on every token tick; finished threads show most recently completed.
            if status in ("waiting_approval", "running"):
                rank = 0 if status == "waiting_approval" else 1
                active_candidates.append(
                    (rank, (-created_at_ms, str(thread.get("id") or "")), thread, status)
                )
            elif (
                updated_at_ms > 0
                and (now - updated_at_ms) <= RECENT_TERMINAL_ACTIVITY_WINDOW_MS
            ):
                terminal_candidates.append(
                    ((-updated_at_ms, -created_at_ms, str(thread.get("id") or "")), thread, status)
                )

        active_candidates.sort(key=lambda item: (item[0], item[1]))
        terminal_candidates.sort(key=lambda item: item[0])

        selected: list[tuple[dict[str, Any], str]] = [
            (thr, st) for _, _, thr, st in active_candidates
        ] + [(thr, st) for _, thr, st in terminal_candidates[:MAX_RECENT_TERMINAL_ACTIVITIES]]

        items: list[dict[str, Any]] = []
        for thread, status in selected[:MAX_LIVE_ACTIVITIES]:
            harness_id = str(thread.get("harness") or "").strip().lower()
            agent = _AGENT_SHORT_NAMES.get(harness_id, harness_id[:24] or "ACP")
            raw_cwd = str(thread.get("cwd") or "").strip()
            subtitle = (Path(raw_cwd).name or raw_cwd)[:80] if raw_cwd else ""
            title = (str(thread.get("title") or "Untitled task").strip() or "Untitled task")[:80]

            pending_approval: dict[str, Any] | None = None
            pending_perms = [
                p for p in (thread.get("pending_permissions") or ()) if isinstance(p, dict)
            ]
            if pending_perms:
                first = pending_perms[0]
                perm_id = str(first.get("request_id") or "").strip()[:80]
                perm_title = (
                    str(first.get("title") or "Permission requested").strip()
                    or "Permission requested"
                )[:120]
                perm_detail = str(first.get("detail") or "").strip()[:400]
                if perm_id:
                    pending_approval = {
                        "id": perm_id,
                        "title": perm_title,
                        "detail": perm_detail,
                    }

            items.append(
                {
                    "plugin_id": PLUGIN_ID,
                    "id": str(thread["id"])[:96],
                    "title": title,
                    "agent": agent[:24],
                    "subtitle": subtitle,
                    "icon": ACTIVITY_ICON,
                    "icon_path": ACTIVITY_ICON_PATH,
                    "status": status,
                    "stage_action_id": STAGE_ACTION_ID,
                    "entries": self._build_activity_entries(thread),
                    "pending_approval": pending_approval,
                    "can_reply": True,
                    "updated_at_ms": int(thread.get("updated_at_ms") or now),
                }
            )
        return items

    def _broadcast_activities_now(self) -> None:
        if self._shutting_down or not self._can_update_activities():
            return
        self.notify("ui.update_activities", {"items": self._build_live_activities()})

    def _broadcast_panels_now(self) -> None:
        if self._shutting_down:
            return
        if self._throttle_task is not None and not self._throttle_task.done():
            self._throttle_task.cancel()
        self._throttle_task = None
        self._last_broadcast_mono = time.monotonic()
        shared_data = self._build_panel_data()
        ts_ms = self._next_panel_ts_ms()
        for action_id in ACTION_IDS:
            self.notify(
                "ui.update_panel",
                self._build_panel(action_id, shared_data=shared_data, updated_at_ms=ts_ms),
            )
        self._broadcast_activities_now()

    def _schedule_broadcast(self, *, immediate: bool = False) -> None:
        if self._shutting_down:
            return
        if immediate:
            self._broadcast_panels_now()
            return
        now = time.monotonic()
        elapsed = now - self._last_broadcast_mono
        if elapsed >= STREAM_BROADCAST_INTERVAL_S:
            self._broadcast_panels_now()
            return
        if self._throttle_task is not None and not self._throttle_task.done():
            return
        delay = max(0.01, STREAM_BROADCAST_INTERVAL_S - elapsed)

        async def _delayed() -> None:
            try:
                await asyncio.sleep(delay)
                self._broadcast_panels_now()
            except asyncio.CancelledError:
                pass

        self._throttle_task = asyncio.create_task(_delayed())

    # --- Streaming event application ---

    def _apply_agent_event(
        self,
        thread: dict[str, Any],
        assistant_msg: dict[str, Any],
        event: dict[str, Any],
    ) -> bool:
        """Apply one normalized agent event to thread/message state.

        Returns True when the update represents a structural transition that should
        flush immediately (tool call, plan, error) rather than wait for chunk throttle.
        """
        kind = str(event.get("kind") or "")
        thread["updated_at_ms"] = _now_ms()

        if kind == "session_id":
            sid = normalize_session_id(event.get("session_id"))
            if sid and thread.get("upstream_session_id") != sid:
                thread["upstream_session_id"] = sid
                self._persist_threads()
                return True
            return False

        if kind == "message_chunk":
            chunk = str(event.get("text") or "")
            if chunk:
                assistant_msg["text"] = _clamp_tail(
                    assistant_msg["text"] + chunk, _MAX_TEXT_CHARS
                )
            return False

        if kind == "thought_chunk":
            chunk = str(event.get("text") or "")
            if chunk:
                assistant_msg["thought"] = _clamp_tail(
                    assistant_msg["thought"] + chunk, _MAX_THOUGHT_CHARS
                )
            return False

        if kind == "tool_call":
            raw_tc = event.get("tool_call")
            if not isinstance(raw_tc, dict):
                return False
            calls: list[dict[str, Any]] = assistant_msg["tool_calls"]
            call_id = str(raw_tc.get("id") or f"tc-{len(calls) + 1}")
            existing = next((c for c in calls if c["id"] == call_id), None)
            if existing is not None:
                for field in ("title", "kind", "status"):
                    if raw_tc.get(field):
                        existing[field] = str(raw_tc[field])
                if raw_tc.get("args_summary"):
                    existing["args_summary"] = str(raw_tc["args_summary"])[
                        :_MAX_ARGS_SUMMARY_CHARS
                    ]
                if raw_tc.get("output"):
                    existing["output"] = _clamp_tail(
                        str(raw_tc["output"]), _MAX_TOOL_OUTPUT_CHARS
                    )
                if raw_tc.get("diff"):
                    existing["diff"] = _clamp_head(str(raw_tc["diff"]), _MAX_TOOL_DIFF_CHARS)
            else:
                calls.append(
                    {
                        "id": call_id,
                        "title": str(raw_tc.get("title") or "Tool call")[:160],
                        "kind": str(raw_tc.get("kind") or "other")[:48],
                        "status": str(raw_tc.get("status") or "in_progress"),
                        "args_summary": str(raw_tc.get("args_summary") or "")[
                            :_MAX_ARGS_SUMMARY_CHARS
                        ],
                        "output": _clamp_tail(
                            str(raw_tc.get("output") or ""), _MAX_TOOL_OUTPUT_CHARS
                        ),
                        "diff": _clamp_head(
                            str(raw_tc.get("diff") or ""), _MAX_TOOL_DIFF_CHARS
                        ),
                    }
                )
                if len(calls) > _MAX_TOOL_CALLS_PER_MESSAGE:
                    del calls[: len(calls) - _MAX_TOOL_CALLS_PER_MESSAGE]
            return True

        if kind == "tool_call_update":
            raw_tc = event.get("tool_call")
            if not isinstance(raw_tc, dict):
                return False
            calls = assistant_msg["tool_calls"]
            call_id = str(raw_tc.get("id") or "")
            existing = next((c for c in calls if call_id and c["id"] == call_id), None)
            if existing is None and not call_id:
                for cand in reversed(calls):
                    if cand["status"] in ("pending", "in_progress"):
                        existing = cand
                        break
            if existing is None:
                calls.append(
                    {
                        "id": call_id or f"tc-{len(calls) + 1}",
                        "title": str(raw_tc.get("title") or "Tool call")[:160],
                        "kind": str(raw_tc.get("kind") or "other")[:48],
                        "status": str(raw_tc.get("status") or "in_progress"),
                        "args_summary": str(raw_tc.get("args_summary") or "")[
                            :_MAX_ARGS_SUMMARY_CHARS
                        ],
                        "output": _clamp_tail(
                            str(raw_tc.get("output") or ""), _MAX_TOOL_OUTPUT_CHARS
                        ),
                        "diff": _clamp_head(
                            str(raw_tc.get("diff") or ""), _MAX_TOOL_DIFF_CHARS
                        ),
                    }
                )
            else:
                for field in ("title", "kind", "status"):
                    if raw_tc.get(field):
                        existing[field] = str(raw_tc[field])
                if raw_tc.get("args_summary"):
                    existing["args_summary"] = str(raw_tc["args_summary"])[
                        :_MAX_ARGS_SUMMARY_CHARS
                    ]
                if raw_tc.get("output"):
                    existing["output"] = _clamp_tail(
                        str(raw_tc["output"]), _MAX_TOOL_OUTPUT_CHARS
                    )
                if raw_tc.get("diff"):
                    existing["diff"] = _clamp_head(str(raw_tc["diff"]), _MAX_TOOL_DIFF_CHARS)
            return True

        if kind == "plan":
            entries = event.get("entries")
            if isinstance(entries, list):
                thread["plan"] = [
                    {
                        "content": str(e.get("content") or "")[:240],
                        "status": str(e.get("status") or "pending"),
                        "priority": str(e.get("priority") or "medium"),
                    }
                    for e in entries[:40]
                    if isinstance(e, dict) and str(e.get("content") or "").strip()
                ]
            return True

        if kind == "result":
            text = str(event.get("text") or "").strip()
            if event.get("is_error"):
                thread["error"] = text or "Agent reported an error"
            elif text and not assistant_msg["text"].strip():
                assistant_msg["text"] = _clamp_tail(text, _MAX_TEXT_CHARS)
            return True

        if kind == "error":
            msg = str(event.get("message") or "Agent execution failed")
            thread["error"] = msg[:1_000]
            return True

        return False

    # --- Agent execution lifecycle (ACP & CLI) ---

    async def _handle_permission_request(
        self, thread: dict[str, Any], raw_card: dict[str, Any]
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        request_id = self._next_perm_id()
        card = {
            "request_id": request_id,
            "title": str(raw_card.get("title") or "Permission requested"),
            "tool_name": str(raw_card.get("tool_name") or "tool"),
            "kind": str(raw_card.get("kind") or "other"),
            "detail": str(raw_card.get("detail") or ""),
            "options": list(raw_card.get("options") or []),
        }
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_permissions[request_id] = _PendingPermission(
            request_id=request_id,
            thread_id=thread["id"],
            title=card["title"],
            options=card["options"],
            future=fut,
        )
        thread["pending_permissions"].append(card)
        thread["status"] = "waiting_approval"
        thread["updated_at_ms"] = _now_ms()
        self._broadcast_panels_now()

        if self._auto_report_voice:
            detail_bit = f" ({card['detail'][:120]})" if card["detail"] else ""
            if self._allow_voice_approval:
                action_hint = (
                    " Ask the user whether to allow once, always allow, or reject; "
                    "once they explicitly confirm by voice, you may call "
                    f"approve_agent_permission(thread_id='{thread['id']}', "
                    f"request_id='{request_id}', decision=...), or they can click "
                    "Allow/Reject in the Background Agents panel."
                )
            else:
                action_hint = (
                    " Voice permission approval is disabled; ask the user to click "
                    "Allow or Reject directly in the Background Agents panel."
                )
            self._emit_voice_event(
                event_type="agent_permission_required",
                content=(
                    f"Background Agents [{thread['title']}] needs approval for "
                    f"{card['title']}{detail_bit}.{action_hint}"
                ),
                wake_policy="idle_only",
                thread_id=thread["id"],
            )

        try:
            return await fut
        finally:
            self._pending_permissions.pop(request_id, None)
            thread["pending_permissions"] = [
                p for p in thread["pending_permissions"] if p.get("request_id") != request_id
            ]

    async def _ensure_acp_client(
        self,
        thread: dict[str, Any],
        argv: list[str],
        cwd: str,
        on_event: Any,
    ) -> AcpClient:
        existing = self._acp_clients.get(thread["id"])
        if existing is not None and existing.is_alive() and existing.session_id:
            # Update callbacks so events route to the new turn's assistant message.
            existing._on_event = on_event
            existing._on_permission_request = lambda card: self._handle_permission_request(
                thread, card
            )
            return existing

        if existing is not None:
            self._acp_clients.pop(thread["id"], None)
            await existing.close(grace_s=0.3)

        client = AcpClient(
            argv,
            cwd=cwd,
            on_event=on_event,
            on_permission_request=lambda card: self._handle_permission_request(thread, card),
        )
        self._acp_clients[thread["id"]] = client
        try:
            await client.start()
            await client.initialize(timeout_s=15.0)
            await client.new_session(cwd=cwd, timeout_s=15.0)
        except BaseException:
            self._acp_clients.pop(thread["id"], None)
            await client.close(grace_s=0.3)
            raise
        return client

    def _start_turn(self, thread: dict[str, Any], prompt: str) -> None:
        clean_prompt = prompt.strip()
        now = _now_ms()
        if not thread["messages"] and thread["title"] in ("", "New Thread"):
            thread["title"] = _derive_thread_title(clean_prompt)

        user_msg = {
            "id": self._next_msg_id(),
            "role": "user",
            "text": _clamp_tail(clean_prompt, _MAX_TEXT_CHARS),
            "thought": "",
            "ts_ms": now,
            "streaming": False,
            "tool_calls": [],
        }
        assistant_msg = {
            "id": self._next_msg_id(),
            "role": "assistant",
            "text": "",
            "thought": "",
            "ts_ms": now,
            "streaming": True,
            "tool_calls": [],
        }
        thread["messages"].append(user_msg)
        thread["messages"].append(assistant_msg)
        if len(thread["messages"]) > _MAX_MESSAGES_PER_THREAD:
            thread["messages"] = thread["messages"][-_MAX_MESSAGES_PER_THREAD:]

        thread["status"] = "running"
        thread["error"] = None
        thread["pending_permissions"] = []
        thread["updated_at_ms"] = now

        # Promote active thread to top of thread list.
        if self._threads and self._threads[0]["id"] != thread["id"]:
            self._threads = [t for t in self._threads if t["id"] != thread["id"]]
            self._threads.insert(0, thread)

        self._persist_threads()
        self._broadcast_panels_now()

        run_record = _ActiveRun(
            thread_id=thread["id"],
            task=asyncio.create_task(self._execute_turn(thread, assistant_msg, clean_prompt)),
        )
        self._active_runs[thread["id"]] = run_record

    async def _run_cli_turn(
        self,
        thread: dict[str, Any],
        assistant_msg: dict[str, Any],
        prompt: str,
        *,
        cwd: str,
        run_record: _ActiveRun | None,
        on_event: Any,
    ) -> None:
        harness_id = thread["harness"]
        resume_id = (
            normalize_session_id(thread.get("upstream_session_id"))
            if harness_id in RESUMABLE_CLI_HARNESSES
            else ""
        )
        attempted_resume = bool(resume_id)

        for attempt in range(2):
            use_resume = resume_id if (attempt == 0 and attempted_resume) else None
            argv = build_harness_argv(
                harness_id,
                prompt=prompt,
                custom_acp_command=self._custom_acp_command,
                resume_session_id=use_resume,
            )
            runner = CliStreamRunner(
                harness_id,
                argv,
                cwd=cwd,
                on_event=on_event,
            )
            if run_record is not None:
                run_record.cli_runner = runner
            exit_code = await runner.run()
            if run_record is not None and run_record.cancelled:
                thread["status"] = "cancelled"
                return

            produced_output = bool(
                assistant_msg["text"].strip() or assistant_msg["tool_calls"]
            )
            if attempt == 0 and attempted_resume and exit_code != 0 and not produced_output:
                # Expired/deleted upstream CLI session: reset and retry once cleanly.
                thread["upstream_session_id"] = ""
                thread["error"] = None
                assistant_msg["thought"] = ""
                self._persist_threads()
                continue

            if exit_code != 0 and not thread.get("error"):
                tail = runner.stderr_tail
                detail = f": {tail[:240]}" if tail else ""
                thread["error"] = f"{harness_id} exited with code {exit_code}{detail}"
                thread["status"] = "error"
            elif thread.get("error"):
                thread["status"] = "error"
            else:
                thread["status"] = "done"
            return

    async def _execute_turn(
        self,
        thread: dict[str, Any],
        assistant_msg: dict[str, Any],
        prompt: str,
    ) -> None:
        thread_id = thread["id"]
        harness_id = thread["harness"]
        cwd = _expand_cwd(thread.get("cwd") or self._effective_default_cwd())
        run_record = self._active_runs.get(thread_id)

        def _on_event(evt: dict[str, Any]) -> None:
            immediate = self._apply_agent_event(thread, assistant_msg, evt)
            self._schedule_broadcast(immediate=immediate)

        try:
            await asyncio.to_thread(_validate_cwd_dir, cwd)

            if harness_id in ACP_HARNESSES:
                argv = build_harness_argv(
                    harness_id,
                    prompt=prompt,
                    custom_acp_command=self._custom_acp_command,
                )
                client = await self._ensure_acp_client(thread, argv, cwd, _on_event)
                if run_record is not None:
                    run_record.acp_client = client
                result = await client.prompt(prompt)
                stop_reason = str(result.get("stopReason") or result.get("stop_reason") or "")
                if stop_reason.lower() in ("cancelled", "canceled") or (
                    run_record is not None and run_record.cancelled
                ):
                    thread["status"] = "cancelled"
                elif thread.get("error"):
                    thread["status"] = "error"
                else:
                    thread["status"] = "done"
            else:
                await self._run_cli_turn(
                    thread,
                    assistant_msg,
                    prompt,
                    cwd=cwd,
                    run_record=run_record,
                    on_event=_on_event,
                )

        except asyncio.CancelledError:
            thread["status"] = "cancelled"
            thread["error"] = None
            raise
        except (AcpError, FileNotFoundError, ValueError, OSError) as exc:
            if run_record is not None and run_record.cancelled:
                thread["status"] = "cancelled"
                thread["error"] = None
            else:
                thread["status"] = "error"
                thread["error"] = str(exc)[:1_000]
                # Drop broken ACP client so next prompt starts cleanly.
                broken = self._acp_clients.pop(thread_id, None)
                if broken is not None:
                    await broken.close(grace_s=0.3)
        except (RuntimeError, KeyError, TypeError, LookupError) as exc:
            if run_record is not None and run_record.cancelled:
                thread["status"] = "cancelled"
                thread["error"] = None
            else:
                thread["status"] = "error"
                thread["error"] = f"Unexpected agent error: {exc}"[:1_000]
                broken = self._acp_clients.pop(thread_id, None)
                if broken is not None:
                    await broken.close(grace_s=0.3)
        finally:
            assistant_msg["streaming"] = False
            thread["pending_permissions"] = []
            thread["updated_at_ms"] = _now_ms()
            self._cancel_thread_permissions(thread_id)
            if self._active_runs.get(thread_id) is run_record:
                self._active_runs.pop(thread_id, None)
            self._persist_threads()
            self._broadcast_panels_now()
            if not self._shutting_down and self._auto_report_voice:
                if thread["status"] == "done":
                    snippet = self._summarize_thread_for_voice(thread, assistant_msg)
                    self._emit_voice_event(
                        event_type="agent_task_completed",
                        content=snippet,
                        wake_policy="idle_only",
                        thread_id=thread_id,
                    )
                elif thread["status"] == "error" and thread.get("error"):
                    self._emit_voice_event(
                        event_type="agent_task_failed",
                        content=(
                            f"Background Agents [{thread['title']}] failed: "
                            f"{str(thread['error'])[:320]}"
                        ),
                        wake_policy="idle_only",
                        thread_id=thread_id,
                    )

    def _summarize_thread_for_voice(
        self, thread: dict[str, Any], assistant_msg: dict[str, Any]
    ) -> str:
        reply = " ".join(str(assistant_msg.get("text") or "").split())
        tool_count = len(assistant_msg.get("tool_calls") or ())
        if reply:
            snippet = reply[:360] + ("..." if len(reply) > 360 else "")
            if tool_count:
                return (
                    f"Background Agents [{thread['title']}] finished "
                    f"({tool_count} tool calls): {snippet}"
                )
            return f"Background Agents [{thread['title']}] finished: {snippet}"
        if tool_count:
            return (
                f"Background Agents [{thread['title']}] finished "
                f"after {tool_count} tool calls."
            )
        return f"Background Agents [{thread['title']}] finished."

    def _cancel_thread_permissions(self, thread_id: str) -> None:
        for req_id, pending in list(self._pending_permissions.items()):
            if pending.thread_id != thread_id:
                continue
            self._pending_permissions.pop(req_id, None)
            if not pending.future.done():
                pending.future.set_result({"outcome": "cancelled"})

    async def _cancel_thread(self, thread_id: str, *, grace_s: float = 0.35) -> bool:
        run = self._active_runs.get(thread_id)
        thread = self._find_thread(thread_id)
        if run is None:
            return False

        run.cancelled = True
        self._cancel_thread_permissions(thread_id)
        if thread is not None:
            thread["pending_permissions"] = []

        if run.acp_client is not None:
            await run.acp_client.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(run.task), timeout=grace_s)
            except (  # noqa: UP041
                TimeoutError,
                asyncio.TimeoutError,
                asyncio.CancelledError,
                AcpError,
                OSError,
                RuntimeError,
            ):
                if not run.task.done():
                    run.task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await run.task
            client = self._acp_clients.pop(thread_id, None)
            if client is not None:
                await client.close(grace_s=min(0.3, grace_s))
        elif run.cli_runner is not None:
            await run.cli_runner.cancel(grace_s=min(0.3, grace_s))
            if not run.task.done():
                run.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await run.task
        else:
            if not run.task.done():
                run.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await run.task
            stray_client = self._acp_clients.pop(thread_id, None)
            if stray_client is not None:
                await stray_client.close(grace_s=min(0.3, grace_s))

        if thread is not None:
            thread["status"] = "cancelled"
            thread["error"] = None
            thread["pending_permissions"] = []
            for msg in thread.get("messages") or ():
                msg["streaming"] = False
            thread["updated_at_ms"] = _now_ms()
        self._active_runs.pop(thread_id, None)
        self._persist_threads()
        self._broadcast_panels_now()
        return True

    # --- HerLive JSON-RPC handlers ---

    async def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        locale = params.get("locale")
        if isinstance(locale, str) and locale.strip():
            self._locale = locale.strip()
        raw_perms = params.get("permissions")
        if isinstance(raw_perms, list):
            self._permissions = {str(p) for p in raw_perms}
        settings = params.get("settings")
        if isinstance(settings, dict):
            self._apply_settings(settings)
        data_dir = params.get("data_dir")
        if isinstance(data_dir, str) and data_dir.strip():
            self._data_dir = Path(data_dir.strip())
            self._load_threads()
        self._refresh_harnesses()
        self._broadcast_panels_now()
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "tools": [
                "delegate_agent_task",
                "check_agent_task",
                "cancel_agent_task",
                "approve_agent_permission",
            ],
            "ui_actions": list(ACTION_IDS),
        }

    async def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        action_id = str(params.get("action_id") or SIDEBAR_ACTION_ID)
        if action_id not in ACTION_IDS:
            action_id = SIDEBAR_ACTION_ID
        event = str(params.get("event") or "refresh").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        if event == "open":
            if not self._harnesses:
                self._refresh_harnesses()
        elif event == "refresh":
            pass
        elif event == "refresh_harnesses":
            self._refresh_harnesses()
        elif event == "create_thread":
            self._create_thread(
                title=str(payload.get("title") or ""),
                harness=str(payload.get("harness") or "") or None,
                cwd=str(payload.get("cwd") or "") or None,
            )
            self._persist_threads()
        elif event == "select_thread":
            target_id = str(payload.get("thread_id") or payload.get("id") or "").strip()
            if self._find_thread(target_id) is not None:
                self._active_thread_id = target_id
                self._persist_threads()
        elif event == "delete_thread":
            target_id = str(
                payload.get("thread_id") or payload.get("id") or self._active_thread_id or ""
            ).strip()
            if target_id:
                await self._cancel_thread(target_id)
                client = self._acp_clients.pop(target_id, None)
                if client is not None:
                    await client.close(grace_s=0.3)
                self._threads = [t for t in self._threads if t["id"] != target_id]
                if self._active_thread_id == target_id:
                    self._active_thread_id = self._threads[0]["id"] if self._threads else None
                self._persist_threads()
        elif event == "update_thread":
            target_id = str(
                payload.get("thread_id") or payload.get("id") or self._active_thread_id or ""
            ).strip()
            thread = self._find_thread(target_id)
            if thread is not None:
                if isinstance(payload.get("title"), str) and payload["title"].strip():
                    thread["title"] = payload["title"].strip()[:80]
                req_h = (
                    payload["harness"].strip()
                    if isinstance(payload.get("harness"), str) and payload["harness"].strip()
                    else None
                )
                req_cwd = (
                    payload["cwd"].strip()
                    if isinstance(payload.get("cwd"), str) and payload["cwd"].strip()
                    else None
                )
                await self._apply_thread_target_overrides(thread, harness=req_h, cwd=req_cwd)
                thread["updated_at_ms"] = _now_ms()
                self._persist_threads()
        elif event == "send_prompt":
            prompt = str(
                payload.get("prompt") or payload.get("text") or payload.get("value") or ""
            ).strip()
            if prompt:
                req_tid = str(payload.get("thread_id") or "").strip()
                thread = self._find_thread(req_tid or self._active_thread_id)
                if thread is None:
                    thread = self._create_thread(
                        harness=str(payload.get("harness") or "") or None,
                        cwd=str(payload.get("cwd") or "") or None,
                    )
                elif thread["id"] not in self._active_runs:
                    req_h = (
                        payload["harness"].strip()
                        if isinstance(payload.get("harness"), str) and payload["harness"].strip()
                        else None
                    )
                    req_cwd = (
                        payload["cwd"].strip()
                        if isinstance(payload.get("cwd"), str) and payload["cwd"].strip()
                        else None
                    )
                    await self._apply_thread_target_overrides(
                        thread, harness=req_h, cwd=req_cwd
                    )
                self._active_thread_id = thread["id"]
                if thread["id"] not in self._active_runs:
                    self._start_turn(thread, prompt)
        elif event == "cancel_turn":
            target_id = str(
                payload.get("thread_id") or payload.get("id") or self._active_thread_id or ""
            ).strip()
            if target_id:
                await self._cancel_thread(target_id)
        elif event == "resolve_permission":
            self._resolve_permission_action(payload)
        elif event == "report_to_call":
            self._report_to_call_action(payload)

        shared_data = self._build_panel_data()
        ts_ms = self._next_panel_ts_ms()
        for sibling_id in ACTION_IDS:
            if sibling_id != action_id:
                self.notify(
                    "ui.update_panel",
                    self._build_panel(sibling_id, shared_data=shared_data, updated_at_ms=ts_ms),
                )
        self._broadcast_activities_now()
        return self._build_panel(action_id, shared_data=shared_data, updated_at_ms=ts_ms)

    async def handle_activity_action(self, params: dict[str, Any]) -> dict[str, Any]:
        activity_id = str(params.get("activity_id") or "").strip()
        action = str(params.get("action") or "").strip().lower()
        approval_id = str(params.get("approval_id") or "").strip()
        text = str(params.get("text") or "").strip()

        if action not in ("approve", "deny", "reply", "focus"):
            raise ValueError(f"Unsupported activity action: {action!r}")

        thread = self._find_thread(activity_id)
        if thread is None:
            return {
                "ok": False,
                "error": "thread_not_found",
                "items": self._build_live_activities(),
            }

        if action in ("approve", "deny"):
            outcome = "allow_once" if action == "approve" else "reject"
            resolved = self._resolve_permission_action(
                {
                    "thread_id": thread["id"],
                    "request_id": approval_id,
                    "outcome": outcome,
                }
            )
            self._broadcast_panels_now()
            return {"ok": resolved, "items": self._build_live_activities()}

        if action == "reply":
            if not text:
                return {
                    "ok": False,
                    "error": "empty_reply",
                    "items": self._build_live_activities(),
                }
            if thread["id"] in self._active_runs:
                return {
                    "ok": False,
                    "error": "thread_busy",
                    "items": self._build_live_activities(),
                }
            self._active_thread_id = thread["id"]
            self._start_turn(thread, text)
            return {"ok": True, "items": self._build_live_activities()}

        self._active_thread_id = thread["id"]
        self._persist_threads()
        self._broadcast_panels_now()
        return {"ok": True, "items": self._build_live_activities()}

    def _resolve_permission_action(self, payload: dict[str, Any]) -> bool:
        req_id = str(payload.get("request_id") or payload.get("requestId") or "").strip()
        outcome = str(payload.get("outcome") or payload.get("decision") or "").strip()
        option_id = str(payload.get("option_id") or payload.get("optionId") or "").strip() or None
        explicit_tid = str(payload.get("thread_id") or "").strip()

        pending = self._pending_permissions.get(req_id) if req_id else None
        if pending is not None and explicit_tid and pending.thread_id != explicit_tid:
            pending = None
        if pending is None:
            target_tid = explicit_tid or str(self._active_thread_id or "").strip()
            for cand in self._pending_permissions.values():
                if not target_tid or cand.thread_id == target_tid:
                    pending = cand
                    break
        if pending is None:
            return False

        acp_outcome = build_acp_permission_outcome(
            pending.options, outcome, option_id=option_id
        )
        self._pending_permissions.pop(pending.request_id, None)
        thread = self._find_thread(pending.thread_id)
        if thread is not None:
            thread["pending_permissions"] = [
                p
                for p in thread["pending_permissions"]
                if p.get("request_id") != pending.request_id
            ]
            if (
                not thread["pending_permissions"]
                and pending.thread_id in self._active_runs
                and thread["status"] == "waiting_approval"
            ):
                thread["status"] = "running"
            thread["updated_at_ms"] = _now_ms()

        if not pending.future.done():
            pending.future.set_result(acp_outcome)
        self._persist_threads()
        return True

    def _report_to_call_action(self, payload: dict[str, Any]) -> None:
        target_id = str(payload.get("thread_id") or self._active_thread_id or "").strip()
        thread = self._find_thread(target_id)
        explicit_text = str(payload.get("content") or payload.get("message") or "").strip()
        wake_policy = str(payload.get("wake_policy") or "next_turn").strip()
        if explicit_text:
            content = explicit_text
        elif thread is not None:
            content = self._format_thread_inspection(thread, max_reply_chars=600)
        else:
            content = "Background Agents has no active threads to report."
        self._emit_voice_event(
            event_type="agent_report",
            content=content,
            wake_policy=wake_policy,
            thread_id=target_id,
        )

    def _format_thread_inspection(
        self, thread: dict[str, Any], *, max_reply_chars: int = 800
    ) -> str:
        lines = [
            (
                f"Thread {thread['id']} ({thread['title']}): status={thread['status']}, "
                f"harness={thread['harness']} ({thread['protocol']}), cwd={thread['cwd']}"
            )
        ]
        if thread.get("error"):
            lines.append(f"Error: {str(thread['error'])[:300]}")
        perms = thread.get("pending_permissions") or []
        if perms:
            perm_desc = "; ".join(
                f"{p['request_id']}: {p['title']} ({p['kind']})" for p in perms[:3]
            )
            lines.append(f"Pending approvals ({len(perms)}): {perm_desc}")
        plan = thread.get("plan") or []
        if plan:
            done_steps = sum(1 for item in plan if item.get("status") == "completed")
            lines.append(f"Plan: {done_steps}/{len(plan)} completed")
        last_assistant = next(
            (m for m in reversed(thread.get("messages") or []) if m.get("role") == "assistant"),
            None,
        )
        if last_assistant is not None:
            calls = last_assistant.get("tool_calls") or []
            if calls:
                recent = ", ".join(f"{c['title']}[{c['status']}]" for c in calls[-4:])
                lines.append(f"Tools ({len(calls)}): {recent}")
            reply = str(last_assistant.get("text") or "").strip()
            if reply:
                snippet = (
                    reply[:max_reply_chars] + "..." if len(reply) > max_reply_chars else reply
                )
                lines.append(f"Latest reply: {snippet}")
        return "\n".join(lines)[:1_900]

    async def handle_tool_execute(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("tool") or params.get("name") or "").strip()
        args = params.get("args") if isinstance(params.get("args"), dict) else {}

        if tool_name == "delegate_agent_task":
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "error_code": "invalid_args",
                    "evidence": "delegate_agent_task requires a non-empty 'prompt'.",
                }
            req_tid = str(args.get("thread_id") or "").strip()
            req_harness = str(args.get("harness") or "").strip() or None
            req_cwd = str(args.get("cwd") or "").strip() or None

            if req_tid:
                thread = self._find_thread(req_tid)
                if thread is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "thread_not_found",
                        "evidence": f"Thread {req_tid!r} was not found.",
                    }
                if thread["id"] in self._active_runs:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "thread_busy",
                        "evidence": (
                            f"Thread {thread['id']} is already running; "
                            "cancel it or start a new thread."
                        ),
                    }
                await self._apply_thread_target_overrides(
                    thread, harness=req_harness, cwd=req_cwd
                )
                self._active_thread_id = thread["id"]
            else:
                thread = self._create_thread(harness=req_harness, cwd=req_cwd)

            self._start_turn(thread, prompt)
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": (
                    f"Started background coding task on thread {thread['id']} "
                    f"(harness={thread['harness']}, protocol={thread['protocol']}, "
                    f"cwd={thread['cwd']}). Progress streams in Background Agents."
                ),
            }

        if tool_name == "check_agent_task":
            req_tid = str(args.get("thread_id") or "").strip()
            if req_tid:
                thread = self._find_thread(req_tid)
                if thread is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "thread_not_found",
                        "evidence": f"Thread {req_tid!r} was not found.",
                    }
                return {
                    "status": "verified",
                    "delivery": "delivered",
                    "evidence": self._format_thread_inspection(thread),
                }
            if not self._threads:
                return {
                    "status": "verified",
                    "delivery": "delivered",
                    "evidence": "Background Agents has no threads yet.",
                }
            summary_lines = [
                (
                    f"- {t['id']} [{t['status']}] ({t['harness']}): {t['title']}"
                    + (
                        f" — {len(t['pending_permissions'])} approval(s) pending"
                        if t.get("pending_permissions")
                        else ""
                    )
                )
                for t in self._threads[:8]
            ]
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": "\n".join(summary_lines)[:1_900],
            }

        if tool_name == "cancel_agent_task":
            req_tid = str(args.get("thread_id") or "").strip()
            if req_tid:
                if self._find_thread(req_tid) is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "thread_not_found",
                        "evidence": f"Thread {req_tid!r} was not found.",
                    }
                target_id = req_tid
            elif self._active_thread_id and self._active_thread_id in self._active_runs:
                target_id = self._active_thread_id
            elif self._active_runs:
                target_id = next(iter(self._active_runs))
            else:
                return {
                    "status": "verified",
                    "delivery": "delivered",
                    "evidence": "No running agent task to cancel.",
                }
            cancelled = await self._cancel_thread(target_id)
            if not cancelled:
                return {
                    "status": "verified",
                    "delivery": "delivered",
                    "evidence": f"Thread {target_id} is not currently running.",
                }
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": f"Cancelled background agent task on thread {target_id}.",
            }

        if tool_name == "approve_agent_permission":
            if not self._allow_voice_approval:
                return {
                    "status": "not_sent",
                    "delivery": "not_sent",
                    "error_code": "voice_approval_disabled",
                    "evidence": (
                        "Voice permission approval is disabled in Background Agents settings. "
                        "Ask the user to click Allow or Reject in the Background Agents panel, "
                        "or enable 'Allow Voice Permission Approval' in Settings."
                    ),
                }
            decision = str(args.get("decision") or "").strip().lower()
            if decision not in ("allow_once", "allow_always", "reject"):
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "error_code": "invalid_args",
                    "evidence": (
                        f"Invalid decision {decision!r}; expected one of "
                        "allow_once, allow_always, or reject."
                    ),
                }

            req_id = str(args.get("request_id") or "").strip()
            req_tid = str(args.get("thread_id") or "").strip()
            pending: _PendingPermission | None = None

            if req_id:
                cand = self._pending_permissions.get(req_id)
                if cand is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "no_pending_permission",
                        "evidence": (
                            f"No pending permission approval found with request_id={req_id!r}."
                        ),
                    }
                if req_tid and cand.thread_id != req_tid:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "no_pending_permission",
                        "evidence": (
                            f"Pending permission {req_id!r} belongs to thread "
                            f"{cand.thread_id!r}, not {req_tid!r}."
                        ),
                    }
                pending = cand
            elif req_tid:
                for cand in self._pending_permissions.values():
                    if cand.thread_id == req_tid:
                        pending = cand
                        break
                if pending is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "no_pending_permission",
                        "evidence": (
                            f"No pending permission approval found on thread {req_tid!r}."
                        ),
                    }
            else:
                all_pending = list(self._pending_permissions.values())
                if len(all_pending) == 1:
                    pending = all_pending[0]
                elif len(all_pending) > 1:
                    listing = "; ".join(
                        f"thread_id={p.thread_id}, request_id={p.request_id} ({p.title})"
                        for p in all_pending[:6]
                    )
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "ambiguous_permission",
                        "evidence": (
                            f"Multiple pending permission requests exist ({len(all_pending)}). "
                            f"Specify thread_id or request_id: {listing}"
                        ),
                    }
                else:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "no_pending_permission",
                        "evidence": "No pending permission approval found.",
                    }

            title = pending.title or "Permission requested"
            resolved_req_id = pending.request_id
            resolved_tid = pending.thread_id
            self._resolve_permission_action(
                {
                    "request_id": resolved_req_id,
                    "thread_id": resolved_tid,
                    "outcome": decision,
                }
            )
            self._broadcast_panels_now()
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": (
                    f"Resolved permission {resolved_req_id} ({title}) "
                    f"on thread {resolved_tid} with decision={decision}."
                ),
            }

        return {
            "status": "error",
            "delivery": "not_sent",
            "error_code": "unknown_tool",
            "evidence": f"Unsupported external tool: {tool_name!r}",
        }

    async def handle_shutdown(self) -> dict[str, Any]:
        self._shutting_down = True
        if self._throttle_task is not None and not self._throttle_task.done():
            self._throttle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._throttle_task
        self._throttle_task = None

        active_ids = list(self._active_runs.keys())
        if active_ids:
            await asyncio.gather(
                *(self._cancel_thread(tid, grace_s=0.18) for tid in active_ids),
                return_exceptions=True,
            )

        remaining_clients = list(self._acp_clients.values())
        self._acp_clients.clear()
        if remaining_clients:
            await asyncio.gather(
                *(client.close(grace_s=0.18) for client in remaining_clients),
                return_exceptions=True,
            )

        self._persist_threads()
        return {"ok": True}

    # --- Event loop & non-blocking stdin reader ---

    async def _handle_request(self, req: dict[str, Any]) -> bool:
        """Process one JSON-RPC request. Returns False when worker should exit."""
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        try:
            if method == "initialize":
                result: Any = await self.handle_initialize(params)
            elif method == "ui.action":
                result = await self.handle_ui_action(params)
            elif method == "activity.action":
                result = await self.handle_activity_action(params)
            elif method == "tool.execute":
                result = await self.handle_tool_execute(params)
            elif method == "hook.invoke":
                result = {"ok": True}
            elif method == "shutdown":
                result = await self.handle_shutdown()
                if req_id is not None:
                    self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
                return False
            else:
                if req_id is not None:
                    self.send(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32601, "message": f"Unknown method: {method}"},
                        }
                    )
                return True
        except (AcpError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            print(f"[acp-workbench] RPC {method} error: {exc}", file=sys.stderr, flush=True)
            if req_id is not None:
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                )
            return True

        if req_id is not None:
            self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
        return True

    async def run_forever(self) -> int:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | None] = asyncio.Queue()

        def _stdin_reader() -> None:
            try:
                for raw_line in sys.stdin:
                    loop.call_soon_threadsafe(queue.put_nowait, raw_line)
            except (OSError, ValueError, RuntimeError) as exc:
                print(f"[acp-workbench] stdin reader ended: {exc}", file=sys.stderr, flush=True)
            finally:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(queue.put_nowait, None)

        reader_thread = threading.Thread(
            target=_stdin_reader,
            name="acp-workbench-stdin",
            daemon=True,
        )
        reader_thread.start()

        try:
            while True:
                raw_line = await queue.get()
                if raw_line is None:
                    await self.handle_shutdown()
                    break
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(req, dict):
                    continue
                keep_running = await self._handle_request(req)
                if not keep_running:
                    break
        finally:
            if not self._shutting_down:
                await self.handle_shutdown()
        return 0


def main() -> int:
    try:
        return asyncio.run(AcpWorkbenchWorker().run_forever())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
