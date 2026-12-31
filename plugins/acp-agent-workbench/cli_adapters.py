"""Harness auto-detection and streaming NDJSON adapters for coding-agent CLIs.

Supports native CLI streaming for Claude Code (`claude`), Codex CLI (`codex`),
and Gemini CLI (`gemini`), plus ACP routing for OpenCode (`opencode acp`) and
user-configured custom ACP servers (`custom_acp`). Stdlib only.
"""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
from collections import deque
from pathlib import Path
from typing import Any, Union

from acp_client import extract_text_content, normalize_tool_status, summarize_args
from proc_io import (
    MAX_STDERR_LINES,
    EventCallback,
    drain_stderr,
    emit_event,
    iter_ndjson_lines,
    spawn_subprocess,
    terminate_process_tree,
)

HARNESS_ORDER: tuple[str, ...] = ("claude", "codex", "gemini", "opencode", "custom_acp")
AUTO_HARNESS_PRIORITY: tuple[str, ...] = ("custom_acp", "opencode", "claude", "codex", "gemini")
ACP_HARNESSES: frozenset[str] = frozenset({"opencode", "custom_acp"})
RESUMABLE_CLI_HARNESSES: frozenset[str] = frozenset({"claude", "codex"})
_SAFE_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

HARNESS_SPECS: dict[str, dict[str, str]] = {
    "claude": {
        "id": "claude",
        "label": "Claude Code",
        "protocol": "stream-json",
        "binary": "claude",
    },
    "codex": {"id": "codex", "label": "Codex CLI", "protocol": "jsonl", "binary": "codex"},
    "gemini": {
        "id": "gemini",
        "label": "Gemini CLI",
        "protocol": "stream-json",
        "binary": "gemini",
    },
    "opencode": {"id": "opencode", "label": "OpenCode", "protocol": "acp", "binary": "opencode"},
    "custom_acp": {"id": "custom_acp", "label": "Custom ACP", "protocol": "acp", "binary": ""},
}


def effective_custom_acp_command(custom_acp_command: str = "") -> str:
    """Return the configured custom ACP command or `HERLIVE_ACP_MOCK_CMD` env fallback."""
    return str(custom_acp_command or "").strip() or str(
        os.environ.get("HERLIVE_ACP_MOCK_CMD") or ""
    ).strip()


def _resolve_executable(token: str, *, path: str | None = None) -> str | None:
    clean = token.strip()
    if not clean:
        return None
    expanded = os.path.expanduser(clean)
    if os.path.sep in expanded or (os.path.altsep and os.path.altsep in expanded):
        candidate = Path(expanded)
        return str(candidate) if (candidate.is_file() and os.access(candidate, os.X_OK)) else None
    return shutil.which(clean, path=path)


def _harness_entry(
    spec: dict[str, str], *, available: bool, command: str, detail: str
) -> dict[str, Any]:
    return {
        "id": spec["id"],
        "label": spec["label"],
        "protocol": spec["protocol"],
        "available": available,
        "command": command,
        "detail": detail,
    }


def detect_harnesses(
    custom_acp_command: str = "",
    *,
    path: str | None = None,
) -> list[dict[str, Any]]:
    """Detect installed coding-agent CLIs and custom ACP command availability."""
    results: list[dict[str, Any]] = []
    custom_cmd = effective_custom_acp_command(custom_acp_command)

    for harness_id in HARNESS_ORDER:
        spec = HARNESS_SPECS[harness_id]
        if harness_id == "custom_acp":
            if not custom_cmd:
                results.append(
                    _harness_entry(
                        spec,
                        available=False,
                        command="",
                        detail="Set custom_acp_command in plugin settings",
                    )
                )
                continue
            try:
                argv = shlex.split(custom_cmd)
            except ValueError as exc:
                results.append(
                    _harness_entry(
                        spec,
                        available=False,
                        command=custom_cmd,
                        detail=f"Invalid command syntax: {exc}",
                    )
                )
                continue
            resolved = _resolve_executable(argv[0], path=path) if argv else None
            results.append(
                _harness_entry(
                    spec,
                    available=bool(resolved),
                    command=custom_cmd,
                    detail=resolved or f"Executable not found: {argv[0] if argv else ''}",
                )
            )
            continue

        binary = spec["binary"]
        resolved = _resolve_executable(binary, path=path)
        results.append(
            _harness_entry(
                spec,
                available=bool(resolved),
                command="opencode acp" if harness_id == "opencode" else binary,
                detail=resolved or f"{binary} not found in PATH",
            )
        )
    return results


