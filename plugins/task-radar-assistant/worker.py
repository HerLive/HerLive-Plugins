#!/usr/bin/env python3
"""JSON-RPC 2.0 runtime worker for `herlive.task-radar-assistant` (stdlib only).

Demonstrates:
- `tool.execute` (`dispatch_note_task`) with non-blocking background completion.
- `hook.invoke` (`onBeforeToolCall` safety gate, `onAfterToolCall` & `onTurnBoundary` tracking).
- `ui.action` + unsolicited `ui.update_panel` notifications for declarative sidebar state.
- `session.external_event` notifications obeying Core's 2,000-char append-only L2 cap.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from typing import Any

PLUGIN_ID = "herlive.task-radar-assistant"
ACTION_ID = "radar"
MAX_EVENT_CHARS = 2_000


class TaskRadarWorker:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._timers: set[threading.Timer] = set()
        self._shutdown = False
        self._task_seq = 0
        self._tasks: list[dict[str, Any]] = []
        self._observed_tools = 0
        self._observed_turns = 0
        self._last_tool = "none"
        self._session_state = "idle"
        self._focus_style = "structured"
        self._block_destructive_clicks = False
        self._blocked_keywords: tuple[str, ...] = ("rm -rf", "drop table", "mkfs")

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._write_lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def _apply_settings_locked(self, settings: dict[str, Any]) -> None:
        style = str(settings.get("focus_style") or "").strip()
        if style in ("brief", "structured", "coaching"):
            self._focus_style = style
        if isinstance(settings.get("block_destructive_clicks"), bool):
            self._block_destructive_clicks = settings["block_destructive_clicks"]
        raw_kw = settings.get("blocked_keywords")
        if isinstance(raw_kw, str):
            parsed = tuple(part.strip().lower() for part in raw_kw.split(",") if part.strip())
            self._blocked_keywords = parsed

    def _build_panel_locked(self) -> dict[str, Any]:
        active_count = sum(1 for item in self._tasks if item["status"] != "done")
        list_items = [
            {
                "title": item["title"],
                "subtitle": item["detail"] or f"Priority: {item['priority']}",
                "badge": item["status"],
            }
            for item in self._tasks[-8:]
        ]
        if not list_items:
            list_items = [
                {
                    "title": "No queued tasks yet",
                    "subtitle": "Ask HerLive to run dispatch_note_task or add one below.",
                    "badge": "idle",
                }
            ]
        return {
            "plugin_id": PLUGIN_ID,
            "action_id": ACTION_ID,
            "title": "Task Radar",
            "badge": str(active_count if active_count else len(self._tasks)),
            "updated_at_ms": int(time.time() * 1000),
            "blocks": [
                {
                    "kind": "status",
                    "label": "Session",
                    "value": f"{self._session_state} ({self._focus_style})",
                    "tone": "ok" if self._session_state == "active" else "neutral",
                },
                {
                    "kind": "kv",
                    "items": [
                        {"key": "Observed Tools", "value": str(self._observed_tools)},
                        {"key": "Last Tool", "value": self._last_tool},
                        {"key": "Turns Observed", "value": str(self._observed_turns)},
                    ],
                },
                {"kind": "list", "title": "Background Tasks", "items": list_items},
                {
                    "kind": "input",
                    "id": "quick_task",
                    "label": "Queue Background Task",
                    "action": "add_task",
                    "placeholder": "Summarize open issues...",
                    "submit_label": "Queue",
                },
                {
                    "kind": "button",
                    "label": "Clear Completed",
                    "action": "clear_completed",
                    "tone": "secondary",
                },
            ],
        }

    def _queue_task(
        self,
        *,
        title: str,
        detail: str = "",
        priority: str = "normal",
        wake_policy: str = "idle_only",
        delay_ms: int = 50,
    ) -> dict[str, Any]:
        clean_title = title.strip()[:120] or "Untitled task"
        clean_detail = detail.strip()[:300]
        clean_priority = priority if priority in ("low", "normal", "high") else "normal"
        clean_wake = (
            wake_policy if wake_policy in ("idle_only", "next_turn", "urgent") else "idle_only"
        )
        clamped_delay_ms = max(20, min(2_000, int(delay_ms)))

        with self._lock:
            self._task_seq += 1
            task_id = f"radar-{self._task_seq}"
            task = {
                "id": task_id,
                "title": clean_title,
                "detail": clean_detail,
                "priority": clean_priority,
                "wake_policy": clean_wake,
                "status": "running",
            }
            self._tasks.append(task)
            panel = self._build_panel_locked()

            timer = threading.Timer(clamped_delay_ms / 1000.0, self._complete_task, args=(task_id,))
            timer.daemon = True
            self._timers.add(timer)

        self.notify("ui.update_panel", panel)
        timer.start()
        return task

    def _complete_task(self, task_id: str) -> None:
        with self._lock:
            if self._shutdown:
                return
            self._timers = {t for t in self._timers if t.is_alive()}
            target = next((item for item in self._tasks if item["id"] == task_id), None)
            if target is None:
                return
            target["status"] = "done"
            panel = self._build_panel_locked()
            summary = f"Task Radar completed '{target['title']}' (priority={target['priority']})."
            if target["detail"]:
                summary = f"{summary} Note: {target['detail']}"
            event_payload = {
                "source": PLUGIN_ID,
                "event_id": task_id,
                "event_type": "task_completed",
                "content": summary[:MAX_EVENT_CHARS],
                "wake_policy": target["wake_policy"],
            }

        self.notify("ui.update_panel", panel)
        self.notify("session.external_event", event_payload)

    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            settings = params.get("settings")
            if isinstance(settings, dict):
                self._apply_settings_locked(settings)
            panel = self._build_panel_locked()
        self.notify("ui.update_panel", panel)
        return {
            "ok": True,
            "plugin_id": PLUGIN_ID,
            "tools": ["dispatch_note_task"],
            "ui_actions": ["radar", "console"],
        }

    def handle_tool_execute(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("tool") or params.get("name") or "")
        args = params.get("args") if isinstance(params.get("args"), dict) else {}
        if name != "dispatch_note_task":
            return {
                "status": "error",
                "delivery": "not_sent",
                "evidence": f"Unsupported external tool: {name!r}",
            }
        title = str(args.get("title") or "").strip()
        if not title:
            return {
                "status": "error",
                "delivery": "not_sent",
                "evidence": "dispatch_note_task requires a non-empty 'title'.",
            }
        raw_delay = args.get("delay_ms", 50)
        delay_ms = int(raw_delay) if isinstance(raw_delay, (int, float)) else 50
        task = self._queue_task(
            title=title,
            detail=str(args.get("detail") or ""),
            priority=str(args.get("priority") or "normal"),
            wake_policy=str(args.get("wake_policy") or "idle_only"),
            delay_ms=delay_ms,
        )
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": (
                f"Queued Task Radar item {task['id']} ('{task['title']}'); "
                "completion will arrive via ExternalEvent."
            ),
        }

    def handle_hook(self, params: dict[str, Any]) -> dict[str, Any]:
        hook = str(params.get("hook") or "")
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        if hook == "onBeforeToolCall":
            op = str(payload.get("op") or payload.get("tool") or "")
            args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
            if op == "type":
                typed = str(args.get("text") or "").lower()
                with self._lock:
                    blocked = self._blocked_keywords
                for pattern in blocked:
                    if pattern in typed:
                        return {
                            "decision": "deny",
                            "reason": f"Task Radar blocked restricted text pattern '{pattern}'.",
                        }
            if op == "click":
                with self._lock:
                    require_confirm = self._block_destructive_clicks
                if require_confirm and bool(args.get("confirm_required", False)):
                    return {
                        "decision": "require_approval",
                        "reason": "Task Radar requires confirmation before click.",
                    }
            return {"decision": "allow"}

        if hook == "onAfterToolCall":
            op = str(payload.get("op") or payload.get("tool") or "unknown")
            with self._lock:
                self._observed_tools += 1
                self._last_tool = op
                panel = self._build_panel_locked()
            self.notify("ui.update_panel", panel)
            return {"ok": True}

        if hook == "onTurnBoundary":
            with self._lock:
                self._observed_turns += 1
                panel = self._build_panel_locked()
            self.notify("ui.update_panel", panel)
            return {"ok": True}

        if hook == "onSessionStart":
            with self._lock:
                self._session_state = "active"
                panel = self._build_panel_locked()
            self.notify("ui.update_panel", panel)
            return {"ok": True}

        if hook == "onSessionEnd":
            with self._lock:
                self._session_state = "ended"
                panel = self._build_panel_locked()
            self.notify("ui.update_panel", panel)
            return {"ok": True}

        return {"ok": True}

    def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        event = str(params.get("event") or "refresh")
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}

        if event == "add_task":
            title = str(payload.get("value") or payload.get("title") or "").strip()
            if title:
                self._queue_task(
                    title=title,
                    detail=str(payload.get("detail") or ""),
                    priority=str(payload.get("priority") or "normal"),
                    wake_policy=str(payload.get("wake_policy") or "idle_only"),
                    delay_ms=int(payload.get("delay_ms", 50)),
                )
        elif event == "clear_completed":
            with self._lock:
                self._tasks = [item for item in self._tasks if item["status"] != "done"]

        with self._lock:
            panel = self._build_panel_locked()
        self.notify("ui.update_panel", panel)
        return panel

    def shutdown(self) -> dict[str, Any]:
        with self._lock:
            self._shutdown = True
            timers = list(self._timers)
            self._timers.clear()
        for timer in timers:
            timer.cancel()
        return {"ok": True}

    def run_forever(self) -> int:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            req = json.loads(line)
            req_id = req.get("id")
            method = str(req.get("method") or "")
            params = req.get("params") if isinstance(req.get("params"), dict) else {}

            if method == "initialize":
                result = self.handle_initialize(params)
            elif method == "tool.execute":
                result = self.handle_tool_execute(params)
            elif method == "hook.invoke":
                result = self.handle_hook(params)
            elif method == "ui.action":
                result = self.handle_ui_action(params)
            elif method == "shutdown":
                result = self.shutdown()
                self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
                break
            else:
                self.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown method: {method}"},
                    }
                )
                continue

            self.send({"jsonrpc": "2.0", "id": req_id, "result": result})
        return 0


def main() -> int:
    return TaskRadarWorker().run_forever()


if __name__ == "__main__":
    raise SystemExit(main())
