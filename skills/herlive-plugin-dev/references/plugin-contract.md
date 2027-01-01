# HerLive Plugin Contract Reference (Schema v1, ADR-013)

Authoritative wire and manifest reference synchronized with `server/contracts/plugins.py`, `server/providers/cua/rpc_surface.py`, `client/src/protocol/types.ts`, and `client/src/protocol/workspace.ts`.

---

## 1. `herlive-plugin.toml` Top-Level Schema (`schema_version = 1`)

All tables enforce strict keys in `verify_plugin.py` (while the host runtime uses `extra="ignore"` on top-level manifest/contributes and per-entry tolerant registry parsing for forward compatibility). All wire/disk identifiers are strictly ASCII.

| Field | Type | Constraints |
| --- | --- | --- |
| `schema_version` | `int` | Required, literal `1` |
| `id` | `str` | Required, regex `^[a-z0-9][a-z0-9._-]{0,63}$` |
| `name` | `str` | Required, non-empty, max `96` chars |
| `version` | `str` | Required, non-empty, max `96` chars |
| `description` | `str` | Optional, default `""` |
| `author` | `str` | Optional, default `""` |
| `readme` | `str \| null` | Optional relative `.md` path (top-level or under `docs/`, UTF-8, `<= 64 KB`, no symlinks) |
| `min_core_protocol` | `int` | Optional, default `1`, must be `>= 1` (enforced at load, install, and auto-update) |
| `min_host_api` | `int` | Optional, default `1`, must be `>= 1` (current host API = `2`; enforced at load, install, and auto-update) |
| `permissions` | `list[str]` | Subset of the 25 permissions below |
| `[settings]` | table | `mount_section` (`general \| appearance \| pointer \| desktop \| models \| plugins`, default `plugins`) + `[[settings.fields]]` |
| `[contributes]` | table | `skins`, `pointer_packs`, `surfaces`, `asr_providers`, `tts_providers`, `audio_bridges`, `personalization`, `talker_presets`, `external_tools`, `hooks`, `ui_actions`, `runtime` |

### `[[settings.fields]]`

- `key`: regex `^[a-zA-Z][a-zA-Z0-9_]{0,47}$` (unique within plugin)
- `type`: `"boolean" | "enum" | "string" | "number" | "slider" | "secret" | "color" | "path"`
- `label`: non-empty, max `80` chars; optional `description`, `placeholder`, `default`, `min`, `max`, `step`
- `binds_to`: optional declarative host binding target (unique within plugin): `"pointer_pack.physics_preset" | "pointer_pack.tap_vfx_enabled" | "pointer_pack.applies_to"`
- `enum` requires non-empty `options = [{id, label}]` with unique ASCII slug IDs (`^[a-z0-9][a-z0-9_-]{0,47}$`); `default` defaults to first option ID.
- `secret` fields ignore/forbid hardcoded defaults (`default = None`), persist exclusively in `0600 credentials.yaml`, and are excluded from `{key}` personalization templates.

---

## 2. All 25 Permissions

| Category | Exact Permission IDs |
| --- | --- |
| **Context Read** | `context:meta`, `context:transcript`, `context:notes`, `context:history`, `context:screen`, `context:debug_surface` |
| **Slots** | `surface:provide`, `provider:register`, `skin:provide`, `pointer:provide`, `personalization:inject`, `tool:register` |
| **Session & Hooks** | `session:inject_event`, `session:user_input`, `hook:lifecycle`, `hook:tool_gate`, `hook:observe` |
| **Workspace UI** | `ui:header_action`, `ui:sidebar`, `ui:modal`, `ui:stage`, `ui:activity_tray` |
| **Speech, Audio & Network** | `asr:lexicon`, `audio:bridge`, `network:outbound` |

### Mandatory Permission Coupling

