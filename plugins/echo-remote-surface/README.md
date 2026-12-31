# Echo Remote Surface (`herlive.echo-remote-surface`)

Minimal language-agnostic JSON-RPC 2.0 `RpcSurfaceProvider` template for building remote Linux/SSH, container, browser, or mobile surfaces in any programming language.

## Protocol Implemented

Speaks newline-delimited JSON-RPC 2.0 over `stdin`/`stdout`:

- `initialize`: Reports `EnvironmentProfile` and `CuaCapabilities` and reads non-secret/secret plugin settings.
- `observe`: Returns foreground label, normalized `0..1000` cursor coordinates, window targets, and either an in-memory synthetic `1x1` PNG frame (`emit_synthetic_frame = true`) or a frame-free snapshot (`emit_synthetic_frame = false`). Never captures real desktop pixels.
- `execute`: Accepts a Core `DesktopOrder`, updates simulated cursor state, and returns a `verified` receipt.
- `shutdown`: Flushes `{"ok": true}` and exits cleanly with status `0`.

## Validate & Smoke-Test

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py examples/plugins/echo-remote-surface --smoke-test
```
