"""Contract and artwork safety tests for `herlive.cartoon-hand-cursors`."""

from __future__ import annotations

import importlib
import re
import subprocess
import sys
from pathlib import Path

tomllib = importlib.import_module("tomllib")

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR.parents[1]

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


def test_manifest_fields_packs_settings_and_i18n() -> None:
    data = _load_manifest_dict()

    assert data["schema_version"] == 1
    assert data["id"] == "herlive.cartoon-hand-cursors"
    assert data["name"] == "Cartoon Hand Cursors"
    assert data["version"] == "1.0.0"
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
    assert fields["elasticity"]["type"] == "enum"
    assert fields["elasticity"]["default"] == "balanced"
    assert [opt["id"] for opt in fields["elasticity"]["options"]] == [
        "soft",
        "balanced",
        "crisp",
    ]
    assert fields["vfx_enabled"]["type"] == "boolean"
    assert fields["vfx_enabled"]["default"] is True
    assert fields["applies_to"]["type"] == "enum"
    assert fields["applies_to"]["default"] == "both"
    assert [opt["id"] for opt in fields["applies_to"]["options"]] == [
        "both",
        "desktop",
        "stage",
    ]

    packs = {p["id"]: p for p in data["contributes"]["pointer_packs"]}
    assert list(packs.keys()) == ["floating_glove", "sleeved_glove", "sleeved_mochi"]

    fg = packs["floating_glove"]
    assert fg["label"] == "Floating Magic Glove"
    assert fg["archetype"] == "sculpted_hand"
    assert fg["applies_to"] == "both"
    assert fg["hotspot"] == [0.08, 0.08]
    assert fg["scale"] == 1.0
    assert fg["tap_vfx"] == "star_tap"
    assert fg["tap_choreography"] == "boop_4phase"
    assert fg["hand"] == {
        "sleeve_mode": "floating",
        "style_variant": "glove",
        "slipstream": True,
        "goodbye_wave": True,
    }
    assert fg["palette"]["primary"] == "#FFFFFF"
    assert fg["palette"]["secondary"] == "#D9E3F2"
    assert fg["palette"]["ink"] == "#1E2430"
    assert fg["palette"]["cuff_top"] == "#FF7A69"
    assert fg["palette"]["cuff_bottom"] == "#E04735"
    assert fg["palette"]["accent"] == "#FACC15"
    assert fg["physics"] == {
        "stiffness": 600.0,
        "damping": 26.0,
        "mass": 0.80,
        "squash": 1.0,
        "flight_style": "swoop",
    }

    sg = packs["sleeved_glove"]
    assert sg["label"] == "Sleeved White Glove"
    assert sg["tap_vfx"] == "star_tap"
    assert sg["tap_choreography"] == "boop_4phase"
    assert sg["hand"] == {
        "sleeve_mode": "border_tethered",
        "style_variant": "glove",
        "slipstream": False,
        "goodbye_wave": True,
    }
    assert sg["palette"]["cuff_top"] == "#FFFFFF"
    assert sg["palette"]["cuff_bottom"] == "#E2E8F0"
    assert sg["palette"]["sleeve_hi"] == "#FF9180"
    assert sg["palette"]["sleeve_mid"] == "#FF6B57"
    assert sg["palette"]["sleeve_lo"] == "#DE4533"
    assert sg["physics"] == {
        "stiffness": 560.0,
        "damping": 24.0,
        "mass": 0.85,
        "squash": 1.0,
        "flight_style": "arc",
    }

    sm = packs["sleeved_mochi"]
    assert sm["label"] == "Sleeved Mochi Hand"
    assert sm["tap_vfx"] == "pop_heart"
    assert sm["tap_choreography"] == "boop_4phase"
    assert sm["hand"] == {
        "sleeve_mode": "border_tethered",
        "style_variant": "mochi",
        "slipstream": False,
        "goodbye_wave": True,
    }
    assert sm["palette"]["primary"] == "#FFF2E8"
    assert sm["palette"]["secondary"] == "#F2B58F"
    assert sm["palette"]["cuff_top"] == "#EFF6FF"
    assert sm["palette"]["cuff_bottom"] == "#DBEAFE"
    assert sm["palette"]["sleeve_hi"] == "#94C4FC"
    assert sm["palette"]["sleeve_mid"] == "#61A6FA"
    assert sm["palette"]["sleeve_lo"] == "#3B82F6"
    assert sm["palette"]["blush"] == "#FA7085"
    assert sm["palette"]["accent"] == "#FACC15"
    assert sm["physics"] == {
        "stiffness": 520.0,
        "damping": 21.0,
        "mass": 0.82,
        "squash": 1.15,
        "flight_style": "hop",
    }

    zh = data["i18n"]["zh-CN"]
    assert zh["name"] == "灵动小手光标"
    assert zh["readme"] == "docs/README.zh-CN.md"
    assert zh["pointer_packs"] == {
        "floating_glove": "悬浮魔术手套",
        "sleeved_glove": "长袖白手套",
        "sleeved_mochi": "长袖糯米手",
    }
    assert set(zh["settings"].keys()) == {"elasticity", "vfx_enabled", "applies_to"}
    assert (PLUGIN_DIR / "README.md").is_file()
    assert (PLUGIN_DIR / "docs" / "README.zh-CN.md").is_file()


def test_artwork_safety_and_verify_plugin() -> None:
    for rel in ("assets/cover.svg", "assets/cover-dark.svg"):
        path = PLUGIN_DIR / rel
        assert path.is_file(), f"Missing {rel}"
        raw = path.read_bytes()
        assert len(raw) <= 64 * 1024
        text = raw.decode("utf-8")
        assert "<svg" in text.lower()
        assert 'viewBox="0 0 240 120"' in text
        assert not _SVG_FORBIDDEN_TAG_RE.search(text)
        assert not _SVG_EVENT_HANDLER_RE.search(text)
        assert not _SVG_UNSAFE_SCHEME_RE.search(text)
        assert not _SVG_EXTERNAL_REF_RE.search(text)
        assert not _SVG_IMPORT_RE.search(text)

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
            return
        sys.path.insert(0, str(sibling_server))
        try:
            contracts_plugins = importlib.import_module("contracts.plugins")
        except ImportError:
            return

    manifest = contracts_plugins.PluginManifest.model_validate(_load_manifest_dict())
    assert manifest.id == "herlive.cartoon-hand-cursors"
    assert len(manifest.contributes.pointer_packs) == 3

    for rel in ("assets/cover.svg", "assets/cover-dark.svg"):
        path = PLUGIN_DIR / rel
        errors = contracts_plugins.validate_artwork_bytes(path.name, path.read_bytes())
        assert errors == [], f"{rel} failed validate_artwork_bytes: {errors}"
