"""Harness auto-detection and streaming NDJSON adapters for coding-agent CLIs.

Supports native CLI streaming for Claude Code (`claude`), Codex CLI (`codex`),
and Gemini CLI (`gemini`), plus ACP routing for OpenCode (`opencode acp`) and
user-configured custom ACP servers (`custom_acp`). Stdlib only.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import shutil
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Optional, Union

from acp_client import (
    extract_text_content,
    normalize_tool_status,
    summarize_args,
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
    "codex": {
        "id": "codex",
        "label": "Codex CLI",
        "protocol": "jsonl",
        "binary": "codex",
    },
    "gemini": {
        "id": "gemini",
        "label": "Gemini CLI",
        "protocol": "stream-json",
        "binary": "gemini",
    },
    "opencode": {
        "id": "opencode",
        "label": "OpenCode",
        "protocol": "acp",
        "binary": "opencode",
    },
    "custom_acp": {
        "id": "custom_acp",
        "label": "Custom ACP",
        "protocol": "acp",
        "binary": "",
    },
}

_STREAM_LIMIT_BYTES = 4 * 1024 * 1024
_MAX_STDERR_LINES = 24


def effective_custom_acp_command(custom_acp_command: str = "") -> str:
    """Return the configured custom ACP command or `HERLIVE_ACP_MOCK_CMD` env fallback."""
    clean = str(custom_acp_command or "").strip()
    if clean:
        return clean
    return str(os.environ.get("HERLIVE_ACP_MOCK_CMD") or "").strip()


def _resolve_executable(token: str, *, path: str | None = None) -> str | None:
    clean = token.strip()
    if not clean:
        return None
    expanded = os.path.expanduser(clean)
    if os.path.sep in expanded or (os.path.altsep and os.path.altsep in expanded):
        candidate = Path(expanded)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return None
    return shutil.which(clean, path=path)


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
                    {
                        "id": "custom_acp",
                        "label": spec["label"],
                        "protocol": spec["protocol"],
                        "available": False,
                        "command": "",
                        "detail": "Set custom_acp_command in plugin settings",
                    }
                )
                continue
            try:
                argv = shlex.split(custom_cmd)
            except ValueError as exc:
                results.append(
                    {
                        "id": "custom_acp",
                        "label": spec["label"],
                        "protocol": spec["protocol"],
                        "available": False,
                        "command": custom_cmd,
                        "detail": f"Invalid command syntax: {exc}",
                    }
                )
                continue
            resolved = _resolve_executable(argv[0], path=path) if argv else None
            results.append(
                {
                    "id": "custom_acp",
                    "label": spec["label"],
                    "protocol": spec["protocol"],
                    "available": bool(resolved),
                    "command": custom_cmd,
                    "detail": resolved or f"Executable not found: {argv[0] if argv else ''}",
                }
            )
            continue

        binary = spec["binary"]
        resolved = _resolve_executable(binary, path=path)
        results.append(
            {
                "id": harness_id,
                "label": spec["label"],
                "protocol": spec["protocol"],
                "available": bool(resolved),
                "command": "opencode acp" if harness_id == "opencode" else binary,
                "detail": resolved or f"{binary} not found in PATH",
            }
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
    req = str(requested or "").strip().lower()
    if req and req != "auto" and req in HARNESS_SPECS:
        return req, harness_protocol(req)

    default_clean = str(default_harness or "auto").strip().lower()
    if default_clean and default_clean != "auto" and default_clean in HARNESS_SPECS:
        return default_clean, harness_protocol(default_clean)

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
    if not _SAFE_SESSION_ID_RE.match(clean):
        return ""
    return clean


def _extract_session_id(obj: dict[str, Any], *keys: str) -> str:
    for key in keys:
        sid = normalize_session_id(obj.get(key))
        if sid:
            return sid
    return ""


def build_harness_argv(
    harness_id: str,
    prompt: str = "",
    *,
    custom_acp_command: str = "",
    resume_session_id: str | None = None,
    path: str | None = None,
) -> list[str]:
    """Build subprocess argv for an ACP or CLI coding-agent harness."""
    resume_id = (resume_session_id or "").strip()
    if resume_id and (
        resume_id.startswith("-")
        or resume_id in (".", "..")
        or not _SAFE_SESSION_ID_RE.match(resume_id)
    ):
        raise ValueError(f"Invalid or unsafe resume_session_id: {resume_id!r}")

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
        if resume_id:
            return [
                resolved,
                "--resume",
                resume_id,
                "-p",
                prompt,
                "--output-format",
                "stream-json",
                "--verbose",
                "--include-partial-messages",
            ]
        return [
            resolved,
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
    if any(tok in lower for tok in ("bash", "shell", "exec", "command", "run", "terminal")):
        return "execute"
    if any(tok in lower for tok in ("edit", "write", "patch", "replace", "multi")):
        return "edit"
    if any(tok in lower for tok in ("delete", "remove", "rm")):
        return "delete"
    if any(tok in lower for tok in ("grep", "glob", "search", "find", "list")):
        return "search"
    if any(tok in lower for tok in ("read", "cat", "view", "open", "inspect")):
        return "read"
    if any(tok in lower for tok in ("fetch", "web", "http", "url")):
        return "fetch"
    return "other"


class ClaudeStreamParser:
    """Stateful NDJSON parser for Claude Code `stream-json --verbose --include-partial-messages`."""

    def __init__(self) -> None:
        self._saw_text_delta = False
        self._saw_thought_delta = False
        self._seq = 0
        self._emitted_session_id = ""

    def _next_id(self) -> str:
        self._seq += 1
        return f"claude-tc-{self._seq}"

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        sid = _extract_session_id(obj, "session_id")
        if sid and sid != self._emitted_session_id:
            self._emitted_session_id = sid
            events.append({"kind": "session_id", "session_id": sid})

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
                name = str(block.get("name") or "Tool")
                events.append(
                    {
                        "kind": "tool_call",
                        "tool_call": {
                            "id": str(block.get("id") or self._next_id()),
                            "title": name,
                            "kind": _infer_tool_kind(name),
                            "status": "in_progress",
                            "args_summary": summarize_args(block.get("input")),
                            "output": "",
                            "diff": "",
                        },
                    }
                )
            return events

        if etype == "tool_use":
            name = str(obj.get("name") or "Tool")
            events.append(
                {
                    "kind": "tool_call",
                    "tool_call": {
                        "id": str(obj.get("id") or self._next_id()),
                        "title": name,
                        "kind": _infer_tool_kind(name),
                        "status": "in_progress",
                        "args_summary": summarize_args(obj.get("input")),
                        "output": "",
                        "diff": "",
                    },
                }
            )
            return events

        if etype == "tool_result":
            is_err = bool(obj.get("is_error", False))
            events.append(
                {
                    "kind": "tool_call_update",
                    "tool_call": {
                        "id": str(obj.get("tool_use_id") or obj.get("id") or ""),
                        "status": "failed" if is_err else "completed",
                        "output": extract_text_content(obj.get("content")),
                    },
                }
            )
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
                        name = str(block.get("name") or "Tool")
                        events.append(
                            {
                                "kind": "tool_call",
                                "tool_call": {
                                    "id": str(block.get("id") or self._next_id()),
                                    "title": name,
                                    "kind": _infer_tool_kind(name),
                                    "status": "in_progress",
                                    "args_summary": summarize_args(block.get("input")),
                                    "output": "",
                                    "diff": "",
                                },
                            }
                        )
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
                        is_err = bool(block.get("is_error", False))
                        events.append(
                            {
                                "kind": "tool_call_update",
                                "tool_call": {
                                    "id": str(block.get("tool_use_id") or block.get("id") or ""),
                                    "status": "failed" if is_err else "completed",
                                    "output": extract_text_content(block.get("content")),
                                },
                            }
                        )
            self._saw_text_delta = False
            self._saw_thought_delta = False
            return events

        if etype == "result":
            is_err = bool(obj.get("is_error", False)) or str(obj.get("subtype") or "") == "error"
            result_text = extract_text_content(obj.get("result") or obj.get("error"))
            events.append({"kind": "result", "text": result_text, "is_error": is_err})
            return events

        if etype == "error":
            err = obj.get("error")
            msg = (
                str(err.get("message") or err)
                if isinstance(err, dict)
                else str(obj.get("message") or err or "Claude CLI error")
            )
            events.append({"kind": "error", "message": msg})
        return events


class CodexStreamParser:
    """Stateful JSONL parser for `codex exec --json --skip-git-repo-check <prompt>`."""

    def __init__(self) -> None:
        self._seq = 0
        self._seen_text_by_item: dict[str, str] = {}
        self._emitted_session_id = ""

    def _next_id(self) -> str:
        self._seq += 1
        return f"codex-item-{self._seq}"

    def _delta_for_item(self, item_id: str, full_text: str) -> str:
        prev = self._seen_text_by_item.get(item_id, "")
        if not full_text or full_text == prev:
            return ""
        self._seen_text_by_item[item_id] = full_text
        if prev and full_text.startswith(prev):
            return full_text[len(prev) :]
        return full_text

    def _parse_item(self, phase: str, item: dict[str, Any]) -> list[dict[str, Any]]:
        itype = str(item.get("type") or "")
        item_id = str(item.get("id") or self._next_id())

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
            event_kind = "tool_call" if phase == "started" else "tool_call_update"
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
                path = str(ch.get("path") or "")
                ckind = str(ch.get("kind") or "update")
                if path:
                    paths.append(f"{ckind} {path}")
                if isinstance(ch.get("diff"), str) and ch["diff"].strip():
                    diff_chunks.append(ch["diff"])
            title = f"Edit {', '.join(paths[:3])}" if paths else "File change"
            raw_status = item.get("status") or (
                "in_progress" if phase == "started" else "completed"
            )
            status = normalize_tool_status(raw_status, default="completed")
            event_kind = "tool_call" if phase == "started" else "tool_call_update"
            payload = {
                "id": item_id,
                "title": title[:140],
                "kind": "edit",
                "status": status,
                "args_summary": "; ".join(paths)[:400],
                "output": "\n".join(paths),
                "diff": "\n".join(diff_chunks),
            }
            return [{"kind": event_kind, "tool_call": payload}]

        if itype == "todo_list" and isinstance(item.get("items"), list):
            entries: list[dict[str, str]] = []
            for entry in item["items"]:
                if not isinstance(entry, dict):
                    continue
                text = str(entry.get("text") or entry.get("content") or "").strip()
                if not text:
                    continue
                done = bool(entry.get("completed", False))
                entries.append(
                    {
                        "content": text,
                        "status": "completed" if done else "pending",
                        "priority": "medium",
                    }
                )
            return [{"kind": "plan", "entries": entries}]

        if itype in ("mcp_tool_call", "tool_call", "web_search"):
            name = str(item.get("tool") or item.get("name") or itype)
            raw_status = item.get("status") or (
                "in_progress" if phase == "started" else "completed"
            )
            event_kind = "tool_call" if phase == "started" else "tool_call_update"
            return [
                {
                    "kind": event_kind,
                    "tool_call": {
                        "id": item_id,
                        "title": name[:140],
                        "kind": _infer_tool_kind(name),
                        "status": normalize_tool_status(raw_status, default="in_progress"),
                        "args_summary": summarize_args(item.get("arguments") or item.get("query")),
                        "output": extract_text_content(item.get("result") or item.get("output")),
                        "diff": "",
                    },
                }
            ]

        return []

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        sid = _extract_session_id(obj, "thread_id", "session_id", "conversation_id")
        if sid and sid != self._emitted_session_id:
            self._emitted_session_id = sid
            events.append({"kind": "session_id", "session_id": sid})

        etype = str(obj.get("type") or "")

        if etype in ("item.started", "item.updated", "item.completed"):
            item = obj.get("item")
            if isinstance(item, dict):
                phase = etype.split(".", 1)[1]
                events.extend(self._parse_item(phase, item))
            return events

        if etype in ("agent_message", "reasoning", "command_execution", "file_change"):
            phase = "started" if str(obj.get("status") or "") == "in_progress" else "completed"
            events.extend(self._parse_item(phase, obj))
            return events

        if etype == "turn.completed":
            events.append({"kind": "result", "text": "", "is_error": False})
            return events

        if etype in ("turn.failed", "error"):
            err = obj.get("error")
            msg = (
                str(err.get("message") or err)
                if isinstance(err, dict)
                else str(obj.get("message") or err or "Codex execution failed")
            )
            events.append({"kind": "error", "message": msg})
            return events

        return events


class GeminiStreamParser:
    """Stateful stream-json parser for `gemini --output-format stream-json -p <prompt>`."""

    def __init__(self) -> None:
        self._seq = 0
        self._emitted_session_id = ""

    def _next_id(self) -> str:
        self._seq += 1
        return f"gemini-tc-{self._seq}"

    def feed(self, obj: dict[str, Any]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        sid = _extract_session_id(obj, "session_id")
        if sid and sid != self._emitted_session_id:
            self._emitted_session_id = sid
            events.append({"kind": "session_id", "session_id": sid})

        etype = str(obj.get("type") or "")

        if etype == "message":
            role = str(obj.get("role") or "assistant").lower()
            if role == "user":
                return events
            text = extract_text_content(obj.get("content") or obj.get("text"))
            if text:
                events.append({"kind": "message_chunk", "text": text})
            return events

        if etype in ("thought", "thinking"):
            text = extract_text_content(obj.get("content") or obj.get("text"))
            if text:
                events.append({"kind": "thought_chunk", "text": text})
            return events

        if etype == "tool_use":
            name = str(obj.get("tool_name") or obj.get("name") or "Tool")
            call_id = str(obj.get("tool_id") or obj.get("id") or self._next_id())
            raw_args = obj.get("parameters")
            if raw_args is None:
                raw_args = obj.get("args") or obj.get("input")
            events.append(
                {
                    "kind": "tool_call",
                    "tool_call": {
                        "id": call_id,
                        "title": name,
                        "kind": _infer_tool_kind(name),
                        "status": "in_progress",
                        "args_summary": summarize_args(raw_args),
                        "output": "",
                        "diff": "",
                    },
                }
            )
            return events

        if etype == "tool_result":
            call_id = str(obj.get("tool_id") or obj.get("id") or "")
            raw_status = str(obj.get("status") or "success").lower()
            is_err = raw_status in ("error", "failed") or bool(obj.get("error"))
            output = extract_text_content(
                obj.get("output") or obj.get("content") or obj.get("result") or obj.get("error")
            )
            events.append(
                {
                    "kind": "tool_call_update",
                    "tool_call": {
                        "id": call_id,
                        "status": "failed" if is_err else "completed",
                        "output": output,
                    },
                }
            )
            return events

        if etype == "result":
            raw_status = str(obj.get("status") or "success").lower()
            is_err = raw_status in ("error", "failed") or bool(obj.get("error"))
            text = extract_text_content(
                obj.get("response") or obj.get("result") or obj.get("text") or obj.get("error")
            )
            events.append({"kind": "result", "text": text, "is_error": is_err})
            return events

        if etype == "error":
            err = obj.get("error")
            msg = (
                str(err.get("message") or err)
                if isinstance(err, dict)
                else str(obj.get("message") or err or "Gemini CLI error")
            )
            events.append({"kind": "error", "message": msg})
            return events

        return events


# Module-level type aliases evaluate at runtime; use Union/Optional for macOS python3 (3.9).
StreamParser = Union[ClaudeStreamParser, CodexStreamParser, GeminiStreamParser]  # noqa: UP007


def create_stream_parser(harness_id: str) -> StreamParser:
    if harness_id == "claude":
        return ClaudeStreamParser()
    if harness_id == "codex":
        return CodexStreamParser()
    if harness_id == "gemini":
        return GeminiStreamParser()
    raise ValueError(f"No CLI NDJSON stream parser for harness: {harness_id!r}")


def parse_claude_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return ClaudeStreamParser().feed(obj)


def parse_codex_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return CodexStreamParser().feed(obj)


def parse_gemini_event(obj: dict[str, Any]) -> list[dict[str, Any]]:
    return GeminiStreamParser().feed(obj)


EventCallback = Callable[[dict[str, Any]], Optional[Awaitable[None]]]  # noqa: UP045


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
        self._harness_id = harness_id
        self._argv = list(argv)
        self._cwd = cwd
        self._env = env
        self._on_event = on_event
        self._parser = create_stream_parser(harness_id)
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_lines: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._cancelled = False

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_lines)

    async def _emit(self, event: dict[str, Any]) -> None:
        if self._on_event is None:
            return
        res = self._on_event(event)
        if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
            await res

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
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

    async def run(self) -> int:
        self._proc = await asyncio.create_subprocess_exec(
            *self._argv,
            cwd=self._cwd,
            env=self._env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_STREAM_LIMIT_BYTES,
            start_new_session=(os.name == "posix"),
        )
        assert self._proc.stdout is not None
        stderr_task = asyncio.create_task(self._drain_stderr(self._proc))
        saw_json = False
        try:
            while True:
                try:
                    raw_line = await self._proc.stdout.readline()
                except ValueError:
                    continue
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    decoded = json.loads(text)
                except ValueError:
                    if not saw_json:
                        await self._emit({"kind": "message_chunk", "text": f"{text}\n"})
                    continue
                if isinstance(decoded, dict):
                    saw_json = True
                    for evt in self._parser.feed(decoded):
                        await self._emit(evt)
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
