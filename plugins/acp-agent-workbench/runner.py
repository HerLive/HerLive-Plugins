"""Asyncio turn execution, ACP session reuse, cancellation, and permission resolution.

Manages concurrent ACP and CLI subprocesses cleanly for `herlive.acp-agent-workbench`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from acp_client import AcpClient, AcpError, build_acp_permission_outcome
from cli_adapters import (
    ACP_HARNESSES,
    RESUMABLE_CLI_HARNESSES,
    CliStreamRunner,
    build_harness_argv,
    normalize_session_id,
)
from proc_io import TIMEOUT_ERRORS
from projector import summarize_thread_for_voice
from store import ThreadStore, expand_cwd, now_ms


@dataclass
class PendingPermission:
    request_id: str
    thread_id: str
    title: str
    options: list[dict[str, str]]
    future: asyncio.Future[dict[str, Any]]


@dataclass
class ActiveRun:
    thread_id: str
    task: asyncio.Task[None]
    acp_client: AcpClient | None = None
    cli_runner: CliStreamRunner | None = None
    cancelled: bool = False


def _validate_cwd_dir(cwd: str) -> None:
    if not Path(cwd).is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {cwd}")


class AgentRunner:
    """Executes parallel ACP and CLI agent turns and coordinates interactive approvals."""

    def __init__(
        self,
        store: ThreadStore,
        *,
        on_broadcast: Callable[[bool], None],
        on_voice_event: Callable[[str, str, str, str], None],
    ) -> None:
        self._store = store
        self._on_broadcast = on_broadcast
        self._on_voice_event = on_voice_event

        self.custom_acp_command = ""
        self.auto_report_voice = True
        self.allow_voice_approval = False
        self.shutting_down = False

        self.active_runs: dict[str, ActiveRun] = {}
        self.acp_clients: dict[str, AcpClient] = {}
        self.pending_permissions: dict[str, PendingPermission] = {}
        self._perm_seq = 0

    def is_running(self, thread_id: str) -> bool:
        return thread_id in self.active_runs

    def has_session_context(self, thread: dict[str, Any]) -> bool:
        harness_id = str(thread.get("harness") or "")
        if harness_id in ACP_HARNESSES:
            client = self.acp_clients.get(thread["id"])
            return bool(client is not None and client.is_alive() and client.session_id)
        if harness_id in RESUMABLE_CLI_HARNESSES:
            return bool(normalize_session_id(thread.get("upstream_session_id")))
        return False

    async def drop_acp_client(self, thread_id: str, *, grace_s: float = 0.25) -> None:
        client = self.acp_clients.pop(thread_id, None)
        if client is not None:
            await client.close(grace_s=grace_s)

    def _next_perm_id(self) -> str:
        self._perm_seq += 1
        return f"perm-{self._perm_seq}"

    # --- Permission lifecycle & unified lookup/resolution ---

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
        self.pending_permissions[request_id] = PendingPermission(
            request_id=request_id,
            thread_id=thread["id"],
            title=card["title"],
            options=card["options"],
            future=fut,
        )
        thread["pending_permissions"].append(card)
        thread["status"] = "waiting_approval"
        thread["updated_at_ms"] = now_ms()
        self._on_broadcast(True)

        if self.auto_report_voice:
            detail_bit = f" ({card['detail'][:120]})" if card["detail"] else ""
            if self.allow_voice_approval:
                hint = (
                    " Ask the user whether to allow once, always allow, or reject; "
                    "once they explicitly confirm by voice, you may call "
                    f"approve_agent_permission(thread_id='{thread['id']}', "
                    f"request_id='{request_id}', decision=...), or they can click "
                    "Allow/Reject in the Background Agents panel."
                )
            else:
                hint = (
                    " Voice permission approval is disabled; ask the user to click "
                    "Allow or Reject directly in the Background Agents panel."
                )
            self._on_voice_event(
                "agent_permission_required",
                f"Background Agents [{thread['title']}] needs approval for "
                f"{card['title']}{detail_bit}.{hint}",
                "idle_only",
                thread["id"],
            )

        try:
            return await fut
        finally:
            self.pending_permissions.pop(request_id, None)
            thread["pending_permissions"] = [
                p for p in thread["pending_permissions"] if p.get("request_id") != request_id
            ]

    def find_pending_permission(
        self,
        *,
        request_id: str = "",
        thread_id: str = "",
        fallback_thread_id: str = "",
        strict: bool = False,
    ) -> tuple[PendingPermission | None, str, str]:
        """Resolve a pending permission entry cleanly for both strict tool and UI callers."""
        if request_id:
            cand = self.pending_permissions.get(request_id)
            if cand is None:
                if strict:
                    return (
                        None,
                        "no_pending_permission",
                        f"No pending permission approval found with request_id={request_id!r}.",
                    )
            elif thread_id and cand.thread_id != thread_id:
                if strict:
                    return (
                        None,
                        "no_pending_permission",
                        f"Pending permission {request_id!r} belongs to thread "
                        f"{cand.thread_id!r}, not {thread_id!r}.",
                    )
            else:
                return cand, "", ""

        if strict:
            if thread_id:
                for cand in self.pending_permissions.values():
                    if cand.thread_id == thread_id:
                        return cand, "", ""
                return (
                    None,
                    "no_pending_permission",
                    f"No pending permission approval found on thread {thread_id!r}.",
                )
            all_pending = list(self.pending_permissions.values())
            if len(all_pending) == 1:
                return all_pending[0], "", ""
            if len(all_pending) > 1:
                listing = "; ".join(
                    f"thread_id={p.thread_id}, request_id={p.request_id} ({p.title})"
                    for p in all_pending[:6]
                )
                return (
                    None,
                    "ambiguous_permission",
                    f"Multiple pending permission requests exist ({len(all_pending)}). "
                    f"Specify thread_id or request_id: {listing}",
                )
            return None, "no_pending_permission", "No pending permission approval found."

        target_tid = thread_id or fallback_thread_id
        for cand in self.pending_permissions.values():
            if not target_tid or cand.thread_id == target_tid:
                return cand, "", ""
        return None, "no_pending_permission", "No pending permission approval found."

    def resolve_pending(
        self,
        pending: PendingPermission,
        outcome: str,
        *,
        option_id: str | None = None,
    ) -> bool:
        """Fulfill a previously located `PendingPermission` and update thread state."""
        acp_outcome = build_acp_permission_outcome(
            pending.options, outcome, option_id=option_id
        )
        self.pending_permissions.pop(pending.request_id, None)
        thread = self._store.find_thread(pending.thread_id)
        if thread is not None:
            thread["pending_permissions"] = [
                p
                for p in thread["pending_permissions"]
                if p.get("request_id") != pending.request_id
            ]
            if (
                not thread["pending_permissions"]
                and pending.thread_id in self.active_runs
                and thread["status"] == "waiting_approval"
            ):
                thread["status"] = "running"
            thread["updated_at_ms"] = now_ms()

        if not pending.future.done():
            pending.future.set_result(acp_outcome)
        self._store.persist()
        return True

    def resolve_permission_payload(
        self, payload: dict[str, Any], *, fallback_thread_id: str = ""
    ) -> bool:
        pending, _, _ = self.find_pending_permission(
            request_id=str(payload.get("request_id") or payload.get("requestId") or "").strip(),
            thread_id=str(payload.get("thread_id") or "").strip(),
            fallback_thread_id=fallback_thread_id,
            strict=False,
        )
        if pending is None:
            return False
        outcome = str(payload.get("outcome") or payload.get("decision") or "").strip()
        option_id = str(payload.get("option_id") or payload.get("optionId") or "").strip() or None
        return self.resolve_pending(pending, outcome, option_id=option_id)

    def _cancel_thread_permissions(self, thread_id: str) -> None:
        for req_id, pending in list(self.pending_permissions.items()):
            if pending.thread_id != thread_id:
                continue
            self.pending_permissions.pop(req_id, None)
            if not pending.future.done():
                pending.future.set_result({"outcome": "cancelled"})

    # --- Turn execution ---

    async def _ensure_acp_client(
        self,
        thread: dict[str, Any],
        argv: list[str],
        cwd: str,
        on_event: Any,
    ) -> AcpClient:
        perm_cb = lambda card: self._handle_permission_request(thread, card)  # noqa: E731
        existing = self.acp_clients.get(thread["id"])
        if existing is not None and existing.is_alive() and existing.session_id:
            existing.set_handlers(on_event=on_event, on_permission_request=perm_cb)
            return existing

        if existing is not None:
            await self.drop_acp_client(thread["id"], grace_s=0.3)

        client = AcpClient(
            argv,
            cwd=cwd,
            on_event=on_event,
            on_permission_request=perm_cb,
        )
        self.acp_clients[thread["id"]] = client
        try:
            await client.start()
            await client.initialize(timeout_s=15.0)
            await client.new_session(cwd=cwd, timeout_s=15.0)
        except BaseException:
            self.acp_clients.pop(thread["id"], None)
            await client.close(grace_s=0.3)
            raise
        return client

    def start_turn(self, thread: dict[str, Any], prompt: str) -> None:
        clean_prompt = prompt.strip()
        assistant_msg = self._store.append_turn_messages(thread, clean_prompt)
        self._store.persist()
        self._on_broadcast(True)
        self.active_runs[thread["id"]] = ActiveRun(
            thread_id=thread["id"],
            task=asyncio.create_task(self._execute_turn(thread, assistant_msg, clean_prompt)),
        )

    async def _run_cli_turn(
        self,
        thread: dict[str, Any],
        assistant_msg: dict[str, Any],
        prompt: str,
        *,
        cwd: str,
        run_record: ActiveRun | None,
        on_event: Any,
    ) -> None:
        harness_id = thread["harness"]
        resume_id = (
            normalize_session_id(thread.get("upstream_session_id"))
            if harness_id in RESUMABLE_CLI_HARNESSES
            else ""
        )
        for attempt in range(2):
            argv = build_harness_argv(
                harness_id,
                prompt=prompt,
                custom_acp_command=self.custom_acp_command,
                resume_session_id=resume_id if (attempt == 0 and resume_id) else None,
            )
            runner = CliStreamRunner(harness_id, argv, cwd=cwd, on_event=on_event)
            if run_record is not None:
                run_record.cli_runner = runner
            exit_code = await runner.run()
            if run_record is not None and run_record.cancelled:
                thread["status"] = "cancelled"
                return

            produced_output = bool(assistant_msg["text"].strip() or assistant_msg["tool_calls"])
            if attempt == 0 and resume_id and exit_code != 0 and not produced_output:
                # Expired/deleted upstream CLI session: reset and retry once cleanly.
                thread["upstream_session_id"] = ""
                thread["error"] = None
                assistant_msg["thought"] = ""
                self._store.persist()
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
        cwd = expand_cwd(thread.get("cwd") or self._store.effective_default_cwd())
        run_record = self.active_runs.get(thread_id)

        def _on_event(evt: dict[str, Any]) -> None:
            immediate = self._store.apply_agent_event(thread, assistant_msg, evt)
            self._on_broadcast(immediate)

        try:
            await asyncio.to_thread(_validate_cwd_dir, cwd)

            if harness_id in ACP_HARNESSES:
                argv = build_harness_argv(
                    harness_id,
                    prompt=prompt,
                    custom_acp_command=self.custom_acp_command,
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
        except (
            AcpError,
            FileNotFoundError,
            ValueError,
            OSError,
            RuntimeError,
            KeyError,
            TypeError,
            LookupError,
        ) as exc:
            if run_record is not None and run_record.cancelled:
                thread["status"] = "cancelled"
                thread["error"] = None
            else:
                prefix = (
                    ""
                    if isinstance(exc, (AcpError, FileNotFoundError, ValueError, OSError))
                    else "Unexpected agent error: "
                )
                thread["status"] = "error"
                thread["error"] = f"{prefix}{exc}"[:1_000]
                await self.drop_acp_client(thread_id, grace_s=0.3)
        finally:
            assistant_msg["streaming"] = False
            thread["pending_permissions"] = []
            thread["updated_at_ms"] = now_ms()
            self._cancel_thread_permissions(thread_id)
            if self.active_runs.get(thread_id) is run_record:
                self.active_runs.pop(thread_id, None)
            self._store.persist()
            self._on_broadcast(True)
            if not self.shutting_down and self.auto_report_voice:
                if thread["status"] == "done":
                    self._on_voice_event(
                        "agent_task_completed",
                        summarize_thread_for_voice(thread, assistant_msg),
                        "idle_only",
                        thread_id,
                    )
                elif thread["status"] == "error" and thread.get("error"):
                    self._on_voice_event(
                        "agent_task_failed",
                        f"Background Agents [{thread['title']}] failed: "
                        f"{str(thread['error'])[:320]}",
                        "idle_only",
                        thread_id,
                    )

    async def cancel_thread(self, thread_id: str, *, grace_s: float = 0.35) -> bool:
        """Cancel a running thread turn, reap its subprocess/ACP client, and flush state."""
        run = self.active_runs.get(thread_id)
        if run is None:
            return False

        run.cancelled = True
        self._cancel_thread_permissions(thread_id)
        thread = self._store.find_thread(thread_id)
        if thread is not None:
            thread["pending_permissions"] = []

        if run.acp_client is not None:
            await run.acp_client.cancel()
            with contextlib.suppress(
                *TIMEOUT_ERRORS, asyncio.CancelledError, AcpError, OSError, RuntimeError
            ):
                await asyncio.wait_for(asyncio.shield(run.task), timeout=grace_s)
        elif run.cli_runner is not None:
            await run.cli_runner.cancel(grace_s=min(0.3, grace_s))

        if not run.task.done():
            run.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, AcpError, OSError, RuntimeError):
                await run.task

        await self.drop_acp_client(thread_id, grace_s=min(0.3, grace_s))

        if thread is not None:
            thread["status"] = "cancelled"
            thread["error"] = None
            thread["pending_permissions"] = []
            for msg in thread.get("messages") or ():
                msg["streaming"] = False
            thread["updated_at_ms"] = now_ms()
        self.active_runs.pop(thread_id, None)
        self._store.persist()
        self._on_broadcast(True)
        return True

    async def shutdown(self) -> None:
        self.shutting_down = True
        if active_ids := list(self.active_runs.keys()):
            await asyncio.gather(
                *(self.cancel_thread(tid, grace_s=0.18) for tid in active_ids),
                return_exceptions=True,
            )
        remaining = list(self.acp_clients.values())
        self.acp_clients.clear()
        if remaining:
            await asyncio.gather(
                *(client.close(grace_s=0.18) for client in remaining),
                return_exceptions=True,
            )
