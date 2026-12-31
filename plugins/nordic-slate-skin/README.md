# Nordic Slate (`herlive.nordic-slate-skin`)

Official HerLive **Skin** plugin pairing a crisp glacial-stone light palette with a calm arctic-navy dark palette inspired by Nordic mineral glass.

## Highlights

- **Zero runtime code** (`permissions = ["skin:provide"]`): pure declarative CSS custom properties with no background subprocess.
- **Full 23-token semantic coverage**: defines every variable in `ALLOWED_SKIN_CSS_VARS` across both `light` and `dark` appearances without altering motion physics, pointer SDF optics, or layout geometry.
- **High-contrast typography & controls**: primary, secondary, muted, call, and hangup pairs are tuned for sustained reading comfort in bright and dim environments.
- **Clean fallback**: disabling or removing the plugin immediately returns HerLive to its built-in default skin.

## Validate & Install

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/nordic-slate-skin
```

Install from **Settings -> Plugins -> Discover**, or copy `plugins/nordic-slate-skin` into `<DataDir>/plugins/herlive.nordic-slate-skin/`, enable **Nordic Slate**, and select **Nordic Slate** in **Settings -> Appearance**.
