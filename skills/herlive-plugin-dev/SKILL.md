---
name: herlive-plugin-dev
description: Build, verify, smoke-test, and package schema-v1 HerLive plugins (`herlive-plugin.toml`) across skins, remote RPC surfaces, personalization, Talker presets, external tools, HookBus handlers, and declarative/iframe workspace UI panels.
---

# HerLive Plugin Development Skill (`herlive-plugin-dev`)

Use this skill whenever designing, scaffolding, implementing, testing, or publishing a HerLive plugin (`herlive-plugin.toml`, `schema_version = 1`, ADR-013). Always consult [`references/plugin-contract.md`](references/plugin-contract.md) for exact field regexes, enums, permissions, and wire payloads, and [`references/artwork-guide.md`](references/artwork-guide.md) when crafting custom gallery cover artwork.

## Step 0: Self-Update Check (Mandatory First Step)

Before authoring or editing a plugin, run the built-in self-updater so your local contract reference and validator scripts match the latest HerLive schema:

```sh
python3 <skill-dir>/scripts/check_update.py
```

The script uses a `2.0 s` HTTP timeout, caches `ETag` in `.etag` (`304 Not Modified` fast-path), verifies exact SHA-256 checksums for every file into a staging directory before atomic replacement inside `<skill-dir>` only, rejects path traversal (`..`) and symlinks, and exits `0` silently when offline.

## Step 1: Choose the Right Slot(s)

A single `herlive-plugin.toml` may combine multiple orthogonal slots. Pick the narrowest set of slots and permissions needed:

| Goal | Slot / Manifest Key | Required Permission(s) | Runtime Subprocess? |
| --- | --- | --- | --- |
| Custom light/dark workspace palette | `[[contributes.skins]]` | `skin:provide` | No |
| Custom SVG pointer pack with spring physics & tap VFX | `[[contributes.pointer_packs]]` | `pointer:provide` | No |
| Remote Linux/SSH, VM, browser, or mobile desktop backend | `[[contributes.surfaces]]` | `surface:provide` | Yes (surface command via `RpcSurfaceProvider`) |
| Custom ASR / TTS speech engines | `[[contributes.asr_providers]]`, `[[contributes.tts_providers]]` | `provider:register` | Yes (`RpcAsrProvider` / `RpcTtsProvider`) |
| Live remote/virtual audio ingress & egress bridge | `[[contributes.audio_bridges]]` | `audio:bridge` | Yes (`RpcAudioBridge`) |
| Session-init L1 persona / instructions template | `[contributes.personalization]` | `personalization:inject` | No |
| Zero-code Talker provider preset / dialect | `[[contributes.talker_presets]]` | `provider:register` | No |
| Static external tools callable by the model | `[[contributes.external_tools]]` | `tool:register` (+ `session:inject_event` / `session:user_input`) | Yes (`[contributes.runtime]`) |
| Lifecycle, tool-gate, or non-blocking observe hooks | `[contributes.hooks]` | `hook:lifecycle`, `hook:tool_gate`, and/or `hook:observe` | Yes (`[contributes.runtime]`) |
| Workspace sidebar, full-stage view, modal, or activity tray | `[[contributes.ui_actions]]` | `ui:header_action` + (`ui:sidebar`, `ui:stage`, or `ui:modal`; optional `ui:activity_tray`) | Optional (needed for interactive `ui.action` / live updates) |
| Personal ASR hotwords, aliases & phonetic rewrites | `[contributes.runtime]` (`asr.update_lexicon`) | `asr:lexicon` | Yes (`[contributes.runtime]`) |

## Step 2: Scaffold the Plugin

Generate a compliant starter directory with `scripts/scaffold_plugin.py`:

```sh
python3 <skill-dir>/scripts/scaffold_plugin.py \
  --slot tool_pack \
  --id community.my-plugin \
  --name "My Plugin" \
  --author "Your Name" \
  --out ./my-plugin
```

Supported `--slot` values: `skin`, `surface`, `personalization`, `tool_pack`, `ui`, `hook`.

## Step 3: Manifest Authoring Rules (`herlive-plugin.toml`)