def harness_protocol(harness_id: str) -> str:
    spec = HARNESS_SPECS.get(harness_id)
    return spec["protocol"] if spec is not None else "acp"


def resolve_harness(
    requested: str | None,
    *,
    default_harness: str = "auto",
    harnesses: list[dict[str, Any]],
) -> tuple[str, str]:
    """Resolve an explicit or `auto` harness request to `(harness_id, protocol)`."""
    for raw in (requested, default_harness):
        clean = str(raw or "").strip().lower()
        if clean and clean != "auto" and clean in HARNESS_SPECS:
            return clean, harness_protocol(clean)

    avail_map = {item["id"]: bool(item.get("available")) for item in harnesses}
    for candidate in AUTO_HARNESS_PRIORITY:
        if avail_map.get(candidate):
            return candidate, harness_protocol(candidate)

    return "claude", harness_protocol("claude")


def normalize_session_id(raw: Any) -> str:
    """Return a validated upstream CLI session/thread ID or empty string if invalid."""
    if not isinstance(raw, str):
        return ""
    clean = raw.strip()
    if not clean or clean.startswith("-") or clean in (".", ".."):
        return ""
    return clean if _SAFE_SESSION_ID_RE.match(clean) else ""


def build_harness_argv(
    harness_id: str,
    prompt: str = "",
    *,
    custom_acp_command: str = "",
    resume_session_id: str | None = None,
    path: str | None = None,
) -> list[str]:
    """Build subprocess argv for an ACP or CLI coding-agent harness."""
    raw_resume = (resume_session_id or "").strip()
    resume_id = normalize_session_id(raw_resume)
    if raw_resume and not resume_id:
        raise ValueError(f"Invalid or unsafe resume_session_id: {raw_resume!r}")

    if harness_id == "custom_acp":
        cmd = effective_custom_acp_command(custom_acp_command)
        if not cmd:
            raise ValueError("Custom ACP command is not configured in plugin settings.")
        argv = shlex.split(cmd)
        if not argv:
            raise ValueError("Custom ACP command is empty.")
        resolved = _resolve_executable(argv[0], path=path)
        if not resolved:
            raise FileNotFoundError(f"Custom ACP executable not found: {argv[0]!r}")
        return [resolved, *argv[1:]]

    if harness_id not in HARNESS_SPECS:
        raise ValueError(f"Unsupported harness: {harness_id!r}")

    binary = HARNESS_SPECS[harness_id]["binary"]
    resolved = _resolve_executable(binary, path=path)
    if not resolved:
        raise FileNotFoundError(
            f"Harness '{harness_id}' ({binary}) is not installed or not in PATH."
        )

    if harness_id == "opencode":
        return [resolved, "acp"]
    if harness_id == "claude":
        prefix = [resolved, "--resume", resume_id] if resume_id else [resolved]
        return [
            *prefix,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
        ]
    if harness_id == "codex":
        if resume_id:
            return [
                resolved,
                "exec",
                "resume",
                "--json",
                "--skip-git-repo-check",
                resume_id,
                prompt,
            ]
        return [resolved, "exec", "--json", "--skip-git-repo-check", prompt]
    if harness_id == "gemini":
        return [resolved, "--output-format", "stream-json", "-p", prompt]
    raise ValueError(f"Unsupported harness: {harness_id!r}")


