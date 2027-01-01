#!/usr/bin/env python3
"""Scaffold compliant schema-v1 HerLive plugins across all major slots (stdlib only)."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SLOTS = ("skin", "surface", "personalization", "tool_pack", "ui", "hook")
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

# 1x1 synthetic PNG used exclusively in scaffolded surface templates (zero real desktop pixels).
_SYNTHETIC_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8n8AAAAASUVORK5CYII="
)

_SLOT_ARTWORK_PALETTE: dict[str, tuple[str, str]] = {
    "skin": ("#b37456", "#ecd6c8"),
    "surface": ("#457687", "#c3d9e1"),
    "personalization": ("#6c648c", "#d6d1e7"),
    "tool_pack": ("#89615c", "#e6cec6"),
    "ui": ("#397366", "#bbd9d0"),
    "hook": ("#497869", "#c4ddd2"),
}


def _cover_svg_source(slot: str) -> str:
    tone, tint = _SLOT_ARTWORK_PALETTE.get(slot, ("#4b6a8a", "#c5d7e9"))
    if slot == "skin":
        body = "\n".join(
            [
                '  <g filter="url(#s)">',
                '    <circle cx="46" cy="60" r="22" fill="#c68d6a" fill-opacity=".86"',
                '      stroke="#ffffffaa" />',
                '    <circle cx="60" cy="60" r="22" fill="#ebc29e" fill-opacity=".88"',
                '      stroke="#ffffffbb" />',
                '    <circle cx="74" cy="60" r="22" fill="#ffefdb" fill-opacity=".92"',
                '      stroke="#ffffffdd" />',
                "  </g>",
            ]
        )
    elif slot == "surface":
        body = "\n".join(
            [
                '  <g filter="url(#s)">',
                '    <rect x="22" y="26" width="54" height="44" rx="8"',
                '      fill="url(#glass)" stroke="#ffffffaa" />',
                '    <rect x="44" y="48" width="54" height="44" rx="8"',
                '      fill="url(#glass)" stroke="#ffffffcc" />',
                f'    <path d="M62 70h18m-6-6 6 6-6 6" fill="none" stroke="{tone}"',
                '      stroke-width="2.4" stroke-linecap="round" />',
                "  </g>",
            ]
        )
    elif slot == "ui":
        body = "\n".join(
            [
                '  <g filter="url(#s)">',
                '    <rect x="22" y="26" width="60" height="32" rx="10"',
                '      fill="url(#glass)" stroke="#ffffffb0" />',
                f'    <rect x="38" y="62" width="60" height="32" rx="10" fill="{tone}"',
                '      fill-opacity=".9" stroke="#ffffff88" />',
                '    <path d="M34 38h28M34 46h38" stroke="#606d7a" stroke-width="2.6"',
                '      stroke-linecap="round" opacity=".55" />',
                '    <path d="M50 74h34M50 82h22" stroke="#ffffff" stroke-width="2.6"',
                '      stroke-linecap="round" opacity=".86" />',
                "  </g>",
            ]
        )
    else:
        body = "\n".join(
            [
                '  <g filter="url(#s)">',
                '    <rect x="26" y="34" width="68" height="7" rx="3.5" fill="url(#glass)" />',
                f'    <circle cx="46" cy="37.5" r="8" fill="{tone}"',
                '      stroke="#ffffff" stroke-width="2" />',
                '    <rect x="26" y="56.5" width="68" height="7" rx="3.5" fill="url(#glass)" />',
                f'    <circle cx="76" cy="60" r="8" fill="{tone}"',
                '      stroke="#ffffff" stroke-width="2" />',
                '    <rect x="26" y="79" width="68" height="7" rx="3.5" fill="url(#glass)" />',
                f'    <circle cx="56" cy="82.5" r="8" fill="{tone}"',
                '      stroke="#ffffff" stroke-width="2" />',
                "  </g>",
            ]
        )
    return "\n".join(
        [
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">',
            "  <defs>",
            '    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">',
            '      <stop offset="0" stop-color="#ffffff" />',
            f'      <stop offset="1" stop-color="{tint}" />',
            "    </linearGradient>",
            '    <filter id="s" x="-30%" y="-30%" width="160%" height="160%">',
            '      <feDropShadow dx="0" dy="3" stdDeviation="3.5"',
            '        flood-color="#1c2434" flood-opacity=".16" />',
            "    </filter>",
            '    <linearGradient id="glass" x2=".8" y2="1">',
            '      <stop stop-color="#ffffff" />',
            '      <stop offset=".5" stop-color="#ffffff" stop-opacity=".82" />',
            '      <stop offset="1" stop-color="#f7fafe" stop-opacity=".62" />',
            "    </linearGradient>",
            "  </defs>",
            '  <rect x="2" y="2" width="116" height="116" rx="27" fill="url(#bg)" />',
            body,
            '  <rect x="2.5" y="2.5" width="115" height="115" rx="26.5" fill="none"',
            '    stroke="#0f172a" stroke-opacity=".08" />',
            "</svg>",
            "",
        ]
    )


def _slug_from_id(plugin_id: str) -> str:
    tail = plugin_id.split(".")[-1]
    slug = re.sub(r"[^a-z0-9_-]+", "-", tail.lower()).strip("-_")
    if not slug or not slug[0].isalnum():
        slug = "plugin"
    return slug[:40]


def _snake_from_slug(slug: str) -> str:
    snake = re.sub(r"[^a-z0-9_]+", "_", slug.lower()).strip("_")
    if not snake or not snake[0].isalpha():
        snake = f"run_{snake or 'task'}"
    return snake[:48]


def _display_name_from_slug(slug: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", slug) if part) or "My Plugin"


def _toml_str(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _surface_worker_source(surface_id: str) -> str:
    return f'''#!/usr/bin/env python3
"""Minimal JSON-RPC 2.0 Surface worker template for HerLive (`RpcSurfaceProvider`)."""

from __future__ import annotations

import json
import sys
import time
from typing import Any

SYNTHETIC_PNG_B64 = "{_SYNTHETIC_PNG_B64}"


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\\n")
    sys.stdout.flush()


def main() -> int:
    surface_label = "{surface_id}"
    cursor_norm = [500, 500]
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {{}}

        if method == "initialize":
            settings = params.get("settings") or {{}}
            surface_label = str(settings.get("label") or surface_label)
            result: dict[str, Any] = {{
                "environment": {{
                    "platform": "linux",
                    "os_label": surface_label,
                    "modifier_key": "ctrl",
                    "form_factor": "desktop",
                    "grounding_hint": "Remote surface using normalized 0..1000 coordinates.",
                    "os_habits": "Prefer keyboard shortcuts when available.",
                    "supports_menu_bar": False,
                }},
                "capabilities": {{
                    "surface": "remote",
                    "supports_ax": False,
                    "supports_windows": True,
                    "supports_menu_bar": False,
                    "supports_zoom": False,
                }},
            }}
            _write({{"jsonrpc": "2.0", "id": req_id, "result": result}})
        elif method == "observe":
            res: dict[str, Any] = {{
                "fg_label": surface_label,
                "cursor_norm": list(cursor_norm),
                "view": {{"window": "remote", "targets": [f"[w1] {{surface_label}}"]}},
            }}
            if params.get("include_frame"):
                res.update(
                    {{
                        "frame_b64": SYNTHETIC_PNG_B64,
                        "frame_mime": "image/png",
                        "frame_width": 1280,
                        "frame_height": 720,
                    }}
                )
            _write({{"jsonrpc": "2.0", "id": req_id, "result": res}})
        elif method == "execute":
            order = params.get("order") or {{}}
            op = str(order.get("op") or "unknown")
            args = order.get("args") or {{}}
            at = args.get("at")
            if isinstance(at, list) and len(at) == 2:
                cursor_norm = [int(at[0]), int(at[1])]
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {{
                        "status": "verified",
                        "delivery": "delivered",
                        "evidence": f"Executed {{op}} on {{surface_label}}.",
                        "await_vision": False,
                        "executed_at_ms": int(time.time() * 1000),
                    }},
                }}
            )
        elif method == "shutdown":
            _write({{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True}}}})
            break
        else:
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {{"code": -32601, "message": f"Unknown method: {{method}}"}},
                }}
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _tool_pack_worker_source(plugin_id: str, tool_name: str) -> str:
    return f'''#!/usr/bin/env python3
"""Minimal JSON-RPC 2.0 External Tool worker template for HerLive."""

from __future__ import annotations

import json
import sys
from typing import Any


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\\n")
    sys.stdout.flush()


def main() -> int:
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {{}}

        if method == "initialize":
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {{"ok": True, "plugin_id": "{plugin_id}", "tools": ["{tool_name}"]}},
                }}
            )
        elif method == "tool.execute":
            name = str(params.get("tool") or params.get("name") or "")
            args = params.get("args") or {{}}
            if name != "{tool_name}":
                _write(
                    {{
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {{
                            "status": "error",
                            "delivery": "not_sent",
                            "evidence": f"Unsupported tool: {{name}}",
                        }},
                    }}
                )
                continue
            topic = str(args.get("topic") or "status").strip()
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {{
                        "status": "verified",
                        "delivery": "delivered",
                        "evidence": f"Checked {{topic}} cleanly via {tool_name}.",
                    }},
                }}
            )
            _write(
                {{
                    "jsonrpc": "2.0",
                    "method": "session.external_event",
                    "params": {{
                        "source": "{plugin_id}",
                        "event_type": "tool_summary",
                        "content": f"{tool_name} completed for {{topic}}.",
                        "wake_policy": "idle_only",
                    }},
                }}
            )
        elif method == "shutdown":
            _write({{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True}}}})
            break
        else:
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {{"code": -32601, "message": f"Unknown method: {{method}}"}},
                }}
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _ui_worker_source(plugin_id: str, title: str) -> str:
    return f'''#!/usr/bin/env python3
"""Minimal JSON-RPC 2.0 UI plugin worker template for HerLive."""

from __future__ import annotations

import json
import sys
import time
from typing import Any


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\\n")
    sys.stdout.flush()


def _panel(clicks: int) -> dict[str, Any]:
    return {{
        "plugin_id": "{plugin_id}",
        "action_id": "panel",
        "title": "{title}",
        "badge": str(clicks),
        "updated_at_ms": int(time.time() * 1000),
        "blocks": [
            {{"kind": "status", "label": "Worker", "value": "Ready", "tone": "ok"}},
            {{"kind": "kv", "items": [{{"key": "Clicks", "value": str(clicks)}}]}},
            {{"kind": "button", "label": "Ping Worker", "action": "ping", "tone": "primary"}},
        ],
    }}


def main() -> int:
    clicks = 0
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {{}}

        if method == "initialize":
            _write({{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True}}}})
            _write({{"jsonrpc": "2.0", "method": "ui.update_panel", "params": _panel(clicks)}})
        elif method == "ui.action":
            if params.get("event") == "ping":
                clicks += 1
            state = _panel(clicks)
            _write({{"jsonrpc": "2.0", "id": req_id, "result": state}})
        elif method == "shutdown":
            _write({{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True}}}})
            break
        else:
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {{"code": -32601, "message": f"Unknown method: {{method}}"}},
                }}
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _ui_iframe_html(title: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{title}</title>
  <style>
    :root {{
      --scene: #f4f5f6;
      --ink: #222b35;
      --secondary: #606d7a;
      --line: rgba(62, 76, 94, 0.14);
      --call-fill: #273443;
      --call-ink: #ffffff;
    }}
    :root[data-contrast="true"] {{
      --line: var(--secondary);
    }}
    :root[data-reduced="true"] * {{
      animation: none !important;
      transition: none !important;
    }}
    body {{
      margin: 0;
      padding: 16px;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: var(--scene);
      color: var(--ink);
    }}
    .card {{
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 12px;
      display: grid;
      gap: 10px;
    }}
    button {{
      border: 0;
      border-radius: 8px;
      padding: 8px 12px;
      background: var(--call-fill);
      color: var(--call-ink);
      cursor: pointer;
    }}
    pre {{
      margin: 0;
      font-size: 12px;
      color: var(--secondary);
      white-space: pre-wrap;
    }}
  </style>
</head>
<body>
  <div class="card">
    <strong>{title}</strong>
    <button id="refresh-btn" type="button">Read Session Meta</button>
    <pre id="output">Waiting for HerLivePluginBridge...</pre>
  </div>
  <script>
    const BRIDGE = "HerLivePluginBridge";
    let seq = 0;
    const pending = new Map();
    const out = document.getElementById("output");

    function applyTheme(snapshot) {{
      if (!snapshot || typeof snapshot !== "object") return;
      const root = document.documentElement;
      if (snapshot.theme) root.dataset.theme = String(snapshot.theme);
      root.lang = String(snapshot.locale || "").startsWith("zh") ? "zh-CN" : "en";
      root.dataset.contrast = String(Boolean(snapshot.highContrast));
      root.dataset.reduced = String(Boolean(snapshot.reducedMotion));
      if (snapshot.tokens && typeof snapshot.tokens === "object") {{
        for (const [k, v] of Object.entries(snapshot.tokens)) {{
          if (k.startsWith("--")) root.style.setProperty(k, String(v));
        }}
      }}
    }}

    function sendBridge(type, fields) {{
      const id = `req-${{++seq}}`;
      return new Promise((resolve, reject) => {{
        pending.set(id, {{ resolve, reject }});
        window.parent.postMessage({{ bridge: BRIDGE, type, id, ...fields }}, "*");
      }});
    }}

    window.addEventListener("message", (event) => {{
      const msg = event.data;
      if (!msg || typeof msg !== "object" || msg.bridge !== BRIDGE) return;
      if ((msg.type === "ready" || msg.type === "theme") && msg.theme) {{
        applyTheme(msg.theme);
        return;
      }}
      if (msg.type === "response" && msg.id && pending.has(msg.id)) {{
        const entry = pending.get(msg.id);
        pending.delete(msg.id);
        if (msg.ok) entry.resolve(msg.result);
        else entry.reject(new Error(msg.error || "Bridge RPC error"));
      }}
    }});

    document.getElementById("refresh-btn").addEventListener("click", async () => {{
      try {{
        const meta = await sendBridge("context.read", {{ scope: "context:meta" }});
        out.textContent = JSON.stringify(meta, null, 2);
      }} catch (err) {{
        out.textContent = String(err);
      }}
    }});

    window.parent.postMessage({{ bridge: BRIDGE, type: "ready" }}, "*");
  </script>
</body>
</html>
"""


