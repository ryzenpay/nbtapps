# SPDX-License-Identifier: LicenseRef-PolyForm-Strict-1.0.0
"""Official NBTApps catalogue client with Ed25519 and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

OFFICIAL_BASE = "https://catalogue.nbtapps.com/v1/"
# From android/app/src/main/java/com/nbtapps/store/data/catalogue/OfficialCatalogue.kt
INDEX_PUBKEY_HEX = "8479c681125f7689611afb2d1cc185ba462fe51d4c52562a25b1a11f491ce208"
PACKAGE_PUBKEY_HEX = "9ee0f6384ee29cdb6db26bd135d0391722134f849e9e42ab982cf93afb13051a"

CACHE_DIR = Path(__file__).resolve().parent / ".cache"
PACKAGES_CACHE_DIR = CACHE_DIR / "packages"

SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def parse_semver(v: str) -> tuple[int, int, int, int, tuple[Any, ...]] | None:
    m = SEMVER_RE.match(v or "")
    if not m:
        return None
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre = m.group(4)
    if pre is None:
        return (major, minor, patch, 1, ())
    parts: list[Any] = []
    for p in pre.split("."):
        parts.append((0, int(p)) if p.isdigit() else (1, p))
    return (major, minor, patch, 0, tuple(parts))


def compare_semver(a: str, b: str) -> int:
    pa, pb = parse_semver(a), parse_semver(b)
    if pa is None or pb is None:
        return (a > b) - (a < b)
    return (pa > pb) - (pa < pb)


def verify_ed25519(pubkey_hex: str, message: bytes, signature: bytes) -> bool:
    if len(signature) != 64:
        return False
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
        key.verify(signature, message)
        return True
    except (InvalidSignature, ValueError):
        return False


class CatalogueError(RuntimeError):
    pass


class CatalogueClient:
    def __init__(self, base_url: str = OFFICIAL_BASE) -> None:
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self._index: dict[str, Any] | None = None
        self._fetched_at: float = 0.0
        self._details_cache: dict[str, dict[str, Any]] = {}
        PACKAGES_CACHE_DIR.mkdir(parents=True, exist_ok=True)

    async def get_index(self, force: bool = False) -> dict[str, Any]:
        if not force and self._index is not None and (time.time() - self._fetched_at) < 300:
            return self._index

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            idx_resp = await client.get(self.base_url + "index.json")
            idx_resp.raise_for_status()
            sig_resp = await client.get(self.base_url + "index.json.sig")
            sig_resp.raise_for_status()

        raw_bytes = idx_resp.content
        sig_bytes = sig_resp.content
        if not verify_ed25519(INDEX_PUBKEY_HEX, raw_bytes, sig_bytes):
            raise CatalogueError("Catalogue index.json failed Ed25519 signature verification")

        try:
            raw = json.loads(raw_bytes.decode("utf-8"))
        except Exception as exc:
            raise CatalogueError(f"Catalogue index.json is malformed: {exc}") from exc

        if raw.get("schema") != 1:
            raise CatalogueError(f"Unsupported catalogue schema: {raw.get('schema')}")

        packages: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        def normalize_pkg(entry: dict[str, Any], community: bool) -> dict[str, Any] | None:
            pkg_id = entry.get("id")
            if not isinstance(pkg_id, str) or not pkg_id or pkg_id in seen_ids:
                return None
            if community and pkg_id.startswith("org.nbtapp."):
                return None

            def clean_versions(vlist: Any, require_sig: bool) -> list[dict[str, Any]]:
                out = []
                if not isinstance(vlist, list):
                    return out
                for item in vlist:
                    if not isinstance(item, dict):
                        continue
                    ver = item.get("version")
                    if not isinstance(ver, str) or parse_semver(ver) is None:
                        continue
                    sig = item.get("signature") if require_sig else None
                    if require_sig:
                        if not isinstance(sig, str) or len(sig) != 128:
                            continue
                        try:
                            bytes.fromhex(sig)
                        except ValueError:
                            continue
                    vcopy = dict(item)
                    vcopy["signature"] = sig
                    out.append(vcopy)
                out.sort(key=lambda x: parse_semver(x["version"]) or (0, 0, 0, 0, ()), reverse=True)
                return out

            stable = clean_versions(entry.get("versions"), require_sig=community)
            channels = entry.get("channels") if isinstance(entry.get("channels"), dict) else {}
            prereleases = clean_versions(channels.get("prerelease"), require_sig=community)
            stable_set = {v["version"] for v in stable}
            prereleases = [v for v in prereleases if v["version"] not in stable_set]

            if not stable and not prereleases:
                return None

            seen_ids.add(pkg_id)
            return {
                "id": pkg_id,
                "name": entry.get("name") or pkg_id,
                "summary": entry.get("summary") or "",
                "author": entry.get("author") or ("NBTApps" if not community else "Community"),
                "category": entry.get("category") or "",
                "details": entry.get("details") or f"details/{pkg_id}.json",
                "community": community,
                "versions": stable,
                "prereleases": prereleases,
                "latest": stable[0]["version"] if stable else prereleases[0]["version"],
            }

        for p in raw.get("packages") or []:
            norm = normalize_pkg(p, community=False)
            if norm:
                packages.append(norm)
        for p in raw.get("community") or []:
            norm = normalize_pkg(p, community=True)
            if norm:
                packages.append(norm)

        parsed = {
            "schema": raw.get("schema"),
            "serial": raw.get("serial"),
            "published": raw.get("published"),
            "source": self.base_url,
            "verified": True,
            "packages": packages,
        }
        self._index = parsed
        self._fetched_at = time.time()
        return parsed

    async def get_details(self, package_id: str) -> dict[str, Any]:
        if package_id in self._details_cache:
            return self._details_cache[package_id]
        idx = await self.get_index()
        pkg = next((p for p in idx["packages"] if p["id"] == package_id), None)
        if not pkg:
            raise CatalogueError(f"Unknown package: {package_id}")
        path = pkg["details"]
        if ".." in path or path.startswith("/"):
            raise CatalogueError(f"Invalid details path: {path}")
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(self.base_url + path)
            resp.raise_for_status()
        data = resp.json()
        self._details_cache[package_id] = data
        return data

    def find_version(self, index: dict[str, Any], package_id: str, version: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        pkg = next((p for p in index["packages"] if p["id"] == package_id), None)
        if not pkg:
            raise CatalogueError(f"Package '{package_id}' not found in catalogue")
        all_versions = pkg["versions"] + pkg["prereleases"]
        if version is None:
            chosen = pkg["versions"][0] if pkg["versions"] else pkg["prereleases"][0]
            return pkg, chosen
        chosen = next((v for v in all_versions if v["version"] == version), None)
        if not chosen:
            raise CatalogueError(f"Version '{version}' of '{package_id}' not found in catalogue")
        return pkg, chosen

    async def download_package(self, package_id: str, version: str | None = None) -> dict[str, Any]:
        """Download and verify a .nbtpkg archive (SHA-256 + Ed25519 manifest signature)."""
        index = await self.get_index()
        pkg, ver = self.find_version(index, package_id, version)
        url = ver.get("url")
        expected_sha256 = (ver.get("sha256") or "").lower()
        if not url or not url.startswith("https://"):
            raise CatalogueError(f"Invalid package URL for {package_id}@{ver['version']}")

        filename = f"{package_id}-{ver['version']}.nbtpkg"
        dest = PACKAGES_CACHE_DIR / filename

        # Check cache first
        need_download = True
        if dest.is_file() and expected_sha256:
            h = hashlib.sha256(dest.read_bytes()).hexdigest().lower()
            if h == expected_sha256:
                need_download = False

        if need_download:
            tmp = dest.with_suffix(".tmp")
            hasher = hashlib.sha256()
            async with httpx.AsyncClient(timeout=120.0, follow_redirects=True) as client:
                async with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    with open(tmp, "wb") as f:
                        async for chunk in resp.aiter_bytes(65536):
                            hasher.update(chunk)
                            f.write(chunk)
            actual_sha = hasher.hexdigest().lower()
            if expected_sha256 and actual_sha != expected_sha256:
                tmp.unlink(missing_ok=True)
                raise CatalogueError(
                    f"SHA-256 mismatch for {package_id}@{ver['version']}: expected {expected_sha256}, got {actual_sha}"
                )
            os.replace(tmp, dest)

        # Verify manifest Ed25519 signature
        with zipfile.ZipFile(dest, "r") as zf:
            manifest_bytes = zf.read("manifest.json")
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            if pkg["community"] and ver.get("signature"):
                sig_bytes = bytes.fromhex(ver["signature"])
            else:
                sig_bytes = zf.read("manifest.sig")

        if not verify_ed25519(PACKAGE_PUBKEY_HEX, manifest_bytes, sig_bytes):
            dest.unlink(missing_ok=True)
            raise CatalogueError(f"Ed25519 signature verification failed for {package_id}@{ver['version']}")

        install_path = dest
        if pkg["community"] and ver.get("signature"):
            # nbtctl reads manifest.sig from inside the zip rather than a detached signature,
            # and the strict zip profile requires manifest.json as entry 1 and manifest.sig as entry 2.
            # Write a staged copy preserving exact entry order, replacing manifest.sig in place.
            staged = PACKAGES_CACHE_DIR / f"{package_id}-{ver['version']}.signed.nbtpkg"
            with zipfile.ZipFile(dest, "r") as zin, zipfile.ZipFile(staged, "w") as zout:
                wrote_sig = False
                for info in zin.infolist():
                    if info.filename == "manifest.sig":
                        sig_info = zipfile.ZipInfo("manifest.sig", date_time=info.date_time)
                        sig_info.compress_type = zipfile.ZIP_STORED
                        sig_info.external_attr = info.external_attr
                        zout.writestr(sig_info, sig_bytes)
                        wrote_sig = True
                    else:
                        zout.writestr(info, zin.read(info.filename), compress_type=info.compress_type)
                        if info.filename == "manifest.json" and not any(i.filename == "manifest.sig" for i in zin.infolist()):
                            sig_info = zipfile.ZipInfo("manifest.sig", date_time=info.date_time)
                            sig_info.compress_type = zipfile.ZIP_STORED
                            zout.writestr(sig_info, sig_bytes)
                            wrote_sig = True
                if not wrote_sig:
                    raise CatalogueError("Archive missing manifest.json")
            install_path = staged

        return {
            "id": package_id,
            "version": ver["version"],
            "path": str(install_path),
            "filename": filename,
            "size": install_path.stat().st_size,
            "sha256": expected_sha256,
            "community": pkg["community"],
            "detached_signature": ver.get("signature"),
            "manifest": manifest,
        }
