#!/usr/bin/env python3
"""Minimal JSON-RPC 2.0 `RpcSurfaceProvider` template for HerLive (stdlib only).

Speaks `initialize`, `observe`, `execute`, and `shutdown` over newline-delimited stdio.
Never captures real desktop screenshots: emits either a synthetic 1x1 PNG or frame-free state.
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

# Valid 1x1 synthetic PNG (zero real desktop pixels).
SYNTHETIC_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8n8AAAAASUVORK5CYII="
)


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    remote_label = "Echo Sandbox VM"
    emit_synthetic_frame = True
    cursor_norm = [500, 500]
    executed_count = 0

    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if method == "initialize":
            settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}
            if isinstance(settings.get("label"), str) and settings["label"].strip():
                remote_label = settings["label"].strip()[:48]
            if isinstance(settings.get("emit_synthetic_frame"), bool):
                emit_synthetic_frame = settings["emit_synthetic_frame"]

            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "environment": {
                            "platform": "linux",
                            "os_label": remote_label,
                            "modifier_key": "ctrl",
                            "form_factor": "desktop",
                            "grounding_hint": (
                                "Synthetic echo surface using top-left normalized 0..1000 coords."
                            ),
                            "os_habits": "Echoes every CUA order immediately for protocol testing.",
                            "supports_menu_bar": False,
                        },
                        "capabilities": {
                            "surface": "remote",
                            "supports_ax": False,
                            "supports_windows": True,
                            "supports_menu_bar": False,
                            "supports_zoom": False,
                        },
                    },
                }
            )
        elif method == "observe":
            want_frame = bool(params.get("include_frame", True)) and emit_synthetic_frame
            result: dict[str, Any] = {
                "fg_label": remote_label,
                "cursor_norm": list(cursor_norm),
                "view": {
                    "window": "remote",
                    "targets": [f"[w1] {remote_label} (executed={executed_count})"],
                },
            }
            if want_frame:
                result.update(
                    {
                        "frame_b64": SYNTHETIC_PNG_B64,
                        "frame_mime": "image/png",
                        "frame_width": 1280,
                        "frame_height": 720,
                    }
                )
            _send({"jsonrpc": "2.0", "id": req_id, "result": result})
        elif method == "execute":
            order = params.get("order") if isinstance(params.get("order"), dict) else {}
            op = str(order.get("op") or "unknown")
            args = order.get("args") if isinstance(order.get("args"), dict) else {}
            at = args.get("at")
            if isinstance(at, list) and len(at) == 2:
                cursor_norm = [
                    max(0, min(1000, int(at[0]))),
                    max(0, min(1000, int(at[1]))),
                ]
            executed_count += 1
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "status": "verified",
                        "delivery": "delivered",
                        "evidence": f"Echoed {op} on {remote_label} with args={args}.",
                        "await_vision": False,
                        "executed_at_ms": int(time.time() * 1000),
                    },
                }
            )
        elif method == "shutdown":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"ok": True}})
            break
        else:
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown method: {method}"},
                }
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
