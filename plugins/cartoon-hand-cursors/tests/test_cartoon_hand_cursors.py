"""Contract and artwork safety tests for `herlive.cartoon-hand-cursors` (v2.1.0 pure custom_svg)."""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
from pathlib import Path

import pytest

tomllib = importlib.import_module("tomllib")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR.parents[1]

BUILTIN_POINTER_IDS = frozenset(
    {"water", "crystal", "mist", "floating_glove", "sleeved_glove", "sleeved_mochi"}
)
ALLOWED_PALETTE_KEYS = frozenset({"primary", "secondary", "shadow", "ink", "accent"})
ALLOWED_PHYSICS_KEYS = frozenset({"stiffness", "damping", "mass", "squash"})
ALLOWED_TAP_VFX = frozenset({"none", "ripple", "star_tap", "pop_heart"})

EXPECTED_PACK_LABELS_ZH = {
    "cat_paw": "软萌猫爪",
    "magic_wand": "星光魔杖",
    "pixel_hand": "像素小手",
    "copilot_tag": "AI 协作名牌",
    "paper_plane": "滑翔纸飞机",
    "pixel_cat": "像素黑猫爪",
    "fluid_amber": "琥珀流体箭头",
    "fluid_ice": "冰白流体箭头",
    "soft_dot": "极简柔光圆点",
}

EXPECTED_PACK_SPECS = {
    "cat_paw": ("Soft Cat Paw", [0.14, 0.12], "pop_heart", True),
    "magic_wand": ("Starlight Wand", [0.10, 0.10], "star_tap", True),
    "pixel_hand": ("Retro Pixel Hand", [0.14, 0.08], "star_tap", False),
    "copilot_tag": ("AI Copilot Tag", [0.18, 0.17], "ripple", False),
    "paper_plane": ("Origami Paper Plane", [0.17, 0.18], "star_tap", True),
    "pixel_cat": ("Pixel Black Cat", [0.16, 0.22], "pop_heart", False),
    "fluid_amber": ("Amber Fluid Arrow", [0.23, 0.19], "ripple", False),
    "fluid_ice": ("Glacier Fluid Arrow", [0.23, 0.19], "ripple", False),
    "soft_dot": ("Magnetic Soft Dot", [0.50, 0.50], "ripple", False),
}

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


def _load_manifest_dict() -> dict:
    return tomllib.loads((PLUGIN_DIR / "herlive-plugin.toml").read_text(encoding="utf-8"))


def _assert_safe_svg(path: Path, *, expected_viewbox: str) -> str:
    assert path.is_file(), f"Missing {path}"
    raw = path.read_bytes()
    assert len(raw) <= 64 * 1024
    text = raw.decode("utf-8")
    assert "<svg" in text.lower()
    assert f'viewBox="{expected_viewbox}"' in text
    assert not _SVG_FORBIDDEN_TAG_RE.search(text)
    assert not _SVG_EVENT_HANDLER_RE.search(text)
    assert not _SVG_UNSAFE_SCHEME_RE.search(text)
    assert not _SVG_EXTERNAL_REF_RE.search(text)
    assert not _SVG_IMPORT_RE.search(text)
    return text