1. **Strict Dev Schema v1 + Host API Versioning**: Always set `schema_version = 1` and `min_core_protocol = 1`. Set `min_host_api = 2` if your plugin uses host API v2 features (`asr_providers`, `tts_providers`, `audio_bridges`, `session:user_input`, `audio:bridge`, or push-frame surfaces); otherwise leave default `1` for widest compatibility. `verify_plugin.py` enforces strict keys during authoring while the host runtime ignores unknown future optional keys.
2. **ASCII Wire Identifiers**: `id` must match `^[a-z0-9][a-z0-9._-]{0,63}$`. Option/skin/pointer/surface/action IDs match `^[a-z0-9][a-z0-9_-]{0,47}$`. Settings field keys match `^[a-zA-Z][a-zA-Z0-9_]{0,47}$` (with optional `binds_to` for declarative pointer-pack bindings). External tool names match `^[a-z][a-z0-9_]{0,63}$` and must not collide with any of the 24 reserved built-in tool names.
3. **Least-Privilege Permissions**: Declare only permissions your plugin actually uses (out of the 25 exact permission strings in `references/plugin-contract.md`). Missing permissions fail validation immediately; extra permissions increase user review friction during install.
4. **Secret Isolation & Live Settings Hot-Reload**: Declare API keys or tokens as `type = "secret"` under `[[settings.fields]]` with no `default`. HerLive routes secrets exclusively to `0600 credentials.yaml`, masks them in UI catalogs, excludes them from `{key}` personalization templates, and registers them with `.herlive` export redaction. Runtime workers should handle incoming `settings.updated` JSON-RPC notifications (`params = {"settings": {...}}`) to refresh configuration live without restarting subprocesses.
5. **Safe Paths, Custom SVG Cursors & CSS Tokens**: All `cwd`, `entry`, cursor SVG, and artwork paths must be safe relative POSIX paths (no leading `/`, no `..`, no symlinks). `entry` for iframe UI actions must live under `ui/` and end in `.html` or `.htm`. Cover artwork under `[artwork]` must live under `assets/` (`.svg`/`.png`/`.webp`). Pointer packs (`[[contributes.pointer_packs]]`) must use `archetype = "custom_svg"` with self-contained `assets/*.svg` artwork (`<= 64 KB`, `viewBox` required) and the 5-color generic palette (`primary`, `secondary`, `shadow`, `ink`, `accent`). Skins may override ONLY the 23 semantic tokens in `ALLOWED_SKIN_CSS_VARS` and never touch motion, layout, or pointer optics files.
6. **Multilingual Display Strings (`[i18n.<locale>]`)**: Keep top-level `name`, `description`, and labels in clear default English (international fallback), and add optional `[i18n.zh-CN]` (or any BCP-47 locale tag, up to 16 locales) for localized marketplace cards, settings fields/options, skins, surfaces, and UI action titles. Never localize ASCII IDs or keys. Workers receive `"locale"` in `initialize`, and `iframe` panels receive `theme.locale` on `ready` and live language switches.
7. **Cover Artwork (`[artwork]`)**: Follow [`references/artwork-guide.md`](references/artwork-guide.md) to craft a crisp `120x120` (`1:1` App Squircle, `rx="27"`) `assets/cover.svg` (authentic product mark or single tactile emblem, zero marketing text/screenshots, zero `<script>`/`<foreignObject>`/external URLs) paired with mineral `tone`/`tint` hex colors, or omit `[artwork]` to use HerLive's built-in slot icons.
8. **KV-Cache Discipline**: L1 contributions (`custom_instructions`, `external_tools`) lock once before the first `observe` and stay byte-identical for the entire run. Never mutate tool catalogs mid-session; push asynchronous updates via append-only `session.external_event` (`<= 2,000` chars).

## Step 4: `HookBus` & `HostContextAPI` Boundaries

### Real-Time `HookBus` Latency Classes

- **Sync-Epoch (`hook:lifecycle`, default `500 ms`, max `2,000 ms`)**: `onSessionStart`, `onBeforeCompact`, `onAfterCompact`, `onSessionEnd`. Only `onSessionStart` shapes L1 init; compaction hooks may archive evicted context or supply bounded `pinned_facts` while Core keeps sole ownership of cut points and `prefix_epoch`.
- **Execution Gate (`hook:tool_gate`, default `80 ms`, max `500 ms`)**: `onBeforeToolCall`, `onAfterToolCall`. Decisions follow **Deny-Overrides** across plugins (`allow | deny | require_approval`). Hooks may never escalate a tool across risk tiers (read-only `0` -> visual hint `1` -> input mutation `2`).
- **Async Fire-and-Forget (`hook:observe`)**: `onTranscriptUpdate`, `onTurnBoundary`, `onViewChanged`, `onObservation`, `onAssistantResponse`, `onPointerActivity`, `onSubagentEvent`. Strictly non-blocking off the 20 ms Core hot path.

### `HostContextAPI` Read Tiers & Five Sovereign Core Redlines

