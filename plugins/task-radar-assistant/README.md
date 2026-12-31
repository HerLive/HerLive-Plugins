# Task Radar Assistant (`herlive.task-radar-assistant`)

Flagship end-to-end HerLive E4 reference plugin showcasing five extension mechanisms in a single pure-stdlib Python package:

1. **Personalization (`[contributes.personalization]`)**: Compiles user-selected `focus_style` (`brief | structured | coaching`) into bounded L1 `custom_instructions` before the first `observe`.
2. **External Tool (`dispatch_note_task`)**: Static `[[contributes.external_tools]]` entry registered in Core's `env.external_tools` that dispatches a non-blocking background timer inside `worker.py`.
3. **Real-Time `HookBus` (`[contributes.hooks]`)**:
   - `onBeforeToolCall`: Denies dangerous typed command patterns configured in `blocked_keywords` and optionally requests confirmation on guarded clicks (`Deny-Overrides`, zero privilege escalation).
   - `onAfterToolCall` & `onTurnBoundary`: Observes tool and turn counts off the hot path and refreshes the sidebar panel.
4. **Dual-Mode Workspace UI (`[[contributes.ui_actions]]`)**:
   - `radar` (`renderer = "declarative"`): Native right-sidebar drawer updated via `ui.update_panel` notifications (`status`, `kv`, `list`, `input`, `button` blocks).
   - `console` (`renderer = "iframe"`, `entry = "ui/index.html"`): CSP-safe HTML panel using `HerLivePluginBridge` (`postMessage` theme sync, `context.read`, `plugin.invoke`, `session.inject_event`).
5. **Append-Only Background Events**: Pushes bounded `session.external_event` notifications (`wake_policy = "idle_only"`) once background tasks complete.

## Validate & Smoke-Test

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py examples/plugins/task-radar-assistant --smoke-test
```