def _infer_tool_kind(tool_name: str) -> str:
    lower = tool_name.lower()
    for kind, tokens in (
        ("execute", ("bash", "shell", "exec", "command", "run", "terminal")),
        ("edit", ("edit", "write", "patch", "replace", "multi")),
        ("delete", ("delete", "remove", "rm")),
        ("search", ("grep", "glob", "search", "find", "list")),
        ("read", ("read", "cat", "view", "open", "inspect")),
        ("fetch", ("fetch", "web", "http", "url")),
    ):
        if any(tok in lower for tok in tokens):
            return kind
    return "other"


class _StreamParser:
    """Shared state and event builders for NDJSON coding-agent CLI stream parsers."""

    _id_prefix: str = "cli-tc"

    def __init__(self) -> None:
        self._seq = 0
        self._emitted_session_id = ""

    def _next_id(self) -> str:
        self._seq += 1
        return f"{self._id_prefix}-{self._seq}"

    def _session_events(self, obj: dict[str, Any], *keys: str) -> list[dict[str, Any]]:
        for key in keys:
            sid = normalize_session_id(obj.get(key))
            if sid:
                if sid != self._emitted_session_id:
                    self._emitted_session_id = sid
                    return [{"kind": "session_id", "session_id": sid}]
                break
        return []

    def _tool_call(
        self,
        *,
        call_id: Any = "",
        title: str,
        kind: str | None = None,
        status: str = "in_progress",
        raw_input: Any = None,
        args_summary: str | None = None,
        output: str = "",
        diff: str = "",
        event_kind: str = "tool_call",
    ) -> dict[str, Any]:
        return {
            "kind": event_kind,
            "tool_call": {
                "id": str(call_id or self._next_id()),
                "title": title,
                "kind": kind if kind is not None else _infer_tool_kind(title),
                "status": status,
                "args_summary": (
                    args_summary if args_summary is not None else summarize_args(raw_input)
                ),
                "output": output,
                "diff": diff,
            },
        }

    def _tool_result(self, *, call_id: Any, is_err: bool, output: str) -> dict[str, Any]:
        return {
            "kind": "tool_call_update",
            "tool_call": {
                "id": str(call_id or ""),
                "status": "failed" if is_err else "completed",
                "output": output,
            },
        }

    def _error_event(self, obj: dict[str, Any], default: str) -> dict[str, Any]:
        err = obj.get("error")
        msg = (
            str(err.get("message") or err)
            if isinstance(err, dict)
            else str(obj.get("message") or err or default)
        )
        return {"kind": "error", "message": msg}


