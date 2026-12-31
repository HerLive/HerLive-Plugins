#!/usr/bin/env python3
"""Self-updating checker & manifest rebuilder for `herlive-plugin-dev` (stdlib only).

Features:
- 2.0 s default HTTP timeout with silent offline fallback (exit 0).
- ETag cache (`.etag`) with `If-None-Match` 304 Not Modified fast-path.
- Atomic staged download + strict SHA-256 verification of every file before replacement.
- Safe relative path guard rejecting absolute paths, `..`, backslashes, and symlinks.
- `--manifest-url` override for local testing/mirrors and `--rebuild-manifest` maintainer helper.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = (
    "https://herlive.github.io/HerLive-Plugins/skills/herlive-plugin-dev"
)
DEFAULT_TIMEOUT_S = 2.0
_MANIFEST_FILENAME = "skill-manifest.json"
_ETAG_FILENAME = ".etag"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SKIP_DIR_NAMES = frozenset({"__pycache__"})
_SKIP_FILE_NAMES = frozenset({_MANIFEST_FILENAME, _ETAG_FILENAME, ".DS_Store"})
_SKIP_SUFFIXES = (".pyc", ".pyo")


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_bytes(dest: Path, payload: bytes, *, mode: int | None = None) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.{secrets.token_hex(6)}.tmp"
    try:
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None and os.name != "nt":
            os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _validate_http_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Unsupported manifest/file URL: {url!r}")
    return url.strip()


def _validate_rel_path(skill_dir: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path or "\\" in rel_path:
        raise ValueError(f"Invalid relative skill path: {rel_path!r}")
    if rel_path.startswith("/") or rel_path in _SKIP_FILE_NAMES:
        raise ValueError(f"Disallowed skill path: {rel_path!r}")
    parts = rel_path.split("/")
    for part in parts:
        if not part or part in (".", "..") or part.startswith(".") or part in _SKIP_DIR_NAMES:
            raise ValueError(f"Unsafe path segment in {rel_path!r}")

    root = skill_dir.resolve()
    cursor = root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Refusing to traverse or overwrite symlink: {rel_path!r}")
    resolved = cursor.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path escapes skill directory: {rel_path!r}") from exc
    return cursor


def _read_local_manifest(skill_dir: Path) -> dict[str, Any]:
    path = skill_dir / _MANIFEST_FILENAME
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _iter_skill_files(skill_dir: Path) -> list[tuple[str, Path]]:
    root = skill_dir.resolve()
    collected: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur_dir = Path(dirpath)
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in _SKIP_DIR_NAMES
            and not d.startswith(".")
            and not (cur_dir / d).is_symlink()
        )
        for name in sorted(filenames):
            if name in _SKIP_FILE_NAMES or name.startswith(".") or name.endswith(_SKIP_SUFFIXES):
                continue
            full = cur_dir / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(root).as_posix()
            collected.append((rel, full))
    collected.sort(key=lambda item: item[0])
    return collected


def rebuild_manifest(skill_dir: Path) -> dict[str, Any]:
    """Recompute exact SHA-256 hashes for all files in `skill_dir` and update manifest."""
    existing = _read_local_manifest(skill_dir)
    files_map = {rel: _sha256_file(path) for rel, path in _iter_skill_files(skill_dir)}
    manifest: dict[str, Any] = {
        "version": str(existing.get("version") or "1.0.0"),
        "min_core_protocol": int(existing.get("min_core_protocol") or 1),
        "changelog": str(
            existing.get("changelog")
            or "Initial release of herlive-plugin-dev skill, contract reference, and tooling."
        ),
        "base_url": str(existing.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
        "files": files_map,
    }
    payload = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _atomic_write_bytes(skill_dir / _MANIFEST_FILENAME, payload, mode=0o644)
    return manifest


def _fetch_bytes(
    url: str, *, timeout_s: float, headers: dict[str, str] | None = None
) -> tuple[bytes, dict[str, str]]:
    safe_url = _validate_http_url(url)
    req_headers = {"User-Agent": "herlive-plugin-dev-updater/1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(safe_url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        return data, resp_headers


def _is_already_current(
    skill_dir: Path, local_manifest: dict[str, Any], remote_version: str, files: dict[str, str]
) -> bool:
    if str(local_manifest.get("version") or "") != remote_version:
        return False
    for rel_path, expected_sha in files.items():
        target = _validate_rel_path(skill_dir, rel_path)
        if not target.is_file() or _sha256_file(target) != expected_sha:
            return False
    return True


def _parse_remote_manifest(
    raw_bytes: bytes, *, skill_dir: Path, manifest_url: str
) -> tuple[dict[str, Any], str, dict[str, str]]:
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"Remote skill-manifest.json is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Remote skill-manifest.json root must be a JSON object")

    version = str(parsed.get("version") or "").strip()
    if not version:
        raise ValueError("Remote skill-manifest.json missing non-empty 'version'")

    raw_files = parsed.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise ValueError("Remote skill-manifest.json missing non-empty 'files' map")

    validated_files: dict[str, str] = {}
    for rel_path, raw_sha in raw_files.items():
        _validate_rel_path(skill_dir, rel_path)
        if not isinstance(raw_sha, str) or not _SHA256_RE.match(raw_sha.strip().lower()):
            raise ValueError(f"Invalid SHA-256 digest for {rel_path!r}: {raw_sha!r}")
        validated_files[rel_path] = raw_sha.strip().lower()

    raw_base = parsed.get("base_url")
    if isinstance(raw_base, str) and raw_base.strip():
        base_url = _validate_http_url(raw_base).rstrip("/")
    else:
        base_url = manifest_url.rsplit("/", 1)[0].rstrip("/")
    return parsed, base_url, validated_files


def check_and_update(
    *,
    skill_dir: Path,
    manifest_url: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    check_only: bool = False,
    quiet: bool = False,
) -> int:
    """Check remote manifest and atomically self-update if verified.

    Returns 0 on up-to-date, 304 cache hit, successful update, or offline fallback.
    Returns 2 on integrity/security failure (tampered SHA-256 or unsafe path).
    """
    local_manifest = _read_local_manifest(skill_dir)
    if manifest_url:
        target_manifest_url = manifest_url.strip()
    else:
        base = str(local_manifest.get("base_url") or DEFAULT_BASE_URL).rstrip("/")
        target_manifest_url = f"{base}/{_MANIFEST_FILENAME}"

    etag_path = skill_dir / _ETAG_FILENAME
    req_headers: dict[str, str] = {}
    if etag_path.is_file() and not etag_path.is_symlink():
        try:
            cached_etag = etag_path.read_text(encoding="utf-8").strip()
            if cached_etag:
                req_headers["If-None-Match"] = cached_etag
        except OSError:
            pass

    try:
        raw_manifest, resp_headers = _fetch_bytes(
            target_manifest_url, timeout_s=timeout_s, headers=req_headers
        )
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            if not quiet:
                print("herlive-plugin-dev is up to date (304 Not Modified).")
            return 0
        if not quiet:
            print(
                f"herlive-plugin-dev update skipped (HTTP {exc.code}; continuing offline).",
                file=sys.stderr,
            )
        return 0
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        if not quiet:
            print(
                f"herlive-plugin-dev update skipped (offline: {exc}).",
                file=sys.stderr,
            )
        return 0

    try:
        remote_manifest, base_url, remote_files = _parse_remote_manifest(
            raw_manifest, skill_dir=skill_dir, manifest_url=target_manifest_url
        )
    except ValueError as exc:
        print(f"herlive-plugin-dev update rejected: {exc}", file=sys.stderr)
        return 2

    remote_version = str(remote_manifest["version"]).strip()
    etag_value = resp_headers.get("etag", "").strip()

    if _is_already_current(skill_dir, local_manifest, remote_version, remote_files):
        if etag_value and not check_only:
            _atomic_write_bytes(etag_path, (etag_value + "\n").encode("utf-8"), mode=0o644)
        if not quiet:
            print(f"herlive-plugin-dev {remote_version} is already up to date.")
        return 0

    if check_only:
        if not quiet:
            local_ver = str(local_manifest.get("version") or "unknown")
            print(f"herlive-plugin-dev update available: {local_ver} -> {remote_version}")
        return 0

    stage_root = Path(tempfile.mkdtemp(prefix=".update-stage-", dir=str(skill_dir)))
    try:
        staged_targets: list[tuple[Path, Path, bool]] = []
        for rel_path, expected_sha in remote_files.items():
            dest_path = _validate_rel_path(skill_dir, rel_path)
            file_url = f"{base_url}/{rel_path}"
            try:
                file_bytes, _ = _fetch_bytes(file_url, timeout_s=timeout_s)
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
                if not quiet:
                    print(
                        f"herlive-plugin-dev download interrupted for {rel_path}: {exc}",
                        file=sys.stderr,
                    )
                return 0

            actual_sha = _sha256_bytes(file_bytes)
            if actual_sha != expected_sha:
                print(
                    f"herlive-plugin-dev SHA-256 mismatch for {rel_path}: "
                    f"expected {expected_sha}, got {actual_sha}. Existing files untouched.",
                    file=sys.stderr,
                )
                return 2

            staged_file = stage_root / rel_path
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            staged_file.write_bytes(file_bytes)
            is_script = rel_path.startswith("scripts/") and rel_path.endswith(".py")
            staged_targets.append((staged_file, dest_path, is_script))

        for staged_file, dest_path, is_script in staged_targets:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(staged_file, 0o755 if is_script else 0o644)
            os.replace(staged_file, dest_path)

        normalized_manifest = (
            json.dumps(remote_manifest, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        _atomic_write_bytes(skill_dir / _MANIFEST_FILENAME, normalized_manifest, mode=0o644)
        if etag_value:
            _atomic_write_bytes(etag_path, (etag_value + "\n").encode("utf-8"), mode=0o644)
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

    if not quiet:
        print(f"herlive-plugin-dev updated cleanly to {remote_version}.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Self-update checker and manifest rebuilder for herlive-plugin-dev."
    )
    parser.add_argument(
        "--skill-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Skill directory containing skill-manifest.json (defaults to parent of scripts/).",
    )
    parser.add_argument(
        "--manifest-url",
        type=str,
        default=None,
        help="Override remote skill-manifest.json URL (for mirrors or local tests).",
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=DEFAULT_TIMEOUT_S,
        help="HTTP request timeout in seconds (default: 2.0).",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Check whether an update is available without modifying files.",
    )
    parser.add_argument(
        "--rebuild-manifest",
        action="store_true",
        help="Recompute SHA-256 hashes for all files in the skill directory.",
    )
    parser.add_argument("--quiet", action="store_true", help="Suppress routine status output.")
    args = parser.parse_args(argv)

    skill_dir = args.skill_dir.resolve()
    if args.rebuild_manifest:
        manifest = rebuild_manifest(skill_dir)
        if not args.quiet:
            print(
                f"Rebuilt {skill_dir / _MANIFEST_FILENAME} "
                f"(version={manifest['version']}, files={len(manifest['files'])})."
            )
        return 0

    return check_and_update(
        skill_dir=skill_dir,
        manifest_url=args.manifest_url,
        timeout_s=args.timeout_s,
        check_only=args.check_only,
        quiet=args.quiet,
    )


if __name__ == "__main__":
    raise SystemExit(main())
