# HerLive Cover Artwork Guide (`[artwork]`)

Every HerLive plugin can ship a custom cover graphic for the in-app Plugin Marketplace and the public `HerLive/HerLive-Plugins` gallery. If you omit `[artwork]`, HerLive renders one of its built-in slot covers automatically so cards always look cohesive.

---

## 1. Manifest Declaration (`herlive-plugin.toml`)

```toml
[artwork]
cover = "assets/cover.svg"           # Recommended: 240x120 transparent-background SVG (<= 64 KB)
cover_dark = "assets/cover-dark.svg" # Optional dark-mode variant; omit if `cover` works on both
tone = "#4b6a8a"                     # Optional accent hex color for the host glass backdrop
tint = "#c5d7e9"                     # Optional soft tint hex color for the host glass backdrop
```

- Paths MUST be safe relative POSIX paths under `assets/` ending in `.svg`, `.png`, or `.webp` (no `..`, no symlinks).
- `tone` and `tint` MUST be hex colors (`#rgb`, `#rrggbb`, or `#rrggbbaa`).

---

## 2. Hard Technical & Security Rules (Enforced by `verify_plugin.py`)

Because plugin covers are rendered via `<img src="...">` both locally (`/plugins/<id>/assets/...`) and on the public registry (`https://herlive.github.io/HerLive-Plugins/covers/...`), every SVG MUST satisfy:

1. **Canvas & Aspect Ratio**: `viewBox="0 0 240 120"` (strict `2:1` aspect ratio). Keep the focal subject inside the safe area **`x: 44..196`, `y: 14..106`** so hover zoom (`scale(1.055)`) never clips.
2. **Transparent Background**: Do **NOT** paint a full-bleed `<rect width="240" height="120">` background inside the SVG. HerLive's `.plugin-art` host container synthesizes the light/dark mineral-glass gradient automatically from your `tone` and `tint`.
3. **Self-Contained Colors**: `<img src="cover.svg">` does not inherit parent CSS variables (`var(--tone)`) or `light-dark()`. Use explicit hex/rgba fills and `<linearGradient>` / `<radialGradient>` inside the SVG. If dark surfaces need tuned contrast, add `cover_dark = "assets/cover-dark.svg"`.
4. **Size Caps**: SVG `<= 64 KB` (aim for `2–12 KB`); PNG/WebP `<= 256 KB`.
5. **Zero Active Content**: Forbidden tags (`<script>`, `<foreignObject>`, `<iframe>`, `<object>`, `<embed>`, `<audio>`, `<video>`, `<animate>`, `<set>`, `<handler>`), inline `on*=` attributes, `javascript:` / `data:text/html` URIs, CSS `@import`, and external `http://` / `https://` / `//` image or font links are all rejected.

---

## 3. Aesthetic Guidelines (Option B · Tactile Mineral Glass)

Design covers so they belong next to HerLive's official gallery cards:

- **One Calm Physical or Geometric Metaphor**: Pick a single tactile object or clean layered form that represents what the plugin does (e.g., swatch fan for a skin, radar dial for background tasks, overlapping glass windows for a remote surface, prism/stack for a model provider, tuning fork for audio).
- **Zero Text & Zero Screenshots**: Never draw title text, version numbers, marketing slogans, badges, or raw UI screenshots inside `cover.svg`. The card caption already displays the localized plugin name and category.
- **Low-Saturation Mineral Palette**: Pair muted earth/stone/slate hues with frosted white glass highlights (`#ffffff` -> `#f7fafe8c`) and a whisper soft shadow (`feDropShadow` at `0.12–0.20` opacity). Avoid neon cyan/magenta/purple AI-slop gradients.

### Recommended `tone` / `tint` Pairings

| Category | Example `tone` | Example `tint` | Feel |
| --- | --- | --- | --- |
| Appearance / Skin | `#94623e` or `#b37456` | `#ead7bb` or `#ecd6c8` | Warm parchment / terracotta |
| Productivity / UI / Persona | `#397366` or `#6c648c` | `#bbd9d0` or `#d6d1e7` | Sage mint / misty iris |
| Devices / Surface | `#4b6a8a` or `#457687` | `#c5d7e9` or `#c3d9e1` | Cool slate / sea glass |
| Models / Provider | `#586989` | `#cbd4e9` | Mineral indigo |
| Tools / Hooks | `#89615c` or `#497869` | `#e6cec6` or `#c4ddd2` | Clay rose / pine |

---

## 4. Minimal Reusable SVG Starter Template

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120">
  <defs>
    <filter id="s" x="-40%" y="-40%" width="180%" height="180%">
      <feDropShadow dx="0" dy="4" stdDeviation="4" flood-color="#1c2434" flood-opacity=".18" />
      <feDropShadow dx="0" dy="1" stdDeviation=".8" flood-color="#1c2434" flood-opacity=".10" />
    </filter>
    <linearGradient id="glass" x2=".8" y2="1">
      <stop stop-color="#ffffff" />
      <stop offset=".5" stop-color="#ffffff" stop-opacity=".76" />
      <stop offset="1" stop-color="#f7fafe" stop-opacity=".55" />
    </linearGradient>
  </defs>
  <!-- Draw your single focal metaphor inside x: 44..196, y: 14..106 -->
  <g filter="url(#s)">
    <rect x="64" y="24" width="112" height="72" rx="14" fill="url(#glass)" stroke="#ffffffb0" />
  </g>
</svg>
```
