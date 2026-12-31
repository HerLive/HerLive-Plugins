#!/usr/bin/env python3
"""JSON-RPC 2.0 stdio runtime worker for `herlive.session-notes-desk` (stdlib only).

Handles:
- Host -> Worker: `initialize`, `tool.execute`, `hook.invoke`, `ui.action`, `shutdown`.
- Worker -> Host: `ui.update_panel` notifications, correlated `context.read` requests, and
  correlated `session.external_event` requests without deadlocking on interleaved host traffic.
"""

from __future__ import annotations

import concurrent.futures
import json
import sys
import threading
import uuid
from typing import Any

from store import NotesDeskStore, is_zh_locale, now_ms

PLUGIN_ID = "herlive.session-notes-desk"
ACTION_ID = "notes_desk"
HOST_RPC_TIMEOUT_S = 2.0
SHUTDOWN_DRAIN_TIMEOUT_S = 1.0


def _opt_str(payload: dict[str, Any], key: str) -> str | None:
    if key in payload and payload[key] is not None:
        return str(payload[key])
    return None


class SessionNotesWorker:
    """Bidirectional stdio JSON-RPC 2.0 runtime worker for Session Notes & Actions."""

    def __init__(self, *, host_rpc_timeout_s: float = HOST_RPC_TIMEOUT_S) -> None:
        self._state_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._host_rpc_timeout_s = max(0.1, float(host_rpc_timeout_s))

        self._host_req_seq = 0
        self._pending_host_calls: dict[str, concurrent.futures.Future[Any]] = {}
        self._shutdown_event = threading.Event()
        self._io_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="notes-rpc"
        )
        self._inflight_tasks: set[concurrent.futures.Future[None]] = set()
        self._inflight_lock = threading.Lock()

        self._auto_capture_notes = True
        self._store = NotesDeskStore()

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def call_host(
        self, method: str, params: dict[str, Any], *, timeout_s: float | None = None
    ) -> Any:
        """Send a correlated Worker -> Host JSON-RPC request and await its reply safely."""
        if self._shutdown_event.is_set():
            raise RuntimeError("Worker is shutting down")
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        with self._pending_lock:
            self._host_req_seq += 1
            call_id = f"worker-{self._host_req_seq}"
            self._pending_host_calls[call_id] = fut
        try:
            self.send({"jsonrpc": "2.0", "id": call_id, "method": method, "params": params})
            wait_s = timeout_s if timeout_s is not None else self._host_rpc_timeout_s
            return fut.result(timeout=wait_s)
        finally:
            with self._pending_lock:
                self._pending_host_calls.pop(call_id, None)

    def _resolve_host_reply(self, msg: dict[str, Any]) -> None:
        msg_id = msg.get("id")
        if msg_id is None:
            return
        key = str(msg_id)
        with self._pending_lock:
            fut = self._pending_host_calls.get(key)
        if fut is None or fut.done():
            return
        if msg.get("error") is not None:
            err = msg["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            fut.set_exception(RuntimeError(str(detail or "Host RPC error")))
        else:
            fut.set_result(msg.get("result"))

    def _fail_pending_host_calls(self, reason: str) -> None:
        with self._pending_lock:
            pending = list(self._pending_host_calls.values())
            self._pending_host_calls.clear()
        exc = RuntimeError(reason)
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)

    def _build_panel_locked(self) -> dict[str, Any]:
        zh = is_zh_locale(self._store.locale)
        return {
            "plugin_id": PLUGIN_ID,
            "action_id": ACTION_ID,
            "title": "会话纪要与待办" if zh else "Session Notes & Actions",
            "badge": self._store.badge(),
            "updated_at_ms": now_ms(),
            "blocks": [],
            "data": self._store.snapshot_data(),
        }

    def _push_panel(self, panel: dict[str, Any]) -> None:
        self.notify("ui.update_panel", panel)

    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        locale = str(params.get("locale") or "en").strip() or "en"
        raw_data_dir = params.get("data_dir")
        data_dir = str(raw_data_dir).strip() if isinstance(raw_data_dir, str) else None
        settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}

        default_template = str(settings.get("default_template") or "meeting_minutes").strip()
        default_owner = str(settings.get("default_owner") or "")
        auto_capture = settings.get("auto_capture_notes")

        with self._state_lock:
            if isinstance(auto_capture, bool):
                self._auto_capture_notes = auto_capture
            else:
                self._auto_capture_notes = True
            self._store = NotesDeskStore(
                data_dir=data_dir or None,
                locale=locale,
                default_template=default_template,
                default_owner=default_owner,
            )
            panel = self._build_panel_locked()

        self._push_panel(panel)
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "tools": [
                "append_session_note",
                "add_action_item",
                "toggle_action_item",
            ],
            "ui_actions": [ACTION_ID],
        }

    def handle_tool_execute(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("tool") or params.get("name") or "").strip()
        args = params.get("args") if isinstance(params.get("args"), dict) else {}

        if tool_name == "append_session_note":
            content = str(args.get("content") or "").strip()
            if not content:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "error_code": "invalid_args",
                    "evidence": "append_session_note requires a non-empty 'content' string.",
                }
            heading = str(args.get("heading") or "") or None
            note_id = str(args.get("note_id") or "") or None
            with self._state_lock:
                updated = self._store.append_note_content(
                    content=content,
                    heading=heading,
                    note_id=note_id,
                    require_existing_id=bool(note_id),
                )
                if updated is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "note_not_found",
                        "evidence": f"Target note {note_id!r} was not found.",
                    }
                panel = self._build_panel_locked()
            self._push_panel(panel)
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": f"Appended note entry to '{updated['title']}' ({updated['id']}).",
            }

        if tool_name == "add_action_item":
            title = str(args.get("title") or "").strip()
            if not title:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "error_code": "invalid_args",
                    "evidence": "add_action_item requires a non-empty 'title' string.",
                }
            note_id = str(args.get("note_id") or "") or None
            owner = str(args["owner"]) if "owner" in args and args["owner"] is not None else None
            priority = str(args.get("priority") or "") or None
            due = str(args.get("due") or "")
            with self._state_lock:
                item = self._store.add_action(
                    title=title,
                    note_id=note_id,
                    owner=owner,
                    priority=priority,
                    due=due,
                    require_existing_note=bool(note_id),
                )
                if item is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "note_not_found",
                        "evidence": f"Target note {note_id!r} was not found.",
                    }
                panel = self._build_panel_locked()
            self._push_panel(panel)
            owner_suffix = f", owner={item['owner']}" if item["owner"] else ""
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": (
                    f"Added action item {item['id']} ('{item['title']}', "
                    f"priority={item['priority']}{owner_suffix})."
                ),
            }

        if tool_name == "toggle_action_item":
            item_id = str(args.get("item_id") or "").strip()
            if not item_id:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "error_code": "invalid_args",
                    "evidence": "toggle_action_item requires a non-empty 'item_id' string.",
                }
            done_arg = args.get("done")
            explicit_done = done_arg if isinstance(done_arg, bool) else None
            with self._state_lock:
                item = self._store.toggle_action(item_id, done=explicit_done)
                if item is None:
                    return {
                        "status": "error",
                        "delivery": "not_sent",
                        "error_code": "action_not_found",
                        "evidence": f"Action item {item_id!r} was not found.",
                    }
                panel = self._build_panel_locked()
            self._push_panel(panel)
            state_label = "done" if item["done"] else "open"
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": (
                    f"Marked action item {item['id']} ('{item['title']}') as {state_label}."
                ),
            }

        return {
            "status": "error",
            "delivery": "not_sent",
            "error_code": "unknown_tool",
            "evidence": f"Unsupported external tool: {tool_name!r}",
        }

    def handle_hook(self, params: dict[str, Any]) -> dict[str, Any]:
        hook = str(params.get("hook") or "").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        if hook == "onTranscriptUpdate":
            text = str(payload.get("text") or "").strip()
            if not text:
                return {"ok": True}
            role = str(payload.get("role") or "user")
            raw_ts = payload.get("ts_ms")
            ts_ms = (
                int(raw_ts)
                if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool)
                else None
            )
            panel: dict[str, Any] | None = None
            with self._state_lock:
                if self._auto_capture_notes:
                    added = self._store.add_transcript_entry(role=role, text=text, ts_ms=ts_ms)
                    if added:
                        panel = self._build_panel_locked()
            if panel is not None:
                self._push_panel(panel)
            return {"ok": True}

        return {"ok": True}

    def _handle_pull_transcript(self) -> dict[str, Any]:
        meta_res: dict[str, Any] | None = None
        transcript_items: list[dict[str, Any]] = []
        notes_items: list[dict[str, Any]] = []
        errors: list[str] = []

        scopes: tuple[tuple[str, dict[str, Any]], ...] = (
            ("context:meta", {}),
            ("context:transcript", {"limit": 80}),
            ("context:notes", {"limit": 50}),
        )
        for scope, scope_params in scopes:
            try:
                reply = self.call_host(
                    "context.read", {"scope": scope, "params": scope_params}
                )
            except concurrent.futures.TimeoutError:
                errors.append(f"{scope} timed out")
                break
            except (RuntimeError, OSError) as exc:
                errors.append(f"{scope}: {exc}")
                continue

            if scope == "context:meta" and isinstance(reply, dict):
                meta_res = reply
            elif scope == "context:transcript" and isinstance(reply, dict):
                raw_items = reply.get("items")
                if isinstance(raw_items, list):
                    transcript_items = [item for item in raw_items if isinstance(item, dict)]
            elif scope == "context:notes" and isinstance(reply, dict):
                raw_notes = reply.get("notes")
                if isinstance(raw_notes, list):
                    notes_items = [item for item in raw_notes if isinstance(item, dict)]

        with self._state_lock:
            zh = is_zh_locale(self._store.locale)
            if meta_res is not None:
                self._store.update_session_meta(meta_res)
            pulled_turns = self._store.merge_transcript_items(transcript_items)
            pulled_notes = self._store.merge_host_notes(notes_items)

            if errors and meta_res is None and not pulled_turns and not pulled_notes:
                self._store.set_notice(
                    "无法拉取会话上下文，当前可能未在通话中。"
                    if zh
                    else "Could not pull session context (host offline or unavailable)."
                )
            elif (
                meta_res is not None
                and not meta_res.get("live")
                and not pulled_turns
                and not pulled_notes
            ):
                self._store.set_notice(
                    "当前无进行中的通话。" if zh else "No active call in progress."
                )
            else:
                self._store.set_notice(
                    f"已同步 {pulled_turns} 条转写与 {pulled_notes} 条主机笔记。"
                    if zh
                    else (
                        f"Synced {pulled_turns} transcript turn(s) "
                        f"and {pulled_notes} host note(s)."
                    )
                )
            panel = self._build_panel_locked()

        self._push_panel(panel)
        return panel

    def _handle_send_to_call(self, payload: dict[str, Any]) -> dict[str, Any]:
        note_id = str(payload.get("note_id") or "") or None
        raw_mode = str(payload.get("mode") or "summary").strip()
        mode = raw_mode if raw_mode in ("summary", "open_actions") else "summary"

        with self._state_lock:
            zh = is_zh_locale(self._store.locale)
            content = self._store.build_call_brief(note_id=note_id, mode=mode)
            if not content:
                self._store.set_notice(
                    "没有可发送到通话的笔记内容。"
                    if zh
                    else "No active note available to send to the call."
                )
                panel = self._build_panel_locked()
                self._push_panel(panel)
                return panel

        event_type = (
            "session_notes_open_actions" if mode == "open_actions" else "session_notes_summary"
        )
        event_id = f"notes-{uuid.uuid4().hex[:10]}"
        sent = False
        err_detail = ""
        try:
            reply = self.call_host(
                "session.external_event",
                {
                    "event_id": event_id,
                    "event_type": event_type,
                    "content": content,
                    "wake_policy": "idle_only",
                },
            )
            sent = isinstance(reply, dict) and bool(reply.get("ok"))
        except concurrent.futures.TimeoutError:
            err_detail = "timeout"
        except (RuntimeError, OSError) as exc:
            err_detail = str(exc)

        with self._state_lock:
            zh = is_zh_locale(self._store.locale)
            if sent:
                self._store.set_notice(
                    "已将待办清单回传到当前通话。"
                    if (zh and mode == "open_actions")
                    else "已将纪要摘要回传到当前通话。"
                    if zh
                    else "Sent open actions to the live call."
                    if mode == "open_actions"
                    else "Sent note summary to the live call."
                )
            elif err_detail:
                self._store.set_notice(
                    f"发送到通话失败：{err_detail}"
                    if zh
                    else f"Failed to send to call: {err_detail}"
                )
            else:
                self._store.set_notice(
                    "当前无进行中的通话，未发送内容。"
                    if zh
                    else "No active call — brief was not sent."
                )
            panel = self._build_panel_locked()

        self._push_panel(panel)
        return panel

    def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        event = str(params.get("event") or "refresh").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        if event == "pull_transcript":
            return self._handle_pull_transcript()
        if event == "send_to_call":
            return self._handle_send_to_call(payload)

        with self._state_lock:
            if event in ("open", "refresh"):
                self._store.set_notice("")
            elif event == "create_note":
                template = str(payload.get("template") or "") or None
                self._store.create_note(title=_opt_str(payload, "title"), template=template)
            elif event == "select_note":
                self._store.select_note(str(payload.get("note_id") or ""))
            elif event == "save_note":
                raw_tags = payload.get("tags")
                tags: list[str] | str | None = (
                    raw_tags if isinstance(raw_tags, (list, str)) else None
                )
                pinned = (
                    payload.get("pinned") if isinstance(payload.get("pinned"), bool) else None
                )
                self._store.save_note(
                    note_id=str(payload.get("note_id") or "") or None,
                    title=_opt_str(payload, "title"),
                    body=_opt_str(payload, "body"),
                    tags=tags,
                    pinned=pinned,
                )
            elif event == "delete_note":
                self._store.delete_note(str(payload.get("note_id") or ""))
            elif event == "add_action":
                self._store.add_action(
                    note_id=str(payload.get("note_id") or "") or None,
                    title=str(payload.get("title") or ""),
                    owner=_opt_str(payload, "owner"),
                    priority=str(payload.get("priority") or "") or None,
                    due=str(payload.get("due") or ""),
                )
            elif event == "toggle_action":
                done_val = payload.get("done")
                self._store.toggle_action(
                    str(payload.get("item_id") or ""),
                    done=done_val if isinstance(done_val, bool) else None,
                )
            elif event == "update_action":
                done_val = payload.get("done")
                self._store.update_action(
                    str(payload.get("item_id") or ""),
                    title=_opt_str(payload, "title"),
                    owner=_opt_str(payload, "owner"),
                    priority=_opt_str(payload, "priority"),
                    due=_opt_str(payload, "due"),
                    done=done_val if isinstance(done_val, bool) else None,
                )
            elif event == "delete_action":
                self._store.delete_action(str(payload.get("item_id") or ""))
            elif event == "clear_completed":
                self._store.clear_completed(
                    note_id=str(payload.get("note_id") or "") or None
                )
            elif event == "append_excerpt":
                self._store.append_excerpt(
                    note_id=str(payload.get("note_id") or "") or None,
                    text=str(payload.get("text") or ""),
                    role=str(payload.get("role") or "") or None,
                )
            elif event == "export_markdown":
                self._store.export_markdown(
                    note_id=str(payload.get("note_id") or "") or None
                )
            panel = self._build_panel_locked()

        self._push_panel(panel)
        return panel

    def shutdown(self) -> dict[str, Any]:
        self._shutdown_event.set()
        self._fail_pending_host_calls("Worker shutting down")
        with self._inflight_lock:
            inflight = list(self._inflight_tasks)
        if inflight:
            concurrent.futures.wait(inflight, timeout=SHUTDOWN_DRAIN_TIMEOUT_S)
        return {"ok": True}

    def _run_async_ui_action(self, req_id: Any, params: dict[str, Any]) -> None:
        try:
            result = self.handle_ui_action(params)
            if req_id is not None and not self._shutdown_event.is_set():
                self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
        except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
            if req_id is not None and not self._shutdown_event.is_set():
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                )

    def _submit_async_ui_action(self, req_id: Any, params: dict[str, Any]) -> None:
        fut = self._io_pool.submit(self._run_async_ui_action, req_id, params)
        with self._inflight_lock:
            self._inflight_tasks.add(fut)
        fut.add_done_callback(self._discard_inflight)

    def _discard_inflight(self, fut: concurrent.futures.Future[None]) -> None:
        with self._inflight_lock:
            self._inflight_tasks.discard(fut)

    def run_forever(self) -> int:
        try:
            while True:
                raw = sys.stdin.readline()
                if not raw:
                    break
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError as exc:
                    sys.stderr.write(f"[session-notes-desk] Ignored invalid JSON line: {exc}\n")
                    sys.stderr.flush()
                    continue
                if not isinstance(msg, dict):
                    continue

                # Replies from Host to our outbound `context.read` / `session.external_event` calls.
                if "method" not in msg:
                    self._resolve_host_reply(msg)
                    continue

                req_id = msg.get("id")
                method = str(msg.get("method") or "")
                params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

                if method == "shutdown":
                    result = self.shutdown()
                    if req_id is not None:
                        self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
                    break

                # Run host-calling UI events off the reader thread so replies and interleaved
                # host hooks can keep flowing on stdin without ever deadlocking.
                if method == "ui.action" and str(params.get("event") or "").strip() in (
                    "pull_transcript",
                    "send_to_call",
                ):
                    self._submit_async_ui_action(req_id, params)
                    continue

                try:
                    if method == "initialize":
                        result = self.handle_initialize(params)
                    elif method == "tool.execute":
                        result = self.handle_tool_execute(params)
                    elif method == "hook.invoke":
                        result = self.handle_hook(params)
                    elif method == "ui.action":
                        result = self.handle_ui_action(params)
                    else:
                        if req_id is not None:
                            self.send(
                                {
                                    "jsonrpc": "2.0",
                                    "id": req_id,
                                    "error": {
                                        "code": -32601,
                                        "message": f"Unknown method: {method}",
                                    },
                                }
                            )
                        continue
                except (RuntimeError, ValueError, TypeError, KeyError, OSError) as exc:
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
        finally:
            self._shutdown_event.set()
            self._fail_pending_host_calls("Worker stdin closed")
            self._io_pool.shutdown(wait=False, cancel_futures=True)
        return 0


def main() -> int:
    return SessionNotesWorker().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
