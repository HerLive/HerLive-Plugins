#!/usr/bin/env python3
"""Deterministic builder for the HerLive Plugin Registry & GitHub Pages site (stdlib only).

Builds `dist/`:
1. Validates every official plugin in `plugins/*/herlive-plugin.toml` using `verify_plugin.py`.
2. Packs deterministic ZIP archives into `dist/packages/<id>-<version>.zip` and computes SHA-256.
3. Validates and merges `community/registry.json` (`verified` entries) with official entries.
4. Writes `dist/registry.json` and validates it with `scripts/validate_registry.py`.
5. Copies `web/*` into `dist/` and publishes `skills/herlive-plugin-dev/` into `dist/skills/`
   after verifying every SHA-256 digest in `skill-manifest.json`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.parse
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SITE_URL = "https://herlive.github.io/HerLive-Plugins"
DEFAULT_REPO_URL = "https://github.com/HerLive/HerLive-Plugins"
FIXED_ZIP_TIME = (2025, 1, 1, 0, 0, 0)
SKIP_DIRS = frozenset({"__pycache__", ".git", ".pytest_cache", "node_modules"})
SKIP_FILES = frozenset({".DS_Store", "Thumbs.db", ".etag"})
SKIP_SUFFIXES = (".pyc", ".pyo")
MAX_README_BYTES = 64 * 1024
MAX_MEDIA_SVG_BYTES = 64 * 1024
MAX_MEDIA_RASTER_BYTES = 256 * 1024
ALLOWED_MEDIA_EXTS = (".svg", ".png", ".webp")

_MD_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_MD_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\("
    r"(?P<target><[^>]+>|[^)\s]+)"
    r"(?P<title>\s+(?:\"[^\"]*\"|'[^']*'))?"
    r"\)"
)
_SVG_FORBIDDEN_TAG_RE = re.compile(
    r"<\s*(?:script|foreignobject|iframe|object|embed|audio|video|animate|set|handler)\b",
    re.IGNORECASE,
)
_SVG_EVENT_HANDLER_RE = re.compile(r"\bon[a-z]+\s*=", re.IGNORECASE)
_SVG_UNSAFE_SCHEME_RE = re.compile(
    r"(?:javascript|vbscript)\s*:|data\s*:\s*text/html", re.IGNORECASE
)
_SVG_EXTERNAL_REF_RE = re.compile(
    r"""(?:(?:xlink:)?href|src)\s*=\s*["']\s*(?:https?:|file:|//)"""
    r"""|url\s*\(\s*["']?\s*(?:https?:|file:|//)""",
    re.IGNORECASE,
)
_SVG_IMPORT_RE = re.compile(r"@import\b", re.IGNORECASE)
_SVG_VIEWBOX_RE = re.compile(r"\bviewBox\s*=", re.IGNORECASE)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_registry_i18n(manifest: dict[str, Any]) -> dict[str, dict[str, str]]:
    raw_i18n = manifest.get("i18n")
    if not isinstance(raw_i18n, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for locale, table in raw_i18n.items():
        if not isinstance(locale, str) or not isinstance(table, dict):
            continue
        item: dict[str, str] = {}
        name = str(table.get("name") or "").strip()
        desc = str(table.get("description") or "").strip()
        if name:
            item["name"] = name
        if desc:
            item["description"] = desc
        if item:
            out[locale] = item
    return out


def _publish_artwork(
    plugin_dir: Path,
    manifest: dict[str, Any],
    *,
    plugin_id: str,
    covers_dir: Path,
    clean_site_url: str,
) -> dict[str, Any] | None:
    raw_art = manifest.get("artwork")
    if not isinstance(raw_art, dict):
        return None
    covers_dir.mkdir(parents=True, exist_ok=True)

    def _copy_cover(rel_path: Any, suffix: str) -> str | None:
        if not isinstance(rel_path, str) or not rel_path.strip():
            return None
        src = (plugin_dir / rel_path.strip()).resolve()
        if not src.is_relative_to(plugin_dir.resolve()) or not src.is_file():
            raise RuntimeError(f"Missing artwork file for {plugin_id}: {rel_path!r}")
        dest_name = f"{plugin_id}{suffix}{src.suffix.lower()}"
        shutil.copy2(src, covers_dir / dest_name)
        return f"{clean_site_url}/covers/{dest_name}"

    cover_url = _copy_cover(raw_art.get("cover"), "")
    cover_dark_url = _copy_cover(raw_art.get("cover_dark"), "-dark")
    tone = str(raw_art.get("tone") or "").strip()
    tint = str(raw_art.get("tint") or "").strip()
    if not cover_url and not cover_dark_url and not tone and not tint:
        return None
    return {
        "cover_url": cover_url,
        "cover_dark_url": cover_dark_url,
        "tone": tone,
        "tint": tint,
    }


def _resolve_safe_plugin_file(plugin_dir: Path, rel_path: str, *, label: str) -> Path:
    clean = rel_path.strip()
    if not clean or "\\" in clean:
        raise RuntimeError(f"Unsafe relative path for {label}: {rel_path!r}")
    rel = PurePosixPath(clean)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise RuntimeError(f"Unsafe relative path for {label}: {rel_path!r}")
    root = plugin_dir.resolve()
    cursor = root
    for part in rel.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise RuntimeError(f"Symlink not allowed for {label}: {rel_path!r}")
    resolved = cursor.resolve()
    if not resolved.is_relative_to(root):
        raise RuntimeError(f"Path escapes plugin root for {label}: {rel_path!r}")
    if not cursor.is_file():
        raise RuntimeError(f"Missing file for {label}: {rel_path!r}")
    return cursor


def _validate_media_asset(src: Path, *, label: str) -> None:
    lower = src.name.lower()
    if not lower.endswith(ALLOWED_MEDIA_EXTS):
        raise RuntimeError(
            f"Unsupported image extension for {label}: {src.name!r} "
            "(allowed: .svg, .png, .webp)"
        )
    raw = src.read_bytes()
    if lower.endswith(".svg"):
        if len(raw) > MAX_MEDIA_SVG_BYTES:
            raise RuntimeError(f"SVG media exceeds {MAX_MEDIA_SVG_BYTES} bytes for {label}")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(f"SVG media must be valid UTF-8 for {label}") from exc
        if "<svg" not in text.lower():
            raise RuntimeError(f"SVG media missing <svg> root for {label}")
        if (
            _SVG_FORBIDDEN_TAG_RE.search(text)
            or _SVG_EVENT_HANDLER_RE.search(text)
            or _SVG_UNSAFE_SCHEME_RE.search(text)
            or _SVG_EXTERNAL_REF_RE.search(text)
            or _SVG_IMPORT_RE.search(text)
        ):
            raise RuntimeError(f"SVG media failed static safety checks for {label}")
        return
    if len(raw) > MAX_MEDIA_RASTER_BYTES:
        raise RuntimeError(f"Raster media exceeds {MAX_MEDIA_RASTER_BYTES} bytes for {label}")
    if lower.endswith(".png") and not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError(f"Invalid PNG header for {label}")
    if lower.endswith(".webp") and (len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP"):
        raise RuntimeError(f"Invalid WebP header for {label}")


def _rewrite_readme_images(
    markdown_text: str,
    *,
    plugin_dir: Path,
    plugin_id: str,
    media_dir: Path,
    clean_site_url: str,
    label: str,
) -> str:
    assets_root = (plugin_dir / "assets").resolve()

    def _replace(match: re.Match[str]) -> str:
        alt = match.group("alt")
        raw_target = match.group("target")
        title = match.group("title") or ""
        target = (
            raw_target[1:-1]
            if raw_target.startswith("<") and raw_target.endswith(">")
            else raw_target
        )
        lower_target = target.lower()
        if lower_target.startswith(("https://", "http://")):
            return match.group(0)
        norm = target[2:] if target.startswith("./") else target
        rel_posix = PurePosixPath(norm)
        if (
            "\\" in norm
            or rel_posix.is_absolute()
            or ".." in rel_posix.parts
            or len(rel_posix.parts) < 2
            or rel_posix.parts[0] != "assets"
        ):
            raise RuntimeError(
                f"{label} references image outside 'assets/': {target!r}"
            )
        src = _resolve_safe_plugin_file(plugin_dir, norm, label=f"{label} image {target!r}")
        if not src.resolve().is_relative_to(assets_root):
            raise RuntimeError(f"{label} image escapes assets/: {target!r}")
        _validate_media_asset(src, label=f"{label} image {target!r}")
        rel_under_assets = PurePosixPath(*rel_posix.parts[1:])
        dest = media_dir / plugin_id / rel_under_assets
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        quoted_rel = urllib.parse.quote(rel_under_assets.as_posix(), safe="/")
        return f"![{alt}]({clean_site_url}/media/{plugin_id}/{quoted_rel}{title})"

    out_lines: list[str] = []
    fence_char = ""
    fence_len = 0
    for line in markdown_text.splitlines(keepends=True):
        fence_match = _MD_FENCE_RE.match(line)
        if fence_match:
            marker = fence_match.group(1)
            if not fence_char:
                fence_char = marker[0]
                fence_len = len(marker)
            elif (
                marker[0] == fence_char
                and len(marker) >= fence_len
                and not line[fence_match.end() :].strip()
            ):
                fence_char = ""
                fence_len = 0
            out_lines.append(line)
            continue
        if fence_char:
            out_lines.append(line)
            continue
        out_lines.append(_MD_IMAGE_RE.sub(_replace, line))
    return "".join(out_lines)


def _publish_readmes(
    plugin_dir: Path,
    manifest: dict[str, Any],
    *,
    plugin_id: str,
    docs_dir: Path,
    media_dir: Path,
    clean_site_url: str,
) -> tuple[str | None, dict[str, str]]:
    """Publish top-level and localized plugin Markdown READMEs and rewrite relative asset images."""

    def _publish_one(rel_path: str, dest_name: str, *, label: str) -> str:
        if not rel_path.strip().lower().endswith(".md"):
            raise RuntimeError(f"README must be a .md file for {label}: {rel_path!r}")
        src = _resolve_safe_plugin_file(plugin_dir, rel_path, label=label)
        raw = src.read_bytes()
        if len(raw) > MAX_README_BYTES:
            raise RuntimeError(f"README exceeds {MAX_README_BYTES} bytes for {label}")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(f"README must be valid UTF-8 for {label}") from exc
        rewritten = _rewrite_readme_images(
            text,
            plugin_dir=plugin_dir,
            plugin_id=plugin_id,
            media_dir=media_dir,
            clean_site_url=clean_site_url,
            label=label,
        )
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / dest_name).write_text(rewritten, encoding="utf-8")
        return f"{clean_site_url}/docs/{dest_name}"

    readme_url: str | None = None
    raw_readme = manifest.get("readme")
    if isinstance(raw_readme, str) and raw_readme.strip():
        readme_url = _publish_one(
            raw_readme.strip(),
            f"{plugin_id}.md",
            label=f"{plugin_id} readme",
        )
    elif (plugin_dir / "README.md").exists() or (plugin_dir / "README.md").is_symlink():
        readme_url = _publish_one(
            "README.md",
            f"{plugin_id}.md",
            label=f"{plugin_id} readme",
        )

    localized_urls: dict[str, str] = {}
    raw_i18n = manifest.get("i18n")
    if isinstance(raw_i18n, dict):
        for locale, table in sorted(raw_i18n.items()):
            if not isinstance(locale, str) or not isinstance(table, dict):
                continue
            raw_loc_readme = table.get("readme")
            if isinstance(raw_loc_readme, str) and raw_loc_readme.strip():
                localized_urls[locale] = _publish_one(
                    raw_loc_readme.strip(),
                    f"{plugin_id}.{locale}.md",
                    label=f"{plugin_id} i18n.{locale}.readme",
                )

    return readme_url, localized_urls


def _validate_pointer_pack_assets(
    plugin_dir: Path,
    manifest: dict[str, Any],
    *,
    plugin_id: str,
) -> None:
    contributes = manifest.get("contributes")
    if not isinstance(contributes, dict):
        return
    packs = contributes.get("pointer_packs")
    if not isinstance(packs, list):
        return
    assets_root = (plugin_dir / "assets").resolve()
    for idx, pack in enumerate(packs):
        if not isinstance(pack, dict):
            continue
        if pack.get("archetype") != "custom_svg":
            continue
        pack_id = str(pack.get("id") or f"#{idx}")
        svg = pack.get("svg")
        if not isinstance(svg, dict):
            raise RuntimeError(
                f"Pointer pack {plugin_id}:{pack_id} with archetype='custom_svg' requires [svg]"
            )
        for key, required in (("asset", True), ("dark_asset", False)):
            raw = svg.get(key)
            if raw is None:
                if required:
                    raise RuntimeError(
                        f"Pointer pack {plugin_id}:{pack_id} missing required svg.{key}"
                    )
                continue
            if not isinstance(raw, str) or not raw.strip():
                raise RuntimeError(
                    f"Pointer pack {plugin_id}:{pack_id} svg.{key} must be a non-empty .svg path"
                )
            rel_posix = PurePosixPath(raw.strip())
            if (
                not rel_posix.parts
                or rel_posix.parts[0] != "assets"
                or not raw.strip().lower().endswith(".svg")
            ):
                raise RuntimeError(
                    f"Pointer pack {plugin_id}:{pack_id} svg.{key} must be a .svg under 'assets/'"
                )
            label = f"{plugin_id} pointer_packs[{pack_id}].svg.{key}"
            src = _resolve_safe_plugin_file(plugin_dir, raw.strip(), label=label)
            if not src.resolve().is_relative_to(assets_root):
                raise RuntimeError(f"{label} escapes assets/: {raw!r}")
            _validate_media_asset(src, label=label)
            if not _SVG_VIEWBOX_RE.search(src.read_text(encoding="utf-8")):
                raise RuntimeError(f"{label} SVG must declare a viewBox attribute")


def _detect_slots(manifest: dict[str, Any]) -> list[str]:
    contributes = manifest.get("contributes")
    if not isinstance(contributes, dict):
        return []
    slots: list[str] = []
    if contributes.get("skins"):
        slots.append("skin")
    if contributes.get("pointer_packs"):
        slots.append("pointer")
    if contributes.get("surfaces"):
        slots.append("surface")
    if contributes.get("personalization"):
        slots.append("personalization")
    if contributes.get("talker_presets"):
        slots.append("provider")
    if contributes.get("external_tools"):
        slots.append("tool_pack")
    if contributes.get("hooks"):
        slots.append("hook")
    if contributes.get("ui_actions"):
        slots.append("ui")
    return slots


def _pack_deterministic_zip(plugin_dir: Path, archive_path: Path, *, root_name: str) -> str:
    """Create a reproducible, symlink-free ZIP archive and return its lowercase SHA-256 hex."""
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    src_root = plugin_dir.resolve()
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and not (current / d).is_symlink()
        )
        for fname in sorted(filenames):
            if fname in SKIP_FILES or fname.endswith(SKIP_SUFFIXES):
                continue
            fpath = current / fname
            if fpath.is_symlink():
                raise ValueError(f"Symlink not allowed inside official plugin: {fpath}")
            if fpath.is_file():
                files.append(fpath)

    with zipfile.ZipFile(
        archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for fpath in sorted(files, key=lambda p: p.relative_to(src_root).as_posix()):
            rel_posix = fpath.relative_to(src_root).as_posix()
            arcname = f"{root_name}/{rel_posix}"
            info = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_TIME)
            mode = 0o755 if os.access(fpath, os.X_OK) else 0o644
            info.external_attr = (0o100000 | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, fpath.read_bytes())

    return _sha256_file(archive_path)