Plugins read only from Server's read-only mirrors (`SessionMirror`, read-only `sessions.db` views, pull-only `FramePool` handles) gated by `context:meta`, `context:transcript`, `context:notes`, `context:history`, `context:screen`, and developer-only `context:debug_surface`. Never query Core directly, never capture real desktop pixels outside a declared surface plugin (and never in tests), and respect all five sovereign redlines:

1. Never mutate or reorder `messages[]` or `l2_frozen`.
2. Never interfere with VAD, EoT, barge-in, or `Freshness` invalidation.
3. Never synthesize OS input or forge `desktop_result` outside Core's `Operator`.
4. Never exceed hard caps (`2,000` chars for `custom_instructions` and `ExternalEvent`, `64` external tools).
5. Never mutate `sessions.db` directly or bypass `.herlive` redaction.

## Step 5: Declarative & Sandboxed `iframe` Workspace UI (Chrome vs Canvas Contract)

Every `[[contributes.ui_actions]]` declares one of three workspace modes:

- **`mode = "stage"`** (`ui:stage`): Primary view replacing the center canvas while keeping active calls alive; mounted as a navigation entry in the left sidebar directly below Plugin Marketplace.
- **`mode = "sidebar"`** (`ui:sidebar`): Companion parallel rounded pane toggled from the persistent top-right header rail; composable side-by-side with both live conversations and `stage` plugins.
- **`mode = "modal"`** (`ui:modal`): Lightweight `GlassDialog` sheet toggled from the persistent top-right header rail.

**Mandatory Host Chrome Contract**: HerLive always owns the top titlebar rail (macOS traffic-light safe area, collapsed sidebar toggle, window drag area, return-to-call control, and persistent companion icons). Plugins own **only** the canvas below it—**never draw custom window titlebars, traffic-light padding, sidebar toggles, or duplicate "Back to chat" buttons inside your plugin UI**.

- **Declarative Renderer (`renderer = "declarative"`)**: Zero HTML/JS required. Your runtime worker handles `ui.action` requests and pushes `ui.update_panel` notifications containing `PluginPanelState` (`title`, `badge`, and `blocks`: `markdown`, `status`, `kv`, `list`, `button`, `input`) rendered with HerLive's native glass tokens (auto-centered to `820px` max width in `stage` mode).
- **Sandboxed `iframe` Renderer (`renderer = "iframe"`, `entry = "ui/index.html"`)**: Full-bleed edge-to-edge canvas below the Host top bar, served under strict CSP with zero external script CDNs. Communicate exclusively through `HerLivePluginBridge` (`window.parent.postMessage` with `bridge: "HerLivePluginBridge"`):
  - Send `{bridge: "HerLivePluginBridge", type: "ready"}` on load and listen for host `ready` (`mode`, `theme.tokens`), `theme`, `panel`, and `chrome.action` updates.
  - Update the Host top bar dynamically via `{bridge: "HerLivePluginBridge", type: "chrome.update", title?, subtitle?, badge?, actions?}` (up to `3` compact actions; clicks arrive as `{bridge: "HerLivePluginBridge", type: "chrome.action", action_id}`).
  - Send correlated RPC messages (`{bridge: "HerLivePluginBridge", type: "context.read" | "plugin.invoke" | "session.inject_event", id, ...}`) and resolve replies from `{bridge: "HerLivePluginBridge", type: "response", id, ok, result | error}`.

## Step 6: Verify, Smoke-Test & Publish

Run the validator against your plugin directory before testing inside HerLive or opening a registry PR:

```sh
python3 <skill-dir>/scripts/verify_plugin.py ./my-plugin --smoke-test
```

Generate a ready-to-PR snippet for `HerLive/HerLive-Plugins` (`community/registry.json`):

```sh
python3 <skill-dir>/scripts/verify_plugin.py ./my-plugin \
  --emit-registry-entry \
  --source-url https://github.com/your-org/herlive-my-plugin
```

To test locally in HerLive, copy or install the validated directory into `<DataDir>/plugins/<id>/` (e.g., `~/.herlive-dev/data/plugins/<id>/` during `./scripts/dev.sh`), open **Plugin Marketplace** from the left sidebar and click **Refresh**, review permissions, and enable the plugin.

## Copyable One-Line User Prompt

```text
Use the herlive-plugin-dev skill: run scripts/check_update.py first, scaffold a HerLive schema-v1 plugin for <describe your goal>, implement minimal permissions and clean JSON-RPC/UI handlers following references/plugin-contract.md, and verify everything passes scripts/verify_plugin.py --smoke-test.
```