class ClaudeStreamParser(_StreamParser):
    """Stateful NDJSON parser for Claude Code `stream-json --verbose --include-partial-messages`."""

    _id_prefix = "claude-tc"

    def __init__(self) -> None:
        super().__init__()
        self._saw_text_delta = False
        self._saw_thought_delta = False

    def _claude_tool_use(self, block: dict[str, Any]) -> dict[str, Any]:
        name = str(block.get("name") or "Tool")
        return self._tool_call(
            call_id=block.get("id"),
            title=name,
            raw_input=block.get("input"),
        )

    def _claude_tool_result(self, block: dict[str, Any]) -> dict[str, Any]:
        return self._tool_result(
            call_id=block.get("tool_use_id") or block.get("id"),
            is_err=bool(block.get("is_error", False)),
            output=extract_text_content(block.get("content")),
        )

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events = self._session_events(obj, "session_id")
        etype = str(obj.get("type") or "")

        if etype == "stream_event" and isinstance(obj.get("event"), dict):
            events.extend(self.feed(obj["event"]))
            return events

        if etype == "message_start":
            self._saw_text_delta = False
            self._saw_thought_delta = False
            return events

        if etype == "content_block_delta":
            delta = obj.get("delta") if isinstance(obj.get("delta"), dict) else {}
            dtype = str(delta.get("type") or "")
            if dtype == "thinking_delta" or (not dtype and "thinking" in delta):
                chunk = str(delta.get("thinking") or delta.get("text") or "")
                if chunk:
                    self._saw_thought_delta = True
                    events.append({"kind": "thought_chunk", "text": chunk})
            elif dtype == "text_delta" or (not dtype and "text" in delta):
                chunk = str(delta.get("text") or "")
                if chunk:
                    self._saw_text_delta = True
                    events.append({"kind": "message_chunk", "text": chunk})
            return events

        if etype == "content_block_start":
            block = obj.get("content_block")
            if isinstance(block, dict) and block.get("type") == "tool_use":
                events.append(self._claude_tool_use(block))
            return events

        if etype == "tool_use":
            events.append(self._claude_tool_use(obj))
            return events

        if etype == "tool_result":
            events.append(self._claude_tool_result(obj))
            return events

        if etype == "assistant":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            blocks = message.get("content")
            had_text = False
            had_thinking = False
            if isinstance(blocks, str) and blocks:
                had_text = True
                if not self._saw_text_delta:
                    events.append({"kind": "message_chunk", "text": blocks})
            elif isinstance(blocks, list):
                for block in blocks:
                    if not isinstance(block, dict):
                        continue
                    btype = str(block.get("type") or "")
                    if btype == "thinking":
                        had_thinking = True
                        if not self._saw_thought_delta:
                            thought = str(block.get("thinking") or block.get("text") or "")
                            if thought:
                                events.append({"kind": "thought_chunk", "text": thought})
                    elif btype == "text":
                        had_text = True
                        if not self._saw_text_delta:
                            text = str(block.get("text") or "")
                            if text:
                                events.append({"kind": "message_chunk", "text": text})
                    elif btype == "tool_use":
                        events.append(self._claude_tool_use(block))
            # Reset only the streamed delta flags whose finalized blocks arrived so per-block
            # assistant snapshots under `--include-partial-messages` never duplicate text.
            if had_text:
                self._saw_text_delta = False
            if had_thinking:
                self._saw_thought_delta = False
            return events

        if etype == "user":
            message = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            blocks = message.get("content")
            if isinstance(blocks, list):
                for block in blocks:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        events.append(self._claude_tool_result(block))
            self._saw_text_delta = False
            self._saw_thought_delta = False
            return events

        if etype == "result":
            is_err = bool(obj.get("is_error", False)) or str(obj.get("subtype") or "") == "error"
            result_text = extract_text_content(obj.get("result") or obj.get("error"))
            events.append({"kind": "result", "text": result_text, "is_error": is_err})
            return events

        if etype == "error":
            events.append(self._error_event(obj, "Claude CLI error"))
        return events