def _run_plugin_verifier(plugin_dir: Path, *, smoke_test: bool) -> None:
    verifier = REPO_ROOT / "skills" / "herlive-plugin-dev" / "scripts" / "verify_plugin.py"
    cmd = [sys.executable, str(verifier), str(plugin_dir)]
    if smoke_test:
        cmd.append("--smoke-test")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Plugin verification failed for {plugin_dir.name}: {detail}")


def _verify_skill_manifest(skill_dir: Path) -> None:
    manifest_path = skill_dir / "skill-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"Missing skill manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        raise RuntimeError("skill-manifest.json must declare a non-empty 'files' map")
    for rel, expected_sha in files.items():
        fpath = skill_dir / rel
        if not fpath.is_file():
            raise RuntimeError(f"Skill file listed in manifest is missing: {rel}")
        actual_sha = _sha256_file(fpath)
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"Skill file checksum drift for {rel}: manifest={expected_sha}, disk={actual_sha}"
            )


def _copy_tree_clean(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames if d not in SKIP_DIRS and not (current / d).is_symlink()
        )
        rel_dir = current.relative_to(src)
        target_dir = dst / rel_dir
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in sorted(filenames):
            if fname in SKIP_FILES or fname.endswith(SKIP_SUFFIXES):
                continue
            fpath = current / fname
            if fpath.is_symlink() or not fpath.is_file():
                continue
            shutil.copy2(fpath, target_dir / fname)


