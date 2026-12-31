# Amber Atelier Skin (`herlive.amber-atelier-skin`)

Reference HerLive **Skin** plugin demonstrating pure semantic CSS token overrides (`ALLOWED_SKIN_CSS_VARS`) for both light and dark workspaces without running any subprocess or touching motion/pointer optics geometry.

## Features

- Zero runtime code (`permissions = ["skin:provide"]`).
- Defines warm parchment light tokens and roasted-walnut dark tokens strictly within the 23 safe `ALLOWED_SKIN_CSS_VARS` variables.
- Gracefully falls back to the built-in `default` skin whenever the plugin is disabled or removed.

## Validate & Install

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py examples/plugins/amber-atelier-skin
```

Copy `examples/plugins/amber-atelier-skin` into `<DataDir>/plugins/herlive.amber-atelier-skin/`, reload plugins in **Settings -> Plugins**, enable **Amber Atelier**, and pick **Amber Atelier** in **Settings -> Appearance**.
