# Persona Studio (`herlive.persona-studio`)

Official HerLive personalization plugin that shapes HerLive's real-time voice, live-screen, and pointer collaboration style using 8 curated behavioral presets plus custom prompt authoring.

## Curated Presets

| Preset ID | Name | Proactivity | Verbosity | Ideal Use Case |
| --- | --- | --- | --- | --- |
| `mind_reader` | Mind Reader | `high` | `terse` | Fast-paced solo work with proactive navigation and crisp one-liners |
| `careful_copilot` | Careful Copilot | `balanced` | `balanced` | Everyday desktop work—explains and previews before mutating |
| `meeting_scribe` | Meeting Scribe | `low` | `balanced` | Silent note capture for decisions, owners, and action items on calls |
| `voice_dictation` | Voice Dictation | `low` | `terse` | Real-time spoken drafting turned into clean, paste-ready prose |
| `pair_programmer` | Pair Programmer | `balanced` | `balanced` | Debugging editors, diffs, and terminal tracebacks with minimal fixes |
| `screen_tutor` | Screen Tutor | `balanced` | `detailed` | Step-by-step coaching via pointer highlights instead of hijacking input |
| `quiet_desk` | Quiet Desk | `low` | `terse` | Deep focus—silent unless explicitly called upon |
| `custom` | Custom Persona | `balanced` | `balanced` | Blank canvas driven entirely by your custom instructions and dials |

## Architecture & Persistence

- **Pure stdlib runtime worker (`worker.py`)**: Speaks newline-delimited JSON-RPC 2.0 over stdio and injects the compiled behavioral profile via `onSessionStart` (`custom_instructions`).
- **Strict L1 budget (`<= 2,000` chars)**: `presets.compile_persona_instructions()` leaves exact headroom for `[contributes.personalization].template` so `Run.initial_env_fields()` never duplicates or truncates instructions mid-sentence.
- **Settings & modal reconciliation**: Interactive edits from the Persona Studio modal persist to `<data_dir>/persona_state.json` with a `settings_fingerprint`. If you later adjust fields in **Settings -> General**, updated settings cleanly take effect on reload while untouched modal choices remain preserved.

## Permissions

- `personalization:inject` — Declares the session personalization header slot.
- `hook:lifecycle` — Injects compiled persona instructions on `onSessionStart`.
- `ui:header_action` & `ui:modal` — Mounts the interactive Persona Studio modal in the workspace header.

## Testing & Verification

```sh
pytest -q plugins/persona-studio/tests/test_persona_studio.py
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/persona-studio --smoke-test
```
