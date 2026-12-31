"""Shared asyncio subprocess, stderr ring, NDJSON reader, and process-tree cleanup.

Used by both `acp_client.py` and `cli_adapters.py` so every child process spawned by
`herlive.acp-agent-workbench` uses consistent stream limits, POSIX process groups,
oversized-line resilience, and orphan-free termination. Stdlib only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Optional

# asyncio.TimeoutError was unified with builtin TimeoutError in Python 3.11; keep 3.9 safe.
TIMEOUT_ERRORS: tuple[type[BaseException], ...] = (TimeoutError, asyncio.TimeoutError)  # noqa: UP041
STREAM_LIMIT_BYTES = 4 * 1024 * 1024
MAX_STDERR_LINES = 24

# Module-level alias evaluates at runtime; keep Optional for macOS system python3 (3.9).
EventCallback = Callable[[dict[str, Any]], Optional[Awaitable[None]]]  # noqa: UP045


async def emit_event(callback: EventCallback | None, event: dict[str, Any]) -> None:
    """Invoke a sync or async event callback if configured."""
    if callback is None:
        return
    res = callback(event)
    if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
        await res


async def spawn_subprocess(
    argv: list[str],
    *,
    cwd: str,
    env: dict[str, str] | None = None,
    stdin: int = asyncio.subprocess.PIPE,
) -> asyncio.subprocess.Process:
    """Spawn a child process in its own POSIX session with bounded pipe buffers."""
    return await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=STREAM_LIMIT_BYTES,
        start_new_session=(os.name == "posix"),
    )


async def drain_stderr(
    stream: asyncio.StreamReader,
    buf: deque[str],
    *,
    max_line_chars: int = 400,
) -> None:
    """Continuously drain stderr into a bounded deque without blocking the child."""
    try:
        while raw_line := await stream.readline():
            line = raw_line.decode("utf-8", errors="replace").strip()
            if line:
                buf.append(line[:max_line_chars])
    except asyncio.CancelledError:
        raise
    except (OSError, ValueError):
        return


async def iter_ndjson_lines(
    stream: asyncio.StreamReader,
) -> AsyncIterator[tuple[dict[str, Any] | None, str]]:
    """Yield `(decoded_dict_or_none, stripped_line)` for each non-empty stdout line.

    Oversized lines exceeding `STREAM_LIMIT_BYTES` raise `ValueError` from `readline()`
    and are safely skipped rather than crashing the stream reader.
    """
    while True:
        try:
            raw_line = await stream.readline()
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
            yield None, text
            continue
        yield (decoded if isinstance(decoded, dict) else None), text


async def terminate_process_tree(
    proc: asyncio.subprocess.Process | None,
    *,
    grace_s: float = 0.5,
) -> None:
    """Terminate and reap a child subprocess (and its POSIX process group) without orphans."""
    if proc is None or proc.returncode is not None:
        return

    if proc.stdin is not None and not proc.stdin.is_closing():
        with contextlib.suppress(OSError, RuntimeError):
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
    except TIMEOUT_ERRORS:
        pass

    _signal_group(signal.SIGKILL)
    with contextlib.suppress(*TIMEOUT_ERRORS, ProcessLookupError):
        await asyncio.wait_for(proc.wait(), timeout=max(0.1, grace_s))
