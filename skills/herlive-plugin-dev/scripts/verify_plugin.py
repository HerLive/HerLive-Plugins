#!/usr/bin/env python3
"""Strict manifest validator, JSON-RPC smoke tester & registry entry emitter (stdlib only).

Automatically cross-checks with `contracts.plugins.PluginManifest` when run inside a HerLive
Python environment, while enforcing the full schema-v1 ruleset in pure Python stdlib standalone.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import subprocess
import sys
import time
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

try:
    from contracts.plugins import PluginManifest as _PydanticPluginManifest
except ImportError:
    _PydanticPluginManifest = None

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SLOT_OPTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
FIELD_KEY_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]{0,47}$")
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
LOCALE_TAG_RE = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,2}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
UNSAFE_CSS_RE = re.compile(r"[;{}<>@\\]|url\s*\(|expression\s*\(|javascript:", re.IGNORECASE)
SVG_PATH_RE = re.compile(r"^[MmLlHhVvCcSsQqTtAaZz0-9.,\s+-]+$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_ARTWORK_SVG_BYTES = 64 * 1024
MAX_ARTWORK_RASTER_BYTES = 256 * 1024
MAX_PLUGIN_README_BYTES = 64 * 1024
MAX_POINTER_PACKS_PER_PLUGIN = 16
ARTWORK_ALLOWED_EXTS = (".svg", ".png", ".webp")
README_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
README_ASSET_IMG_RE = re.compile(r"!\[[^\]]*\]\((?:\./)?assets/([^)\s]+)(?:\s[^)]*)?\)")
SVG_FORBIDDEN_TAG_RE = re.compile(
    r"<\s*(?:script|foreignobject|iframe|object|embed|audio|video|animate|set|handler)\b",
    re.IGNORECASE,
)
SVG_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE)
SVG_UNSAFE_SCHEME_RE = re.compile(
    r"(?:javascript|vbscript)\s*:|data\s*:\s*text/html", re.IGNORECASE
)
SVG_EXTERNAL_REF_RE = re.compile(
    r"""(?:(?:xlink:)?href|src)\s*=\s*["']\s*(?:https?:|file:|//)"""
    r"""|url\s*\(\s*["']?\s*(?:https?:|file:|//)""",
    re.IGNORECASE,
)
SVG_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
SVG_VIEWBOX_RE = re.compile(r"\bviewBox\s*=", re.IGNORECASE)

ALLOWED_PERMISSIONS: frozenset[str] = frozenset(
    {
        "context:meta",
        "context:transcript",
        "context:notes",
        "context:history",
        "context:screen",
        "context:debug_surface",
        "surface:provide",
        "provider:register",
        "skin:provide",
        "pointer:provide",
        "personalization:inject",
        "tool:register",
        "session:inject_event",
        "session:user_input",
        "hook:lifecycle",
        "hook:tool_gate",
        "hook:observe",
        "ui:header_action",
        "ui:sidebar",
        "ui:modal",
        "ui:stage",
        "ui:activity_tray",
        "asr:lexicon",
        "audio:bridge",
        "network:outbound",
    }
)

ALLOWED_SKIN_CSS_VARS: frozenset[str] = frozenset(
    {
        "--scene",
        "--stage-base",
        "--stage-warm",
        "--stage-cool",
        "--ink",
        "--secondary",
        "--call-fill",
        "--call-ink",
        "--hangup-ink",
        "--hangup-fill",
        "--focus-shade",
        "--control-hover",
        "--control-pressed",
        "--surface-inset",
        "--settings-surface",
        "--settings-nav",
        "--settings-divider",
        "--surface",
        "--line",
        "--faint",
        "--liquid-tint",
        "--liquid-solid",
        "--edge-outer",
    }
)

RESERVED_BUILTIN_TOOLS: frozenset[str] = frozenset(
    {
        "click",
        "clipboard_read",
        "clipboard_write",
        "dismiss",
        "drag",
        "draw",
        "finish",
        "inspect",
        "invoke_menu",
        "lookback",
        "note",
        "open_app",
        "point",
        "press",
        "render",
        "scroll",
        "set_window_frame",
        "speak",
        "switch_window",
        "timer",
        "type",
        "wait",
        "watch",
        "zoom",
    }
)

ALLOWED_MOUNT_SECTIONS = frozenset(
    {"general", "appearance", "pointer", "desktop", "models", "plugins"}
)
ALLOWED_FIELD_TYPES = frozenset(
    {"boolean", "enum", "string", "number", "slider", "secret", "color", "path"}
)
ALLOWED_SETTING_BINDINGS = frozenset(
    {
        "pointer_pack.physics_preset",
        "pointer_pack.tap_vfx_enabled",
        "pointer_pack.applies_to",
    }
)
ALLOWED_PROTOCOLS = frozenset({"openai_chat", "openai_responses", "anthropic", "google_genai"})
ALLOWED_FOCUS_IMPACTS = frozenset({"unaffected", "takeover", "mutation"})
ALLOWED_FRESHNESS = frozenset(
    {"current_only", "current_or_extended", "read_only_same_turn", "always"}
)
ALLOWED_VISUAL_FRESHNESS = frozenset({"always", "current_or_minor"})
ALLOWED_LIFECYCLE_HOOKS = frozenset(
    {"onSessionStart", "onBeforeCompact", "onAfterCompact", "onSessionEnd"}
)
ALLOWED_TOOL_GATE_HOOKS = frozenset({"onBeforeToolCall", "onAfterToolCall"})
ALLOWED_OBSERVE_HOOKS = frozenset(
    {
        "onTranscriptUpdate",
        "onTurnBoundary",
        "onViewChanged",
        "onObservation",
        "onAssistantResponse",
        "onPointerActivity",
        "onSubagentEvent",
    }
)
ALLOWED_POINTER_ARCHETYPES = frozenset({"custom_svg"})
ALLOWED_POINTER_SCOPES = frozenset({"both", "desktop", "stage"})
ALLOWED_POINTER_TAP_VFX = frozenset({"none", "ripple", "star_tap", "pop_heart"})
ALLOWED_POINTER_PALETTE_KEYS = frozenset(
    {
        "primary",
        "secondary",
        "shadow",
        "ink",
        "accent",
    }
)


def _check_extra_keys(
    table: dict[str, Any], allowed: frozenset[str], label: str, errors: list[str]
) -> None:
    extra = sorted(set(table.keys()) - allowed)
    if extra:
        errors.append(f"{label} contains unknown field(s): {', '.join(extra)}")


def _check_safe_rel_path(
    plugin_root: Path, raw_path: Any, *, label: str, errors: list[str]
) -> Path | None:
    if raw_path is None:
        return None
    if not isinstance(raw_path, str) or not raw_path.strip():
        errors.append(f"{label} must be a non-empty relative path string")
        return None
    clean = raw_path.strip()
    rel = PurePosixPath(clean)
    if rel.is_absolute() or ".." in rel.parts or "\\" in clean or "\x00" in clean:
        errors.append(f"{label} must be a safe relative path: {raw_path!r}")
        return None
    root = plugin_root.resolve()
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            errors.append(f"{label} must not traverse or point to a symlink: {raw_path!r}")
            return None
    resolved = cursor.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        errors.append(f"{label} escapes plugin root: {raw_path!r}")
        return None
    return cursor


