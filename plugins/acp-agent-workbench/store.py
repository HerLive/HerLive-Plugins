"""Thread state, atomic JSON persistence, payload bounding, and event application.

Pure stdlib storage module for `herlive.acp-agent-workbench`.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from cli_adapters import harness_protocol, normalize_session_id

MAX_PANEL_DATA_BYTES = 180_000
DEFAULT_MAX_HISTORY_THREADS = 20
MIN_HISTORY_THREADS = 5
MAX_HISTORY_THREADS = 50

MAX_MESSAGES_PER_THREAD = 60
MAX_TOOL_CALLS_PER_MESSAGE = 64
MAX_TEXT_CHARS = 32_000
MAX_THOUGHT_CHARS = 16_000
MAX_TOOL_OUTPUT_CHARS = 8_000
MAX_TOOL_DIFF_CHARS = 12_000
MAX_ARGS_SUMMARY_CHARS = 600


def now_ms() -> int:
    return int(time.time() * 1000)


def clamp_tail(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "...[truncated]\n"
    keep = max(0, max_chars - len(marker))
    return marker + text[-keep:] if keep else text[:max_chars]


def clamp_head(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n...[truncated]"
    keep = max(0, max_chars - len(marker))
    return text[:keep] + marker if keep else text[:max_chars]


def derive_thread_title(prompt: str) -> str:
    first_line = " ".join(prompt.strip().splitlines()[:1]).strip()
    if not first_line:
        return "Untitled task"
    return first_line if len(first_line) <= 60 else f"{first_line[:57].rstrip()}..."


def expand_cwd(raw: str) -> str:
    return os.path.expanduser(raw)


def is_home_dir(path_str: str) -> bool:
    if not path_str:
        return True
    return os.path.realpath(expand_cwd(path_str)) == os.path.realpath(os.path.expanduser("~"))


def _encoded_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _compact_group(
    group: list[dict[str, Any]],
    *,
    msg_limit: int | None = None,
    text_cap: int | None = None,
    thought_cap: int | None = None,
    out_cap: int | None = None,
    diff_cap: int | None = None,
) -> None:
    for thr in group:
        msgs = thr.get("messages") or []
        if msg_limit is not None and len(msgs) > msg_limit:
            msgs = msgs[-msg_limit:]
            thr["messages"] = msgs
        if text_cap is None and thought_cap is None and out_cap is None and diff_cap is None:
            continue
        for msg in msgs:
            if thought_cap is not None and msg.get("thought"):
                msg["thought"] = clamp_tail(str(msg["thought"]), thought_cap)
            if text_cap is not None and msg.get("text"):
                msg["text"] = clamp_tail(str(msg["text"]), text_cap)
            if out_cap is not None or diff_cap is not None:
                for tc in msg.get("tool_calls") or ():
                    if out_cap is not None and tc.get("output"):
                        tc["output"] = clamp_tail(str(tc["output"]), out_cap)
                    if diff_cap is not None and tc.get("diff"):
                        tc["diff"] = clamp_head(str(tc["diff"]), diff_cap)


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
    inactive = [t for t in threads if t.get("id") != active_id]
    active = [t for t in threads if t.get("id") == active_id]

    tiers: tuple[tuple[list[dict[str, Any]], dict[str, int | None]], ...] = (
        (inactive, {"text_cap": 3_000, "thought_cap": 300, "out_cap": 400, "diff_cap": 400}),
        (inactive, {"msg_limit": 6}),
        (inactive, {"msg_limit": 2}),
        (active, {"text_cap": 12_000, "thought_cap": 2_000, "out_cap": 1_500, "diff_cap": 2_000}),
        (
            active,
            {
                "msg_limit": 20,
                "text_cap": 6_000,
                "thought_cap": 400,
                "out_cap": 800,
                "diff_cap": 800,
            },
        ),
        (
            active,
            {
                "msg_limit": 10,
                "text_cap": 3_000,
                "thought_cap": 400,
                "out_cap": 400,
                "diff_cap": 400,
            },
        ),
        (
            active,
            {
                "msg_limit": 4,
                "text_cap": 1_500,
                "thought_cap": 400,
                "out_cap": 200,
                "diff_cap": 200,
            },
        ),
    )
    for group, kwargs in tiers:
        if not group:
            continue
        _compact_group(group, **kwargs)
        if _encoded_size(data) <= max_bytes:
            return data

    while len(threads) > 1 and _encoded_size(data) > max_bytes:
        drop_idx = next(
            (i for i in range(len(threads) - 1, -1, -1) if threads[i].get("id") != active_id),
            len(threads) - 1,
        )
        threads.pop(drop_idx)

    if _encoded_size(data) > max_bytes and threads:
        thr = threads[0]
        thr["messages"] = (thr.get("messages") or [])[-2:]
        for msg in thr["messages"]:
            msg["text"] = clamp_tail(str(msg.get("text") or ""), 2_000)
            msg["thought"] = ""
            msg["tool_calls"] = (msg.get("tool_calls") or [])[-4:]
            for tc in msg["tool_calls"]:
                tc["output"] = ""
                tc["diff"] = ""

    return data


def _upsert_tool_call(
    calls: list[dict[str, Any]],
    raw_tc: dict[str, Any],
    *,
    fallback_active: bool,
) -> None:
    """Insert or update a normalized tool-call entry while enforcing the per-message cap."""
    call_id = str(raw_tc.get("id") or "")
    existing = next((c for c in calls if call_id and c["id"] == call_id), None)
    if existing is None and fallback_active and not call_id:
        existing = next(
            (c for c in reversed(calls) if c["status"] in ("pending", "in_progress")),
            None,
        )

    if existing is not None:
        for field in ("title", "kind", "status"):
            if raw_tc.get(field):
                existing[field] = str(raw_tc[field])
        if raw_tc.get("args_summary"):
            existing["args_summary"] = str(raw_tc["args_summary"])[:MAX_ARGS_SUMMARY_CHARS]
        if raw_tc.get("output"):
            existing["output"] = clamp_tail(str(raw_tc["output"]), MAX_TOOL_OUTPUT_CHARS)
        if raw_tc.get("diff"):
            existing["diff"] = clamp_head(str(raw_tc["diff"]), MAX_TOOL_DIFF_CHARS)
        return

    calls.append(
        {
            "id": call_id or f"tc-{len(calls) + 1}",
            "title": str(raw_tc.get("title") or "Tool call")[:160],
            "kind": str(raw_tc.get("kind") or "other")[:48],
            "status": str(raw_tc.get("status") or "in_progress"),
            "args_summary": str(raw_tc.get("args_summary") or "")[:MAX_ARGS_SUMMARY_CHARS],
            "output": clamp_tail(str(raw_tc.get("output") or ""), MAX_TOOL_OUTPUT_CHARS),
            "diff": clamp_head(str(raw_tc.get("diff") or ""), MAX_TOOL_DIFF_CHARS),
        }
    )
    if len(calls) > MAX_TOOL_CALLS_PER_MESSAGE:
        del calls[: len(calls) - MAX_TOOL_CALLS_PER_MESSAGE]


class ThreadStore:
    """Bounded in-memory thread repository with crash-safe atomic JSON persistence."""

    def __init__(self) -> None:
        self.data_dir: Path | None = None
        self.default_cwd = ""
        self.last_used_cwd = ""
        self.max_history_threads = DEFAULT_MAX_HISTORY_THREADS
        self.threads: list[dict[str, Any]] = []
        self.active_thread_id: str | None = None
        self._thread_seq = 0
        self._msg_seq = 0

    def next_thread_id(self) -> str:
        self._thread_seq += 1
        return f"thr-{now_ms()}-{self._thread_seq}"

    def next_msg_id(self) -> str:
        self._msg_seq += 1
        return f"msg-{self._msg_seq}"

    def find_thread(self, thread_id: str | None) -> dict[str, Any] | None:
        if not thread_id:
            return None
        return next((t for t in self.threads if t["id"] == thread_id), None)

    def remember_cwd(self, raw_cwd: str | None) -> None:
        clean = str(raw_cwd or "").strip()
        if not clean:
            return
        expanded = expand_cwd(clean)
        if Path(expanded).is_dir():
            self.last_used_cwd = expanded

    def effective_default_cwd(self) -> str:
        if self.default_cwd:
            return expand_cwd(self.default_cwd)
        if self.last_used_cwd:
            candidate = expand_cwd(self.last_used_cwd)
            if Path(candidate).is_dir():
                return candidate
        active = self.find_thread(self.active_thread_id)
        if active is not None:
            active_cwd = str(active.get("cwd") or "").strip()
            if active_cwd and Path(candidate := expand_cwd(active_cwd)).is_dir():
                return candidate
        return os.path.expanduser("~")

    def create_thread(
        self,
        *,
        title: str = "",
        harness: str,
        protocol: str,
        cwd: str | None = None,
        active_run_ids: set[str] | frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        raw_cwd = str(cwd or "").strip()
        if raw_cwd:
            effective_cwd = expand_cwd(raw_cwd)
            self.remember_cwd(effective_cwd)
        else:
            effective_cwd = self.effective_default_cwd()
        now = now_ms()
        thread = {
            "id": self.next_thread_id(),
            "title": title.strip()[:80] or "New Thread",
            "harness": harness,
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
        self.threads.insert(0, thread)
        self.active_thread_id = thread["id"]
        self.trim_threads(active_run_ids)
        return thread

    def delete_thread(self, thread_id: str) -> None:
        self.threads = [t for t in self.threads if t["id"] != thread_id]
        if self.active_thread_id == thread_id:
            self.active_thread_id = self.threads[0]["id"] if self.threads else None

    def promote_thread(self, thread: dict[str, Any]) -> None:
        if self.threads and self.threads[0]["id"] != thread["id"]:
            self.threads = [t for t in self.threads if t["id"] != thread["id"]]
            self.threads.insert(0, thread)

    def trim_threads(self, active_run_ids: set[str] | frozenset[str] = frozenset()) -> None:
        while len(self.threads) > self.max_history_threads:
            drop_idx = next(
                (
                    i
                    for i in range(len(self.threads) - 1, -1, -1)
                    if self.threads[i]["id"] != self.active_thread_id
                    and self.threads[i]["id"] not in active_run_ids
                ),
                len(self.threads) - 1,
            )
            dropped = self.threads.pop(drop_idx)
            if dropped["id"] == self.active_thread_id:
                self.active_thread_id = self.threads[0]["id"] if self.threads else None

    def append_turn_messages(self, thread: dict[str, Any], prompt: str) -> dict[str, Any]:
        """Append user + streaming assistant messages, derive title on first turn, and promote."""
        now = now_ms()
        if not thread["messages"] and thread["title"] in ("", "New Thread"):
            thread["title"] = derive_thread_title(prompt)
        user_msg = {
            "id": self.next_msg_id(),
            "role": "user",
            "text": clamp_tail(prompt, MAX_TEXT_CHARS),
            "thought": "",
            "ts_ms": now,
            "streaming": False,
            "tool_calls": [],
        }
        assistant_msg = {
            "id": self.next_msg_id(),
            "role": "assistant",
            "text": "",
            "thought": "",
            "ts_ms": now,
            "streaming": True,
            "tool_calls": [],
        }
        thread["messages"].extend((user_msg, assistant_msg))
        if len(thread["messages"]) > MAX_MESSAGES_PER_THREAD:
            thread["messages"] = thread["messages"][-MAX_MESSAGES_PER_THREAD:]
        thread["status"] = "running"
        thread["error"] = None
        thread["pending_permissions"] = []
        thread["updated_at_ms"] = now
        self.promote_thread(thread)
        return assistant_msg

    def apply_agent_event(
        self,
        thread: dict[str, Any],
        assistant_msg: dict[str, Any],
        event: dict[str, Any],
    ) -> bool:
        """Apply one normalized agent event. Returns True when an immediate flush is warranted."""
        kind = str(event.get("kind") or "")
        thread["updated_at_ms"] = now_ms()

        if kind == "session_id":
            sid = normalize_session_id(event.get("session_id"))
            if sid and thread.get("upstream_session_id") != sid:
                thread["upstream_session_id"] = sid
                self.persist()
                return True
            return False

        if kind == "message_chunk":
            if chunk := str(event.get("text") or ""):
                assistant_msg["text"] = clamp_tail(assistant_msg["text"] + chunk, MAX_TEXT_CHARS)
            return False

        if kind == "thought_chunk":
            if chunk := str(event.get("text") or ""):
                assistant_msg["thought"] = clamp_tail(
                    assistant_msg["thought"] + chunk, MAX_THOUGHT_CHARS
                )
            return False

        if kind in ("tool_call", "tool_call_update"):
            raw_tc = event.get("tool_call")
            if not isinstance(raw_tc, dict):
                return False
            _upsert_tool_call(
                assistant_msg["tool_calls"],
                raw_tc,
                fallback_active=(kind == "tool_call_update"),
            )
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
                assistant_msg["text"] = clamp_tail(text, MAX_TEXT_CHARS)
            return True

        if kind == "error":
            thread["error"] = str(event.get("message") or "Agent execution failed")[:1_000]
            return True

        return False

    def _threads_path(self) -> Path | None:
        return self.data_dir / "threads.json" if self.data_dir is not None else None

    def persist(self) -> None:
        target = self._threads_path()
        if target is None:
            return
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            bounded = bound_panel_data(
                {
                    "schema_version": 1,
                    "active_thread_id": self.active_thread_id,
                    "last_used_cwd": self.last_used_cwd,
                    "threads": self.threads,
                },
                max_bytes=MAX_PANEL_DATA_BYTES,
            )
            tmp_path = target.with_name(f"{target.name}.tmp.{os.getpid()}")
            tmp_path.write_text(
                json.dumps(bounded, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp_path, target)
        except OSError as exc:
            print(f"[acp-workbench] failed to persist threads: {exc}", file=sys.stderr, flush=True)

    def load(self) -> None:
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

        if isinstance(raw.get("last_used_cwd"), str) and raw["last_used_cwd"].strip():
            self.remember_cwd(raw["last_used_cwd"])

        loaded: list[dict[str, Any]] = []
        for item in raw.get("threads") or ():
            if not isinstance(item, dict) or not item.get("id"):
                continue
            status = str(item.get("status") or "idle")
            if status in ("running", "waiting_approval"):
                status = "cancelled"
            messages = [
                {
                    "id": str(msg.get("id") or self.next_msg_id()),
                    "role": str(msg.get("role") or "assistant"),
                    "text": str(msg.get("text") or ""),
                    "thought": str(msg.get("thought") or ""),
                    "ts_ms": int(msg.get("ts_ms") or now_ms()),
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
                for msg in (item.get("messages") or ())
                if isinstance(msg, dict)
            ]
            harness = str(item.get("harness") or "claude")
            loaded.append(
                {
                    "id": str(item["id"]),
                    "title": str(item.get("title") or "Untitled task"),
                    "harness": harness,
                    "protocol": str(item.get("protocol") or harness_protocol(harness)),
                    "cwd": str(item.get("cwd") or self.effective_default_cwd()),
                    "upstream_session_id": normalize_session_id(item.get("upstream_session_id")),
                    "status": status,
                    "created_at_ms": int(item.get("created_at_ms") or now_ms()),
                    "updated_at_ms": int(item.get("updated_at_ms") or now_ms()),
                    "error": str(item["error"]) if item.get("error") else None,
                    "plan": [
                        {
                            "content": str(e.get("content") or ""),
                            "status": str(e.get("status") or "pending"),
                            "priority": str(e.get("priority") or "medium"),
                        }
                        for e in (item.get("plan") or ())
                        if isinstance(e, dict)
                    ],
                    "pending_permissions": [],
                    "messages": messages[-MAX_MESSAGES_PER_THREAD:],
                }
            )
        self.threads = loaded[: self.max_history_threads]
        saved_active = raw.get("active_thread_id")
        if isinstance(saved_active, str) and self.find_thread(saved_active) is not None:
            self.active_thread_id = saved_active
        else:
            self.active_thread_id = self.threads[0]["id"] if self.threads else None
