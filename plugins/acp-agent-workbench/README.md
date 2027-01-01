# Background Agents

Run **Claude Code**, **Codex CLI**, **Gemini CLI**, **OpenCode (ACP)**, or any custom stdio **Agent Client Protocol (ACP)** coding agent in the background while staying in your live HerLive voice session.

![Background Agents sidebar beside the live HerLive stage](assets/preview-sidebar.webp)

![Full-stage Background Agents view with parallel threads](assets/preview-stage.webp)

## Key Capabilities

- **Voice-first task delegation**: Ask HerLive during a call to hand off coding, debugging, or test runs to a background agent without pausing your conversation.
- **Parallel threads & dual views**: Run multiple agent threads simultaneously across different repositories or harnesses, switching freely between the compact sidebar and the full-stage view.
- **Multi-turn continuity (ACP & CLI `--resume`)**: Continue any existing thread with follow-up prompts while keeping full session context—natively over persistent ACP sessions or via CLI `--resume` for supported local CLIs.
- **Live tool streaming & permission cards**: Follow reasoning, plans, and tool executions as they stream in, and approve or deny sensitive agent actions directly in the panel.
- **Optional voice permission approval**: Permission prompts require an explicit UI click by default; enable **Allow Voice Permission Approval** in plugin settings if you want to confirm pending requests verbally during a call.

## Supported Harnesses

| Harness | Local Command | Connection |
| --- | --- | --- |
| Auto-detect | Picks the first installed local CLI/ACP binary | Automatic |
| Claude Code | `claude` | Local CLI (`--resume` follow-ups) |
| Codex CLI | `codex` | Local CLI (`--resume` follow-ups) |
| Gemini CLI | `gemini` | Local CLI (`--resume` follow-ups) |
| OpenCode (ACP) | `opencode acp` | Persistent ACP session |
| Custom ACP Command | Any stdio ACP server configured in settings | Persistent ACP session |

## Quick Start & Tips

1. Install at least one supported coding CLI (such as `claude`, `codex`, `gemini`, or `opencode`) on your `PATH`, or enter a custom stdio command in **Custom ACP Command** (for example, `opencode acp`).
2. Open **Plugin Marketplace -> Background Agents -> Settings** to set your **Default Agent Harness**, **Default Workspace Directory**, **Voice Progress Updates**, and—optionally—**Allow Voice Permission Approval**.
3. Open **Agents** from the workspace header (sidebar view) or **Background Agents** from the left navigation bar (full-stage view).
4. During a live voice session, try saying:
   - *"Delegate a task to run the test suite and summarize any failures in this repo."*
   - *"Check how the background coding agent is doing."*
   - *"Follow up on that thread and ask it to add a regression test."*