def _validate_settings(settings: Any, errors: list[str]) -> None:
    if not isinstance(settings, dict):
        errors.append("[settings] must be a table")
        return
    _check_extra_keys(settings, frozenset({"mount_section", "fields"}), "[settings]", errors)
    mount = settings.get("mount_section", "plugins")
    if mount not in ALLOWED_MOUNT_SECTIONS:
        errors.append(f"[settings].mount_section invalid: {mount!r}")
    fields = settings.get("fields", [])
    if not isinstance(fields, list):
        errors.append("[settings].fields must be a list of tables")
        return
    seen_keys: set[str] = set()
    seen_bindings: set[str] = set()
    for idx, field in enumerate(fields):
        label = f"settings.fields[{idx}]"
        if not isinstance(field, dict):
            errors.append(f"{label} must be a table")
            continue
        _check_extra_keys(
            field,
            frozenset(
                {
                    "key",
                    "type",
                    "label",
                    "description",
                    "default",
                    "options",
                    "min",
                    "max",
                    "step",
                    "placeholder",
                    "binds_to",
                }
            ),
            label,
            errors,
        )
        key = str(field.get("key") or "").strip()
        if not FIELD_KEY_RE.match(key):
            errors.append(f"{label}.key must be an ASCII identifier: {key!r}")
        elif key in seen_keys:
            errors.append(f"Duplicate settings field key: {key!r}")
        else:
            seen_keys.add(key)

        binds_to = field.get("binds_to")
        if binds_to is not None:
            if not isinstance(binds_to, str) or binds_to not in ALLOWED_SETTING_BINDINGS:
                errors.append(f"{label}.binds_to invalid: {binds_to!r}")
            elif binds_to in seen_bindings:
                errors.append(f"Duplicate settings binds_to target: {binds_to!r}")
            else:
                seen_bindings.add(binds_to)

        ftype = field.get("type")
        if ftype not in ALLOWED_FIELD_TYPES:
            errors.append(f"{label}.type invalid: {ftype!r}")
            continue
        flabel = str(field.get("label") or "").strip()
        if not flabel:
            errors.append(f"{label}.label must not be empty")

        default = field.get("default")
        if ftype == "enum":
            opts = field.get("options")
            if not isinstance(opts, list) or not opts:
                errors.append(f"{label} enum field requires non-empty options")
                continue
            opt_ids: list[str] = []
            for opt_i, opt in enumerate(opts):
                if not isinstance(opt, dict):
                    errors.append(f"{label}.options[{opt_i}] must be a table")
                    continue
                _check_extra_keys(
                    opt, frozenset({"id", "label"}), f"{label}.options[{opt_i}]", errors
                )
                oid = str(opt.get("id") or "").strip()
                if not SLOT_OPTION_ID_RE.match(oid):
                    errors.append(f"{label}.options[{opt_i}].id invalid ASCII slug: {oid!r}")
                if not str(opt.get("label") or "").strip():
                    errors.append(f"{label}.options[{opt_i}].label must not be empty")
                opt_ids.append(oid)
            if len(set(opt_ids)) != len(opt_ids):
                errors.append(f"{label} has duplicate enum option IDs")
            if default is not None and (not isinstance(default, str) or default not in opt_ids):
                errors.append(f"{label}.default must match an enum option id")
        elif ftype == "boolean":
            if default is not None and not isinstance(default, bool):
                errors.append(f"{label}.default must be a boolean")
        elif ftype in ("number", "slider"):
            fmin, fmax = field.get("min"), field.get("max")
            if fmin is not None and fmax is not None and fmin > fmax:
                errors.append(f"{label}.min must be <= max")
            if default is not None and (
                isinstance(default, bool) or not isinstance(default, (int, float))
            ):
                errors.append(f"{label}.default must be numeric")
        elif ftype == "secret":
            if default is not None:
                errors.append(f"{label} secret field must not embed a hardcoded default")
        elif default is not None and not isinstance(default, str):
            errors.append(f"{label}.default must be a string")


def _validate_css_table(tokens: Any, label: str, errors: list[str]) -> None:
    if not isinstance(tokens, dict):
        errors.append(f"{label} must be a table of CSS variables")
        return
    for raw_key, raw_val in tokens.items():
        key = str(raw_key).strip()
        if key not in ALLOWED_SKIN_CSS_VARS:
            errors.append(f"{label} uses unsupported CSS token: {key!r}")
            continue
        val = str(raw_val).strip()
        if not val or len(val) > 128 or UNSAFE_CSS_RE.search(val):
            errors.append(f"{label}[{key!r}] has unsafe or invalid CSS value: {raw_val!r}")


def _validate_command(
    plugin_root: Path, command: Any, cwd_path: Path, label: str, errors: list[str]
) -> None:
    if not isinstance(command, list) or not [str(a) for a in command if str(a).strip()]:
        errors.append(f"{label}.command must be a non-empty argv list")
        return
    if len(command) >= 2 and Path(str(command[0])).name in ("python", "python3", "node", "sh"):
        script_arg = str(command[1]).strip()
        if script_arg and not script_arg.startswith("-"):
            rel_base = cwd_path.relative_to(plugin_root.resolve()).as_posix()
            script_rel = (
                str(PurePosixPath(rel_base) / script_arg)
                if cwd_path != plugin_root.resolve()
                else script_arg
            )
            checked = _check_safe_rel_path(
                plugin_root,
                script_rel,
                label=f"{label}.command[1]",
                errors=errors,
            )
            if checked is not None and not checked.is_file():
                errors.append(f"{label} script does not exist: {script_arg!r}")


def _validate_artwork_file(
    path: Path, label: str, errors: list[str], *, require_viewbox: bool = True
) -> None:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        errors.append(f"{label} could not be read: {exc}")
        return
    lower = path.name.lower()
    if lower.endswith(".svg"):
        if len(raw) > MAX_ARTWORK_SVG_BYTES:
            errors.append(f"{label} exceeds {MAX_ARTWORK_SVG_BYTES} byte SVG limit")
            return
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"{label} must be valid UTF-8 SVG")
            return
        if "<svg" not in text.lower():
            errors.append(f"{label} must contain an <svg> root element")
        if require_viewbox and not SVG_VIEWBOX_RE.search(text):
            errors.append(f"{label} must declare a viewBox attribute (recommended: 0 0 120 120)")
        if SVG_FORBIDDEN_TAG_RE.search(text):
            errors.append(f"{label} contains forbidden active/embedded SVG element")
        if SVG_EVENT_HANDLER_RE.search(text):
            errors.append(f"{label} must not contain inline on* event handlers")
        if SVG_UNSAFE_SCHEME_RE.search(text):
            errors.append(f"{label} contains unsafe URI scheme")
        if SVG_EXTERNAL_REF_RE.search(text):
            errors.append(f"{label} must be self-contained (external URLs are forbidden)")
        if SVG_IMPORT_RE.search(text):
            errors.append(f"{label} must not use CSS @import")
    elif lower.endswith(".png"):
        if len(raw) > MAX_ARTWORK_RASTER_BYTES:
            errors.append(f"{label} exceeds {MAX_ARTWORK_RASTER_BYTES} byte PNG limit")
        elif not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            errors.append(f"{label} is not a valid PNG file")
    elif lower.endswith(".webp"):
        if len(raw) > MAX_ARTWORK_RASTER_BYTES:
            errors.append(f"{label} exceeds {MAX_ARTWORK_RASTER_BYTES} byte WebP limit")
        elif len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            errors.append(f"{label} is not a valid WebP file")
    else:
        errors.append(f"{label} must end with .svg, .png, or .webp")