class CodexStreamParser(_StreamParser):
    """Stateful JSONL parser for `codex exec --json --skip-git-repo-check <prompt>`."""

    _id_prefix = "codex-item"

    def __init__(self) -> None:
        super().__init__()
        self._seen_text_by_item: dict[str, str] = {}

    def _delta_for_item(self, item_id: str, full_text: str) -> str:
        prev = self._seen_text_by_item.get(item_id, "")
        if not full_text or full_text == prev:
            return ""
        self._seen_text_by_item[item_id] = full_text
        return full_text[len(prev) :] if (prev and full_text.startswith(prev)) else full_text

    def _parse_item(self, phase: str, item: dict[str, Any]) -> list[dict[str, Any]]:
        itype = str(item.get("type") or "")
        item_id = str(item.get("id") or self._next_id())
        event_kind = "tool_call" if phase == "started" else "tool_call_update"

        if itype == "reasoning":
            text = extract_text_content(item.get("text") or item.get("summary"))
            delta = self._delta_for_item(f"r:{item_id}", text)
            return [{"kind": "thought_chunk", "text": delta}] if delta else []

        if itype == "agent_message":
            text = extract_text_content(item.get("text") or item.get("content"))
            delta = self._delta_for_item(f"m:{item_id}", text)
            return [{"kind": "message_chunk", "text": delta}] if delta else []

        if itype == "command_execution":
            cmd = str(item.get("command") or "Run command")
            exit_code = item.get("exit_code")
            raw_status = item.get("status")
            if raw_status is None:
                raw_status = "in_progress" if phase == "started" else "completed"
            status = normalize_tool_status(raw_status, default="in_progress")
            if status == "completed" and isinstance(exit_code, int) and exit_code != 0:
                status = "failed"
            output = str(item.get("aggregated_output") or item.get("output") or "")
            payload: dict[str, Any] = {
                "id": item_id,
                "title": cmd[:140],
                "kind": "execute",
                "status": status,
                "args_summary": cmd[:400],
            }
            if output:
                payload["output"] = output
            if event_kind == "tool_call":
                payload.setdefault("output", "")
                payload.setdefault("diff", "")
            return [{"kind": event_kind, "tool_call": payload}]

        if itype == "file_change":
            changes = item.get("changes") if isinstance(item.get("changes"), list) else []
            paths: list[str] = []
            diff_chunks: list[str] = []
            for ch in changes:
                if not isinstance(ch, dict):
                    continue
                if path := str(ch.get("path") or ""):
                    paths.append(f"{str(ch.get('kind') or 'update')} {path}")
                if isinstance(ch.get("diff"), str) and ch["diff"].strip():
                    diff_chunks.append(ch["diff"])
            title = f"Edit {', '.join(paths[:3])}" if paths else "File change"
            raw_status = item.get("status") or (
                "in_progress" if phase == "started" else "completed"
            )
            return [
                self._tool_call(
                    call_id=item_id,
                    title=title[:140],
                    kind="edit",
                    status=normalize_tool_status(raw_status, default="completed"),
                    args_summary="; ".join(paths)[:400],
                    output="\n".join(paths),
                    diff="\n".join(diff_chunks),
                    event_kind=event_kind,
                )
            ]

        if itype == "todo_list" and isinstance(item.get("items"), list):
            entries = [
                {
                    "content": text,
                    "status": "completed" if entry.get("completed") else "pending",
                    "priority": "medium",
                }
                for entry in item["items"]
                if isinstance(entry, dict)
                and (text := str(entry.get("text") or entry.get("content") or "").strip())
            ]
            return [{"kind": "plan", "entries": entries}]

        if itype in ("mcp_tool_call", "tool_call", "web_search"):
            name = str(item.get("tool") or item.get("name") or itype)
            raw_status = item.get("status") or (
                "in_progress" if phase == "started" else "completed"
            )
            return [
                self._tool_call(
                    call_id=item_id,
                    title=name[:140],
                    status=normalize_tool_status(raw_status, default="in_progress"),
                    raw_input=item.get("arguments") or item.get("query"),
                    output=extract_text_content(item.get("result") or item.get("output")),
                    event_kind=event_kind,
                )
            ]

        return []

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events = self._session_events(obj, "thread_id", "session_id", "conversation_id")
        etype = str(obj.get("type") or "")

        if etype in ("item.started", "item.updated", "item.completed"):
            if isinstance(item := obj.get("item"), dict):
                events.extend(self._parse_item(etype.split(".", 1)[1], item))
            return events

        if etype in ("agent_message", "reasoning", "command_execution", "file_change"):
            phase = "started" if str(obj.get("status") or "") == "in_progress" else "completed"
            events.extend(self._parse_item(phase, obj))
            return events

        if etype == "turn.completed":
            events.append({"kind": "result", "text": "", "is_error": False})
        elif etype in ("turn.failed", "error"):
            events.append(self._error_event(obj, "Codex execution failed"))
        return events