def test_manifest_fields_packs_settings_and_i18n() -> None:
    data = _load_manifest_dict()

    assert data["schema_version"] == 1
    assert data["id"] == "herlive.cartoon-hand-cursors"
    assert data["name"] == "Creative Cursor Collection"
    assert data["version"] == "2.1.0"
    assert data["author"] == "HerLive Official"
    assert data["readme"] == "README.md"
    assert data["min_core_protocol"] == 1
    assert data["permissions"] == ["pointer:provide"]

    assert data["artwork"] == {
        "cover": "assets/cover.svg",
        "cover_dark": "assets/cover-dark.svg",
        "tone": "#FF6B57",
        "tint": "#FADCD6",
    }

    settings = data["settings"]
    assert settings["mount_section"] == "pointer"
    fields = {f["key"]: f for f in settings["fields"]}
    assert list(fields.keys()) == ["elasticity", "vfx_enabled", "applies_to"]
    assert fields["elasticity"]["binds_to"] == "pointer_pack.physics_preset"
    assert fields["elasticity"]["type"] == "enum"
    assert fields["elasticity"]["default"] == "balanced"
    assert [opt["id"] for opt in fields["elasticity"]["options"]] == [
        "soft",
        "balanced",
        "crisp",
    ]
    assert fields["vfx_enabled"]["binds_to"] == "pointer_pack.tap_vfx_enabled"
    assert fields["vfx_enabled"]["type"] == "boolean"
    assert fields["vfx_enabled"]["default"] is True
    assert fields["applies_to"]["binds_to"] == "pointer_pack.applies_to"
    assert fields["applies_to"]["type"] == "enum"
    assert fields["applies_to"]["default"] == "both"
    assert [opt["id"] for opt in fields["applies_to"]["options"]] == [
        "both",
        "desktop",
        "stage",
    ]

    packs = {p["id"]: p for p in data["contributes"]["pointer_packs"]}
    assert list(packs.keys()) == list(EXPECTED_PACK_LABELS_ZH.keys())
    assert set(packs.keys()).isdisjoint(BUILTIN_POINTER_IDS)

    for pack_id, pack in packs.items():
        expected_label, expected_hotspot, expected_vfx, expected_rotate = EXPECTED_PACK_SPECS[
            pack_id
        ]
        assert pack["label"] == expected_label
        assert pack["archetype"] == "custom_svg", pack_id
        assert pack["applies_to"] == "both"
        assert "hand" not in pack
        assert "tap_choreography" not in pack
        assert pack["tap_vfx"] in ALLOWED_TAP_VFX
        assert pack["tap_vfx"] == expected_vfx
        assert pack["hotspot"] == expected_hotspot
        assert set(pack["palette"].keys()) == ALLOWED_PALETTE_KEYS
        assert set(pack["physics"].keys()) == ALLOWED_PHYSICS_KEYS
        assert "flight_style" not in pack["physics"]
        assert "svg" in pack
        assert pack["svg"]["asset"].startswith("assets/")
        assert pack["svg"]["dark_asset"].startswith("assets/")
        assert pack["svg"]["rotate_with_velocity"] is expected_rotate
        hx, hy = pack["hotspot"]
        assert 0.0 <= hx <= 1.0 and 0.0 <= hy <= 1.0

    zh = data["i18n"]["zh-CN"]
    assert zh["name"] == "灵动创意光标库"
    assert zh["readme"] == "docs/README.zh-CN.md"
    assert zh["pointer_packs"] == EXPECTED_PACK_LABELS_ZH
    assert set(zh["settings"].keys()) == {"elasticity", "vfx_enabled", "applies_to"}
    assert (PLUGIN_DIR / "README.md").is_file()
    assert (PLUGIN_DIR / "docs" / "README.zh-CN.md").is_file()


def test_svg_cursor_assets_artwork_safety_and_verify_plugin() -> None:
    for rel in ("assets/cover.svg", "assets/cover-dark.svg"):
        _assert_safe_svg(PLUGIN_DIR / rel, expected_viewbox="0 0 120 120")

    data = _load_manifest_dict()
    for pack in data["contributes"]["pointer_packs"]:
        light_text = _assert_safe_svg(
            PLUGIN_DIR / pack["svg"]["asset"], expected_viewbox="0 0 120 120"
        )
        dark_text = _assert_safe_svg(
            PLUGIN_DIR / pack["svg"]["dark_asset"], expected_viewbox="0 0 120 120"
        )
        if pack["id"] in ("pixel_hand", "pixel_cat"):
            assert 'shape-rendering="crispEdges"' in light_text
            assert 'shape-rendering="crispEdges"' in dark_text

    verifier = REPO_ROOT / "skills" / "herlive-plugin-dev" / "scripts" / "verify_plugin.py"
    if verifier.is_file():
        proc = subprocess.run(
            [sys.executable, str(verifier), str(PLUGIN_DIR), "--smoke-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout


def test_manifest_and_artwork_against_herlive_contracts() -> None:
    """Validate against HerLive's canonical `PluginManifest` and `validate_artwork_bytes`."""
    try:
        contracts_plugins = importlib.import_module("contracts.plugins")
    except ImportError:
        sibling_server = REPO_ROOT.parent / "HerLive" / "server"
        if not (sibling_server / "contracts" / "plugins.py").is_file():
            pytest.skip("Sibling HerLive server checkout not available")
        sys.path.insert(0, str(sibling_server))
        try:
            contracts_plugins = importlib.import_module("contracts.plugins")
        except ImportError:
            pytest.skip("Unable to import HerLive contracts.plugins")

    manifest = contracts_plugins.PluginManifest.model_validate(_load_manifest_dict())
    assert manifest.id == "herlive.cartoon-hand-cursors"
    assert manifest.version == "2.1.0"
    assert len(manifest.contributes.pointer_packs) == 9
    for pack in manifest.contributes.pointer_packs:
        assert pack.archetype == "custom_svg"
        assert pack.svg is not None

    svg_paths = ["assets/cover.svg", "assets/cover-dark.svg"]
    for pack in manifest.contributes.pointer_packs:
        svg_paths.append(pack.svg.asset)
        if pack.svg.dark_asset:
            svg_paths.append(pack.svg.dark_asset)

    for rel in svg_paths:
        path = PLUGIN_DIR / rel
        errors = contracts_plugins.validate_artwork_bytes(path.name, path.read_bytes())
        assert errors == [], f"{rel} failed validate_artwork_bytes: {errors}"