def _validate_artwork(root: Path, artwork: Any, errors: list[str]) -> None:
    if not isinstance(artwork, dict):
        errors.append("[artwork] must be a table")
        return
    _check_extra_keys(
        artwork, frozenset({"cover", "cover_dark", "tone", "tint"}), "[artwork]", errors
    )
    for key in ("cover", "cover_dark"):
        raw = artwork.get(key)
        if raw is None:
            continue
        checked = _check_safe_rel_path(root, raw, label=f"artwork.{key}", errors=errors)
        if isinstance(raw, str):
            parts = PurePosixPath(raw.strip()).parts
            valid_ext = raw.strip().lower().endswith(ARTWORK_ALLOWED_EXTS)
            if not parts or parts[0] != "assets" or not valid_ext:
                errors.append(
                    f"artwork.{key} must be a relative .svg/.png/.webp path under 'assets/'"
                )
            elif checked is not None:
                if not checked.is_file():
                    errors.append(f"artwork.{key} file not found: {raw!r}")
                else:
                    _validate_artwork_file(checked, f"artwork.{key}", errors)
    for color_key in ("tone", "tint"):
        raw_color = artwork.get(color_key, "")
        if raw_color and (
            not isinstance(raw_color, str) or not HEX_COLOR_RE.match(raw_color.strip())
        ):
            errors.append(f"artwork.{color_key} must be a hex color (#rgb/#rrggbb)")


def _validate_readme_file(root: Path, raw_path: Any, *, label: str, errors: list[str]) -> None:
    checked = _check_safe_rel_path(root, raw_path, label=label, errors=errors)
    if not isinstance(raw_path, str) or not raw_path.strip():
        return
    clean = raw_path.strip()
    parts = PurePosixPath(clean).parts
    if (
        not parts
        or not clean.lower().endswith(".md")
        or (len(parts) > 1 and parts[0] != "docs")
    ):
        errors.append(
            f"{label} must be a top-level .md file or a relative .md file under 'docs/'"
        )
        return
    if checked is None:
        return
    if not checked.is_file():
        errors.append(f"{label} file not found: {raw_path!r}")
        return
    try:
        raw = checked.read_bytes()
    except OSError as exc:
        errors.append(f"{label} could not be read: {exc}")
        return
    if len(raw) > MAX_PLUGIN_README_BYTES:
        errors.append(f"{label} exceeds {MAX_PLUGIN_README_BYTES} byte limit")
        return
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        errors.append(f"{label} must be valid UTF-8")
        return
    seen_assets: set[str] = set()
    fence_char = ""
    fence_len = 0
    for line in text.splitlines():
        fence_match = README_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not fence_char:
                fence_char, fence_len = marker[0], len(marker)
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and not line[fence_match.end() :].strip()
            ):
                fence_char, fence_len = "", 0
            continue
        if fence_char:
            continue
        for match in README_ASSET_IMG_RE.finditer(line):
            sub_path = match.group(1)
            if sub_path in seen_assets:
                continue
            seen_assets.add(sub_path)
            asset_rel = f"assets/{sub_path}"
            asset_label = f"{label} image {asset_rel!r}"
            asset_checked = _check_safe_rel_path(root, asset_rel, label=asset_label, errors=errors)
            if asset_checked is None:
                continue
            if not asset_checked.is_file():
                errors.append(f"{asset_label} file not found")
                continue
            _validate_artwork_file(asset_checked, asset_label, errors, require_viewbox=False)


def _validate_i18n(root: Path, i18n: Any, errors: list[str]) -> None:
    if not isinstance(i18n, dict):
        errors.append("[i18n] must be a table keyed by BCP-47 locale tags")
        return
    if len(i18n) > 16:
        errors.append("[i18n] supports at most 16 locales")
        return
    for locale, table in i18n.items():
        if not isinstance(locale, str) or not LOCALE_TAG_RE.match(locale):
            errors.append(f"[i18n] invalid BCP-47 locale tag: {locale!r}")
            continue
        label = f"[i18n.{locale}]"
        if not isinstance(table, dict):
            errors.append(f"{label} must be a table")
            continue
        _check_extra_keys(
            table,
            frozenset(
                {
                    "name",
                    "description",
                    "readme",
                    "skins",
                    "pointer_packs",
                    "surfaces",
                    "asr_providers",
                    "tts_providers",
                    "audio_bridges",
                    "settings",
                    "ui_actions",
                }
            ),
            label,
            errors,
        )
        for text_key in ("name", "description"):
            val = table.get(text_key)
            if val is not None and not isinstance(val, str):
                errors.append(f"{label}.{text_key} must be a string")
        if table.get("readme") is not None:
            _validate_readme_file(root, table["readme"], label=f"{label}.readme", errors=errors)
        for map_key in (
            "skins",
            "pointer_packs",
            "surfaces",
            "asr_providers",
            "tts_providers",
            "audio_bridges",
        ):
            slot_map = table.get(map_key)
            if slot_map is None:
                continue
            if not isinstance(slot_map, dict):
                errors.append(f"{label}.{map_key} must be a table")
                continue
            for item_id, item_label in slot_map.items():
                if not isinstance(item_id, str) or not SLOT_OPTION_ID_RE.match(item_id.strip()):
                    errors.append(f"{label}.{map_key} invalid slug key: {item_id!r}")
                if not isinstance(item_label, str):
                    errors.append(f"{label}.{map_key}[{item_id!r}] must be a string")
        settings_map = table.get("settings")
        if settings_map is not None:
            if not isinstance(settings_map, dict):
                errors.append(f"{label}.settings must be a table")
            else:
                for fkey, ftable in settings_map.items():
                    if not isinstance(fkey, str) or not FIELD_KEY_RE.match(fkey.strip()):
                        errors.append(f"{label}.settings invalid field key: {fkey!r}")
                        continue
                    if not isinstance(ftable, dict):
                        errors.append(f"{label}.settings.{fkey} must be a table")
                        continue
                    _check_extra_keys(
                        ftable,
                        frozenset({"label", "description", "placeholder", "options"}),
                        f"{label}.settings.{fkey}",
                        errors,
                    )
                    opts = ftable.get("options")
                    if opts is not None and not isinstance(opts, dict):
                        errors.append(f"{label}.settings.{fkey}.options must be a table")
        ui_map = table.get("ui_actions")
        if ui_map is not None:
            if not isinstance(ui_map, dict):
                errors.append(f"{label}.ui_actions must be a table")
            else:
                for aid, atable in ui_map.items():
                    if not isinstance(aid, str) or not SLOT_OPTION_ID_RE.match(aid.strip()):
                        errors.append(f"{label}.ui_actions invalid action id: {aid!r}")
                        continue
                    if not isinstance(atable, dict):
                        errors.append(f"{label}.ui_actions.{aid} must be a table")
                        continue
                    _check_extra_keys(
                        atable,
                        frozenset({"label", "title"}),
                        f"{label}.ui_actions.{aid}",
                        errors,
                    )


