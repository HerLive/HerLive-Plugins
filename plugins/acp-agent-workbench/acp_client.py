"""Stdlib-only asyncio Agent Client Protocol (ACP) JSON-RPC 2.0 stdio client.

Implements the ACP handshake (`initialize` -> `session/new` -> `session/prompt`),
bidirectional streaming (`session/update` notifications, `session/request_permission`
server->client requests), `session/cancel`, and orphan-free process-group reaping.
"""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import os
import signal
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, Optional

# asyncio.TimeoutError was unified with builtin TimeoutError in Python 3.11; keep 3.9 safe.
_TIMEOUT_ERRORS: tuple[type[BaseException], ...] = (TimeoutError, asyncio.TimeoutError)  # noqa: UP041

ACP_PROTOCOL_VERSION = 1
CLIENT_INFO = {"name": "herlive-acp-workbench", "version": "1.0.0"}
_STREAM_LIMIT_BYTES = 4 * 1024 * 1024
_MAX_ARGS_SUMMARY_CHARS = 500
_MAX_STDERR_LINES = 24
_VALID_TOOL_STATUSES = frozenset({"pending", "in_progress", "completed", "failed"})


class AcpError(RuntimeError):
    """Raised when an ACP server fails, returns a JSON-RPC error, or exits unexpectedly."""


def normalize_tool_status(raw: Any, *, default: str = "in_progress") -> str:
    """Normalize tool call status strings across ACP servers and CLI stream schemas."""
    value = str(raw or "").strip().lower()
    if value in _VALID_TOOL_STATUSES:
        return value
    if value in ("running", "started", "active", "executing"):
        return "in_progress"
    if value in ("done", "success", "succeeded", "ok", "finished"):
        return "completed"
    if value in ("error", "errored", "cancelled", "canceled", "rejected", "denied"):
        return "failed"
    return default


def summarize_args(raw: Any, *, max_chars: int = _MAX_ARGS_SUMMARY_CHARS) -> str:
    """Build a compact single-line summary of structured tool input arguments."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = " ".join(raw.split())
        return text[:max_chars]
    if isinstance(raw, dict):
        if not raw:
            return ""
        parts: list[str] = []
        for key, val in raw.items():
            if val is None or val == "":
                continue
            rendered = (
                val
                if isinstance(val, str)
                else json.dumps(val, ensure_ascii=False, separators=(",", ":"))
            )
            rendered_clean = " ".join(str(rendered).split())
            if len(rendered_clean) > 160:
                rendered_clean = f"{rendered_clean[:157]}..."
            parts.append(f"{key}={rendered_clean}")
        joined = " · ".join(parts)
        return joined[:max_chars]
    rendered = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    return rendered[:max_chars]


def extract_text_content(value: Any) -> str:
    """Extract plain text from ACP/CLI content fields (string, content object, or block list)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if isinstance(value.get("text"), str):
            return value["text"]
        if isinstance(value.get("thinking"), str):
            return value["thinking"]
        inner = value.get("content")
        if inner is not None and inner is not value:
            return extract_text_content(inner)
        return ""
    if isinstance(value, list):
        chunks = [extract_text_content(item) for item in value]
        return "".join(chunk for chunk in chunks if chunk)
    return str(value)


def _format_diff_block(item: dict[str, Any]) -> str:
    if isinstance(item.get("diff"), str) and item["diff"].strip():
        return item["diff"]
    path = str(item.get("path") or item.get("file") or "file")
    old_text = item.get("oldText")
    new_text = item.get("newText")
    if isinstance(old_text, str) or isinstance(new_text, str):
        old_lines = str(old_text or "").splitlines(keepends=True)
        new_lines = str(new_text or "").splitlines(keepends=True)
        diff_lines = list(
            difflib.unified_diff(
                old_lines,
                new_lines,
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                n=2,
            )
        )
        if diff_lines:
            return "".join(diff_lines)
        return f"--- a/{path}\n+++ b/{path}\n"
    return ""


