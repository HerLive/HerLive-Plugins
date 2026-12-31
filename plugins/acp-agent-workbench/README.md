# ACP Agent Workbench (`herlive.acp-agent-workbench`)

Run **Claude Code**, **Codex CLI**, **Gemini CLI**, **OpenCode (ACP)**, or any stdio **Agent Client Protocol (ACP)** coding agent in parallel from inside HerLive — with real-time reasoning and tool-call streaming, interactive permission approval cards, dual Sidebar + Stage views, and optional voice progress updates.

## Architecture

Pure Python 3.11+ standard library runtime worker with zero external dependencies:

- [`herlive-plugin.toml`](herlive-plugin.toml) — Schema v1 manifest declaring sidebar & stage iframe UI actions, 3 non-blocking external tools, settings, artwork, and `zh-CN` localization.
- [`acp_client.py`](acp_client.py) — Bidirectional asyncio ACP JSON-RPC 2.0 stdio client implementing `initialize` -> `session/new` -> `session/prompt`, `session/update` streaming (`agent_message_chunk`, `agent_thought_chunk`, `tool_call`, `tool_call_update`, `plan`), non-blocking `session/request_permission` approvals, `session/cancel`, and orphan-free process-group reaping.
- [`cli_adapters.py`](cli_adapters.py) — Auto-detection via `shutil.which` + custom ACP command routing and stateful NDJSON streaming adapters for `claude`, `codex`, and `gemini`, plus ACP launch support for `opencode acp` and `custom_acp`.
- [`worker.py`](worker.py) — HerLive JSON-RPC 2.0 stdio worker synchronizing both `workbench_sidebar` and `workbench_stage` via throttled `ui.update_panel` notifications, atomic bounded thread persistence (`<data_dir>/threads.json`, strictly `<= 180 KB` wire payloads), and optional `session.external_event` voice updates.

## Supported Harnesses

| Harness ID | Command | Protocol |
| --- | --- | --- |
| `claude` | `claude -p <prompt> --output-format stream-json --verbose` | `stream-json` |
| `codex` | `codex exec --json <prompt>` | `jsonl` |
| `gemini` | `gemini --output-format stream-json -p <prompt>` | `stream-json` |
| `opencode` | `opencode acp` | `acp` |
| `custom_acp` | Configured `custom_acp_command` (or `HERLIVE_ACP_MOCK_CMD`) | `acp` |

## External Tools

- `delegate_agent_task(prompt, cwd?, harness?, thread_id?)` — Starts a coding agent asynchronously in the background and returns `thread_id` immediately without blocking the real-time voice loop.
- `check_agent_task(thread_id?)` — Read-only status, plan, pending approvals, tool calls, and latest reply inspection.
- `cancel_agent_task(thread_id?)` — Sends `session/cancel` (ACP) or terminates the CLI process group cleanly.

## Verification

```sh
pytest -q tests/test_acp_workbench.py
python3 ../../skills/herlive-plugin-dev/scripts/verify_plugin.py . --smoke-test
```
