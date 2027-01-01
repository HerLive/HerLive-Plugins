#!/usr/bin/env python3
"""JSON-RPC 2.0 stdio runtime plugin worker for `herlive.acp-agent-workbench`.

Coordinates parallel coding-agent threads across ACP (`opencode acp`, custom ACP
servers) and native streaming CLIs (`claude`, `codex`, `gemini`) using pure Python
3.9+ stdlib `asyncio`, pushing throttled `ui.update_panel` snapshots to the active
UI surface (`workbench_stage` or `workbench_sidebar`), hot-reloading live
`settings.updated` notifications, persisting bounded thread history, and emitting
optional `session.external_event` voice progress updates.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
import time
from pathlib import Path
from typing import Any

from acp_client import AcpError
from cli_adapters import detect_harnesses, resolve_harness
from projector import (
    ACTION_IDS,
    PLUGIN_ID,
    SIDEBAR_ACTION_ID,
    STAGE_ACTION_ID,
    build_live_activities,
    build_panel,
    build_panel_data,
    format_thread_inspection,
    format_threads_overview,
    sanitize_event_text,
)
from runner import AgentRunner
from store import (
    MAX_HISTORY_THREADS,
    MAX_PANEL_DATA_BYTES,
    MIN_HISTORY_THREADS,
    ThreadStore,
    bound_panel_data,
    expand_cwd,
    now_ms,
)

STREAM_BROADCAST_INTERVAL_S = 0.12

__all__ = ["AcpWorkbenchWorker", "MAX_PANEL_DATA_BYTES", "bound_panel_data", "main"]


def _tool_ok(evidence: str) -> dict[str, Any]:
    return {"status": "verified", "delivery": "delivered", "evidence": evidence}


def _tool_err(error_code: str, evidence: str, *, status: str = "error") -> dict[str, Any]:
    return {
        "status": status,
        "delivery": "not_sent",
        "error_code": error_code,
        "evidence": evidence,
    }


def _str_opt(mapping: dict[str, Any], key: str) -> str | None:
    val = mapping.get(key)
    return val.strip() if isinstance(val, str) and val.strip() else None


class AcpWorkbenchWorker:
    """Asyncio HerLive runtime plugin worker managing parallel ACP & CLI coding agents."""

    def __init__(self) -> None:
        self._locale = "en"
        self._permissions: set[str] | None = None
        self.settings: dict[str, Any] = {}
        self._default_harness = "auto"
        self._harnesses: list[dict[str, Any]] = []
        self._event_seq = 0
        self._active_action_id = STAGE_ACTION_ID

        self._store = ThreadStore()
        self._runner = AgentRunner(
            self._store,
            on_broadcast=lambda immediate: self._schedule_broadcast(immediate=immediate),
            on_voice_event=lambda et, content, policy, tid: self._emit_voice_event(
                event_type=et, content=content, wake_policy=policy, thread_id=tid
            ),
        )

        self._throttle_task: asyncio.Task[None] | None = None
        self._last_broadcast_mono = 0.0
        self._last_panel_ts_ms = 0
        self._shutting_down = False

    # Exposed for unit tests inspecting projection directly.
    @property
    def _threads(self) -> list[dict[str, Any]]:
        return self._store.threads

    @_threads.setter
    def _threads(self, value: list[dict[str, Any]]) -> None:
        self._store.threads = value

    def _build_live_activities(self, *, now_ms: int | None = None) -> list[dict[str, Any]]:
        return build_live_activities(
            self._store.threads, locale=self._locale, now_ms_val=now_ms
        )

    # --- JSON-RPC stdio transport (single asyncio event loop writes stdout) ---

    def send(self, payload: dict[str, Any]) -> None:
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def _has_permission(self, perm: str) -> bool:
        return self._permissions is None or perm in self._permissions

    def _emit_voice_event(
        self,
        *,
        event_type: str,
        content: str,
        wake_policy: str = "idle_only",
        thread_id: str = "",
    ) -> None:
        if not self._has_permission("session:inject_event"):
            return
        clean = sanitize_event_text(content)
        if not clean:
            return
        policy = wake_policy if wake_policy in ("idle_only", "next_turn", "urgent") else "idle_only"
        self._event_seq += 1
        self.notify(
            "session.external_event",
            {
                "event_id": f"acp-{thread_id or 'global'}-{self._event_seq}",
                "event_type": event_type,
                "content": clean,
                "wake_policy": policy,
            },
        )

    # --- Settings & thread helpers ---

    def _apply_settings(self, settings: dict[str, Any]) -> None:
        harness = str(settings.get("default_harness") or "").strip().lower()
        if harness in ("auto", "claude", "codex", "gemini", "opencode", "custom_acp"):
            self._default_harness = harness
        if isinstance(settings.get("default_cwd"), str):
            self._store.default_cwd = settings["default_cwd"].strip()
        if isinstance(settings.get("custom_acp_command"), str):
            self._runner.custom_acp_command = settings["custom_acp_command"].strip()
        if isinstance(settings.get("auto_report_voice"), bool):
            self._runner.auto_report_voice = settings["auto_report_voice"]
        if isinstance(settings.get("allow_voice_approval"), bool):
            self._runner.allow_voice_approval = settings["allow_voice_approval"]
        raw_max = settings.get("max_history_threads")
        if isinstance(raw_max, (int, float)) and not isinstance(raw_max, bool):
            self._store.max_history_threads = max(
                MIN_HISTORY_THREADS, min(MAX_HISTORY_THREADS, int(raw_max))
            )

    def _refresh_harnesses(self) -> list[dict[str, Any]]:
        self._harnesses = detect_harnesses(self._runner.custom_acp_command)
        return self._harnesses

    def _create_thread(
        self,
        *,
        title: str = "",
        harness: str | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        resolved_h, protocol = resolve_harness(
            harness, default_harness=self._default_harness, harnesses=self._harnesses
        )
        return self._store.create_thread(
            title=title,
            harness=resolved_h,
            protocol=protocol,
            cwd=cwd,
            active_run_ids=set(self._runner.active_runs.keys()),
        )

    async def _apply_thread_overrides(
        self,
        thread: dict[str, Any],
        *,
        harness: str | None = None,
        cwd: str | None = None,
    ) -> bool:
        changed = False
        if harness:
            new_h, new_proto = resolve_harness(
                harness, default_harness=self._default_harness, harnesses=self._harnesses
            )
            if new_h != thread["harness"]:
                thread["harness"] = new_h
                thread["protocol"] = new_proto
                changed = True
        if cwd:
            new_cwd = expand_cwd(cwd)
            self._store.remember_cwd(new_cwd)
            if new_cwd != thread["cwd"]:
                thread["cwd"] = new_cwd
                changed = True
        if changed:
            thread["upstream_session_id"] = ""
            if not self._runner.is_running(thread["id"]):
                await self._runner.drop_acp_client(thread["id"], grace_s=0.25)
        return changed

    # --- Panel & Live Activity broadcasting ---

    def _next_panel_ts_ms(self) -> int:
        now = now_ms()
        if now <= self._last_panel_ts_ms:
            now = self._last_panel_ts_ms + 1
        self._last_panel_ts_ms = now
        return now

    def _build_panel_data(self) -> dict[str, Any]:
        return build_panel_data(
            threads=self._store.threads,
            harnesses=self._harnesses,
            default_cwd=self._store.effective_default_cwd(),
            auto_report_voice=self._runner.auto_report_voice,
            allow_voice_approval=self._runner.allow_voice_approval,
            active_thread_id=self._store.active_thread_id,
            has_session_context_fn=self._runner.has_session_context,
        )

    def _build_panel(
        self,
        action_id: str,
        *,
        shared_data: dict[str, Any],
        updated_at_ms: int,
    ) -> dict[str, Any]:
        return build_panel(
            action_id=action_id,
            locale=self._locale,
            threads=self._store.threads,
            data=shared_data,
            updated_at_ms=updated_at_ms,
        )

    def _broadcast_activities_now(self) -> None:
        if not self._shutting_down and self._has_permission("ui:activity_tray"):
            self.notify("ui.update_activities", {"items": self._build_live_activities()})

    def _broadcast_panels_now(self, *, all_actions: bool = False) -> None:
        if self._shutting_down:
            return
        if self._throttle_task is not None and not self._throttle_task.done():
            self._throttle_task.cancel()
        self._throttle_task = None
        self._last_broadcast_mono = time.monotonic()
        shared_data = self._build_panel_data()
        ts_ms = self._next_panel_ts_ms()
        # Push once to the active UI surface during streaming ticks; HerLive shares the
        # newest sibling iframe panel across `workbench_sidebar` and `workbench_stage`.
        targets = ACTION_IDS if all_actions else (self._active_action_id,)
        for action_id in targets:
            self.notify(
                "ui.update_panel",
                self._build_panel(action_id, shared_data=shared_data, updated_at_ms=ts_ms),
            )
        self._broadcast_activities_now()

    def _schedule_broadcast(self, *, immediate: bool = False) -> None:
        if self._shutting_down:
            return
        elapsed = time.monotonic() - self._last_broadcast_mono
        if immediate or elapsed >= STREAM_BROADCAST_INTERVAL_S:
            self._broadcast_panels_now()
            return
        if self._throttle_task is not None and not self._throttle_task.done():
            return
        delay = max(0.01, STREAM_BROADCAST_INTERVAL_S - elapsed)

        async def _delayed() -> None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.sleep(delay)
                self._broadcast_panels_now()

        self._throttle_task = asyncio.create_task(_delayed())

    # --- UI Action handlers ---

    def _target_thread_id(self, payload: dict[str, Any]) -> str:
        return str(
            payload.get("thread_id") or payload.get("id") or self._store.active_thread_id or ""
        ).strip()

    async def _ui_open(self, _payload: dict[str, Any]) -> None:
        if not self._harnesses:
            self._refresh_harnesses()

    async def _ui_refresh_harnesses(self, _payload: dict[str, Any]) -> None:
        self._refresh_harnesses()

    async def _ui_create_thread(self, payload: dict[str, Any]) -> None:
        self._create_thread(
            title=str(payload.get("title") or ""),
            harness=_str_opt(payload, "harness"),
            cwd=_str_opt(payload, "cwd"),
        )
        self._store.persist()

    async def _ui_select_thread(self, payload: dict[str, Any]) -> None:
        tid = str(payload.get("thread_id") or payload.get("id") or "").strip()
        if self._store.find_thread(tid) is not None:
            self._store.active_thread_id = tid
            self._store.persist()

    async def _ui_delete_thread(self, payload: dict[str, Any]) -> None:
        if tid := self._target_thread_id(payload):
            await self._runner.cancel_thread(tid)
            await self._runner.drop_acp_client(tid, grace_s=0.3)
            self._store.delete_thread(tid)
            self._store.persist()

    async def _ui_update_thread(self, payload: dict[str, Any]) -> None:
        thread = self._store.find_thread(self._target_thread_id(payload))
        if thread is None:
            return
        if title := _str_opt(payload, "title"):
            thread["title"] = title[:80]
        await self._apply_thread_overrides(
            thread, harness=_str_opt(payload, "harness"), cwd=_str_opt(payload, "cwd")
        )
        thread["updated_at_ms"] = now_ms()
        self._store.persist()

    async def _ui_send_prompt(self, payload: dict[str, Any]) -> None:
        prompt = str(
            payload.get("prompt") or payload.get("text") or payload.get("value") or ""
        ).strip()
        if not prompt:
            return
        req_tid = str(payload.get("thread_id") or "").strip()
        thread = self._store.find_thread(req_tid or self._store.active_thread_id)
        req_h, req_cwd = _str_opt(payload, "harness"), _str_opt(payload, "cwd")
        if thread is None:
            thread = self._create_thread(harness=req_h, cwd=req_cwd)
        elif not self._runner.is_running(thread["id"]):
            await self._apply_thread_overrides(thread, harness=req_h, cwd=req_cwd)
        self._store.active_thread_id = thread["id"]
        if not self._runner.is_running(thread["id"]):
            self._runner.start_turn(thread, prompt)

    async def _ui_cancel_turn(self, payload: dict[str, Any]) -> None:
        if tid := self._target_thread_id(payload):
            await self._runner.cancel_thread(tid)

    async def _ui_resolve_permission(self, payload: dict[str, Any]) -> None:
        self._runner.resolve_permission_payload(
            payload, fallback_thread_id=str(self._store.active_thread_id or "")
        )

    async def _ui_report_to_call(self, payload: dict[str, Any]) -> None:
        target_id = str(payload.get("thread_id") or self._store.active_thread_id or "").strip()
        thread = self._store.find_thread(target_id)
        explicit_text = str(payload.get("content") or payload.get("message") or "").strip()
        content = (
            explicit_text
            or (format_thread_inspection(thread, max_reply_chars=600) if thread is not None else "")
            or "Background Agents has no active threads to report."
        )
        self._emit_voice_event(
            event_type="agent_report",
            content=content,
            wake_policy=str(payload.get("wake_policy") or "next_turn").strip(),
            thread_id=target_id,
        )

    # --- Tool Execution handlers ---

    async def _tool_delegate(self, args: dict[str, Any]) -> dict[str, Any]:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            return _tool_err("invalid_args", "delegate_agent_task requires a non-empty 'prompt'.")
        req_tid = str(args.get("thread_id") or "").strip()
        req_h, req_cwd = _str_opt(args, "harness"), _str_opt(args, "cwd")
        if req_tid:
            thread = self._store.find_thread(req_tid)
            if thread is None:
                return _tool_err("thread_not_found", f"Thread {req_tid!r} was not found.")
            if self._runner.is_running(thread["id"]):
                return _tool_err(
                    "thread_busy",
                    f"Thread {thread['id']} is already running; cancel it or start a new thread.",
                )
            await self._apply_thread_overrides(thread, harness=req_h, cwd=req_cwd)
            self._store.active_thread_id = thread["id"]
        else:
            thread = self._create_thread(harness=req_h, cwd=req_cwd)
        self._runner.start_turn(thread, prompt)
        return _tool_ok(
            f"Started background coding task on thread {thread['id']} "
            f"(harness={thread['harness']}, protocol={thread['protocol']}, "
            f"cwd={thread['cwd']}). Progress streams in Background Agents."
        )

    async def _tool_check(self, args: dict[str, Any]) -> dict[str, Any]:
        if req_tid := str(args.get("thread_id") or "").strip():
            thread = self._store.find_thread(req_tid)
            if thread is None:
                return _tool_err("thread_not_found", f"Thread {req_tid!r} was not found.")
            return _tool_ok(format_thread_inspection(thread))
        return _tool_ok(format_threads_overview(self._store.threads))

    async def _tool_cancel(self, args: dict[str, Any]) -> dict[str, Any]:
        if req_tid := str(args.get("thread_id") or "").strip():
            if self._store.find_thread(req_tid) is None:
                return _tool_err("thread_not_found", f"Thread {req_tid!r} was not found.")
            target_id = req_tid
        elif self._store.active_thread_id and self._runner.is_running(self._store.active_thread_id):
            target_id = self._store.active_thread_id
        elif self._runner.active_runs:
            target_id = next(iter(self._runner.active_runs))
        else:
            return _tool_ok("No running agent task to cancel.")

        cancelled = await self._runner.cancel_thread(target_id)
        if not cancelled:
            return _tool_ok(f"Thread {target_id} is not currently running.")
        return _tool_ok(f"Cancelled background agent task on thread {target_id}.")

    async def _tool_approve_permission(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self._runner.allow_voice_approval:
            return _tool_err(
                "voice_approval_disabled",
                "Voice permission approval is disabled in Background Agents settings. "
                "Ask the user to click Allow or Reject in the Background Agents panel, "
                "or enable 'Allow Voice Permission Approval' in Settings.",
                status="not_sent",
            )
        decision = str(args.get("decision") or "").strip().lower()
        if decision not in ("allow_once", "allow_always", "reject"):
            return _tool_err(
                "invalid_args",
                f"Invalid decision {decision!r}; expected one of "
                "allow_once, allow_always, or reject.",
            )
        pending, err_code, err_msg = self._runner.find_pending_permission(
            request_id=str(args.get("request_id") or "").strip(),
            thread_id=str(args.get("thread_id") or "").strip(),
            strict=True,
        )
        if pending is None:
            return _tool_err(err_code, err_msg)

        title = pending.title or "Permission requested"
        self._runner.resolve_pending(pending, decision)
        self._broadcast_panels_now()
        return _tool_ok(
            f"Resolved permission {pending.request_id} ({title}) "
            f"on thread {pending.thread_id} with decision={decision}."
        )

    # --- Top-level JSON-RPC handlers ---

    async def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        if isinstance(params.get("locale"), str) and params["locale"].strip():
            self._locale = params["locale"].strip()
        if isinstance(params.get("permissions"), list):
            self._permissions = {str(p) for p in params["permissions"]}
        if isinstance(params.get("settings"), dict):
            self.settings = dict(params["settings"])
            self._apply_settings(self.settings)
        if isinstance(params.get("data_dir"), str) and params["data_dir"].strip():
            self._store.data_dir = Path(params["data_dir"].strip())
            self._store.load()
        self._refresh_harnesses()
        self._broadcast_panels_now(all_actions=True)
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

    async def handle_settings_updated(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_settings = params.get("settings")
        if isinstance(raw_settings, dict):
            prev_custom_cmd = self._runner.custom_acp_command
            self.settings.update(raw_settings)
            self._apply_settings(raw_settings)
            if self._runner.custom_acp_command != prev_custom_cmd:
                self._refresh_harnesses()
        self._broadcast_panels_now()
        return {"ok": True}

    async def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        action_id = str(params.get("action_id") or self._active_action_id)
        if action_id not in ACTION_IDS:
            action_id = SIDEBAR_ACTION_ID
        self._active_action_id = action_id
        event = str(params.get("event") or "refresh").strip()
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        ui_handlers = {
            "open": self._ui_open,
            "refresh_harnesses": self._ui_refresh_harnesses,
            "create_thread": self._ui_create_thread,
            "select_thread": self._ui_select_thread,
            "delete_thread": self._ui_delete_thread,
            "update_thread": self._ui_update_thread,
            "send_prompt": self._ui_send_prompt,
            "cancel_turn": self._ui_cancel_turn,
            "resolve_permission": self._ui_resolve_permission,
            "report_to_call": self._ui_report_to_call,
        }
        if handler := ui_handlers.get(event):
            await handler(payload)

        shared_data = self._build_panel_data()
        ts_ms = self._next_panel_ts_ms()
        self._broadcast_activities_now()
        return self._build_panel(action_id, shared_data=shared_data, updated_at_ms=ts_ms)

    async def handle_activity_action(self, params: dict[str, Any]) -> dict[str, Any]:
        activity_id = str(params.get("activity_id") or "").strip()
        action = str(params.get("action") or "").strip().lower()
        approval_id = str(params.get("approval_id") or "").strip()
        text = str(params.get("text") or "").strip()

        if action not in ("approve", "deny", "reply", "focus"):
            raise ValueError(f"Unsupported activity action: {action!r}")

        thread = self._store.find_thread(activity_id)
        if thread is None:
            return {
                "ok": False,
                "error": "thread_not_found",
                "items": self._build_live_activities(),
            }

        if action in ("approve", "deny"):
            resolved = self._runner.resolve_permission_payload(
                {
                    "thread_id": thread["id"],
                    "request_id": approval_id,
                    "outcome": "allow_once" if action == "approve" else "reject",
                },
                fallback_thread_id=thread["id"],
            )
            self._broadcast_panels_now()
            return {"ok": resolved, "items": self._build_live_activities()}

        if action == "reply":
            if not text:
                return {"ok": False, "error": "empty_reply", "items": self._build_live_activities()}
            if self._runner.is_running(thread["id"]):
                return {"ok": False, "error": "thread_busy", "items": self._build_live_activities()}
            self._store.active_thread_id = thread["id"]
            self._runner.start_turn(thread, text)
            return {"ok": True, "items": self._build_live_activities()}

        self._store.active_thread_id = thread["id"]
        self._store.persist()
        self._active_action_id = STAGE_ACTION_ID
        self._broadcast_panels_now()
        return {"ok": True, "items": self._build_live_activities()}

    async def handle_tool_execute(self, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(params.get("tool") or params.get("name") or "").strip()
        args = params.get("args") if isinstance(params.get("args"), dict) else {}
        tool_handlers = {
            "delegate_agent_task": self._tool_delegate,
            "check_agent_task": self._tool_check,
            "cancel_agent_task": self._tool_cancel,
            "approve_agent_permission": self._tool_approve_permission,
        }
        if handler := tool_handlers.get(tool_name):
            return await handler(args)
        return _tool_err("unknown_tool", f"Unsupported external tool: {tool_name!r}")

    async def handle_shutdown(self) -> dict[str, Any]:
        self._shutting_down = True
        if self._throttle_task is not None and not self._throttle_task.done():
            self._throttle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._throttle_task
        self._throttle_task = None
        await self._runner.shutdown()
        self._store.persist()
        return {"ok": True}

    async def _handle_request(self, req: dict[str, Any]) -> bool:
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        try:
            if method == "shutdown":
                result: Any = await self.handle_shutdown()
                if req_id is not None:
                    self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
                return False
            rpc_handlers = {
                "initialize": self.handle_initialize,
                "settings.updated": self.handle_settings_updated,
                "ui.action": self.handle_ui_action,
                "activity.action": self.handle_activity_action,
                "tool.execute": self.handle_tool_execute,
            }
            if handler := rpc_handlers.get(method):
                result = await handler(params)
            elif method == "hook.invoke":
                result = {"ok": True}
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

        threading.Thread(target=_stdin_reader, name="acp-workbench-stdin", daemon=True).start()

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
                if isinstance(req, dict) and not await self._handle_request(req):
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
