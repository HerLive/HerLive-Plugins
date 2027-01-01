# HerLive App Icon Artwork Guide (`[artwork]`)

Every HerLive plugin can ship a custom `1:1` App Squircle icon for the in-app Plugin Marketplace and the public `HerLive/HerLive-Plugins` gallery. If you omit `[artwork]`, HerLive renders a clean slot-specific icon automatically so cards always look cohesive.

---

## 1. Manifest Declaration (`herlive-plugin.toml`)

```toml
[artwork]
cover = "assets/cover.svg"           # Recommended: 120x120 1:1 App Squircle SVG (<= 64 KB)
cover_dark = "assets/cover-dark.svg" # Optional dark-mode variant; omit if `cover` works on both
tone = "#4b6a8a"                     # Optional accent hex color for the host container fallback
tint = "#c5d7e9"                     # Optional soft tint hex color for the host container fallback
```

- Paths MUST be safe relative POSIX paths under `assets/` ending in `.svg`, `.png`, or `.webp` (no `..`, no symlinks).
- `tone` and `tint` MUST be hex colors (`#rgb`, `#rrggbb`, or `#rrggbbaa`).

---

## 2. Hard Technical & Security Rules (Enforced by `verify_plugin.py`)

Because plugin icons are rendered via `<img src="...">` both locally (`/plugins/<id>/assets/...`) and on the public registry (`https://herlive.github.io/HerLive-Plugins/covers/...`), every SVG MUST satisfy:

1. **Canvas & Aspect Ratio**: `viewBox="0 0 120 120"` (`1:1` square canvas, rendered at `56×56` on gallery cards and `64×64` in detail headers). Draw a self-contained macOS-style App Squircle (`<rect x="2" y="2" width="116" height="116" rx="27" />`) and keep the primary emblem inside **`x: 20..100`, `y: 20..100`**.
2. **Self-Contained Colors & Vector Paths**: `<img src="cover.svg">` does not inherit parent CSS variables (`var(--tone)`), `light-dark()`, or web fonts. Use explicit hex/rgba fills, `<linearGradient>` / `<radialGradient>`, and pure `<path>` vector outlines (convert any monogram glyphs to `<path>` rather than `<text>` so metrics stay identical across macOS, Windows, Linux, and mobile). If dark surfaces need tuned contrast, add `cover_dark = "assets/cover-dark.svg"`.
3. **Size Caps**: SVG `<= 64 KB` (aim for `1.5–8 KB`); PNG/WebP `<= 256 KB`.
4. **Zero Active Content**: Forbidden tags (`<script>`, `<foreignObject>`, `<iframe>`, `<object>`, `<embed>`, `<audio>`, `<video>`, `<animate>`, `<set>`, `<handler>`), inline `on*=` attributes, `javascript:` / `data:text/html` URIs, CSS `@import`, and external `http://` / `https://` / `//` image or font links are all rejected.

---

## 3. Aesthetic Guidelines (Authentic Product Marks & Tactile App Squircles)

Follow the visual craft of ChatGPT Apps / Connectors and Google Gemini Extensions:

- **Integrations & Multi-Backend Connectors**: When a plugin connects to real external apps, runtimes, or browsers (e.g. Chrome CDP, Claude Code / Codex / Gemini CLI, Ollama / Apple MLX / LM Studio), feature the **authentic recognizable brand mark**—or a crisp `2×2` mini-app squircle cluster (`44×44`, `rx="11"`) when bridging multiple ecosystems.
- **First-Party & Native Capabilities**: Use **one unmistakable physical or WYSIWYG emblem** per squircle (e.g., actual cursor graphic for pointer packs, split light/dark workspace swatch for skins, hardcover dictionary book for lexicons, tactile notepad for meeting notes, sapphire shield for safety gates).
- **Zero Marketing Text & Zero Full-Screen Clutter**: Never draw plugin titles, version numbers, promotional badges, or miniature desktop screenshots inside `cover.svg`. The horizontal card already displays the localized title, verified badge, category, and 2-line summary right beside the icon.

### Recommended `tone` / `tint` Pairings

| Category | Example `tone` | Example `tint` | Feel |
| --- | --- | --- | --- |
| Appearance / Skin / Pointer | `#94623e` or `#ff6b57` | `#ead7bb` or `#fadcd6` | Warm parchment / coral |
| Productivity / UI / Persona | `#148463` or `#6c648c` | `#c8ece0` or `#d6d1e7` | Emerald / misty iris |
| Devices / Surface | `#2563eb` or `#457687` | `#dbeafe` or `#c3d9e1` | Chrome blue / sea glass |
| Models / Provider | `#586989` | `#cbd4e9` | Mineral indigo |
| Tools / Hooks | `#1e40af` or `#497869` | `#dbeafe` or `#c4ddd2` | Sapphire / pine |

---

## 4. Minimal Reusable `120×120` App Squircle SVG Template

```xml
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#FFFFFF" />
      <stop offset="1" stop-color="#F2F5FA" />
    </linearGradient>
    <filter id="s" x="-20%" y="-20%" width="140%" height="150%">
      <feDropShadow dx="0" dy="3" stdDeviation="3.5" flood-color="#0F172A" flood-opacity=".14" />
    </filter>
  </defs>
  <rect x="2" y="2" width="116" height="116" rx="27" fill="url(#bg)" />
  <!-- Draw your single focal emblem or 2x2 brand cluster inside x: 20..100, y: 20..100 -->
  <g filter="url(#s)">
    <rect x="28" y="28" width="64" height="64" rx="16" fill="#2563EB" />
    <path d="M46 61l10 10 18-21" fill="none" stroke="#FFFFFF" stroke-width="6" stroke-linecap="round" stroke-linejoin="round" />
  </g>
  <rect x="2.5" y="2.5" width="115" height="115" rx="26.5" fill="none" stroke="#0F172A" stroke-opacity=".08" />
</svg>
```
