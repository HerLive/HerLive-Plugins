# Safety Guard (`herlive.safety-guard`)

Official HerLive execution-gate plugin implementing a sub-80ms **Deny-Overrides** policy engine for desktop actions and external tools, sensitive window protection, interactive dry-run rule testing, and a persistent live audit trail.

## Protection Rules

1. **Zero Friction on Observation**: Read-only tools (`is_read_only = true` or `risk_tier = 0`) always pass immediately.
2. **Destructive Shell / SQL / Git Blocking (`deny`)**: Catches `rm -rf` / `rm -fr`, `sudo rm`, `mkfs`, `dd if=`, `format c:`, `DROP TABLE`, `DROP DATABASE`, `TRUNCATE TABLE`, `git push --force` / `-f`, `git reset --hard`, `chmod -R 777`, `curl/wget ... | sh/bash`, and `shutdown -h` in typed text, delegated task prompts, and string arguments.
3. **Custom Blocked Patterns (`deny`)**: Supports comma-separated substrings or safe regex patterns with automatic fallback to literal substring matching on malformed or ReDoS-prone expressions.
4. **Destructive Hotkeys (`require_approval` / `deny`)**: Gates `Cmd+Q` / `Alt+F4` and `Cmd+Shift+Delete` (empty trash) in `standard` mode, escalating empty trash to `deny` in `strict` mode.
5. **Protected Foreground Windows (`require_approval`)**: Watches live window switches via `onViewChanged` and requires confirmation for mutating ops whenever an active window matches configured keywords (finance, password managers, production consoles, etc.).
6. **Strict Mode (`strict`)**: Additionally requires confirmation before `open_app`, `Enter`/`Return` submissions, menu invocations, and non-built-in mutating external tools.
7. **Monotonic Risk-Tier Guard**: Never rewrites `op` or weakens tool arguments—emits pure `allow` / `require_approval` / `deny` verdicts.

## Persistence & Audit Trail

- Bounded 200-entry audit ring stored in `<data_dir>/audit.jsonl` (compacted automatically to prevent unbounded disk growth).
- Protection level overrides, pause state, and cumulative stats persisted in `<data_dir>/safety_guard.json`.

## Permissions

- `hook:tool_gate` — Evaluates `onBeforeToolCall` (80 ms gate budget) and annotates outcomes in `onAfterToolCall`.
- `hook:observe` — Tracks active foreground windows via `onViewChanged`.
- `ui:header_action` & `ui:modal` — Mounts the Safety Guard audit & rule-testing modal with live alert badge counts.

## Testing & Verification

```sh
pytest -q plugins/safety-guard/tests/test_safety_guard.py
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/safety-guard --smoke-test
```
