# Browser CDP Surface (`herlive.browser-cdp-surface`)

Official zero-dependency HerLive **Surface** plugin that observes and operates a Chrome, Chromium, Edge, or Brave tab directly over the **Chrome DevTools Protocol (CDP)**—without moving or stealing your host mouse or keyboard focus.

## Highlights

- **Pure Python 3.11+ standard library**: includes a complete RFC 6455 WebSocket client (`cdp_client.py`) with handshake verification, masked frames, fragmented messages, extended payload lengths, ping/pong handling, and direct HTTP target discovery (zero `pip` dependencies).
- **Background browser automation**: captures real viewport JPEG screenshots via `Page.captureScreenshot`, extracts visible interactive DOM elements in HerLive's unified `0..1000` coordinate space, and dispatches `click` (left/right, single/double, `hover`), `type` (`Input.insertText` + optional `at`/`replace`/`submit`), `press` (shortcuts & navigation keys), `scroll` (`mouseWheel`), `drag`, `open_app`/`navigate` (`Page.navigate`), and `switch_window` across open tabs.
- **Graceful offline behavior**: `initialize` never blocks if Chrome isn't running yet, and `observe`/`execute` return clear launch guidance when the configured debugging port is unreachable.

## Quick Start

1. Launch Chrome/Chromium with remote debugging enabled (using a separate profile directory if Chrome is already running):

   ```sh
   # macOS
   open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Linux
   google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Windows (PowerShell)
   Start-Process chrome.exe "--remote-debugging-port=9222 --user-data-dir=$env:TEMP\chrome-cdp"
   ```

2. Install and enable **Browser CDP Surface** in **Settings -> Plugins**, adjust host/port or optional URL filter in **Settings -> Desktop**, and select **Browser Tab (CDP)** as your active surface.

## Validate & Test

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/browser-cdp-surface --smoke-test
pytest plugins/browser-cdp-surface/tests/test_browser_cdp_surface.py
```
