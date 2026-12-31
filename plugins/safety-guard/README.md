# Safety Guard

A fast, always-on execution guard for HerLive that checks desktop actions and external tools before they run—blocking destructive commands and risky shortcuts, protecting sensitive windows, and keeping a live audit trail.

![Safety Guard live audit log and rule controls](assets/preview-modal.webp)

## Key Capabilities

- **Zero friction on observation**: Reading the screen, zooming in, and taking notes always pass immediately without slowing down conversation.
- **Destructive command & hotkey blocking**: Automatically denies dangerous shell, SQL, and Git patterns (`rm -rf`, `DROP TABLE`, `git push --force`, `curl ... | sh`) and guards risky shortcuts like quitting apps (`Cmd+Q` / `Alt+F4`) or emptying the trash.
- **Sensitive window protection**: Monitors the active foreground window and requires explicit confirmation before any clicking, typing, or mutating action while finance, payment, password manager, or production windows are open.
- **Custom blocked patterns**: Define your own comma-separated keywords or regular expressions (for example, `DROP DATABASE, prod-cluster`) to block before execution.
- **Live audit trail & dry-run simulator**: Inspect every allowed, confirmed, and blocked event from the workspace header modal, test rules safely with the built-in simulator, or pause protection temporarily when needed.

## Protection Levels

| Level | Destructive Commands & Custom Patterns | Destructive Hotkeys | Sensitive Windows | App Launches, Enter Submissions & External Mutating Tools |
| --- | --- | --- | --- | --- |
| **Relaxed** | Denied (when enabled) | Allowed | Require confirmation (when enabled) | Allowed |
| **Standard** *(default)* | Denied | Require confirmation (`Cmd+Q`, `Alt+F4`, empty trash) | Require confirmation | Allowed |
| **Strict** | Denied | Empty trash denied; quit hotkeys require confirmation | Require confirmation | Require confirmation |

## Quick Start & Tips

1. Click the shield icon in the HerLive header bar to open **Safety Guard**, switch between **Relaxed**, **Standard**, and **Strict**, or review live audit counts.
2. Customize **Protected Window Keywords** (pre-populated with `Bank`, `Stripe`, `AWS`, `Production`, `Payroll`, `1Password`, and more) and **Custom Blocked Patterns** in **Settings -> Desktop -> Safety Guard**.
3. Expand **Rule Simulator** inside the Safety Guard modal to dry-run sample commands, hotkeys, or window titles before trusting a new pattern in live sessions.