- `contributes.skins` -> requires `skin:provide`
- `contributes.pointer_packs` -> requires `pointer:provide`
- `contributes.surfaces` -> requires `surface:provide`
- `contributes.personalization` -> requires `personalization:inject`
- `contributes.talker_presets` / `contributes.asr_providers` / `contributes.tts_providers` -> requires `provider:register`
- `contributes.audio_bridges` -> requires `audio:bridge`
- `contributes.external_tools` -> requires `tool:register` **and** `[contributes.runtime]`
- `contributes.hooks.lifecycle` -> requires `hook:lifecycle` **and** `[contributes.runtime]`
- `contributes.hooks.tool_gate` -> requires `hook:tool_gate` **and** `[contributes.runtime]`
- `contributes.hooks.observe` -> requires `hook:observe` **and** `[contributes.runtime]`
- `contributes.ui_actions` -> requires `ui:header_action`, plus `ui:sidebar` for `mode = "sidebar"`, `ui:modal` for `mode = "modal"`, and `ui:stage` for `mode = "stage"`
- `ui.update_activities` / `activity.action` -> requires `ui:activity_tray`
- `asr.update_lexicon` -> requires `asr:lexicon`
- `session.user_input` -> requires `session:user_input`

---

## 3. `SkinContribution` & `ALLOWED_SKIN_CSS_VARS` (23 Tokens)

Each `[[contributes.skins]]` requires `id` (`^[a-z0-9][a-z0-9_-]{0,47}$`), `label` (max `64` chars), and at least one non-empty `light` or `dark` token table.

Allowed CSS variable keys (exact set of 23):

```text
--scene            --stage-base       --stage-warm       --stage-cool
--ink              --secondary        --call-fill        --call-ink
--hangup-ink       --hangup-fill      --focus-shade      --control-hover
--control-pressed  --surface-inset    --settings-surface --settings-nav
--settings-divider --surface          --line             --faint
--liquid-tint      --liquid-solid     --edge-outer
```

