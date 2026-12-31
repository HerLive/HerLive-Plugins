# Session Notes & Actions (`herlive.session-notes-desk`)

Official full-stage HerLive plugin for persistent meeting notes, checkable action items, live call transcript capture, and one-click Markdown export. Built with pure Python 3.11+ stdlib (`store.py`, `worker.py`) and a sandboxed stage iframe workspace (`ui/index.html`).

## Capabilities

- **Full-Stage Workspace (`notes_desk`)**: Persistent notes list with pinning, tagging, starter templates (`meeting_minutes`, `research_log`, `standup_brief`, `blank`), and a live open-action badge in the HerLive header bar.
- **Crash-Safe Atomic Storage**: Saves notes and action items atomically to `<data_dir>/notes_desk.json` (with automatic in-memory fallback when `data_dir` is omitted) and seeds a localized starter note (`en` / `zh-CN`) on first launch.
- **Live Transcript Capture & Excerpts**:
  - Passively mirrors live transcript updates through the non-blocking `onTranscriptUpdate` observe hook when `auto_capture_notes` is enabled.
  - Pulls `context:meta`, `context:transcript`, and `context:notes` on demand via bidirectional JSON-RPC `context.read`, and inserts selected excerpts into the active note with one click.
- **Assistant External Tools**:
  - `append_session_note`: Appends structured notes or takeaways directly under an optional Markdown heading.
  - `add_action_item`: Creates a checkable action item with owner, priority (`low | medium | high`), and due date.
  - `toggle_action_item`: Marks an action item open or done and refreshes the workspace badge immediately.
- **Markdown Export & Live Call Handoff**: Exports self-contained Markdown with YAML frontmatter and `- [ ]` / `- [x]` checklists, or sends a bounded summary / open-actions brief back to an active call via `session.external_event` (`wake_policy = "idle_only"`).

## Settings (`mount_section = "general"`)

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `default_template` | `enum` | `meeting_minutes` | Starter template (`meeting_minutes`, `research_log`, `standup_brief`, `blank`). |
| `auto_capture_notes` | `boolean` | `true` | Mirror live call turns into the transcript feed via `onTranscriptUpdate`. |
| `default_owner` | `string` | `""` | Fallback owner applied to new action items when omitted. |

## Permissions

`ui:header_action`, `ui:stage`, `context:meta`, `context:transcript`, `context:notes`, `tool:register`, `session:inject_event`, `hook:observe`.

## Verify & Test

```sh
pytest -q plugins/session-notes-desk/tests/test_session_notes.py
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/session-notes-desk --smoke-test
```