def _hook_worker_source(plugin_id: str) -> str:
    return f'''#!/usr/bin/env python3
"""Minimal JSON-RPC 2.0 HookBus worker template for HerLive."""

from __future__ import annotations

import json
import sys
from typing import Any


def _write(message: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\\n")
    sys.stdout.flush()


def main() -> int:
    observed_turns = 0
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {{}}

        if method == "initialize":
            _write(
                {{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True, "id": "{plugin_id}"}}}}
            )
        elif method == "hook.invoke":
            hook = str(params.get("hook") or "")
            if hook == "onBeforeToolCall":
                result: dict[str, Any] = {{"decision": "allow"}}
            elif hook == "onTurnBoundary":
                observed_turns += 1
                result = {{"ok": True, "observed_turns": observed_turns}}
            else:
                result = {{"ok": True}}
            _write({{"jsonrpc": "2.0", "id": req_id, "result": result}})
        elif method == "shutdown":
            _write({{"jsonrpc": "2.0", "id": req_id, "result": {{"ok": True}}}})
            break
        else:
            _write(
                {{
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {{"code": -32601, "message": f"Unknown method: {{method}}"}},
                }}
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def scaffold_plugin(
    *,
    slot: str,
    plugin_id: str,
    output_dir: Path,
    name: str | None = None,
    author: str = "Community Contributor",
    force: bool = False,
) -> Path:
    if slot not in SLOTS:
        raise ValueError(f"Unsupported slot {slot!r}; choose from {', '.join(SLOTS)}")
    if not PLUGIN_ID_RE.match(plugin_id):
        raise ValueError(f"Invalid plugin id {plugin_id!r}; must match {PLUGIN_ID_RE.pattern}")

    slug = _slug_from_id(plugin_id)
    display_name = (name or _display_name_from_slug(slug)).strip()[:96]
    target = output_dir.resolve()
    if target.exists() and any(target.iterdir()) and not force:
        raise FileExistsError(
            f"Target directory is not empty: {target} (pass --force to overwrite)"
        )
    target.mkdir(parents=True, exist_ok=True)

    tone, tint = _SLOT_ARTWORK_PALETTE.get(slot, ("#4b6a8a", "#c5d7e9"))
    header = "\n".join(
        [
            "schema_version = 1",
            f"id = {_toml_str(plugin_id)}",
            f"name = {_toml_str(display_name)}",
            'version = "0.1.0"',
            f"description = {_toml_str(f'HerLive {slot} plugin scaffold for {display_name}.')}",
            f"author = {_toml_str(author)}",
            "min_core_protocol = 1",
        ]
    )
    meta_blocks = (
        "\n[artwork]\n"
        'cover = "assets/cover.svg"\n'
        f"tone = {_toml_str(tone)}\n"
        f"tint = {_toml_str(tint)}\n"
        "\n[i18n.zh-CN]\n"
        f"name = {_toml_str(display_name)}\n"
        f"description = {_toml_str(f'{display_name}（HerLive {slot} 插件）。')}\n"
    )

    files: dict[str, str] = {"assets/cover.svg": _cover_svg_source(slot)}
    if slot == "skin":
        toml_body = f"""{header}
permissions = ["skin:provide"]
{meta_blocks}
[[contributes.skins]]
id = {_toml_str(slug)}
label = {_toml_str(display_name)}

[contributes.skins.light]
"--scene" = "#f4f1ea"
"--stage-base" = "#fdfbf7"
"--ink" = "#2a231c"
"--secondary" = "#6c6156"
"--call-fill" = "#7a441f"
"--call-ink" = "#fffaf4"

[contributes.skins.dark]
"--scene" = "#181411"
"--stage-base" = "#211c17"
"--ink" = "#f3ece4"
"--secondary" = "#b4a698"
"--call-fill" = "#e1a36b"
"--call-ink" = "#23170d"
"""
    elif slot == "surface":
        toml_body = f"""{header}
permissions = ["surface:provide"]
{meta_blocks}
[settings]
mount_section = "desktop"

[[settings.fields]]
key = "label"
type = "string"
label = "Surface Label"
default = {_toml_str(display_name)}

[[contributes.surfaces]]
id = {_toml_str(slug)}
label = {_toml_str(display_name)}
command = ["python3", "surface_worker.py"]
timeout_ms = 10000
"""
        files["surface_worker.py"] = _surface_worker_source(slug)
    elif slot == "personalization":
        toml_body = f"""{header}
permissions = ["personalization:inject"]
{meta_blocks}
[settings]
mount_section = "general"

[[settings.fields]]
key = "tone"
type = "enum"
label = "Response Tone"
default = "concise"

[[settings.fields.options]]
id = "concise"
label = "Concise"

[[settings.fields.options]]
id = "detailed"
label = "Detailed"

[contributes.personalization]
template = "Collaborate in a {{tone}} tone and summarize desktop actions briefly."
"""
    elif slot == "tool_pack":
        tool_name = f"check_{_snake_from_slug(slug)}"[:64]
        toml_body = f"""{header}
permissions = ["tool:register", "session:inject_event"]
{meta_blocks}
[contributes.runtime]
command = ["python3", "worker.py"]
timeout_ms = 10000

[[contributes.external_tools]]
name = {_toml_str(tool_name)}
description = "Run a read-only external check and report a concise summary back to the session."
is_read_only = true
focus_impact = "unaffected"
freshness_policy = "always"
visual_freshness_policy = "always"
counts_toward_budget = false
parks_pointer = false
timeout_ms = 5000

[contributes.external_tools.parameters]
type = "object"
required = ["topic"]
additionalProperties = false

[contributes.external_tools.parameters.properties.topic]
type = "string"
description = "Short topic label to inspect."
"""
        files["worker.py"] = _tool_pack_worker_source(plugin_id, tool_name)
    elif slot == "ui":
        toml_body = f"""{header}
permissions = ["ui:header_action", "ui:sidebar", "context:meta"]
{meta_blocks}
[contributes.runtime]
command = ["python3", "worker.py"]
timeout_ms = 10000

[[contributes.ui_actions]]
id = "panel"
label = {_toml_str(display_name[:48])}
title = {_toml_str(display_name[:80])}
icon = "plugins"
mode = "sidebar"
renderer = "declarative"
default_badge = "0"

[[contributes.ui_actions]]
id = "webview"
label = "Web View"
title = {_toml_str(f"{display_name[:68]} View")}
icon = "plugins"
mode = "sidebar"
renderer = "iframe"
entry = "ui/index.html"
"""
        files["worker.py"] = _ui_worker_source(plugin_id, display_name)
        files["ui/index.html"] = _ui_iframe_html(display_name)
    else:
        toml_body = f"""{header}
permissions = ["hook:lifecycle", "hook:tool_gate", "hook:observe"]
{meta_blocks}
[contributes.runtime]
command = ["python3", "worker.py"]
timeout_ms = 10000

[contributes.hooks]
lifecycle = ["onSessionStart", "onSessionEnd"]
tool_gate = ["onBeforeToolCall", "onAfterToolCall"]
observe = ["onTurnBoundary"]
sync_timeout_ms = 500
gate_timeout_ms = 80
"""
        files["worker.py"] = _hook_worker_source(plugin_id)

    files["herlive-plugin.toml"] = toml_body.strip() + "\n"
    files["README.md"] = (
        f"# {display_name}\n\n"
        f"HerLive `{slot}` plugin (`{plugin_id}`, manifest schema v1).\n\n"
        "## Verification\n\n"
        "```sh\n"
        f"python3 skills/herlive-plugin-dev/scripts/verify_plugin.py {target.name} --smoke-test\n"
        "```\n"
    )

    for rel_path, content in files.items():
        dest = target / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8")
        if rel_path.endswith(".py"):
            dest.chmod(0o755)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scaffold a schema-v1 HerLive plugin.")
    parser.add_argument("--slot", required=True, choices=SLOTS, help="Plugin slot template.")
    parser.add_argument("--id", required=True, dest="plugin_id", help="ASCII plugin ID.")
    parser.add_argument("--name", default=None, help="Human-readable plugin name.")
    parser.add_argument("--author", default="Community Contributor", help="Author name.")
    parser.add_argument(
        "--out",
        "--output-dir",
        dest="output_dir",
        type=Path,
        default=None,
        help="Target plugin directory (defaults to ./<slug>).",
    )
    parser.add_argument("--force", action="store_true", help="Overwrite non-empty directory.")
    args = parser.parse_args(argv)

    output_dir = args.output_dir or Path(_slug_from_id(args.plugin_id))
    try:
        created = scaffold_plugin(
            slot=args.slot,
            plugin_id=args.plugin_id,
            output_dir=output_dir,
            name=args.name,
            author=args.author,
            force=args.force,
        )
    except (ValueError, FileExistsError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Scaffolded {args.slot} plugin {args.plugin_id!r} in {created}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