CSS value safety rules: non-empty, max `128` chars, must not contain `;`, `{`, `}`, `<`, `>`, `@`, `\`, `url(`, `expression(`, or `javascript:` (case-insensitive).

### `[[contributes.pointer_packs]]` (`PointerPackContribution`)

Max `16` pointer packs per plugin, unique ASCII slug IDs (`^[a-z0-9][a-z0-9_-]{0,47}$`), requires `pointer:provide`. Plugin pointer packs are strictly declarative `custom_svg` packs (first-party sculpted styles live in HerLive core). Settings fields can bind directly to pointer-pack parameters using `binds_to` (`"pointer_pack.physics_preset"`, `"pointer_pack.tap_vfx_enabled"`, `"pointer_pack.applies_to"`).

| Field | Type / Default | Constraints |
| --- | --- | --- |
| `id`, `label` | `str` | Unique ASCII slug `id` (never collide with built-ins), non-empty `label` |
| `archetype` | `"custom_svg"` (`"custom_svg"`) | Only `"custom_svg"` is valid for plugin pointer packs |
| `applies_to` | `"both" \| "desktop" \| "stage"` (`"both"`) | Surface scope |
| `hotspot` | `[float, float]` (`[0.04, 0.04]`) | Normalized `[x, y]` in `[0.0, 1.0]` |
| `scale` | `float` (`1.0`) | Range `0.6..1.6` |
| `tap_vfx` | `"none" \| "ripple" \| "star_tap" \| "pop_heart"` (`"ripple"`) | Tap visual effect |
| `palette` | table | Optional 5-color hex overrides (`primary`, `secondary`, `shadow`, `ink`, `accent`) |
| `physics` | table | Optional `{stiffness: 180..1200, damping: 10..60, mass: 0.4..2.0, squash: 0..1.8}` |
| `svg` | table (required) | `{asset: "assets/*.svg", dark_asset?: "assets/*.svg", rotate_with_velocity?: bool}`; self-contained UTF-8 SVG `<= 64 KB` with `viewBox` |

---

## 4. `ExternalToolContribution`

Max `64` tools per plugin, unique names, requires `[contributes.runtime]` and `tool:register`.

| Field | Type / Default | Constraints |
| --- | --- | --- |
| `name` | `str` | Regex `^[a-z][a-z0-9_]{0,63}$`, must NOT collide with `RESERVED_BUILTIN_TOOLS` |
| `description` | `str` | Non-empty, max `600` chars |
| `parameters` | JSON Schema object | `{"type": "object", "properties": {...}, "required": [...], "additionalProperties": bool}` |
| `is_read_only` | `bool` (`true`) | Risk tier `0` when `true` |
| `focus_impact` | `"unaffected" \| "takeover" \| "mutation"` (`"unaffected"`) | Focus scheduling policy in Core `Operator` |
| `freshness_policy` | `"current_only" \| "current_or_extended" \| "read_only_same_turn" \| "always"` (`"current_only"`) | Revision freshness gate |
| `visual_freshness_policy` | `"always" \| "current_or_minor"` (`"always"`) | Visual staleness policy |
| `counts_toward_budget` | `bool` (`false`) | Whether execution consumes turn action budget |
| `parks_pointer` | `bool` (`false`) | Whether pointer parks during execution |
| `timeout_ms` | `int` (`7500`) | Range `1000..60000` |

Reserved built-in tool names (24, forbidden for external tools): `click`, `clipboard_read`, `clipboard_write`, `dismiss`, `drag`, `draw`, `finish`, `inspect`, `invoke_menu`, `lookback`, `note`, `open_app`, `point`, `press`, `render`, `scroll`, `set_window_frame`, `speak`, `switch_window`, `timer`, `type`, `wait`, `watch`, `zoom`.

---

## 5. `HookContribution`

| Field | Allowed Values / Bounds | Default |
| --- | --- | --- |
| `lifecycle` | `onSessionStart`, `onBeforeCompact`, `onAfterCompact`, `onSessionEnd` | `[]` |
| `tool_gate` | `onBeforeToolCall`, `onAfterToolCall` | `[]` |
| `observe` | `onTranscriptUpdate`, `onTurnBoundary`, `onViewChanged`, `onObservation`, `onAssistantResponse`, `onPointerActivity`, `onSubagentEvent` | `[]` |
| `sync_timeout_ms` | `20..2000` | `500` |
| `gate_timeout_ms` | `10..500` | `80` |

Gate decisions: `"allow" | "deny" | "require_approval"` with **Deny-Overrides** across plugins. Risk tiers: `0` (read-only), `1` (visual hint: `point`, `draw`, `dismiss`, `speak`, `render`), `2` (input mutation). Hooks cannot silently escalate risk tier.

---

## 6. `UiActionContribution` & Declarative Blocks

| Field | Type / Default | Constraints |
| --- | --- | --- |
| `id`, `icon` | `str` (`icon = "plugins"`) | Regex `^[a-z0-9][a-z0-9_-]{0,47}$`, `id` unique within plugin |
| `label` | `str` | Non-empty, max `48` chars |
| `title` | `str` (defaults to `label`) | Max `80` chars |
| `icon_path` | `str \| null` | Optional SVG path `d` attribute, max `512` chars, regex `^[MmLlHhVvCcSsQqTtAaZz0-9.,\s+-]+$` |
| `mode` | `"sidebar" \| "modal" \| "stage"` (`"sidebar"`) | Requires `ui:sidebar`, `ui:modal`, or `ui:stage` respectively |
| `renderer` | `"declarative" \| "iframe"` (`"declarative"`) | `iframe` requires `entry` |
| `entry` | `str \| null` | Safe relative POSIX path under `ui/` ending in `.html` or `.htm` |
| `default_badge` | `str` (`""`) | Max `16` chars |

### Declarative `PluginPanelState` & Block Union

```json
{
  "plugin_id": "herlive.task-radar-assistant",
  "action_id": "radar",
  "title": "Task Radar",
  "badge": "2",
  "updated_at_ms": 1735625000000,
  "data": {"custom_state": "optional JSON object <= 256 KB for iframe UIs"},
  "blocks": [
    {"kind": "status", "label": "Worker", "value": "Online", "tone": "ok"},
    {"kind": "markdown", "text": "Summary text"},
    {"kind": "kv", "items": [{"key": "Mode", "value": "structured"}]},
    {"kind": "list", "title": "Tasks", "items": [{"title": "Audit logs", "subtitle": "Done", "badge": "done"}]},
    {"kind": "input", "id": "new_task", "label": "Queue task", "action": "add_task", "placeholder": "Title...", "submit_label": "Add"},
    {"kind": "button", "label": "Clear completed", "action": "clear_completed", "tone": "secondary"}
  ]
}
```

---

## 7. JSON-RPC 2.0 Worker Protocols (Newline-Delimited Over Stdio)

Every message is a single UTF-8 JSON object terminated by `\n`. Workers MUST flush `stdout` after every line and write diagnostic logs only to `stderr`.

### 7.1 Runtime Plugin Worker (`[contributes.runtime]`)

**Host -> Worker requests & notifications** (`{"jsonrpc":"2.0","id":N,"method":...,"params":{...}}`; notifications omit `"id"`):

| Method | Params | Expected Result |
| --- | --- | --- |
| `initialize` | `{"protocol_version": 1, "host_api_version": 2, "host_capabilities": [str], "plugin_id": str, "locale": str, "data_dir"?: str, "settings": {...}, "permissions": [str]}` | `{"ok": true, ...}` |
| `settings.updated` (notification) | `{"settings": {...}}` | None (hot-reload settings live in-place without restarting worker or child subprocesses; push updated `ui.update_panel` if applicable) |
| `tool.execute` | `{"tool": str, "action_id": str, "generation": int, "args": {...}}` | `{"status": "verified"\|"error"\|"not_sent"\|"unknown", "delivery": "delivered"\|"not_sent", "evidence": str, "error_code"?: str}` |
| `hook.invoke` | `{"hook": str, "payload": {...}}` | For `onBeforeToolCall`: `{"decision": "allow"\|"deny"\|"require_approval", "reason"?: str, "args"?: {...}}`; `onSessionStart`: `{"custom_instructions"?: str}`; `onBeforeCompact`: `{"pinned_facts"?: [str]}`; `onAfterToolCall`: `{"append_evidence"?: str}`; others: `{"ok": true}` |
| `ui.action` | `{"action_id": str, "event": str, "payload": {...}}` | `PluginPanelState` object (or `{"panel": PluginPanelState}`) or `null` |
| `activity.action` | `{"activity_id": str, "action": "approve"\|"deny"\|"reply"\|"focus", "approval_id"?: str, "text"?: str}` | `{"ok": bool, "error"?: str, "items"?: [LiveActivityItem]}` |
| `shutdown` | `{}` | `{"ok": true}` (flush reply, cancel timers, exit `0`) |

**Worker -> Host notifications & requests** (no `"id"` for notifications; include `"id"` when awaiting a reply):

| Method | Params | Required Permission |
| --- | --- | --- |
| `ui.update_panel` | `PluginPanelState` (`action_id`, `title`, `badge`, `blocks`, `data` (optional JSON object <= 256 KB), `updated_at_ms`) | `ui:header_action` + (`ui:sidebar`, `ui:modal`, or `ui:stage`) |
| `ui.update_activities` | `{"items": [LiveActivityItem]}` (`id`, `plugin_id`, `title`, `badge`, `subtitle`, `icon` default `"plugins"`, `icon_path`, `status`, `stage_action_id`, `entries` with localized `entry.meta`, `pending_approval`, `can_reply` default `false`, `updated_at_ms`) | `ui:activity_tray` |
| `asr.update_lexicon` | `{"entries": [AsrLexiconEntry]}` (max `2,000` entries: `canonical`, `aliases`, `blacklist`, `apps`, `pinned`, `phonetic`, `is_snippet`, `boost`) | `asr:lexicon` |
| `session.external_event` | `{"event_id"?: str, "event_type"?: str, "content": str (<=2000 chars), "wake_policy": "idle_only"\|"next_turn"\|"urgent"}` | `session:inject_event` |
| `session.user_input` | `{"text": str (<=1024 chars), "closed"?: bool}` (submits canonical user text turn) | `session:user_input` |
| `context.read` | `{"scope": "context:meta"\|..., "params"?: {...}}` | Declared `context:*` permission |

### 7.2 Surface Plugin Worker (`[[contributes.surfaces]]`, `RpcSurfaceProvider`)

**Host -> Worker requests & notifications**:

| Method | Params | Expected Result |
| --- | --- | --- |
| `initialize` | `{"protocol_version": 1, "host_api_version": 2, "host_capabilities": [str], "surface_id": str, "locale": str, "data_dir"?: str, "settings": {...}}` | `{"environment": {...}, "capabilities": {...}, "features"?: ["push_frames", "watch_stream"]}` |
| `observe` | `{"include_frame": bool, "force_frame": bool, "query": str\|null, "max_depth": int\|null, "ax_timeout_ms": int, "wait_ms": int}` | `{"fg_label": str, "cursor_norm": [x, y]\|null, "frame_b64"?: str, "frame_mime"?: str, "frame_width"?: int, "frame_height"?: int, "view": {"window": str, "targets": [str]}}` |
| `execute` | `{"order": {"op": str, "args": {...}}}` | `{"status": str, "delivery": str, "evidence": str, "await_vision"?: bool, "needs_vision_refresh"?: bool, "settle_intent"?: str, "settle_hint_ms"?: int, "l2_images"?: [{"kind": "zoom", "crop_b64": str, "width": int, "height": int, "region": [x1,y1,x2,y2]}], "screen_update"?: {...}, "error_code"?: str, "executed_at_ms"?: int}` |
| `surface.watch_stream` (notification) | `{"active": bool, "box_norm"?: [x1, y1, x2, y2]}` (sent only when worker advertises `"watch_stream"`) | None |
| `shutdown` | `{}` | `{"ok": true}` (flush reply and exit `0`) |

**Worker -> Host notifications**:

- `surface.frame_dirty`: `{"fg_label"?: str, "frame_b64": str, "frame_width": int, "frame_height": int, "frame_mime"?: str, "captured_at_ms"?: int, "view"?: {...}}` — enables push-stream mode (`has_push_stream = True`), eliminates 1.2s polling, and feeds `watch` / `sync_live_frame_if_changed`.

All coordinates (`cursor_norm`, `at`, `rect`) use top-left normalized `0..1000` integers.

### 7.3 Speech Providers (`[[contributes.asr_providers]]`, `[[contributes.tts_providers]]`) & Audio Bridges (`[[contributes.audio_bridges]]`)

- **ASR (`RpcAsrProvider`)**: Host calls `initialize` (`sample_rate: 16000`), notifies `audio.chunk` (`{pcm_b64, sample_rate}`), `turn.begin`, `turn.end`, `context.update` (`{context}`), and `shutdown`. Worker emits `asr.partial` (`{text, stable?, cues?}`) notifications.
- **TTS (`RpcTtsProvider`)**: Host calls `initialize` (`sample_rate: 24000`), calls `synthesize` (`{stream_id, text, style?}` -> returns `{streamed: true}` or `{pcm_b64}`), and `shutdown`. Worker streams `tts.chunk` (`{stream_id, pcm_b64?, final?}`) notifications.
- **Audio Bridge (`RpcAudioBridge`, permission `audio:bridge`)**: Host calls `initialize` (`uplink_sample_rate: 16000`, `downlink_sample_rate: 24000`, `supports_uplink`, `supports_downlink`, `downlink_mode`), notifies `audio.downlink` (`{answer_id, part, rate, start, final, pcm_b64}`), `audio.speak_text` (`{answer_id, part, text}` when `downlink_mode = "text"`), `audio.cancel`, and `shutdown`. Worker notifies `audio.uplink` (`{pcm_b64}` 16 kHz PCM16) and `audio.playback` (`{answer_id, part, status}`).

---

## 8. `HerLivePluginBridge` (`postMessage` Protocol for Sandboxed `iframe`)

Every message uses `bridge: "HerLivePluginBridge"` over `window.parent.postMessage(...)` and `window.addEventListener("message", ...)`.

**Host Chrome vs Canvas Rule**: In all modes (`stage`, `sidebar`, `modal`), HerLive owns the standardized top header bar (macOS traffic-light clearance, collapsed sidebar toggle, draggable titlebar region, live-call return pill, and persistent right-sidebar/modal icons). The iframe renders edge-to-edge directly below the Host top bar and must **never** draw its own window titlebar or traffic-light offset. Use `chrome.update` to synchronize dynamic titles, subtitles, badges, or up to 3 compact header actions.

### Host -> Iframe Messages

- **Initial handshake**: `{"bridge": "HerLivePluginBridge", "type": "ready", "protocol_version": 1, "capabilities": [str], "plugin_id": str, "action_id": str, "mode": "sidebar"|"modal"|"stage", "theme": {"theme": "light"|"dark", "skin": str, "locale": str, "reducedMotion": bool, "highContrast": bool, "tokens": {"--scene": "...", ...}}}`
- **Theme sync**: `{"bridge": "HerLivePluginBridge", "type": "theme", "theme": {"theme": "light"|"dark", "skin": str, "locale": str, "reducedMotion": bool, "highContrast": bool, "tokens": {"--scene": "...", ...}}}`
- **Panel state update**: `{"bridge": "HerLivePluginBridge", "type": "panel", "panel": PluginPanelState}`
- **Host top-bar action click**: `{"bridge": "HerLivePluginBridge", "type": "chrome.action", "action_id": str}`
- **Correlated response**: `{"bridge": "HerLivePluginBridge", "type": "response", "id": "<req_id>", "ok": true, "result": ...}` or `{"bridge": "HerLivePluginBridge", "type": "response", "id": "<req_id>", "ok": false, "error": "..."}`

### Iframe -> Host Messages

- **Ready signal**: `{"bridge": "HerLivePluginBridge", "type": "ready"}`
- **Update Host top-bar chrome** (`id` optional; omit for fire-and-forget or pass `id` for correlated ack): `{"bridge": "HerLivePluginBridge", "type": "chrome.update", "id"?: "<req_id>", "title"?: str (<=80), "subtitle"?: str (<=96), "badge"?: str (<=24), "actions"?: [{"id": str, "label": str (<=24), "icon"?: str, "disabled"?: bool}] (<=3)}`
- **Read context**: `{"bridge": "HerLivePluginBridge", "type": "context.read", "id": "<req_id>", "scope": "context:meta" | "context:transcript" | "context:notes" | "context:history" | "context:screen" | "context:debug_surface", "params"?: {...}}`
- **Invoke UI action**: `{"bridge": "HerLivePluginBridge", "type": "plugin.invoke", "id": "<req_id>", "event": str, "payload"?: {...}}`
- **Inject external event**: `{"bridge": "HerLivePluginBridge", "type": "session.inject_event", "id": "<req_id>", "content": str, "event_type"?: str, "wake_policy"?: "idle_only" | "next_turn" | "urgent"}`
- **Close host modal dialog** (e.g. on `Escape` inside a `mode = "modal"` iframe): `{"bridge": "HerLivePluginBridge", "type": "modal.close"}`

---

## 9. `PluginRegistryDocument` (Schema v1 for `HerLive/HerLive-Plugins`)

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-31T00:00:00Z",
  "registry_url": "https://herlive.github.io/HerLive-Plugins/registry.json",
  "plugins": [
    {
      "id": "herlive.amber-atelier-skin",
      "name": "Amber Atelier",
      "version": "1.0.0",
      "description": "Warm light and dark semantic palette.",
      "author": "HerLive Team",
      "trust": "official",
      "slots": ["skin"],
      "permissions": ["skin:provide"],
      "source_url": "https://github.com/HerLive/HerLive-Plugins/tree/main/plugins/amber-atelier-skin",
      "archive_url": "https://herlive.github.io/HerLive-Plugins/packages/herlive.amber-atelier-skin-1.0.0.zip",
      "sha256": null,
      "min_core_protocol": 1,
      "homepage": "https://herlive.github.io/HerLive-Plugins/#herlive.amber-atelier-skin",
      "readme_url": "https://herlive.github.io/HerLive-Plugins/docs/herlive.amber-atelier-skin.md",
      "i18n": {
        "zh-CN": {
          "name": "琥珀工坊",
          "description": "以温润的纸白和深琥珀色为工作区配色，提供浅色和深色两套主题。",
          "readme_url": "https://herlive.github.io/HerLive-Plugins/docs/herlive.amber-atelier-skin.zh-CN.md"
        }
      },
      "artwork": {
        "cover_url": "https://herlive.github.io/HerLive-Plugins/covers/herlive.amber-atelier-skin.svg",
        "cover_dark_url": "https://herlive.github.io/HerLive-Plugins/covers/herlive.amber-atelier-skin-dark.svg",
        "tone": "#94623e",
        "tint": "#ead7bb"
      }
    }
  ]
}
```

---

## 10. Optional `[artwork]`, `[i18n.<locale>]` & Markdown READMEs

- **`[artwork]`**: `{ cover?: "assets/*.svg|png|webp", cover_dark?: "assets/*.svg|png|webp", tone?: "#hex", tint?: "#hex" }`. SVG covers must be UTF-8, `<= 64 KB`, include `viewBox` (recommended `0 0 120 120` `1:1` App Squircle), and contain zero active elements (`<script>`, `<foreignObject>`, `on*=`, external URLs). Raster PNG/WebP covers are capped at `256 KB`. See [`artwork-guide.md`](artwork-guide.md).
- **`[i18n.<locale>]`**: Optional BCP-47 locale map (up to 16 locales, e.g. `[i18n.zh-CN]`) with keys `name`, `description`, `readme`, `skins` (`{ <skin_id> = "..." }`), `pointer_packs` (`{ <pack_id> = "..." }`), `surfaces` (`{ <surface_id> = "..." }`), `settings.<field_key>` (`{ label, description, placeholder, options }`), and `ui_actions.<action_id>` (`{ label, title }`). Missing fields fall back to top-level defaults.
- **Bilingual Markdown READMEs (`readme`, `[i18n.<locale>].readme`, `readme_url`)**: Plugins may ship a default Markdown README (`readme = "README.md"` or `"docs/README.md"`, or an implicit root `README.md`) plus per-locale overrides under `[i18n.<locale>].readme` (e.g. `"docs/README.zh-CN.md"`). Every README path must be a top-level `.md` file or a relative `.md` file under `docs/`, UTF-8 encoded, `<= 64 KB`, and symlink-free. Resolution checks locale-matched `[i18n.<locale>].readme` (exact tag, case-insensitive tag, then language prefix), then top-level `readme`, then root `README.md`.
- **Inline README Screenshots (`assets/*.webp|png|svg`)**: README files may reference local screenshots using plugin-root-relative Markdown image links `![alt](assets/preview.webp)` (or `./assets/...`). Targets must reside under `assets/`, avoid symlinks, and pass artwork validation (`<= 256 KB` for `.webp`/`.png`, `<= 64 KB` self-contained `.svg`); the host rewrites verified references to `/plugins/<plugin_id>/assets/...` and leaves broken or unsafe links unrewritten.
- **Remote Registry Previews (`readme_url` & `plugin_read_readme`)**: `PluginRegistryEntry` and `PluginRegistryLocaleSummary` support optional `readme_url` (`https://`, `<= 64 KB`, strict UTF-8) for pre-install documentation previews. The `plugin_read_readme` WebSocket RPC (`{plugin_id, locale?, readme_url?}`) reads the installed plugin's local README first, falls back to fetching `readme_url`, and returns `{"markdown": "", "source": "none"}` when unavailable.
