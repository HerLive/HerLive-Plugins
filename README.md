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
  - [`amber-atelier-skin`](plugins/amber-atelier-skin/README.md) — Warm light/dark semantic palette skin.
  - [`task-radar-assistant`](plugins/task-radar-assistant/README.md) — End-to-end personalization + external tool + `HookBus` + declarative/iframe sidebar UI + async `ExternalEvent` sample.
  - [`echo-remote-surface`](plugins/echo-remote-surface/README.md) — Minimal language-agnostic JSON-RPC 2.0 `RpcSurfaceProvider` template.
- `community/registry.json` — Community-maintained (`verified`) plugin directory. Submit a PR here to list your plugin in the official gallery.
- `skills/herlive-plugin-dev/` — Self-updating AI agent skill (`check_update.py`, `scaffold_plugin.py`, `verify_plugin.py`, and full v1 contract reference).
- `web/` — Zero-build dynamic plugin marketplace frontend (live `fetch('./registry.json')`, search, slot/trust filtering, custom feed URL switcher, and 19-permission audit cards).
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
