#!/usr/bin/env python3
"""CI validator for `HerLive/HerLive-Plugins` `registry.json` (stdlib only)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
LOCALE_TAG_RE = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8}){0,2}$")
HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

ALLOWED_ROOT_KEYS = frozenset({"schema_version", "generated_at", "registry_url", "plugins"})
ALLOWED_ENTRY_KEYS = frozenset(
    {
        "id",
        "name",
        "version",
        "description",
        "author",
        "trust",
        "slots",
        "permissions",
        "source_url",
        "archive_url",
        "sha256",
        "min_core_protocol",
        "homepage",
        "readme_url",
        "i18n",
        "artwork",
    }
)
ALLOWED_TRUST = frozenset({"official", "verified"})
RESERVED_OFFICIAL_PREFIX = "herlive."
ALLOWED_SLOTS = frozenset(
    {
        "skin",
        "pointer",
        "surface",
        "personalization",
        "provider",
        "tool_pack",
        "perception",
        "hook",
        "ui",
        "pack",
    }
)
ALLOWED_PERMISSIONS = frozenset(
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
        "hook:lifecycle",
        "hook:tool_gate",
        "hook:observe",
        "ui:header_action",
        "ui:sidebar",
        "ui:modal",
        "ui:stage",
        "ui:activity_tray",
        "network:outbound",
    }
)


def _is_https_url(raw: Any) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    parsed = urllib.parse.urlparse(raw.strip())
    return parsed.scheme == "https" and bool(parsed.netloc)


def _is_https_or_loopback_url(raw: Any) -> bool:
    if not isinstance(raw, str) or not raw.strip():
        return False
    parsed = urllib.parse.urlparse(raw.strip())
    if parsed.username or parsed.password or not parsed.netloc:
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in LOOPBACK_HOSTS


def validate_registry_document(doc: Any) -> list[str]:
    """Validate a parsed `PluginRegistryDocument` JSON object; return list of errors."""
    errors: list[str] = []
    if not isinstance(doc, dict):
        return ["Registry document root must be a JSON object"]

    extra_root = sorted(set(doc.keys()) - ALLOWED_ROOT_KEYS)
    if extra_root:
        errors.append(f"Unknown top-level key(s): {', '.join(extra_root)}")

    if doc.get("schema_version") != 1:
        errors.append(f"schema_version must be 1, got {doc.get('schema_version')!r}")

    registry_url = doc.get("registry_url", "")
    if registry_url and not _is_https_url(registry_url):
        errors.append(f"registry_url must be a valid https:// URL: {registry_url!r}")

    plugins = doc.get("plugins")
    if not isinstance(plugins, list):
        errors.append("'plugins' must be a JSON array")
        return errors

    seen_ids: set[str] = set()
    for idx, entry in enumerate(plugins):
        label = f"plugins[{idx}]"
        if not isinstance(entry, dict):
            errors.append(f"{label} must be a JSON object")
            continue

        extra = sorted(set(entry.keys()) - ALLOWED_ENTRY_KEYS)
        if extra:
            errors.append(f"{label} contains unknown field(s): {', '.join(extra)}")

        pid = str(entry.get("id") or "").strip()
        if not PLUGIN_ID_RE.match(pid):
            errors.append(f"{label}.id must match {PLUGIN_ID_RE.pattern}: {pid!r}")
        elif pid in seen_ids:
            errors.append(f"Duplicate registry plugin id: {pid!r}")
        else:
            seen_ids.add(pid)

        for req_str in ("name", "version"):
            val = str(entry.get(req_str) or "").strip()
            if not val:
                errors.append(f"{label}.{req_str} must be non-empty")

        trust = entry.get("trust", "verified")
        if trust not in ALLOWED_TRUST:
            errors.append(f"{label}.trust must be 'official' or 'verified', got {trust!r}")
        elif trust == "verified" and pid.startswith(RESERVED_OFFICIAL_PREFIX):
            errors.append(
                f"{label}.id {pid!r} uses reserved official prefix {RESERVED_OFFICIAL_PREFIX!r} with trust='verified'"
            )

        min_proto = entry.get("min_core_protocol", 1)
        if isinstance(min_proto, bool) or not isinstance(min_proto, int) or min_proto < 1:
            errors.append(f"{label}.min_core_protocol must be an integer >= 1")

        slots = entry.get("slots", [])
        if not isinstance(slots, list) or not all(
            isinstance(s, str) and s in ALLOWED_SLOTS for s in slots
        ):
            errors.append(f"{label}.slots contains unsupported slot(s): {slots!r}")

        perms = entry.get("permissions", [])
        if not isinstance(perms, list):
            errors.append(f"{label}.permissions must be an array")
        else:
            bad_perms = [p for p in perms if not isinstance(p, str) or p not in ALLOWED_PERMISSIONS]
            if bad_perms:
                errors.append(f"{label}.permissions contains unknown permission(s): {bad_perms!r}")

        if not _is_https_url(entry.get("source_url")):
            errors.append(f"{label}.source_url must be a valid https:// URL")

        archive_url = entry.get("archive_url")
        if archive_url is not None and not _is_https_url(archive_url):
            errors.append(f"{label}.archive_url must be null or a valid https:// URL")

        homepage = entry.get("homepage", "")
        if homepage and not _is_https_url(homepage):
            errors.append(f"{label}.homepage must be empty or a valid https:// URL")

        readme_url = entry.get("readme_url")
        if readme_url is not None and not _is_https_or_loopback_url(readme_url):
            errors.append(
                f"{label}.readme_url must be null or a valid https:// (or loopback http://) URL"
            )

        sha256 = entry.get("sha256")
        if sha256 is not None:
            if not isinstance(sha256, str) or not SHA256_RE.match(sha256):
                errors.append(f"{label}.sha256 must be null or 64 lowercase hex characters")

        i18n = entry.get("i18n")
        if i18n is not None:
            if not isinstance(i18n, dict) or len(i18n) > 16:
                errors.append(f"{label}.i18n must be an object with at most 16 locales")
            else:
                for loc, loc_val in i18n.items():
                    if not isinstance(loc, str) or not LOCALE_TAG_RE.match(loc):
                        errors.append(f"{label}.i18n contains invalid locale tag: {loc!r}")
                        continue
                    if not isinstance(loc_val, dict):
                        errors.append(f"{label}.i18n[{loc!r}] must be an object")
                        continue
                    extra_loc = sorted(set(loc_val.keys()) - {"name", "description", "readme_url"})
                    if extra_loc:
                        errors.append(
                            f"{label}.i18n[{loc!r}] contains unknown key(s): {', '.join(extra_loc)}"
                        )
                    for text_key in ("name", "description"):
                        text_val = loc_val.get(text_key)
                        if text_val is not None and not isinstance(text_val, str):
                            errors.append(f"{label}.i18n[{loc!r}].{text_key} must be a string")
                    loc_readme = loc_val.get("readme_url")
                    if loc_readme is not None and not _is_https_or_loopback_url(loc_readme):
                        errors.append(
                            f"{label}.i18n[{loc!r}].readme_url must be null or a valid https:// "
                            "(or loopback http://) URL"
                        )

        artwork = entry.get("artwork")
        if artwork is not None:
            if not isinstance(artwork, dict):
                errors.append(f"{label}.artwork must be an object or null")
            else:
                extra_art = sorted(
                    set(artwork.keys()) - {"cover_url", "cover_dark_url", "tone", "tint"}
                )
                if extra_art:
                    errors.append(
                        f"{label}.artwork contains unknown key(s): {', '.join(extra_art)}"
                    )
                for url_key in ("cover_url", "cover_dark_url"):
                    url_val = artwork.get(url_key)
                    if url_val is not None and not _is_https_url(url_val):
                        errors.append(f"{label}.artwork.{url_key} must be null or https:// URL")
                for color_key in ("tone", "tint"):
                    color_val = artwork.get(color_key, "")
                    if color_val and (
                        not isinstance(color_val, str) or not HEX_COLOR_RE.match(color_val.strip())
                    ):
                        errors.append(f"{label}.artwork.{color_key} must be a hex color")

    return errors


def validate_registry_file(path: Path) -> list[str]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"Failed to read/parse {path}: {exc}"]
    return validate_registry_document(parsed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate a HerLive plugin registry JSON file.")
    parser.add_argument("registry_path", type=Path, help="Path to registry.json")
    args = parser.parse_args(argv)

    errors = validate_registry_file(args.registry_path)
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1

    parsed = json.loads(args.registry_path.read_text(encoding="utf-8"))
    print(f"OK: {args.registry_path} is valid ({len(parsed.get('plugins', []))} plugins).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
