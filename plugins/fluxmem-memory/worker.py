#!/usr/bin/env python3
"""JSON-RPC 2.0 runtime worker for `herlive.fluxmem-memory`."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from fluxmem_engine import (
    FluxMemEngine,
    FluxMemSettings,
    RecallHit,
    extract_app_name,
    now_ms,
)


class FluxMemWorker:
    """Stdio JSON-RPC 2.0 server bridging HerLive HookBus, tools, and workspace UI."""

    def __init__(self) -> None:
        self._locale = "zh-CN"
        self._settings = FluxMemSettings()
        self._engine: FluxMemEngine | None = None
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None

        self._active_session_id = "default"
        self._active_foreground = ""
        self._active_is_private = False
        self._pending_user_turn = ""
        self._last_turn_page_id: str | None = None
        self._recalled_ids_in_session: set[str] = set()
        self._last_probe_result: dict[str, Any] | None = None

    def _ensure_engine(self, data_dir: str | None = None) -> FluxMemEngine:
        if self._engine is not None:
            return self._engine
        if data_dir:
            root = Path(data_dir)
        else:
            self._tmp_dir = tempfile.TemporaryDirectory(prefix="herlive-fluxmem-")
            root = Path(self._tmp_dir.name)
        self._engine = FluxMemEngine(root / "fluxmem.db", self._settings)
        return self._engine

    def _emit_notification(self, method: str, params: dict[str, Any]) -> None:
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def _build_panel_state(
        self, action_id: str, *, snap: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if snap is None:
            snap = self._ensure_engine().snapshot()
        panel_data = dict(snap)
        if self._last_probe_result is not None:
            panel_data["last_probe"] = self._last_probe_result
        stats = panel_data["stats"]
        total_items = int(stats["ltsm_count"]) + int(stats["mtem_count"])
        is_zh = self._locale.lower().startswith("zh")
        if is_zh:
            title = "FluxMem 长期记忆" if action_id == "fluxmem-stage" else "FluxMem 记忆助手"
        else:
            title = (
                "FluxMem Adaptive Memory" if action_id == "fluxmem-stage" else "FluxMem Companion"
            )
        badge = str(total_items) if total_items > 0 else ""
        status_val = (
            f"LTSM {stats['ltsm_count']} · MTEM {stats['mtem_count']} · STIM {stats['stim_count']}"
        )
        return {
            "plugin_id": "herlive.fluxmem-memory",
            "action_id": action_id,
            "title": title,
            "badge": badge,
            "updated_at_ms": now_ms(),
            "data": panel_data,
            "blocks": [
                {
                    "kind": "status",
                    "label": "FluxMem" if not is_zh else "记忆引擎",
                    "value": status_val,
                    "tone": "ok",
                }
            ],
        }

    def _broadcast_panels(
        self, *, exclude_action_id: str | None = None, snap: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        shared_snap = snap if snap is not None else self._ensure_engine().snapshot()
        for action_id in ("fluxmem-stage", "fluxmem-sidebar"):
            if action_id == exclude_action_id:
                continue
            self._emit_notification(
                "ui.update_panel", self._build_panel_state(action_id, snap=shared_snap)
            )
        return shared_snap

    def _maybe_inject_passive_recall(self, query_text: str, app_scope: str) -> None:
        if self._settings.auto_recall_mode != "hybrid":
            return
        engine = self._ensure_engine()
        if engine.is_private_context(app_scope, is_private_flag=self._active_is_private):
            return
        passive_tau = max(0.78, self._settings.bmm_posterior_threshold)
        # Keep HookBus callbacks strictly local & sub-millisecond (zero remote HTTP blocking).
        hits = engine.recall(
            query_text,
            app_scope=app_scope,
            limit=3,
            tau_override=passive_tau,
            record_visit=False,
            allow_remote=False,
        )
        fresh_hits = [
            h
            for h in hits
            if h.memory_id not in self._recalled_ids_in_session
            and h.tier in ("MTEM", "LTSM")
            and not (h.tier == "LTSM" and h.extra.get("pinned"))
            and h.raw_score >= 0.28
        ]
        if not fresh_hits:
            return
        chosen = fresh_hits[:2]
        for h in chosen:
            self._recalled_ids_in_session.add(h.memory_id)

        lines = ["[FluxMem Context Recall]"]
        for h in chosen:
            scope = f" ({h.app_scope})" if h.app_scope else ""
            lines.append(
                f"- [{h.tier}/{h.structure_type} P={h.posterior:.2f}]{scope} {h.content[:420]}"
            )
        content = "\n".join(lines)[:1600]
        self._emit_notification(
            "session.external_event",
            {
                "event_type": "fluxmem_recall",
                "content": content,
                "wake_policy": "next_turn",
            },
        )

    # --- RPC Method Handlers ---

    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        self._locale = str(params.get("locale") or "zh-CN")
        raw_settings = params.get("settings")
        if isinstance(raw_settings, dict):
            self._settings = FluxMemSettings.from_mapping(raw_settings)
        data_dir = params.get("data_dir")
        resolved_dir = str(data_dir) if isinstance(data_dir, str) and data_dir else None
        engine = self._ensure_engine(resolved_dir)
        engine.update_settings(self._settings)
        self._broadcast_panels()
        return {"ok": True, "version": "1.0.2"}

    def handle_settings_updated(self, params: dict[str, Any]) -> None:
        raw_settings = params.get("settings")
        if isinstance(raw_settings, dict):
            self._settings = FluxMemSettings.from_mapping(raw_settings)
            self._ensure_engine().update_settings(self._settings)
            self._broadcast_panels()

    def handle_hook(self, params: dict[str, Any]) -> dict[str, Any]:
        hook = str(params.get("hook") or "")
        payload = params.get("payload")
        data = payload if isinstance(payload, dict) else {}
        engine = self._ensure_engine()

        if hook == "onSessionStart":
            self._active_session_id = str(data.get("session_id") or "live")
            self._active_foreground = ""
            self._active_is_private = False
            self._pending_user_turn = ""
            self._last_turn_page_id = None
            self._recalled_ids_in_session.clear()
            if self._settings.auto_recall_mode in ("hybrid", "tool_only"):
                digest = engine.build_l1_session_digest()
                if digest:
                    return {"custom_instructions": digest}
            return {"ok": True}

        if hook == "onBeforeCompact":
            if self._pending_user_turn:
                engine.record_turn(
                    session_id=self._active_session_id,
                    user_input=self._pending_user_turn,
                    foreground_app=self._active_foreground,
                    is_private=self._active_is_private,
                )
                self._pending_user_turn = ""
            self._last_turn_page_id = None
            pinned = engine.build_compaction_pinned_facts()
            self._broadcast_panels()
            return {"pinned_facts": pinned}

        if hook == "onSessionEnd":
            if self._pending_user_turn:
                engine.record_turn(
                    session_id=self._active_session_id,
                    user_input=self._pending_user_turn,
                    foreground_app=self._active_foreground,
                    is_private=self._active_is_private,
                )
                self._pending_user_turn = ""
            self._last_turn_page_id = None
            self._active_foreground = ""
            self._active_is_private = False
            engine.run_maintenance_cycle()
            self._broadcast_panels()
            return {"ok": True}

        if hook == "onViewChanged":
            fg = data.get("foreground")
            if fg is None:
                self._active_is_private = True
                self._active_foreground = ""
                self._pending_user_turn = ""
                self._last_turn_page_id = None
            else:
                new_fg = str(fg).strip()
                prev_app = extract_app_name(self._active_foreground)
                next_app = extract_app_name(new_fg)
                self._active_foreground = new_fg
                self._active_is_private = engine.is_private_context(new_fg)
                if self._active_is_private:
                    self._pending_user_turn = ""
                    self._last_turn_page_id = None
                elif next_app and next_app != prev_app:
                    self._maybe_inject_passive_recall(next_app, next_app)
            return {"ok": True}

        if hook == "onTranscriptUpdate":
            role = str(data.get("role") or "")
            text = str(data.get("text") or "").strip()
            if "foreground" in data:
                fg = data.get("foreground")
                if fg is None:
                    # Fail-closed: HerLive redacts `foreground` to None on private windows.
                    self._active_is_private = True
                    self._active_foreground = ""
                    self._pending_user_turn = ""
                    self._last_turn_page_id = None
                    return {"ok": True}
                if isinstance(fg, str) and fg.strip():
                    self._active_foreground = fg.strip()
                    self._active_is_private = engine.is_private_context(self._active_foreground)
            if role == "user" and text and not self._active_is_private:
                self._pending_user_turn = text
                self._last_turn_page_id = None
                if len(text) >= 6:
                    self._maybe_inject_passive_recall(
                        text, extract_app_name(self._active_foreground)
                    )
            return {"ok": True}

        if hook == "onAssistantResponse":
            reply = str(data.get("text") or "").strip()
            channel = str(data.get("channel") or "").strip().lower()
            if self._active_is_private:
                return {"ok": True}
            if self._pending_user_turn:
                rec = engine.record_turn(
                    session_id=self._active_session_id,
                    user_input=self._pending_user_turn,
                    agent_response=reply,
                    foreground_app=self._active_foreground,
                    is_private=self._active_is_private,
                )
                self._pending_user_turn = ""
                self._last_turn_page_id = (
                    str(rec["page_id"])
                    if rec.get("stored") and not rec.get("flushed_episode_id")
                    else None
                )
                self._broadcast_panels()
            elif reply and self._last_turn_page_id and channel in ("answer", "caption", ""):
                # Coalesce sealed caption onto the same buffered STIM turn (no empty-user orphan).
                if engine.update_stim_response(self._last_turn_page_id, reply):
                    self._broadcast_panels()
                self._last_turn_page_id = None
            return {"ok": True}

        if hook == "onTurnBoundary":
            if "foreground" in data and data.get("foreground") is None:
                self._active_is_private = True
                self._active_foreground = ""
                self._pending_user_turn = ""
                self._last_turn_page_id = None
                return {"ok": True}
            if self._pending_user_turn and not self._active_is_private:
                targets = data.get("verified_targets")
                t_list = [str(t) for t in targets[:3]] if isinstance(targets, list) else []
                synth_reply = f"[Executed desktop actions: {', '.join(t_list)}]" if t_list else ""
                engine.record_turn(
                    session_id=self._active_session_id,
                    user_input=self._pending_user_turn,
                    agent_response=synth_reply,
                    foreground_app=self._active_foreground,
                    is_private=self._active_is_private,
                )
                self._pending_user_turn = ""
                self._broadcast_panels()
            self._last_turn_page_id = None
            return {"ok": True}

        return {"ok": True}

    def handle_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        tool = str(params.get("tool") or "")
        raw_args = params.get("args")
        args = raw_args if isinstance(raw_args, dict) else {}
        engine = self._ensure_engine()

        if tool == "memory_recall":
            query = str(args.get("query") or "").strip()
            if not query:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "evidence": "Error: memory_recall requires a non-empty 'query'.",
                    "error_code": "invalid_argument",
                }
            structure = str(args.get("structure") or "auto").strip()
            app_scope = str(args.get("app_scope") or "").strip()
            raw_limit = args.get("limit")
            try:
                limit = 5 if raw_limit is None else int(raw_limit)
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "evidence": "Error: memory_recall 'limit' must be an integer.",
                    "error_code": "invalid_argument",
                }
            hits = engine.recall(
                query,
                structure_override=structure,
                app_scope=app_scope,
                limit=max(1, min(10, limit)),
                allow_remote=True,
            )
            self._broadcast_panels()
            if not hits:
                return {
                    "status": "verified",
                    "delivery": "delivered",
                    "evidence": f"No matching memories passed BMM gate for query {query!r}.",
                }
            formatted = self._format_hits_for_model(query, hits)
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": formatted,
            }

        if tool == "memory_remember":
            content = str(args.get("content") or "").strip()
            if not content:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "evidence": "Error: memory_remember requires non-empty 'content'.",
                    "error_code": "invalid_argument",
                }
            category = str(args.get("category") or "fact").strip()
            slot = str(args.get("slot") or "").strip()
            app_scope = str(args.get("app_scope") or "").strip()
            pinned = bool(args.get("pinned", False))
            rec = engine.remember(
                content=content,
                category=category,
                slot=slot,
                app_scope=app_scope,
                pinned=pinned,
                allow_remote=True,
            )
            self._broadcast_panels()
            if rec["action"] == "revised_slot":
                msg = (
                    f"Revised LTSM slot {rec['slot']!r} ({rec['entry_id']}): "
                    f"replaced {rec['previous_content']!r} with {rec['content']!r}."
                )
            else:
                msg = (
                    f"Saved to LTSM ({rec['action']}, id={rec['entry_id']}, "
                    f"category={rec['category']}): {rec['content']}"
                )
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": msg,
            }

        if tool == "memory_forget":
            target = str(args.get("target") or "").strip()
            if not target:
                return {
                    "status": "error",
                    "delivery": "not_sent",
                    "evidence": "Error: memory_forget requires non-empty 'target'.",
                    "error_code": "invalid_argument",
                }
            res = engine.forget(target)
            self._broadcast_panels()
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": f"Deleted {res['deleted']} memory item(s) matching {target!r}.",
            }

        return {
            "status": "error",
            "delivery": "not_sent",
            "evidence": f"Error: Unsupported FluxMem tool {tool!r}.",
            "error_code": "unsupported",
        }

    @staticmethod
    def _format_hits_for_model(query: str, hits: list[RecallHit]) -> str:
        lines = [f"FluxMem recall for {query!r} ({len(hits)} BMM-accepted item(s)):"]
        for idx, hit in enumerate(hits, start=1):
            meta_parts = [f"{hit.tier}:{hit.structure_type}", f"P={hit.posterior:.2f}"]
            if hit.slot:
                meta_parts.append(f"slot={hit.slot}")
            if hit.app_scope:
                meta_parts.append(f"app={hit.app_scope}")
            if hit.tier == "MTEM":
                meta_parts.append(f"H={hit.heat_score:.1f}")
            lines.append(f"{idx}. [{', '.join(meta_parts)}] (id={hit.memory_id}) {hit.content}")
        return "\n".join(lines)

    def handle_ui_action(self, params: dict[str, Any]) -> dict[str, Any]:
        action_id = str(params.get("action_id") or "fluxmem-stage")
        event = str(params.get("event") or "snapshot")
        raw_payload = params.get("payload")
        payload = raw_payload if isinstance(raw_payload, dict) else {}
        engine = self._ensure_engine()

        if event == "add_ltsm":
            content = str(payload.get("content") or "").strip()
            if content:
                engine.remember(
                    content=content,
                    category=str(payload.get("category") or "fact"),
                    slot=str(payload.get("slot") or ""),
                    app_scope=str(payload.get("app_scope") or ""),
                    pinned=bool(payload.get("pinned", False)),
                    allow_remote=True,
                )
        elif event == "toggle_pin":
            entry_id = str(payload.get("entry_id") or "").strip()
            if entry_id:
                engine.toggle_pin(entry_id, bool(payload.get("pinned", True)))
        elif event == "delete_item":
            target_id = str(payload.get("target") or "").strip()
            if target_id:
                engine.forget(target_id)
        elif event == "consolidate":
            engine.run_maintenance_cycle()
        elif event == "probe_recall":
            query = str(payload.get("query") or "").strip()
            structure = str(payload.get("structure") or "auto").strip()
            app_scope = str(payload.get("app_scope") or "").strip()
            hits = (
                engine.recall(
                    query,
                    structure_override=structure,
                    app_scope=app_scope,
                    limit=6,
                    record_visit=False,
                    allow_remote=True,
                )
                if query
                else []
            )
            self._last_probe_result = {
                "query": query,
                "structure": structure,
                "hits": [h.to_dict() for h in hits],
            }

        # Single DB snapshot per UI action: notify sibling panel and return active panel directly.
        shared_snap = self._broadcast_panels(exclude_action_id=action_id)
        return self._build_panel_state(action_id, snap=shared_snap)

    def handle_shutdown(self) -> dict[str, Any]:
        if self._engine is not None:
            self._engine.close()
            self._engine = None
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None
        return {"ok": True}

    def serve_forever(self) -> int:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                sys.stderr.write(f"Invalid JSON-RPC frame: {exc}\n")
                continue

            req_id = req.get("id")
            method = str(req.get("method") or "")
            raw_params = req.get("params")
            params = raw_params if isinstance(raw_params, dict) else {}

            if method == "settings.updated":
                self.handle_settings_updated(params)
                continue

            try:
                if method == "initialize":
                    result = self.handle_initialize(params)
                elif method == "hook.invoke":
                    result = self.handle_hook(params)
                elif method == "tool.execute":
                    result = self.handle_tool(params)
                elif method == "ui.action":
                    result = self.handle_ui_action(params)
                elif method == "shutdown":
                    result = self.handle_shutdown()
                    if req_id is not None:
                        resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
                        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                        sys.stdout.flush()
                    return 0
                else:
                    if req_id is not None:
                        err = {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {"code": -32601, "message": f"Unknown method: {method}"},
                        }
                        sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                        sys.stdout.flush()
                    continue

                if req_id is not None:
                    resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
                    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
            except Exception as exc:  # noqa: BLE001 - JSON-RPC boundary returns structured error
                sys.stderr.write(f"Worker error in {method}: {exc}\n")
                if req_id is not None:
                    err = {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                    sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
        self.handle_shutdown()
        return 0


if __name__ == "__main__":
    raise SystemExit(FluxMemWorker().serve_forever())
