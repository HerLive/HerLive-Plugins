# Contributing to HerLive-Plugins

Community plugins are listed in [`community/registry.json`](community/registry.json) with `trust: "verified"`.

## Quick Checklist

1. Validate and smoke-test your plugin locally using the official skill validator:

   ```sh
   python3 skills/herlive-plugin-dev/scripts/verify_plugin.py /path/to/your-plugin --smoke-test
   ```

2. Generate a compliant registry entry snippet:

   ```sh
   python3 skills/herlive-plugin-dev/scripts/verify_plugin.py /path/to/your-plugin \
     --emit-registry-entry \
     --source-url https://github.com/your-org/your-herlive-plugin \
     --archive-url https://github.com/your-org/your-herlive-plugin/releases/download/v1.0.0/plugin.zip \
     --sha256 <64-char-lowercase-hex>
   ```

3. Add the entry to `community/registry.json` with `"trust": "verified"` and your own namespace (e.g. `yourname.my-plugin` — the `"official"` trust tier and `herlive.*` ID prefix are reserved for first-party plugins in `plugins/`).
4. Verify the full registry build locally before opening your PR:

   ```sh
   python3 scripts/build_registry.py
   ```