def build_site(
    *,
    site_url: str,
    repo_url: str,
    out_dir: Path,
    smoke_test: bool = True,
) -> dict[str, Any]:
    clean_site_url = site_url.rstrip("/")
    clean_repo_url = repo_url.rstrip("/")
    plugins_root = REPO_ROOT / "plugins"
    community_path = REPO_ROOT / "community" / "registry.json"
    web_root = REPO_ROOT / "web"
    skill_root = REPO_ROOT / "skills" / "herlive-plugin-dev"

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy static gallery frontend into dist/.
    if web_root.is_dir():
        _copy_tree_clean(web_root, out_dir)

    # 2. Verify and copy public self-updating skill into dist/skills/herlive-plugin-dev/.
    _verify_skill_manifest(skill_root)
    _copy_tree_clean(skill_root, out_dir / "skills" / "herlive-plugin-dev")

    # 3. Validate and package every official plugin under plugins/.
    official_entries: list[dict[str, Any]] = []
    official_ids: set[str] = set()
    packages_dir = out_dir / "packages"
    covers_dir = out_dir / "covers"
    docs_dir = out_dir / "docs"
    media_dir = out_dir / "media"
    for entry in sorted(plugins_root.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        manifest_path = entry / "herlive-plugin.toml"
        if not manifest_path.is_file():
            continue
        _run_plugin_verifier(entry, smoke_test=smoke_test)
        manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        plugin_id = str(manifest["id"]).strip()
        version = str(manifest["version"]).strip()
        if plugin_id in official_ids:
            raise RuntimeError(f"Duplicate official plugin id: {plugin_id!r}")
        official_ids.add(plugin_id)
        _validate_pointer_pack_assets(entry, manifest, plugin_id=plugin_id)

        archive_name = f"{plugin_id}-{version}.zip"
        archive_path = packages_dir / archive_name
        digest = _pack_deterministic_zip(entry, archive_path, root_name=entry.name)
        i18n_summary = _extract_registry_i18n(manifest)
        artwork_meta = _publish_artwork(
            entry,
            manifest,
            plugin_id=plugin_id,
            covers_dir=covers_dir,
            clean_site_url=clean_site_url,
        )
        readme_url, localized_readmes = _publish_readmes(
            entry,
            manifest,
            plugin_id=plugin_id,
            docs_dir=docs_dir,
            media_dir=media_dir,
            clean_site_url=clean_site_url,
        )
        for loc, loc_readme_url in localized_readmes.items():
            i18n_summary.setdefault(loc, {})["readme_url"] = loc_readme_url
        registry_item: dict[str, Any] = {
            "id": plugin_id,
            "name": str(manifest["name"]).strip(),
            "version": version,
            "description": str(manifest.get("description") or "").strip(),
            "author": str(manifest.get("author") or "HerLive Team").strip(),
            "trust": "official",
            "slots": _detect_slots(manifest),
            "permissions": list(manifest.get("permissions") or []),
            "source_url": f"{clean_repo_url}/tree/main/plugins/{entry.name}",
            "archive_url": f"{clean_site_url}/packages/{archive_name}",
            "sha256": digest,
            "min_core_protocol": int(manifest.get("min_core_protocol", 1)),
            "homepage": f"{clean_site_url}/#{plugin_id}",
        }
        if readme_url:
            registry_item["readme_url"] = readme_url
        if i18n_summary:
            registry_item["i18n"] = i18n_summary
        if artwork_meta:
            registry_item["artwork"] = artwork_meta
        official_entries.append(registry_item)

    # 4. Load and validate community PR entries (must be 'verified' and non-colliding).
    community_entries: list[dict[str, Any]] = []
    if community_path.is_file():
        community_doc = json.loads(community_path.read_text(encoding="utf-8"))
        raw_plugins = community_doc.get("plugins")
        if not isinstance(raw_plugins, list):
            raise RuntimeError("community/registry.json 'plugins' must be a list")
        for item in raw_plugins:
            if not isinstance(item, dict):
                raise RuntimeError("community/registry.json entry must be an object")
            pid = str(item.get("id") or "").strip()
            if pid in official_ids:
                raise RuntimeError(
                    f"Community plugin id {pid!r} collides with an official plugin"
                )
            if pid.startswith("herlive."):
                raise RuntimeError(
                    f"Community plugin id {pid!r} cannot use reserved official prefix 'herlive.'"
                )
            if item.get("trust") != "verified":
                raise RuntimeError(
                    f"Community plugin {pid!r} must have trust='verified' (not 'official')"
                )
            community_entries.append(item)

    generated_at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    registry_doc: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": generated_at,
        "registry_url": f"{clean_site_url}/registry.json",
        "plugins": official_entries + community_entries,
    }
    registry_out = out_dir / "registry.json"
    registry_out.write_text(
        json.dumps(registry_doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 5. Validate merged registry.json with the canonical validator.
    validator = REPO_ROOT / "scripts" / "validate_registry.py"
    proc = subprocess.run(
        [sys.executable, str(validator), str(registry_out)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Merged registry validation failed: {detail}")

    return registry_doc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build HerLive Plugin Registry & Pages dist/")
    parser.add_argument(
        "--site-url",
        default=os.environ.get("HERLIVE_PLUGINS_SITE_URL", DEFAULT_SITE_URL),
    )
    parser.add_argument("--repo-url", default=DEFAULT_REPO_URL)
    parser.add_argument("--out-dir", default=str(REPO_ROOT / "dist"))
    parser.add_argument("--no-smoke-test", action="store_true")
    args = parser.parse_args(argv)

    doc = build_site(
        site_url=args.site_url,
        repo_url=args.repo_url,
        out_dir=Path(args.out_dir),
        smoke_test=not args.no_smoke_test,
    )
    print(
        f"BUILT HerLive-Plugins dist/ ({len(doc['plugins'])} plugins, "
        f"registry={doc['registry_url']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