def extract_tool_output_and_diff(update: dict[str, Any]) -> tuple[str, str]:
    """Extract human-readable text output and unified diff text from an ACP tool update."""
    output_parts: list[str] = []
    diff_parts: list[str] = []

    raw_diff = update.get("diff")
    if isinstance(raw_diff, str) and raw_diff.strip():
        diff_parts.append(raw_diff)

    content = update.get("content")
    items = content if isinstance(content, list) else ([content] if content is not None else [])
    for item in items:
        if isinstance(item, str):
            if item:
                output_parts.append(item)
            continue
        if not isinstance(item, dict):
            continue
        ctype = str(item.get("type") or "").lower()
        if ctype == "diff" or "oldText" in item or "newText" in item or "diff" in item:
            diff_text = _format_diff_block(item)
            if diff_text:
                diff_parts.append(diff_text)
            continue
        if ctype == "content" and isinstance(item.get("content"), (dict, list, str)):
            text = extract_text_content(item["content"])
            if text:
                output_parts.append(text)
            continue
        text = extract_text_content(item)
        if text:
            output_parts.append(text)

    raw_output = update.get("rawOutput")
    if not output_parts and raw_output is not None:
        if isinstance(raw_output, str):
            output_parts.append(raw_output)
        elif isinstance(raw_output, dict):
            for key in ("output", "stdout", "text", "result", "message"):
                val = raw_output.get(key)
                if isinstance(val, str) and val:
                    output_parts.append(val)
                    break
            else:
                output_parts.append(json.dumps(raw_output, ensure_ascii=False, indent=2))
        else:
            output_parts.append(json.dumps(raw_output, ensure_ascii=False))

    return "\n".join(output_parts).strip(), "\n".join(diff_parts).strip()


