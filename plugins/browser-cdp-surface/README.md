# Browser Control (CDP)

Connect HerLive directly to a Chrome, Chromium, Edge, or Brave tab over the **Chrome DevTools Protocol (CDP)**—letting HerLive see live viewport screenshots, click, type, scroll, and navigate pages in the background without touching your host mouse or keyboard.

![Browser Control (CDP) configuration in Settings -> Desktop](assets/preview-settings.webp)

## Key Capabilities

- **Background browser operation**: Interacts directly with the target browser tab over CDP without moving your system cursor or stealing window focus from your active apps.
- **Full page interaction**: Captures real viewport screenshots, identifies interactive page links and inputs, and supports clicking (left, right, double, hover), typing, keyboard shortcuts, scrolling, dragging, URL navigation, and tab switching.
- **Flexible tab targeting**: Automatically attaches to the first regular webpage tab, or targets a specific tab by adding an optional **Target URL Filter** substring.
- **Tunable viewport & screenshot quality**: Customize CDP host/port, fallback viewport dimensions, and JPEG screenshot quality directly inside **Settings -> Desktop**.

## Quick Start & Tips

1. Launch Chrome or Chromium with remote debugging enabled (use a separate `--user-data-dir` if Chrome is already running):

   ```sh
   # macOS
   open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Linux
   google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Windows (PowerShell)
   Start-Process chrome.exe "--remote-debugging-port=9222 --user-data-dir=$env:TEMP\chrome-cdp"
   ```

2. Open any webpage you want HerLive to work with in that debugging browser window.
3. Enable **Browser Control (CDP)** in **Plugin Marketplace** from the left sidebar, then open **Settings -> Desktop** and set **Collaboration Surface** to **Browser (CDP)**.
4. Leave **CDP Host** (`127.0.0.1`) and **CDP Port** (`9222`) at their defaults unless you launched Chrome on a different port, and optionally add a **Target URL Filter** (such as `github.com` or `docs`) to pin a specific tab.