def validate_plugin(plugin_dir: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate `<plugin_dir>/herlive-plugin.toml` and referenced files.

    Returns `(parsed_manifest, errors)`. An empty `errors` list means fully valid.
    """
    errors: list[str] = []
    root = plugin_dir.resolve()
    if not root.is_dir():
        return None, [f"Plugin directory not found: {plugin_dir}"]

    manifest_path = root / "herlive-plugin.toml"
    if manifest_path.is_symlink():
        return None, ["herlive-plugin.toml must not be a symlink"]
    if not manifest_path.is_file():
        return None, [f"Missing manifest: {manifest_path}"]

    try:
        data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        return None, [f"Failed to parse TOML: {exc}"]

    if not isinstance(data, dict):
        return None, ["Manifest root must be a TOML table"]

    _check_extra_keys(
        data,
        frozenset(
            {
                "schema_version",
                "id",
                "name",
                "version",
                "description",
                "author",
                "readme",
                "min_core_protocol",
                "min_host_api",
                "permissions",
                "artwork",
                "i18n",
                "settings",
                "contributes",
            }
        ),
        "manifest",
        errors,
    )

    if data.get("schema_version") != 1:
        errors.append(f"schema_version must be 1, got {data.get('schema_version')!r}")

    plugin_id = str(data.get("id") or "").strip()
    if not PLUGIN_ID_RE.match(plugin_id):
        errors.append(f"id must match {PLUGIN_ID_RE.pattern}: {plugin_id!r}")

    for meta_key in ("name", "version"):
        val = str(data.get(meta_key) or "").strip()
        if not val or len(val) > 96:
            errors.append(f"{meta_key} must be 1..96 non-whitespace chars")

    min_proto = data.get("min_core_protocol", 1)
    if isinstance(min_proto, bool) or not isinstance(min_proto, int) or min_proto < 1:
        errors.append(f"min_core_protocol must be an integer >= 1: {min_proto!r}")

    min_host_api = data.get("min_host_api", 1)
    if isinstance(min_host_api, bool) or not isinstance(min_host_api, int) or min_host_api < 1:
        errors.append(f"min_host_api must be an integer >= 1: {min_host_api!r}")

    raw_perms = data.get("permissions", [])
    if not isinstance(raw_perms, list):
        errors.append("permissions must be a list of strings")
        perms: set[str] = set()
    else:
        perms = set()
        for perm in raw_perms:
            if not isinstance(perm, str) or perm not in ALLOWED_PERMISSIONS:
                errors.append(f"Unknown permission: {perm!r}")
            else:
                perms.add(perm)

    if data.get("readme") is not None:
        _validate_readme_file(root, data["readme"], label="readme", errors=errors)

    if "artwork" in data:
        _validate_artwork(root, data["artwork"], errors)

    if "i18n" in data:
        _validate_i18n(root, data["i18n"], errors)

    if "settings" in data:
        _validate_settings(data["settings"], errors)

    contributes = data.get("contributes", {})
    if not isinstance(contributes, dict):
        errors.append("[contributes] must be a table")
        return data, errors

    _check_extra_keys(
        contributes,
        frozenset(
            {
                "skins",
                "pointer_packs",
                "surfaces",
                "asr_providers",
                "tts_providers",
                "audio_bridges",
                "personalization",
                "talker_presets",
                "external_tools",
                "hooks",
                "ui_actions",
                "runtime",
            }
        ),
        "[contributes]",
        errors,
    )

    runtime = contributes.get("runtime")
    has_runtime = runtime is not None
    if runtime is not None:
        if not isinstance(runtime, dict):
            errors.append("[contributes.runtime] must be a table")
        else:
            _check_extra_keys(
                runtime,
                frozenset({"command", "cwd", "timeout_ms"}),
                "[contributes.runtime]",
                errors,
            )
            rt_cwd = root
            if runtime.get("cwd") is not None:
                checked_cwd = _check_safe_rel_path(
                    root, runtime.get("cwd"), label="contributes.runtime.cwd", errors=errors
                )
                if checked_cwd is not None:
                    if not checked_cwd.is_dir():
                        errors.append(f"contributes.runtime.cwd does not exist: {runtime['cwd']!r}")
                    else:
                        rt_cwd = checked_cwd
            _validate_command(root, runtime.get("command"), rt_cwd, "contributes.runtime", errors)
            rt_timeout = runtime.get("timeout_ms", 10_000)
            if (
                isinstance(rt_timeout, bool)
                or not isinstance(rt_timeout, int)
                or not (1_000 <= rt_timeout <= 60_000)
            ):
                errors.append("contributes.runtime.timeout_ms must be 1000..60000")

    skins = contributes.get("skins", [])
    if skins:
        if "skin:provide" not in perms:
            errors.append("contributes.skins requires permission 'skin:provide'")
        for idx, skin in enumerate(skins):
            label = f"contributes.skins[{idx}]"
            if not isinstance(skin, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(skin, frozenset({"id", "label", "light", "dark"}), label, errors)
            if not SLOT_OPTION_ID_RE.match(str(skin.get("id") or "").strip()):
                errors.append(f"{label}.id must be an ASCII slug")
            if not str(skin.get("label") or "").strip():
                errors.append(f"{label}.label must not be empty")
            light = skin.get("light", {})
            dark = skin.get("dark", {})
            if light:
                _validate_css_table(light, f"{label}.light", errors)
            if dark:
                _validate_css_table(dark, f"{label}.dark", errors)
            if not light and not dark:
                errors.append(f"{label} must define light or dark CSS tokens")

    pointer_packs = contributes.get("pointer_packs", [])
    if pointer_packs:
        if "pointer:provide" not in perms:
            errors.append("contributes.pointer_packs requires permission 'pointer:provide'")
        if not isinstance(pointer_packs, list):
            errors.append("contributes.pointer_packs must be a list of tables")
        else:
            if len(pointer_packs) > MAX_POINTER_PACKS_PER_PLUGIN:
                errors.append(
                    f"Plugin declares more than {MAX_POINTER_PACKS_PER_PLUGIN} pointer packs"
                )
            seen_packs: set[str] = set()
            for idx, pack in enumerate(pointer_packs):
                label = f"contributes.pointer_packs[{idx}]"
                if not isinstance(pack, dict):
                    errors.append(f"{label} must be a table")
                    continue
                _check_extra_keys(
                    pack,
                    frozenset(
                        {
                            "id",
                            "label",
                            "archetype",
                            "applies_to",
                            "hotspot",
                            "scale",
                            "palette",
                            "svg",
                            "physics",
                            "tap_vfx",
                        }
                    ),
                    label,
                    errors,
                )
                pack_id = str(pack.get("id") or "").strip()
                if not SLOT_OPTION_ID_RE.match(pack_id):
                    errors.append(f"{label}.id must be an ASCII slug: {pack_id!r}")
                elif pack_id in seen_packs:
                    errors.append(f"Duplicate pointer pack id: {pack_id!r}")
                else:
                    seen_packs.add(pack_id)
                if not str(pack.get("label") or "").strip():
                    errors.append(f"{label}.label must not be empty")
                archetype = pack.get("archetype", "custom_svg")
                if archetype not in ALLOWED_POINTER_ARCHETYPES:
                    errors.append(f"{label}.archetype must be 'custom_svg', got: {archetype!r}")
                applies_to = pack.get("applies_to", "both")
                if applies_to not in ALLOWED_POINTER_SCOPES:
                    errors.append(f"{label}.applies_to invalid: {applies_to!r}")
                hotspot = pack.get("hotspot")
                if hotspot is not None:
                    if (
                        not isinstance(hotspot, list)
                        or len(hotspot) != 2
                        or any(
                            isinstance(v, bool)
                            or not isinstance(v, (int, float))
                            or not (0.0 <= float(v) <= 1.0)
                            for v in hotspot
                        )
                    ):
                        errors.append(f"{label}.hotspot must be [x, y] in [0.0, 1.0]")
                scale = pack.get("scale", 1.0)
                if (
                    isinstance(scale, bool)
                    or not isinstance(scale, (int, float))
                    or not (0.6 <= float(scale) <= 1.6)
                ):
                    errors.append(f"{label}.scale must be in 0.6..1.6")
                tap_vfx = pack.get("tap_vfx", "ripple")
                if tap_vfx not in ALLOWED_POINTER_TAP_VFX:
                    errors.append(f"{label}.tap_vfx invalid: {tap_vfx!r}")
                palette = pack.get("palette")
                if palette is not None:
                    if not isinstance(palette, dict):
                        errors.append(f"{label}.palette must be a table")
                    else:
                        _check_extra_keys(
                            palette, ALLOWED_POINTER_PALETTE_KEYS, f"{label}.palette", errors
                        )
                        for pkey, pval in palette.items():
                            if not isinstance(pval, str) or (
                                pval.strip() and not HEX_COLOR_RE.match(pval.strip())
                            ):
                                errors.append(
                                    f"{label}.palette.{pkey} must be a hex color: {pval!r}"
                                )
                physics = pack.get("physics")
                if physics is not None:
                    if not isinstance(physics, dict):
                        errors.append(f"{label}.physics must be a table")
                    else:
                        _check_extra_keys(
                            physics,
                            frozenset({"stiffness", "damping", "mass", "squash"}),
                            f"{label}.physics",
                            errors,
                        )
                        for pname, lo, hi in (
                            ("stiffness", 180.0, 1200.0),
                            ("damping", 10.0, 60.0),
                            ("mass", 0.4, 2.0),
                            ("squash", 0.0, 1.8),
                        ):
                            if pname in physics:
                                val = physics[pname]
                                if (
                                    isinstance(val, bool)
                                    or not isinstance(val, (int, float))
                                    or not (lo <= float(val) <= hi)
                                ):
                                    errors.append(f"{label}.physics.{pname} must be in {lo}..{hi}")
                svg = pack.get("svg")
                if svg is None:
                    errors.append(f"{label} requires [svg] with 'asset'")
                if svg is not None:
                    if not isinstance(svg, dict):
                        errors.append(f"{label}.svg must be a table")
                    else:
                        _check_extra_keys(
                            svg,
                            frozenset({"asset", "dark_asset", "rotate_with_velocity"}),
                            f"{label}.svg",
                            errors,
                        )
                        if (
                            "rotate_with_velocity" in svg
                            and not isinstance(svg["rotate_with_velocity"], bool)
                        ):
                            errors.append(f"{label}.svg.rotate_with_velocity must be a boolean")
                        for skey, req_asset in (("asset", True), ("dark_asset", False)):
                            raw_svg = svg.get(skey)
                            if raw_svg is None:
                                if req_asset:
                                    errors.append(f"{label}.svg.{skey} is required")
                                continue
                            checked_svg = _check_safe_rel_path(
                                root, raw_svg, label=f"{label}.svg.{skey}", errors=errors
                            )
                            if isinstance(raw_svg, str):
                                sparts = PurePosixPath(raw_svg.strip()).parts
                                if (
                                    not sparts
                                    or sparts[0] != "assets"
                                    or not raw_svg.strip().lower().endswith(".svg")
                                ):
                                    errors.append(
                                        f"{label}.svg.{skey} must be a relative .svg "
                                        "under 'assets/'"
                                    )
                                elif checked_svg is not None:
                                    if not checked_svg.is_file():
                                        errors.append(
                                            f"{label}.svg.{skey} file not found: {raw_svg!r}"
                                        )
                                    else:
                                        _validate_artwork_file(
                                            checked_svg, f"{label}.svg.{skey}", errors
                                        )

    surfaces = contributes.get("surfaces", [])
    if surfaces:
        if "surface:provide" not in perms:
            errors.append("contributes.surfaces requires permission 'surface:provide'")
        for idx, surf in enumerate(surfaces):
            label = f"contributes.surfaces[{idx}]"
            if not isinstance(surf, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                surf, frozenset({"id", "label", "command", "cwd", "timeout_ms"}), label, errors
            )
            if not SLOT_OPTION_ID_RE.match(str(surf.get("id") or "").strip()):
                errors.append(f"{label}.id must be an ASCII slug")
            if not str(surf.get("label") or "").strip():
                errors.append(f"{label}.label must not be empty")
            s_cwd = root
            if surf.get("cwd") is not None:
                checked = _check_safe_rel_path(
                    root, surf.get("cwd"), label=f"{label}.cwd", errors=errors
                )
                if checked is not None:
                    if not checked.is_dir():
                        errors.append(f"{label}.cwd does not exist: {surf['cwd']!r}")
                    else:
                        s_cwd = checked
            _validate_command(root, surf.get("command"), s_cwd, label, errors)
            s_timeout = surf.get("timeout_ms", 10_000)
            if (
                isinstance(s_timeout, bool)
                or not isinstance(s_timeout, int)
                or not (1_000 <= s_timeout <= 60_000)
            ):
                errors.append(f"{label}.timeout_ms must be 1000..60000")

    for speech_key in ("asr_providers", "tts_providers"):
        speech_items = contributes.get(speech_key, [])
        if not speech_items:
            continue
        if "provider:register" not in perms:
            errors.append(f"contributes.{speech_key} requires permission 'provider:register'")
        seen_speech: set[str] = set()
        for idx, item in enumerate(speech_items):
            label = f"contributes.{speech_key}[{idx}]"
            if not isinstance(item, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                item, frozenset({"id", "label", "command", "cwd", "timeout_ms"}), label, errors
            )
            sid = str(item.get("id") or "").strip()
            if not SLOT_OPTION_ID_RE.match(sid):
                errors.append(f"{label}.id must be an ASCII slug")
            elif sid in seen_speech:
                errors.append(f"Duplicate {speech_key} id: {sid!r}")
            else:
                seen_speech.add(sid)
            if not str(item.get("label") or "").strip():
                errors.append(f"{label}.label must not be empty")
            sp_cwd = root
            if item.get("cwd") is not None:
                checked = _check_safe_rel_path(
                    root, item.get("cwd"), label=f"{label}.cwd", errors=errors
                )
                if checked is not None:
                    if not checked.is_dir():
                        errors.append(f"{label}.cwd does not exist: {item['cwd']!r}")
                    else:
                        sp_cwd = checked
            _validate_command(root, item.get("command"), sp_cwd, label, errors)
            sp_timeout = item.get("timeout_ms", 15_000)
            if (
                isinstance(sp_timeout, bool)
                or not isinstance(sp_timeout, int)
                or not (1_000 <= sp_timeout <= 60_000)
            ):
                errors.append(f"{label}.timeout_ms must be 1000..60000")

    audio_bridges = contributes.get("audio_bridges", [])
    if audio_bridges:
        if "audio:bridge" not in perms:
            errors.append("contributes.audio_bridges requires permission 'audio:bridge'")
        seen_bridges: set[str] = set()
        for idx, bridge in enumerate(audio_bridges):
            label = f"contributes.audio_bridges[{idx}]"
            if not isinstance(bridge, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                bridge,
                frozenset(
                    {
                        "id",
                        "label",
                        "command",
                        "cwd",
                        "timeout_ms",
                        "supports_uplink",
                        "supports_downlink",
                        "mute_local_audio",
                        "downlink_mode",
                    }
                ),
                label,
                errors,
            )
            bid = str(bridge.get("id") or "").strip()
            if not SLOT_OPTION_ID_RE.match(bid):
                errors.append(f"{label}.id must be an ASCII slug")
            elif bid in seen_bridges:
                errors.append(f"Duplicate audio_bridges id: {bid!r}")
            else:
                seen_bridges.add(bid)
            if not str(bridge.get("label") or "").strip():
                errors.append(f"{label}.label must not be empty")
            ab_cwd = root
            if bridge.get("cwd") is not None:
                checked = _check_safe_rel_path(
                    root, bridge.get("cwd"), label=f"{label}.cwd", errors=errors
                )
                if checked is not None:
                    if not checked.is_dir():
                        errors.append(f"{label}.cwd does not exist: {bridge['cwd']!r}")
                    else:
                        ab_cwd = checked
            _validate_command(root, bridge.get("command"), ab_cwd, label, errors)
            ab_timeout = bridge.get("timeout_ms", 10_000)
            if (
                isinstance(ab_timeout, bool)
                or not isinstance(ab_timeout, int)
                or not (1_000 <= ab_timeout <= 60_000)
            ):
                errors.append(f"{label}.timeout_ms must be 1000..60000")
            for bkey in ("supports_uplink", "supports_downlink", "mute_local_audio"):
                if bkey in bridge and not isinstance(bridge[bkey], bool):
                    errors.append(f"{label}.{bkey} must be a boolean")
            if "downlink_mode" in bridge and bridge["downlink_mode"] not in ("pcm", "text"):
                errors.append(f"{label}.downlink_mode must be 'pcm' or 'text'")

    personalization = contributes.get("personalization")
    if personalization is not None:
        if "personalization:inject" not in perms:
            errors.append(
                "contributes.personalization requires permission 'personalization:inject'"
            )
        if not isinstance(personalization, dict):
            errors.append("[contributes.personalization] must be a table")
        else:
            _check_extra_keys(
                personalization, frozenset({"template"}), "[contributes.personalization]", errors
            )
            tmpl = str(personalization.get("template") or "").strip()
            if not tmpl or len(tmpl) > 2_000:
                errors.append("contributes.personalization.template must be 1..2000 chars")

    presets = contributes.get("talker_presets", [])
    if presets:
        if "provider:register" not in perms:
            errors.append("contributes.talker_presets requires permission 'provider:register'")
        for idx, preset in enumerate(presets):
            label = f"contributes.talker_presets[{idx}]"
            if not isinstance(preset, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                preset,
                frozenset(
                    {
                        "id",
                        "label",
                        "protocol",
                        "base_url",
                        "default_model",
                        "default_context_window",
                        "requires_api_key",
                        "compat",
                    }
                ),
                label,
                errors,
            )
            if not SLOT_OPTION_ID_RE.match(str(preset.get("id") or "").strip()):
                errors.append(f"{label}.id must be an ASCII slug")
            if preset.get("protocol") not in ALLOWED_PROTOCOLS:
                errors.append(f"{label}.protocol invalid: {preset.get('protocol')!r}")

    ext_tools = contributes.get("external_tools", [])
    if ext_tools:
        if "tool:register" not in perms:
            errors.append("contributes.external_tools requires permission 'tool:register'")
        if not has_runtime:
            errors.append("contributes.external_tools requires [contributes.runtime]")
        if len(ext_tools) > 64:
            errors.append("Plugin declares more than 64 external_tools")
        seen_tools: set[str] = set()
        for idx, tool in enumerate(ext_tools):
            label = f"contributes.external_tools[{idx}]"
            if not isinstance(tool, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                tool,
                frozenset(
                    {
                        "name",
                        "description",
                        "parameters",
                        "is_read_only",
                        "focus_impact",
                        "freshness_policy",
                        "visual_freshness_policy",
                        "counts_toward_budget",
                        "parks_pointer",
                        "timeout_ms",
                    }
                ),
                label,
                errors,
            )
            tname = str(tool.get("name") or "").strip()
            if not TOOL_NAME_RE.match(tname):
                errors.append(f"{label}.name must be ASCII snake_case: {tname!r}")
            elif tname in RESERVED_BUILTIN_TOOLS:
                errors.append(f"{label}.name collides with built-in tool: {tname!r}")
            elif tname in seen_tools:
                errors.append(f"Duplicate external tool name: {tname!r}")
            else:
                seen_tools.add(tname)
            tdesc = str(tool.get("description") or "").strip()
            if not tdesc or len(tdesc) > 600:
                errors.append(f"{label}.description must be 1..600 chars")
            if tool.get("focus_impact", "unaffected") not in ALLOWED_FOCUS_IMPACTS:
                errors.append(f"{label}.focus_impact invalid")
            if tool.get("freshness_policy", "current_only") not in ALLOWED_FRESHNESS:
                errors.append(f"{label}.freshness_policy invalid")
            if tool.get("visual_freshness_policy", "always") not in ALLOWED_VISUAL_FRESHNESS:
                errors.append(f"{label}.visual_freshness_policy invalid")
            t_params = tool.get("parameters")
            if t_params is not None:
                if not isinstance(t_params, dict) or t_params.get("type") != "object":
                    errors.append(f"{label}.parameters must be a JSON Schema object")

    hooks = contributes.get("hooks")
    if hooks is not None:
        if not isinstance(hooks, dict):
            errors.append("[contributes.hooks] must be a table")
        else:
            _check_extra_keys(
                hooks,
                frozenset(
                    {"lifecycle", "tool_gate", "observe", "sync_timeout_ms", "gate_timeout_ms"}
                ),
                "[contributes.hooks]",
                errors,
            )
            lifecycle = hooks.get("lifecycle", [])
            tool_gate = hooks.get("tool_gate", [])
            observe = hooks.get("observe", [])
            if (lifecycle or tool_gate or observe) and not has_runtime:
                errors.append("contributes.hooks requires [contributes.runtime]")
            if lifecycle:
                if "hook:lifecycle" not in perms:
                    errors.append("contributes.hooks.lifecycle requires 'hook:lifecycle'")
                for item in lifecycle:
                    if item not in ALLOWED_LIFECYCLE_HOOKS:
                        errors.append(f"Unknown lifecycle hook: {item!r}")
            if tool_gate:
                if "hook:tool_gate" not in perms:
                    errors.append("contributes.hooks.tool_gate requires 'hook:tool_gate'")
                for item in tool_gate:
                    if item not in ALLOWED_TOOL_GATE_HOOKS:
                        errors.append(f"Unknown tool_gate hook: {item!r}")
            if observe:
                if "hook:observe" not in perms:
                    errors.append("contributes.hooks.observe requires 'hook:observe'")
                for item in observe:
                    if item not in ALLOWED_OBSERVE_HOOKS:
                        errors.append(f"Unknown observe hook: {item!r}")
            sync_ms = hooks.get("sync_timeout_ms", 500)
            gate_ms = hooks.get("gate_timeout_ms", 80)
            if (
                isinstance(sync_ms, bool)
                or not isinstance(sync_ms, int)
                or not (20 <= sync_ms <= 2_000)
            ):
                errors.append("contributes.hooks.sync_timeout_ms must be 20..2000")
            if (
                isinstance(gate_ms, bool)
                or not isinstance(gate_ms, int)
                or not (10 <= gate_ms <= 500)
            ):
                errors.append("contributes.hooks.gate_timeout_ms must be 10..500")

    ui_actions = contributes.get("ui_actions", [])
    if ui_actions:
        if "ui:header_action" not in perms:
            errors.append("contributes.ui_actions requires permission 'ui:header_action'")
        seen_ui: set[str] = set()
        for idx, action in enumerate(ui_actions):
            label = f"contributes.ui_actions[{idx}]"
            if not isinstance(action, dict):
                errors.append(f"{label} must be a table")
                continue
            _check_extra_keys(
                action,
                frozenset(
                    {
                        "id",
                        "label",
                        "title",
                        "icon",
                        "icon_path",
                        "mode",
                        "renderer",
                        "entry",
                        "default_badge",
                    }
                ),
                label,
                errors,
            )
            aid = str(action.get("id") or "").strip()
            if not SLOT_OPTION_ID_RE.match(aid):
                errors.append(f"{label}.id must be an ASCII slug: {aid!r}")
            elif aid in seen_ui:
                errors.append(f"Duplicate ui_action id: {aid!r}")
            else:
                seen_ui.add(aid)
            if not str(action.get("label") or "").strip():
                errors.append(f"{label}.label must not be empty")
            icon_path = action.get("icon_path")
            if icon_path is not None:
                clean_svg = str(icon_path).strip()
                if len(clean_svg) > 512 or not SVG_PATH_RE.match(clean_svg):
                    errors.append(f"{label}.icon_path contains unsafe SVG path syntax")
            mode = action.get("mode", "sidebar")
            if mode == "sidebar" and "ui:sidebar" not in perms:
                errors.append(f"{label} sidebar mode requires permission 'ui:sidebar'")
            elif mode == "modal" and "ui:modal" not in perms:
                errors.append(f"{label} modal mode requires permission 'ui:modal'")
            elif mode == "stage" and "ui:stage" not in perms:
                errors.append(f"{label} stage mode requires permission 'ui:stage'")
            elif mode not in ("sidebar", "modal", "stage"):
                errors.append(f"{label}.mode must be 'sidebar', 'modal', or 'stage'")
            renderer = action.get("renderer", "declarative")
            if renderer not in ("declarative", "iframe"):
                errors.append(f"{label}.renderer must be 'declarative' or 'iframe'")
            entry = action.get("entry")
            if renderer == "iframe":
                if not entry:
                    errors.append(f"{label} renderer='iframe' requires 'entry'")
                else:
                    checked = _check_safe_rel_path(
                        root, entry, label=f"{label}.entry", errors=errors
                    )
                    rel_parts = PurePosixPath(str(entry).strip()).parts
                    if (
                        not rel_parts
                        or rel_parts[0] != "ui"
                        or not str(entry).strip().lower().endswith((".html", ".htm"))
                    ):
                        errors.append(f"{label}.entry must be a relative HTML path under 'ui/'")
                    elif checked is not None and not checked.is_file():
                        errors.append(f"{label}.entry file not found: {entry!r}")

    if _PydanticPluginManifest is not None and not errors:
        try:
            _PydanticPluginManifest.model_validate(data)
        except Exception as exc:
            errors.append(f"Pydantic PluginManifest validation failed: {exc}")

    return data, errors


def _read_json_line(
    proc: subprocess.Popen[bytes], read_buf: bytearray, *, timeout_s: float
) -> dict[str, Any]:
    assert proc.stdout is not None
    fd = proc.stdout.fileno()
    deadline = time.monotonic() + timeout_s
    while True:
        nl_idx = read_buf.find(b"\n")
        if nl_idx != -1:
            raw = bytes(read_buf[: nl_idx + 1])
            del read_buf[: nl_idx + 1]
            msg = json.loads(raw.decode("utf-8"))
            if not isinstance(msg, dict):
                raise RuntimeError(f"Worker emitted non-object JSON line: {msg!r}")
            return msg

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Timed out waiting for JSON-RPC response line")
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            raise TimeoutError("Timed out waiting for JSON-RPC response line")
        chunk = os.read(fd, 65_536)
        if not chunk:
            stderr_tail = ""
            if proc.stderr is not None:
                stderr_tail = proc.stderr.read(512).decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Worker closed stdout unexpectedly ({stderr_tail or 'EOF'})")
        read_buf.extend(chunk)


def _rpc_roundtrip(
    proc: subprocess.Popen[bytes],
    read_buf: bytearray,
    req_id: int,
    method: str,
    params: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    assert proc.stdin is not None
    wire = (
        json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    )
    proc.stdin.write(wire.encode("utf-8"))
    proc.stdin.flush()
    deadline = time.monotonic() + timeout_s
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Timed out waiting for reply to {method!r}")
        msg = _read_json_line(proc, read_buf, timeout_s=remaining)
        # Skip async worker->host notifications emitted during startup/operation.
        if "id" not in msg:
            continue
        if msg.get("id") != req_id:
            continue
        if msg.get("error") is not None:
            raise RuntimeError(f"Worker returned RPC error for {method!r}: {msg['error']}")
        result = msg.get("result")
        if not isinstance(result, dict):
            raise RuntimeError(f"Worker returned non-object result for {method!r}: {result!r}")
        return result


def _spawn_and_smoke_test(
    plugin_root: Path,
    *,
    command: list[str],
    cwd_rel: str | None,
    init_params: dict[str, Any],
    timeout_s: float,
) -> None:
    argv = list(command)
    if argv and argv[0] in ("python", "python3"):
        argv[0] = sys.executable
    cwd = (plugin_root / cwd_rel).resolve() if cwd_rel else plugin_root.resolve()
    # Unbuffered stdout prevents Python's BufferedReader from hiding lines from select().
    proc = subprocess.Popen(
        argv,
        cwd=str(cwd),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    read_buf = bytearray()
    try:
        _rpc_roundtrip(proc, read_buf, 1, "initialize", init_params, timeout_s=timeout_s)
        _rpc_roundtrip(proc, read_buf, 2, "shutdown", {}, timeout_s=timeout_s)
        if proc.stdin is not None:
            proc.stdin.close()
        proc.wait(timeout=timeout_s)
        if proc.returncode != 0:
            raise RuntimeError(
                f"Worker exited with non-zero status {proc.returncode} after shutdown"
            )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def smoke_test_plugin(
    plugin_dir: Path, manifest: dict[str, Any], *, timeout_s: float = 5.0
) -> list[str]:
    """Run JSON-RPC initialize + shutdown smoke tests against runtime and surface workers."""
    errors: list[str] = []
    root = plugin_dir.resolve()
    contributes = manifest.get("contributes") or {}

    runtime = contributes.get("runtime")
    if isinstance(runtime, dict):
        try:
            _spawn_and_smoke_test(
                root,
                command=[str(a) for a in runtime["command"]],
                cwd_rel=runtime.get("cwd"),
                init_params={
                    "protocol_version": 1,
                    "plugin_id": manifest["id"],
                    "settings": {},
                },
                timeout_s=timeout_s,
            )
        except Exception as exc:
            errors.append(f"runtime smoke test failed: {exc}")

    surfaces = contributes.get("surfaces") or []
    if surfaces:
        surf = surfaces[0]
        try:
            _spawn_and_smoke_test(
                root,
                command=[str(a) for a in surf["command"]],
                cwd_rel=surf.get("cwd"),
                init_params={
                    "protocol_version": 1,
                    "surface_id": surf["id"],
                    "settings": {},
                },
                timeout_s=timeout_s,
            )
        except Exception as exc:
            errors.append(f"surface {surf['id']!r} smoke test failed: {exc}")

    return errors


def infer_slots(manifest: dict[str, Any]) -> list[str]:
    contributes = manifest.get("contributes") or {}
    slots: list[str] = []
    if contributes.get("skins"):
        slots.append("skin")
    if contributes.get("pointer_packs"):
        slots.append("pointer")
    if contributes.get("surfaces"):
        slots.append("surface")
    if contributes.get("personalization") is not None:
        slots.append("personalization")
    if (
        contributes.get("talker_presets")
        or contributes.get("asr_providers")
        or contributes.get("tts_providers")
    ):
        slots.append("provider")
    if contributes.get("audio_bridges"):
        slots.append("audio")
    if contributes.get("external_tools"):
        slots.append("tool_pack")
    if contributes.get("hooks") is not None:
        slots.append("hook")
    if contributes.get("ui_actions"):
        slots.append("ui")
    return slots


def emit_registry_entry(
    manifest: dict[str, Any],
    *,
    source_url: str,
    homepage: str = "",
    trust: str = "verified",
    archive_url: str | None = None,
    sha256: str | None = None,
    cover_url: str | None = None,
    cover_dark_url: str | None = None,
    readme_url: str | None = None,
    i18n_readme_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    if trust not in ("official", "verified"):
        raise ValueError("Registry trust tier must be 'official' or 'verified'")
    if sha256 is not None and not SHA256_RE.match(sha256):
        raise ValueError("sha256 must be a 64-character lowercase hex digest")
    entry: dict[str, Any] = {
        "id": manifest["id"],
        "name": manifest["name"],
        "version": manifest["version"],
        "description": manifest.get("description", ""),
        "author": manifest.get("author", ""),
        "trust": trust,
        "slots": infer_slots(manifest),
        "permissions": list(manifest.get("permissions", [])),
        "source_url": source_url,
        "archive_url": archive_url,
        "sha256": sha256,
        "min_core_protocol": int(manifest.get("min_core_protocol", 1)),
        "homepage": homepage or source_url,
    }
    min_host_api = int(manifest.get("min_host_api", 1))
    if min_host_api > 1:
        entry["min_host_api"] = min_host_api
    if readme_url and readme_url.strip():
        entry["readme_url"] = readme_url.strip()
    raw_i18n = manifest.get("i18n")
    i18n_summary: dict[str, dict[str, str]] = {}
    if isinstance(raw_i18n, dict):
        for loc, table in raw_i18n.items():
            if not isinstance(loc, str) or not isinstance(table, dict):
                continue
            item: dict[str, str] = {}
            if str(table.get("name") or "").strip():
                item["name"] = str(table["name"]).strip()
            if str(table.get("description") or "").strip():
                item["description"] = str(table["description"]).strip()
            if item:
                i18n_summary[loc] = item
    if i18n_readme_urls:
        for loc, raw_url in i18n_readme_urls.items():
            clean_url = str(raw_url or "").strip()
            if clean_url:
                i18n_summary.setdefault(loc, {})["readme_url"] = clean_url
    if i18n_summary:
        entry["i18n"] = i18n_summary
    raw_art = manifest.get("artwork")
    if isinstance(raw_art, dict) or cover_url or cover_dark_url:
        tone = str(raw_art.get("tone") or "").strip() if isinstance(raw_art, dict) else ""
        tint = str(raw_art.get("tint") or "").strip() if isinstance(raw_art, dict) else ""
        if cover_url or cover_dark_url or tone or tint:
            entry["artwork"] = {
                "cover_url": cover_url,
                "cover_dark_url": cover_dark_url,
                "tone": tone,
                "tint": tint,
            }
    return entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate and smoke-test a HerLive plugin.")
    parser.add_argument("plugin_dir", type=Path, help="Path to plugin directory.")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Spawn runtime/surface worker and verify JSON-RPC initialize + shutdown.",
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=5.0,
        help="Per-RPC smoke-test timeout in seconds (default: 5.0).",
    )
    parser.add_argument(
        "--emit-registry-entry",
        action="store_true",
        help="Print a ready-to-PR JSON snippet for HerLive/HerLive-Plugins registry.json.",
    )
    parser.add_argument(
        "--source-url",
        default="https://github.com/OWNER/REPO",
        help="HTTPS source repository URL for --emit-registry-entry.",
    )
    parser.add_argument("--homepage", default="", help="Optional HTTPS homepage URL.")
    parser.add_argument(
        "--trust",
        choices=("official", "verified"),
        default="verified",
        help="Registry trust tier for --emit-registry-entry.",
    )
    parser.add_argument("--archive-url", default=None, help="Optional release archive HTTPS URL.")
    parser.add_argument("--sha256", default=None, help="Optional lowercase SHA-256 digest.")
    parser.add_argument("--readme-url", default=None, help="Optional HTTPS README Markdown URL.")
    args = parser.parse_args(argv)

    manifest, errors = validate_plugin(args.plugin_dir)
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    assert manifest is not None

    if args.smoke_test:
        smoke_errors = smoke_test_plugin(args.plugin_dir, manifest, timeout_s=args.timeout_s)
        if smoke_errors:
            for err in smoke_errors:
                print(f"FAIL: {err}", file=sys.stderr)
            return 1

    if args.emit_registry_entry:
        try:
            entry = emit_registry_entry(
                manifest,
                source_url=args.source_url,
                homepage=args.homepage,
                trust=args.trust,
                archive_url=args.archive_url,
                sha256=args.sha256,
                readme_url=args.readme_url,
            )
        except ValueError as exc:
            print(f"FAIL: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(entry, indent=2, ensure_ascii=False))
        return 0

    mode = " + smoke test" if args.smoke_test else ""
    print(f"OK: {manifest['id']} v{manifest['version']} passed manifest validation{mode}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