def parse_acp_session_update(params: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize an ACP `session/update` notification into workbench internal events."""
    raw_update = params.get("update")
    update = raw_update if isinstance(raw_update, dict) else params
    kind = str(update.get("sessionUpdate") or update.get("type") or params.get("type") or "")

    if kind == "agent_message_chunk":
        text = extract_text_content(
            update.get("content")
            if update.get("content") is not None
            else (
                update.get("delta") if update.get("delta") is not None else update.get("text")
            )
        )
        return [{"kind": "message_chunk", "text": text}] if text else []

    if kind == "agent_thought_chunk":
        text = extract_text_content(
            update.get("content")
            if update.get("content") is not None
            else (
                update.get("delta") if update.get("delta") is not None else update.get("text")
            )
        )
        return [{"kind": "thought_chunk", "text": text}] if text else []

    if kind == "tool_call":
        call_id = str(update.get("toolCallId") or update.get("id") or "")
        raw_input = update.get("rawInput")
        if raw_input is None:
            raw_input = update.get("input") or update.get("arguments")
        output, diff = extract_tool_output_and_diff(update)
        return [
            {
                "kind": "tool_call",
                "tool_call": {
                    "id": call_id,
                    "title": str(update.get("title") or update.get("name") or "Tool call"),
                    "kind": str(update.get("kind") or "other"),
                    "status": normalize_tool_status(update.get("status"), default="in_progress"),
                    "args_summary": summarize_args(raw_input),
                    "output": output,
                    "diff": diff,
                },
            }
        ]

    if kind == "tool_call_update":
        call_id = str(update.get("toolCallId") or update.get("id") or "")
        patch: dict[str, Any] = {"id": call_id}
        if update.get("title") is not None:
            patch["title"] = str(update["title"])
        if update.get("kind") is not None:
            patch["kind"] = str(update["kind"])
        if update.get("status") is not None:
            patch["status"] = normalize_tool_status(update["status"], default="in_progress")
        if update.get("rawInput") is not None:
            patch["args_summary"] = summarize_args(update["rawInput"])
        output, diff = extract_tool_output_and_diff(update)
        if output:
            patch["output"] = output
        if diff:
            patch["diff"] = diff
        return [{"kind": "tool_call_update", "tool_call": patch}]

    if kind == "plan":
        raw_entries = update.get("entries")
        entries: list[dict[str, str]] = []
        if isinstance(raw_entries, list):
            for entry in raw_entries:
                if not isinstance(entry, dict):
                    continue
                content = str(entry.get("content") or entry.get("text") or "").strip()
                if not content:
                    continue
                entries.append(
                    {
                        "content": content,
                        "status": str(entry.get("status") or "pending"),
                        "priority": str(entry.get("priority") or "medium"),
                    }
                )
        return [{"kind": "plan", "entries": entries}]

    return []


def normalize_permission_options(raw_options: Any) -> list[dict[str, str]]:
    """Normalize ACP permission options so both camelCase and snake_case UIs work cleanly."""
    normalized: list[dict[str, str]] = []
    if isinstance(raw_options, list):
        for idx, item in enumerate(raw_options):
            if not isinstance(item, dict):
                continue
            opt_id = str(item.get("optionId") or item.get("option_id") or item.get("id") or "")
            if not opt_id:
                opt_id = f"option-{idx + 1}"
            opt_name = str(item.get("name") or item.get("label") or opt_id)
            opt_kind = str(item.get("kind") or "allow_once")
            normalized.append(
                {
                    "optionId": opt_id,
                    "option_id": opt_id,
                    "name": opt_name,
                    "label": opt_name,
                    "kind": opt_kind,
                }
            )
    if normalized:
        return normalized
    return [
        {
            "optionId": "allow_once",
            "option_id": "allow_once",
            "name": "Allow once",
            "label": "Allow once",
            "kind": "allow_once",
        },
        {
            "optionId": "reject_once",
            "option_id": "reject_once",
            "name": "Reject",
            "label": "Reject",
            "kind": "reject_once",
        },
    ]


def parse_permission_request(
    request_id: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Convert an ACP `session/request_permission` params dict to a workbench permission card."""
    tool_call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
    title = str(
        tool_call.get("title")
        or params.get("title")
        or tool_call.get("name")
        or "Permission requested"
    )
    tool_name = str(
        tool_call.get("name")
        or params.get("toolName")
        or params.get("tool_name")
        or tool_call.get("title")
        or "tool"
    )
    kind = str(tool_call.get("kind") or params.get("kind") or "other")
    raw_input = tool_call.get("rawInput")
    if raw_input is None:
        raw_input = params.get("rawInput") or params.get("input")
    detail = str(params.get("detail") or "").strip()
    if not detail:
        detail = summarize_args(raw_input)
    if not detail and isinstance(tool_call.get("content"), (list, dict, str)):
        detail = extract_text_content(tool_call.get("content"))[:400]
    options = normalize_permission_options(params.get("options"))
    return {
        "request_id": request_id,
        "title": title[:160],
        "tool_name": tool_name[:120],
        "kind": kind[:48],
        "detail": detail[:600],
        "options": options,
    }


def build_acp_permission_outcome(
    options: list[dict[str, str]],
    outcome: str,
    *,
    option_id: str | None = None,
) -> dict[str, Any]:
    """Map a UI/caller decision to the standard ACP `session/request_permission` outcome."""
    clean_option_id = str(option_id or "").strip()
    clean_outcome = str(outcome or "").strip()
    lower_outcome = clean_outcome.lower()

    opt_ids = {opt["optionId"] for opt in options if opt.get("optionId")}
    if clean_option_id and clean_option_id in opt_ids:
        return {"outcome": "selected", "optionId": clean_option_id}
    if clean_outcome and clean_outcome in opt_ids:
        return {"outcome": "selected", "optionId": clean_outcome}

    if lower_outcome in ("cancel", "cancelled", "canceled"):
        return {"outcome": "cancelled"}

    if lower_outcome in ("reject", "reject_once", "reject_always", "deny", "denied"):
        for opt in options:
            if opt.get("kind") == lower_outcome:
                return {"outcome": "selected", "optionId": opt["optionId"]}
        for opt in options:
            if str(opt.get("kind") or "").startswith("reject"):
                return {"outcome": "selected", "optionId": opt["optionId"]}
        return {"outcome": "cancelled"}

    if lower_outcome in ("allow", "allow_once", "allow_always", "approve", "approved", "selected"):
        for opt in options:
            if opt.get("kind") == lower_outcome:
                return {"outcome": "selected", "optionId": opt["optionId"]}
        for opt in options:
            if str(opt.get("kind") or "").startswith("allow"):
                return {"outcome": "selected", "optionId": opt["optionId"]}
        if options:
            return {"outcome": "selected", "optionId": options[0]["optionId"]}
        return {"outcome": "selected", "optionId": "allow_once"}

    return {"outcome": "cancelled"}


async def terminate_process_tree(
    proc: asyncio.subprocess.Process | None,
    *,
    grace_s: float = 0.5,
) -> None:
    """Terminate and reap a child subprocess (and its POSIX process group) without orphans."""
    if proc is None:
        return
    if proc.returncode is not None:
        return

    if proc.stdin is not None and not proc.stdin.is_closing():
        with contextlib.suppress(Exception):
            proc.stdin.close()

    def _signal_group(sig: int) -> None:
        if os.name == "posix" and proc.pid:
            try:
                os.killpg(proc.pid, sig)
                return
            except ProcessLookupError:
                return
            except OSError:
                pass
        with contextlib.suppress(ProcessLookupError):
            if sig == signal.SIGTERM:
                proc.terminate()
            else:
                proc.kill()

    _signal_group(signal.SIGTERM)
    try:
        await asyncio.wait_for(proc.wait(), timeout=max(0.05, grace_s))
        return
    except _TIMEOUT_ERRORS:
        pass

    _signal_group(signal.SIGKILL)
    with contextlib.suppress(*_TIMEOUT_ERRORS, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), timeout=max(0.1, grace_s))


