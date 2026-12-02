"""Install an official, checksum-verified Deno binary inside youtube download gui.

No shell installer or system package manager is used. The caller must prevent
engine jobs from running during installation. Existing binaries remain in place
until the downloaded replacement has passed its checksum and version checks.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zipfile


RELEASE_API = "https://api.github.com/repos/denoland/deno/releases/latest"
ASSET_PREFIX = "https://github.com/denoland/deno/releases/download/"
MAX_DOWNLOAD = 300 * 1024 * 1024
TIMEOUT = 30
_REDIRECT_HOSTS = frozenset({
    "api.github.com", "github.com", "objects.githubusercontent.com",
    "release-assets.githubusercontent.com", "github-releases.githubusercontent.com",
})


class RuntimeInstallError(RuntimeError):
    """A readable installation failure; the prior runtime is retained."""


class _HTTPSRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if (parsed.scheme != "https" or parsed.hostname not in _REDIRECT_HOSTS
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise RuntimeInstallError("Deno download redirected outside the approved HTTPS download servers.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _asset_name() -> tuple[str, str]:
    system = platform.system()
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        arch = "aarch64"
    elif machine in {"x86_64", "amd64"}:
        arch = "x86_64"
    else:
        raise RuntimeInstallError(f"No automatic Deno installer is available for {system} {machine}. Install a supported runtime manually.")
    target = {"Darwin": "apple-darwin", "Windows": "pc-windows-msvc",
              "Linux": "unknown-linux-gnu"}.get(system)
    if not target:
        raise RuntimeInstallError(f"No automatic Deno installer is available for {system}. Install a supported runtime manually.")
    return f"deno-{arch}-{target}.zip", "deno.exe" if system == "Windows" else "deno"


def _read_url(url: str, destination: Path | None = None, limit: int = MAX_DOWNLOAD) -> bytes | str:
    """Read a bounded HTTPS response, or stream it to disk and return SHA256."""
    request = Request(url, headers={"User-Agent": "youtube-download-gui/1.0",
                                    "Accept": "application/vnd.github+json" if url == RELEASE_API else "application/octet-stream"})
    opener = build_opener(_HTTPSRedirects())
    digest = hashlib.sha256()
    pieces: list[bytes] = []
    size = 0
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            if urlsplit(response.geturl()).scheme != "https":
                raise RuntimeInstallError("The Deno download did not use HTTPS.")
            advertised = response.headers.get("Content-Length")
            if advertised:
                try:
                    if int(advertised) > limit:
                        raise RuntimeInstallError("The Deno download exceeds the allowed size.")
                except ValueError as exc:
                    raise RuntimeInstallError("The Deno download has an invalid content length.") from exc
            stream = destination.open("wb") if destination else None
            try:
                while chunk := response.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise RuntimeInstallError("The Deno download exceeds the allowed size.")
                    digest.update(chunk)
                    if stream:
                        stream.write(chunk)
                    else:
                        pieces.append(chunk)
                if stream:
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                if stream:
                    stream.close()
            if advertised and size != int(advertised):
                raise RuntimeInstallError("The Deno download was interrupted before the file was complete. Try again.")
    except HTTPError as exc:
        detail = "GitHub's download limit was reached" if exc.code in (403, 429) else f"GitHub returned HTTP {exc.code}"
        raise RuntimeInstallError(f"{detail}. Try again later or install Deno manually.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeInstallError(f"Unable to download Deno: {exc}. Check your connection and try again.") from exc
    return digest.hexdigest() if destination else b"".join(pieces)


def _asset_url(asset: dict, expected_name: str) -> str:
    url = asset.get("browser_download_url", "")
    if not isinstance(url, str) or not url.startswith(ASSET_PREFIX):
        raise RuntimeInstallError("GitHub did not provide an approved Deno release download URL.")
    parsed = urlsplit(url)
    if (parsed.netloc != "github.com" or parsed.query or parsed.fragment
            or ".." in parsed.path.split("/") or parsed.path.rsplit("/", 1)[-1] != expected_name):
        raise RuntimeInstallError("GitHub returned an unexpected Deno release download URL.")
    return url


def _expected_checksum(asset: dict, assets: list, archive_name: str) -> str:
    digest = asset.get("digest")
    if isinstance(digest, str) and re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest):
        return digest.split(":", 1)[1].lower()
    checksum_name = archive_name + ".sha256sum"
    checksum_asset = next((item for item in assets if isinstance(item, dict) and item.get("name") == checksum_name), None)
    if not checksum_asset:
        raise RuntimeInstallError("This Deno release has no SHA256 checksum for your platform. No binary was installed; try again later or install Deno manually.")
    checksum_url = _asset_url(checksum_asset, checksum_name)
    raw = _read_url(checksum_url, limit=64 * 1024)
    assert isinstance(raw, bytes)
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RuntimeInstallError("The official Deno checksum file is not valid text.") from exc
    for line in text.splitlines():
        match = re.fullmatch(r"\s*([a-fA-F0-9]{64})(?:\s+\*?(.+?))?\s*", line)
        if match and (not match[2] or match[2].strip() == archive_name):
            return match[1].lower()
    raise RuntimeInstallError("The official Deno checksum file does not identify the requested download.")


def install_runtime(root: Path) -> dict[str, str]:
    """Install verified Deno into ``root/bin``; return its version and path.

    Raises RuntimeInstallError on failure. Downloads and extraction are staged
    under root on the same filesystem, so replacing the existing binary is an
    atomic operation. Only the exact binary member is extracted from the ZIP.
    """
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    archive_name, executable_name = _asset_name()
    raw = _read_url(RELEASE_API, limit=4 * 1024 * 1024)
    assert isinstance(raw, bytes)
    try:
        release = json.loads(raw)
    except (ValueError, UnicodeError) as exc:
        raise RuntimeInstallError("GitHub returned unreadable Deno release information.") from exc
    if not isinstance(release, dict) or not isinstance(release.get("assets"), list):
        raise RuntimeInstallError("GitHub returned incomplete Deno release information.")
    assets = release["assets"]
    asset = next((item for item in assets if isinstance(item, dict) and item.get("name") == archive_name), None)
    if not asset:
        raise RuntimeInstallError(f"The latest Deno release does not include {archive_name}. Install a supported JavaScript runtime manually or try again later.")
    download_url = _asset_url(asset, archive_name)
    expected = _expected_checksum(asset, assets, archive_name)
    with tempfile.TemporaryDirectory(prefix=".deno-install-", dir=root) as temporary:
        staging = Path(temporary)
        archive = staging / archive_name
        actual = _read_url(download_url, destination=archive)
        if actual != expected:
            raise RuntimeInstallError("The Deno download failed SHA256 verification. The existing runtime was kept; try again.")
        executable = staging / executable_name
        try:
            with zipfile.ZipFile(archive) as zipped:
                members = [member for member in zipped.infolist() if member.filename == executable_name]
                if len(members) != 1 or members[0].is_dir() or not (0 < members[0].file_size <= MAX_DOWNLOAD):
                    raise RuntimeInstallError("The Deno archive does not contain the expected executable.")
                # Reject symbolic links and special files, even though contents
                # are copied manually to a fixed path rather than extracted.
                mode = (members[0].external_attr >> 16) & 0o170000
                if mode not in (0, 0o100000):
                    raise RuntimeInstallError("The Deno archive executable is not a regular file.")
                with zipped.open(members[0]) as source, executable.open("wb") as target:
                    copied = 0
                    while chunk := source.read(1024 * 1024):
                        copied += len(chunk)
                        if copied > MAX_DOWNLOAD:
                            raise RuntimeInstallError("The expanded Deno executable exceeds the allowed size.")
                        target.write(chunk)
                    target.flush()
                    os.fsync(target.fileno())
                if copied != members[0].file_size:
                    raise RuntimeInstallError("The Deno archive executable is incomplete.")
        except (zipfile.BadZipFile, KeyError, RuntimeError, OSError) as exc:
            if isinstance(exc, RuntimeInstallError):
                raise
            raise RuntimeInstallError(f"Unable to unpack the Deno executable: {exc}") from exc
        executable.chmod(0o755)
        try:
            result = subprocess.run([str(executable), "--version"], capture_output=True, text=True,
                                    timeout=10, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise RuntimeInstallError("The downloaded Deno executable could not run on this computer. The existing runtime was kept.") from exc
        version_match = re.search(r"^deno (\d+)\.(\d+)\.(\d+)(?:[-+][\w.-]+)?(?:\s|$)", result.stdout, re.MULTILINE)
        if result.returncode or not version_match:
            raise RuntimeInstallError("The downloaded Deno executable did not pass its version check. The existing runtime was kept.")
        version = ".".join(version_match.groups())
        if tuple(map(int, version_match.groups()[:2])) < (2, 3):
            raise RuntimeInstallError("The downloaded Deno version is too old for yt-dlp. The existing runtime was kept.")
        tag = release.get("tag_name", "")
        if isinstance(tag, str) and re.fullmatch(r"v\d+\.\d+\.\d+", tag) and tag[1:] != version:
            raise RuntimeInstallError("The Deno executable version does not match its release. The existing runtime was kept.")
        destination = root / "bin" / executable_name
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(executable, destination)
        except OSError as exc:
            raise RuntimeInstallError("Could not replace youtube download gui's Deno executable. Close active downloads and try again; the existing runtime was kept.") from exc
    return {"version": version, "path": str(destination)}