class GeminiStreamParser(_StreamParser):
    """Stateful stream-json parser for `gemini --output-format stream-json -p <prompt>`."""

    _id_prefix = "gemini-tc"

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events = self._session_events(obj, "session_id")
        etype = str(obj.get("type") or "")

        if etype == "message":
            if str(obj.get("role") or "assistant").lower() != "user":
                if text := extract_text_content(obj.get("content") or obj.get("text")):
                    events.append({"kind": "message_chunk", "text": text})
            return events

        if etype in ("thought", "thinking"):
            if text := extract_text_content(obj.get("content") or obj.get("text")):
                events.append({"kind": "thought_chunk", "text": text})
            return events

        if etype == "tool_use":
            name = str(obj.get("tool_name") or obj.get("name") or "Tool")
            raw_args = obj.get("parameters")
            if raw_args is None:
                raw_args = obj.get("args") or obj.get("input")
            events.append(
                self._tool_call(
                    call_id=obj.get("tool_id") or obj.get("id"),
                    title=name,
                    raw_input=raw_args,
                )
            )
            return events

        if etype == "tool_result":
            raw_status = str(obj.get("status") or "success").lower()
            is_err = raw_status in ("error", "failed") or bool(obj.get("error"))
            output = extract_text_content(
                obj.get("output") or obj.get("content") or obj.get("result") or obj.get("error")
            )
            events.append(
                self._tool_result(
                    call_id=obj.get("tool_id") or obj.get("id"),
                    is_err=is_err,
                    output=output,
                )
            )
            return events

        if etype == "result":
            raw_status = str(obj.get("status") or "success").lower()
            is_err = raw_status in ("error", "failed") or bool(obj.get("error"))
            text = extract_text_content(
                obj.get("response") or obj.get("result") or obj.get("text") or obj.get("error")
            )
            events.append({"kind": "result", "text": text, "is_error": is_err})
        elif etype == "error":
            events.append(self._error_event(obj, "Gemini CLI error"))
        return events


# Module-level type alias evaluates at runtime; keep Union for macOS system python3 (3.9).
StreamParser = Union[ClaudeStreamParser, CodexStreamParser, GeminiStreamParser]  # noqa: UP007


def create_stream_parser(harness_id: str) -> StreamParser:
    parsers: dict[str, type[StreamParser]] = {
        "claude": ClaudeStreamParser,
        "codex": CodexStreamParser,
        "gemini": GeminiStreamParser,
    }
    cls = parsers.get(harness_id)
    if cls is None:
        raise ValueError(f"No CLI NDJSON stream parser for harness: {harness_id!r}")
    return cls()


def parse_claude_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return ClaudeStreamParser().feed(obj)


def parse_codex_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return CodexStreamParser().feed(obj)


def parse_gemini_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return GeminiStreamParser().feed(obj)


class CliStreamRunner:
    """Subprocess streaming runner for NDJSON coding-agent CLIs with clean reaping."""

    def __init__(
        self,
        harness_id: str,
        argv: list[str],
        *,
        cwd: str,
        env: dict[str, str] | None = None,
        on_event: EventCallback | None = None,
    ) -> None:
        self._argv = list(argv)
        self._cwd = cwd
        self._env = env
        self._on_event = on_event
        self._parser = create_stream_parser(harness_id)
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_lines: deque[str] = deque(maxlen=MAX_STDERR_LINES)
        self._cancelled = False

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_lines)

    async def run(self) -> int:
        self._proc = await spawn_subprocess(
            self._argv, cwd=self._cwd, env=self._env, stdin=asyncio.subprocess.DEVNULL
        )
        assert self._proc.stdout is not None and self._proc.stderr is not None
        stderr_task = asyncio.create_task(drain_stderr(self._proc.stderr, self._stderr_lines))
        saw_json = False
        try:
            async for decoded, text in iter_ndjson_lines(self._proc.stdout):
                if decoded is None:
                    if not saw_json:
                        await emit_event(
                            self._on_event, {"kind": "message_chunk", "text": f"{text}\n"}
                        )
                    continue
                saw_json = True
                for evt in self._parser.feed(decoded):
                    await emit_event(self._on_event, evt)
            return await self._proc.wait()
        except asyncio.CancelledError:
            self._cancelled = True
            await terminate_process_tree(self._proc, grace_s=0.3)
            raise
        finally:
            if self._proc is not None and self._proc.returncode is None:
                await terminate_process_tree(self._proc, grace_s=0.3)
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)

    async def cancel(self, *, grace_s: float = 0.3) -> None:
        self._cancelled = True
        await terminate_process_tree(self._proc, grace_s=grace_s)