# Module-level type aliases evaluate at runtime; use Optional for macOS system python3 (3.9).
UpdateCallback = Callable[[dict[str, Any]], Optional[Awaitable[None]]]  # noqa: UP045
PermissionCallback = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


class AcpClient:
    """Bidirectional newline-delimited JSON-RPC 2.0 ACP client over stdio."""

    def __init__(
        self,
        argv: list[str],
        *,
        cwd: str,
        env: dict[str, str] | None = None,
        on_event: UpdateCallback | None = None,
        on_permission_request: PermissionCallback | None = None,
    ) -> None:
        if not argv:
            raise ValueError("AcpClient requires a non-empty command argv")
        self._argv = list(argv)
        self._cwd = cwd
        self._env = env
        self._on_event = on_event
        self._on_permission_request = on_permission_request

        self._proc: asyncio.subprocess.Process | None = None
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._permission_tasks: set[asyncio.Task[None]] = set()
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._req_seq = 0
        self._perm_seq = 0
        self._stderr_lines: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._closed = False

        self.session_id: str | None = None
        self.server_capabilities: dict[str, Any] = {}

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_lines)

    def is_alive(self) -> bool:
        return not self._closed and self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if self.is_alive():
            return
        self._closed = False
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv,
                cwd=self._cwd,
                env=self._env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=_STREAM_LIMIT_BYTES,
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            raise AcpError(f"Failed to launch ACP command {self._argv[0]!r}: {exc}") from exc
        self._reader_task = asyncio.create_task(self._reader_loop(self._proc))
        self._stderr_task = asyncio.create_task(self._stderr_loop(self._proc))

    async def initialize(self, *, timeout_s: float = 15.0) -> dict[str, Any]:
        if not self.is_alive():
            await self.start()
        result = await self._call(
            "initialize",
            {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": dict(CLIENT_INFO),
            },
            timeout_s=timeout_s,
        )
        if isinstance(result, dict):
            self.server_capabilities = result
            return result
        return {}

    async def new_session(
        self,
        cwd: str | None = None,
        *,
        mcp_servers: list[dict[str, Any]] | None = None,
        timeout_s: float = 15.0,
    ) -> str:
        target_cwd = cwd or self._cwd
        result = await self._call(
            "session/new",
            {"cwd": target_cwd, "mcpServers": list(mcp_servers or [])},
            timeout_s=timeout_s,
        )
        if not isinstance(result, dict):
            raise AcpError(f"ACP session/new returned invalid result: {result!r}")
        sid = str(result.get("sessionId") or result.get("session_id") or "").strip()
        if not sid:
            raise AcpError("ACP session/new did not return a sessionId")
        self.session_id = sid
        return sid

    async def prompt(
        self,
        text: str,
        *,
        session_id: str | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        sid = session_id or self.session_id
        if not sid:
            raise AcpError("ACP session has not been created yet")
        result = await self._call(
            "session/prompt",
            {
                "sessionId": sid,
                "prompt": [{"type": "text", "text": text}],
            },
            timeout_s=timeout_s,
        )
        return result if isinstance(result, dict) else {"result": result}

    async def cancel(self, *, session_id: str | None = None) -> None:
        sid = session_id or self.session_id
        if not sid or not self.is_alive():
            return
        with contextlib.suppress(Exception):
            await self._write_json(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": sid},
                }
            )

    async def close(self, *, grace_s: float = 0.4) -> None:
        self._closed = True
        proc, self._proc = self._proc, None
        reader, self._reader_task = self._reader_task, None
        stderr_t, self._stderr_task = self._stderr_task, None

        for ptask in list(self._permission_tasks):
            ptask.cancel()
        if self._permission_tasks:
            await asyncio.gather(*tuple(self._permission_tasks), return_exceptions=True)
            self._permission_tasks.clear()

        if proc is not None:
            if proc.returncode is None and proc.stdin is not None and not proc.stdin.is_closing():
                with contextlib.suppress(Exception):
                    proc.stdin.close()
                with contextlib.suppress(*_TIMEOUT_ERRORS):
                    await asyncio.wait_for(proc.wait(), timeout=min(0.2, grace_s))
            await terminate_process_tree(proc, grace_s=grace_s)

        for task in (reader, stderr_t):
            if task is not None and not task.done():
                task.cancel()
        tasks = [t for t in (reader, stderr_t) if t is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._fail_pending(AcpError("ACP client closed"))

    async def _write_json(self, payload: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.stdin.is_closing():
            raise AcpError("ACP server stdin is closed")
        raw = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
        async with self._write_lock:
            if proc.stdin.is_closing():
                raise AcpError("ACP server stdin is closed")
            proc.stdin.write(raw)
            await proc.stdin.drain()

    async def _call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_s: float | None,
    ) -> Any:
        loop = asyncio.get_running_loop()
        self._req_seq += 1
        req_id = self._req_seq
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        try:
            await self._write_json(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            )
            if timeout_s is None:
                return await fut
            return await asyncio.wait_for(fut, timeout=timeout_s)
        finally:
            self._pending.pop(req_id, None)

    async def _emit_event(self, event: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        res = self._on_event(event)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

    async def _handle_permission_rpc(
        self, rpc_id: Any, params: dict[str, Any]
    ) -> None:
        self._perm_seq += 1
        req_key = f"perm-{self._perm_seq}"
        card = parse_permission_request(req_key, params)
        try:
            if self._on_permission_request is None:
                outcome: dict[str, Any] = {"outcome": "cancelled"}
            else:
                outcome = await self._on_permission_request(card)
        except asyncio.CancelledError:
            if not self._closed:
                with contextlib.suppress(Exception, *_TIMEOUT_ERRORS):
                    await asyncio.wait_for(
                        self._write_json(
                            {
                                "jsonrpc": "2.0",
                                "id": rpc_id,
                                "result": {"outcome": {"outcome": "cancelled"}},
                            }
                        ),
                        timeout=0.1,
                    )
            raise
        except (AcpError, RuntimeError, ValueError, KeyError, TypeError, OSError):
            outcome = {"outcome": "cancelled"}

        with contextlib.suppress(Exception):
            await self._write_json(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {"outcome": outcome},
                }
            )

    async def _handle_server_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        if isinstance(method, str):
            params = msg.get("params")
            clean_params = params if isinstance(params, dict) else {}
            if method == "session/update":
                for evt in parse_acp_session_update(clean_params):
                    await self._emit_event(evt)
                return
            if method == "session/request_permission" and "id" in msg:
                task = asyncio.create_task(
                    self._handle_permission_rpc(msg["id"], clean_params)
                )
                self._permission_tasks.add(task)
                task.add_done_callback(self._permission_tasks.discard)
                return
            if "id" in msg:
                with contextlib.suppress(Exception):
                    await self._write_json(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {
                                "code": -32601,
                                "message": f"Unsupported client method: {method}",
                            },
                        }
                    )
            return

        req_id = msg.get("id")
        if not isinstance(req_id, int):
            return
        fut = self._pending.get(req_id)
        if fut is None or fut.done():
            return
        if "error" in msg and msg["error"] is not None:
            err = msg["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            fut.set_exception(AcpError(f"ACP RPC error: {detail}"))
        else:
            fut.set_result(msg.get("result"))

    async def _reader_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                try:
                    raw_line = await proc.stdout.readline()
                except ValueError:
                    # Skip an unusually long non-protocol stdout line rather than crashing.
                    continue
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    await self._handle_server_message(msg)
        finally:
            tail = self.stderr_tail
            detail = f" ({tail[:240]})" if tail else ""
            self._fail_pending(AcpError(f"ACP server exited unexpectedly{detail}"))

    async def _stderr_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while raw_line := await proc.stderr.readline():
                line = raw_line.decode("utf-8", errors="replace").strip()
                if line:
                    self._stderr_lines.append(line[:400])
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError):
            return

    def _fail_pending(self, exc: Exception) -> None:
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
