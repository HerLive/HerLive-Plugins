"""Panel snapshot, Live Activity Tray projection, and voice/inspection formatters.

Pure stateless projection helpers for `herlive.acp-agent-workbench`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from store import MAX_PANEL_DATA_BYTES, bound_panel_data, clamp_tail, is_home_dir, now_ms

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


def sanitize_event_text(raw: str, *, max_chars: int = MAX_EVENT_CHARS) -> str:
    clean = "".join(ch for ch in raw if ch in ("\n", "\t") or ord(ch) >= 32).strip()
    return clean[:max_chars].strip()


def panel_title(locale: str) -> str:
    return "后台 Agent 委派" if locale.lower().startswith("zh") else "Background Agents"


def panel_badge(threads: list[dict[str, Any]]) -> str:
    pending = sum(len(t.get("pending_permissions") or ()) for t in threads)
    if pending > 0:
        return f"!{pending}"
    running = sum(1 for t in threads if t.get("status") == "running")
    return str(running) if running > 0 else ""


def build_panel_data(
    *,
    threads: list[dict[str, Any]],
    harnesses: list[dict[str, Any]],
    default_cwd: str,
    auto_report_voice: bool,
    allow_voice_approval: bool,
    active_thread_id: str | None,
    has_session_context_fn: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    raw = {
        "harnesses": harnesses,
        "default_cwd": default_cwd,
        "cwd_is_home": is_home_dir(default_cwd),
        "auto_report_voice": auto_report_voice,
        "allow_voice_approval": allow_voice_approval,
        "active_thread_id": active_thread_id,
        "threads": [
            {**thread, "has_session_context": has_session_context_fn(thread)}
            for thread in threads
        ],
    }
    return bound_panel_data(raw, max_bytes=MAX_PANEL_DATA_BYTES)


def build_panel(
    *,
    action_id: str,
    locale: str,
    threads: list[dict[str, Any]],
    data: dict[str, Any],
    updated_at_ms: int,
) -> dict[str, Any]:
    # Both actions render via iframe (`ui/index.html`); declarative blocks are unused.
    return {
        "plugin_id": PLUGIN_ID,
        "action_id": action_id,
        "title": panel_title(locale),
        "badge": panel_badge(threads),
        "updated_at_ms": updated_at_ms,
        "blocks": [],
        "data": data,
    }


def build_activity_entries(
    thread: dict[str, Any], *, locale: str = "en"
) -> list[dict[str, Any]]:
    is_zh = locale.lower().startswith("zh")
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
                        "text": clamp_tail(text, 1_200),
                        "meta": "",
                        "steps": [],
                        "ts_ms": ts_ms,
                    }
                )
            continue

        tool_calls = [tc for tc in (msg.get("tool_calls") or ()) if isinstance(tc, dict)]
        if tool_calls:
            steps = [
                (
                    f"{title} [{status}]"
                    if (status := str(tc.get("status") or "").strip())
                    else title
                )[:160]
                for tc in tool_calls[-MAX_LIVE_ACTIVITY_STEPS:]
                if (title := str(tc.get("title") or "Tool call").strip() or "Tool call")
            ]
            if steps:
                step_count = len(steps)
                tool_meta = (
                    f"已完成 {step_count} 步工具调用"
                    if is_zh
                    else f"Completed {step_count} tool steps"
                )
                entries.append(
                    {
                        "id": f"{msg_id}:tools",
                        "role": "tool_summary",
                        "text": ", ".join(steps[:3])[:1_200],
                        "meta": tool_meta,
                        "steps": steps,
                        "ts_ms": ts_ms,
                    }
                )
        if text:
            entries.append(
                {
                    "id": f"{msg_id}:assistant",
                    "role": "assistant",
                    "text": clamp_tail(text, 1_200),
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


def build_live_activities(
    threads: list[dict[str, Any]],
    *,
    locale: str = "en",
    now_ms_val: int | None = None,
) -> list[dict[str, Any]]:
    now = now_ms_val if now_ms_val is not None else now_ms()
    active_candidates: list[tuple[int, tuple[int, str], dict[str, Any], str]] = []
    terminal_candidates: list[tuple[tuple[int, int, str], dict[str, Any], str]] = []

    for thread in threads:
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
        elif updated_at_ms > 0 and (now - updated_at_ms) <= RECENT_TERMINAL_ACTIVITY_WINDOW_MS:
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
        badge = _AGENT_SHORT_NAMES.get(harness_id, harness_id[:24] or "ACP")
        raw_cwd = str(thread.get("cwd") or "").strip()
        subtitle = (Path(raw_cwd).name or raw_cwd)[:80] if raw_cwd else ""
        title = (str(thread.get("title") or "Untitled task").strip() or "Untitled task")[:80]

        pending_approval: dict[str, Any] | None = None
        pending_perms = [
            p for p in (thread.get("pending_permissions") or ()) if isinstance(p, dict)
        ]
        if pending_perms:
            first = pending_perms[0]
            if perm_id := str(first.get("request_id") or "").strip()[:80]:
                pending_approval = {
                    "id": perm_id,
                    "title": (
                        str(first.get("title") or "Permission requested").strip()
                        or "Permission requested"
                    )[:120],
                    "detail": str(first.get("detail") or "").strip()[:400],
                }

        items.append(
            {
                "plugin_id": PLUGIN_ID,
                "id": str(thread["id"])[:96],
                "title": title,
                "badge": badge[:24],
                "subtitle": subtitle,
                "icon": ACTIVITY_ICON,
                "icon_path": ACTIVITY_ICON_PATH,
                "status": status,
                "stage_action_id": STAGE_ACTION_ID,
                "entries": build_activity_entries(thread, locale=locale),
                "pending_approval": pending_approval,
                "can_reply": True,
                "updated_at_ms": int(thread.get("updated_at_ms") or now),
            }
        )
    return items


def summarize_thread_for_voice(thread: dict[str, Any], assistant_msg: dict[str, Any]) -> str:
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
        return f"Background Agents [{thread['title']}] finished after {tool_count} tool calls."
    return f"Background Agents [{thread['title']}] finished."


def format_thread_inspection(thread: dict[str, Any], *, max_reply_chars: int = 800) -> str:
    lines = [
        (
            f"Thread {thread['id']} ({thread['title']}): status={thread['status']}, "
            f"harness={thread['harness']} ({thread['protocol']}), cwd={thread['cwd']}"
        )
    ]
    if thread.get("error"):
        lines.append(f"Error: {str(thread['error'])[:300]}")
    if perms := (thread.get("pending_permissions") or []):
        perm_desc = "; ".join(f"{p['request_id']}: {p['title']} ({p['kind']})" for p in perms[:3])
        lines.append(f"Pending approvals ({len(perms)}): {perm_desc}")
    if plan := (thread.get("plan") or []):
        done_steps = sum(1 for item in plan if item.get("status") == "completed")
        lines.append(f"Plan: {done_steps}/{len(plan)} completed")
    last_assistant = next(
        (m for m in reversed(thread.get("messages") or []) if m.get("role") == "assistant"),
        None,
    )
    if last_assistant is not None:
        if calls := (last_assistant.get("tool_calls") or []):
            recent = ", ".join(f"{c['title']}[{c['status']}]" for c in calls[-4:])
            lines.append(f"Tools ({len(calls)}): {recent}")
        if reply := str(last_assistant.get("text") or "").strip():
            snippet = reply[:max_reply_chars] + ("..." if len(reply) > max_reply_chars else "")
            lines.append(f"Latest reply: {snippet}")
    return "\n".join(lines)[:1_900]


def format_threads_overview(threads: list[dict[str, Any]]) -> str:
    if not threads:
        return "Background Agents has no threads yet."
    lines = [
        (
            f"- {t['id']} [{t['status']}] ({t['harness']}): {t['title']}"
            + (
                f" — {len(t['pending_permissions'])} approval(s) pending"
                if t.get("pending_permissions")
                else ""
            )
        )
        for t in threads[:8]
    ]
    return "\n".join(lines)[:1_900]
