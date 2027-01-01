# HerLive-Plugins

[简体中文](README.zh-CN.md) · [Live Plugin Gallery](https://herlive.github.io/HerLive-Plugins/) · [Raw `registry.json`](https://herlive.github.io/HerLive-Plugins/registry.json)

Official open plugin registry, starter plugins, and self-updating AI development skill for **HerLive** (`herlive-plugin.toml`, schema v1).

---

## Live Public Endpoints (GitHub Pages)

| Resource | URL |
| --- | --- |
| **Interactive Plugin Gallery** | `https://herlive.github.io/HerLive-Plugins/` |
| **Official Registry Feed (`registry.json`)** | `https://herlive.github.io/HerLive-Plugins/registry.json` |
| **Official ZIP Archives (SHA-256 verified)** | `https://herlive.github.io/HerLive-Plugins/packages/<id>-<version>.zip` |
| **AI Plugin Dev Skill (`herlive-plugin-dev`)** | `https://herlive.github.io/HerLive-Plugins/skills/herlive-plugin-dev/SKILL.md` |

---

## Repository Layout

- `plugins/` — Official first-party plugins automatically validated, packaged into reproducible ZIPs, and SHA-256-hashed by CI:
  - [`acp-agent-workbench`](plugins/acp-agent-workbench/README.md) — **Background Agents**: Real ACP JSON-RPC 2.0 & local CLI (`claude`, `codex`, `gemini`, `opencode`) background coding agents with streaming tool calls, permission approvals, and voice briefings (`sidebar` + `stage`).
  - [`session-notes-desk`](plugins/session-notes-desk/README.md) — **Notes & Tasks**: Full-stage persistent meeting notes, checkable action items, live call transcript capture, and Markdown export (`stage`).
  - [`persona-studio`](plugins/persona-studio/README.md) — **Assistant Personas**: 8 curated real-time collaboration personas (Mind Reader, Careful Copilot, Meeting Scribe, Voice Dictation, Pair Programmer, Screen Tutor, Quiet Desk, Custom) with L1 prompt preview (`modal`).
  - [`safety-guard`](plugins/safety-guard/README.md) — **Safety Guard**: Sub-80 ms Deny-Overrides execution gate blocking destructive commands/hotkeys, guarding sensitive windows, and recording a live audit log (`modal`).
  - [`browser-cdp-surface`](plugins/browser-cdp-surface/README.md) — **Browser Control (CDP)**: Zero-dependency Chrome DevTools Protocol (`RpcSurfaceProvider`) browser control operating tabs in the background without stealing the host cursor.
  - [`local-inference-presets`](plugins/local-inference-presets/README.md) — **Local Model Presets**: Zero-code `TalkerCompat` presets for Ollama, LM Studio, Apple Silicon MLX-LM, llama.cpp Server, SiliconFlow, and Groq Cloud.
  - [`amber-atelier-skin`](plugins/amber-atelier-skin/README.md) — **Warm Amber**: Warm parchment & roasted-amber light/dark semantic palette skin.
  - [`nordic-slate-skin`](plugins/nordic-slate-skin/README.md) — **Nordic Slate**: Crisp glacial-stone & arctic-navy light/dark semantic palette skin.
  - [`cartoon-hand-cursors`](plugins/cartoon-hand-cursors/README.md) — **Creative Cursor Collection**: Nine handcrafted light/dark `custom_svg` cursor packs (Soft Cat Paw, Starlight Wand, Retro Pixel Hand, AI Copilot Tag, Origami Paper Plane, Pixel Black Cat, Amber & Glacier Fluid Arrows, and Magnetic Soft Dot) with spring bounce physics and tap effects synced across Web Stage and desktop.
  - [`personal-dictionary`](plugins/personal-dictionary/README.md) — **Personal Dictionary**: Local speech vocabulary with pre-ASR dynamic hotword biasing, sub-millisecond phonetic & fuzzy-pinyin correction, anti-false-positive blacklists, app-scoped terms, and privacy-safe auto-learn (`stage` + `sidebar`).
  - [`fluxmem-memory`](plugins/fluxmem-memory/README.md) — **FluxMem Adaptive Memory**: Three-tier cognitive memory (`STIM -> MTEM -> LTSM`) with conversation-aware Linear/Graph/Hierarchical structure selection, Beta Mixture Model (`BMM`) probabilistic gating, slot-conflict revision, and KV-cache-safe dual-channel recall (`stage` + `sidebar`).
- `community/registry.json` — Community-maintained (`verified`) plugin directory. Submit a PR here to list your plugin in the official gallery.
- `skills/herlive-plugin-dev/` — Self-updating AI agent skill (`check_update.py`, `scaffold_plugin.py`, `verify_plugin.py`, artwork guide, and full v1 contract reference).
- `web/` — Zero-build Option-B mineral-glass plugin gallery frontend (live `fetch('./registry.json')`, bilingual search, custom feed URL switcher, and 23-permission audit cards).
- `scripts/` — Pure-stdlib deterministic builder (`build_registry.py`) and schema validator (`validate_registry.py`).

---

## Build & Verify Locally

```sh
python3 scripts/build_registry.py
python3 -m http.server 8080 --directory dist
```

Then open `http://127.0.0.1:8080/` to browse the gallery or point HerLive at `http://127.0.0.1:8080/registry.json`.

---

## Submit a Community Plugin

See [CONTRIBUTING.md](CONTRIBUTING.md). Every PR is automatically validated by `.github/workflows/publish.yml`.
