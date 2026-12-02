"""Verified, staged full-app updates from this app's public GitHub releases.

Downloads are checked before extraction; replacement happens in a detached
system helper after the app exits. Download folders and user data are external
to the installation and are never moved by an update.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid
import zipfile

APP_NAME = "youtube download gui"
BUNDLE_ID = "local.youtubedownloadgui.downloader"
ASSET_NAMES = {"Darwin": "youtube-download-gui-macOS-universal.zip",
               "Windows": "youtube-download-gui-Windows-x64.zip"}
MAX_DOWNLOAD = 2 * 1024 ** 3
MAX_UNPACKED = 6 * 1024 ** 3
MAX_ENTRIES = 30000
_HOSTS = {"api.github.com", "github.com", "objects.githubusercontent.com",
          "release-assets.githubusercontent.com", "github-releases.githubusercontent.com"}


class AppUpdateError(RuntimeError):
    pass


def version_key(value: str) -> tuple[int, int, int]:
    match = re.fullmatch(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", value or "")
    if not match:
        raise AppUpdateError("The app release must have a stable version such as 1.2.0.")
    return tuple(int(part) for part in match.groups())


def validate_repository(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}", value):
        raise AppUpdateError("App updates need a public GitHub repository configured as owner/name.")
    if value.split("/")[1] in {".", ".."}:
        raise AppUpdateError("The configured app update repository is invalid.")
    return value


class _HTTPSRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.username or parsed.password or parsed.port not in (None, 443):
            raise AppUpdateError("The app update redirected outside GitHub's HTTPS download servers.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_https(url: str, *, limit: int = 5 * 1024 ** 2, destination: Path | None = None, progress=None):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in _HOSTS or parsed.username or parsed.password or parsed.port not in (None, 443):
        raise AppUpdateError("App updates must come from GitHub over HTTPS.")
    request = Request(url, headers={"User-Agent": "youtube-download-gui-app-updater/1.2",
                                    "Accept": "application/vnd.github+json" if parsed.hostname == "api.github.com" else "application/octet-stream"})
    digest = hashlib.sha256()
    content = bytearray()
    try:
        with build_opener(_HTTPSRedirects()).open(request, timeout=30) as response:
            total_header = response.headers.get("Content-Length")
            try:
                total = int(total_header) if total_header else None
            except ValueError as exc:
                raise AppUpdateError("The update download has an invalid file size.") from exc
            if total is not None and (total < 0 or total > limit):
                raise AppUpdateError("The update download exceeds its allowed size.")
            stream = destination.open("wb") if destination else None
            size = 0
            try:
                while chunk := response.read(1024 ** 2):
                    size += len(chunk)
                    if size > limit:
                        raise AppUpdateError("The update download exceeds its allowed size.")
                    digest.update(chunk)
                    if stream:
                        stream.write(chunk)
                    else:
                        content.extend(chunk)
                    if progress:
                        progress(size, total)
                if stream:
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                if stream:
                    stream.close()
            if total is not None and size != total:
                raise AppUpdateError("The app update download was interrupted. Your current app was kept; try again.")
    except HTTPError as exc:
        if exc.code == 404:
            raise AppUpdateError("No public app release was found. The repository may be private or may not have a published release yet.") from exc
        if exc.code in (403, 429):
            raise AppUpdateError("GitHub's download limit was reached. Try the app update again later.") from exc
        raise AppUpdateError(f"GitHub returned HTTP {exc.code}. Your current app was kept; try again later.") from exc
    except (URLError, TimeoutError) as exc:
        raise AppUpdateError("The app update could not reach GitHub. Check your connection and try again.") from exc
    return digest.hexdigest() if destination else bytes(content)


def _asset_url(asset: dict, repository: str) -> str:
    value = asset.get("browser_download_url", "")
    prefix = f"https://github.com/{repository}/releases/download/"
    if not isinstance(value, str) or not value.lower().startswith(prefix.lower()):
        raise AppUpdateError("The app release download is outside the configured repository.")
    parsed = urlsplit(value)
    if parsed.query or parsed.fragment or ".." in parsed.path.split("/") or parsed.path.rsplit("/", 1)[-1] != asset.get("name"):
        raise AppUpdateError("The app release has an unexpected download URL.")
    return value


def _checksum(release: dict, asset: dict, repository: str) -> str:
    value = asset.get("digest")
    api_digest = value[7:].lower() if isinstance(value, str) and re.fullmatch(r"sha256:[a-fA-F0-9]{64}", value) else None
    sums = next((entry for entry in release.get("assets", []) if isinstance(entry, dict) and entry.get("name") == "SHA256SUMS.txt"), None)
    file_digest = None
    if sums:
        raw = _read_https(_asset_url(sums, repository), limit=256 * 1024)
        sums_digest = sums.get("digest", "")
        if isinstance(sums_digest, str) and re.fullmatch(r"sha256:[a-fA-F0-9]{64}", sums_digest):
            if hashlib.sha256(raw).hexdigest() != sums_digest[7:].lower():
                raise AppUpdateError("The release checksum file failed its own SHA256 verification.")
        try:
            text = raw.decode("ascii")
        except UnicodeDecodeError as exc:
            raise AppUpdateError("The release checksum file is unreadable.") from exc
        matches = re.findall(r"^([a-fA-F0-9]{64})\s+\*?" + re.escape(asset["name"]) + r"\s*$", text, re.MULTILINE)
        if not matches or len(set(value.lower() for value in matches)) != 1:
            raise AppUpdateError("The release checksum file does not identify this app download unambiguously.")
        file_digest = matches[0].lower()
    if api_digest and file_digest and api_digest != file_digest:
        raise AppUpdateError("GitHub's file digest and the release checksum disagree. Your current app was kept.")
    if not api_digest and not file_digest:
        raise AppUpdateError("This app release has no SHA256 checksum. Your current app was kept.")
    return file_digest or api_digest


def _zip_parts(name: str, windows: bool) -> tuple[str, ...]:
    if not name or "\\" in name or "\x00" in name or any(ord(char) < 32 for char in name):
        raise AppUpdateError("The update archive contains an unsafe file path.")
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or ".." in path.parts or any(":" in part for part in path.parts):
        raise AppUpdateError("The update archive contains a path outside the app.")
    if windows:
        for part in path.parts:
            stem = part.split(".")[0].upper()
            if part.endswith((".", " ")) or stem in {"CON", "PRN", "AUX", "NUL", *{f"COM{i}" for i in range(1, 10)}, *{f"LPT{i}" for i in range(1, 10)}}:
                raise AppUpdateError("The update archive contains an unsafe Windows filename.")
    return path.parts


def _resolve_link(parts: tuple[str, ...], links: dict[tuple[str, ...], tuple[str, ...]], seen=frozenset()):
    resolved = []
    for index, part in enumerate(parts):
        if part in {"", "."}:
            continue
        if part == "..":
            if not resolved:
                raise AppUpdateError("An update archive symbolic link escapes the extraction folder.")
            resolved.pop()
            continue
        resolved.append(part)
        prefix = tuple(resolved)
        if prefix in links:
            if prefix in seen:
                raise AppUpdateError("The update archive contains a symbolic-link cycle.")
            return _resolve_link(tuple(resolved[:-1]) + links[prefix] + parts[index + 1:], links, seen | {prefix})
    return tuple(resolved)


def validate_zip(archive: Path, platform_name: str) -> dict:
    """Validate paths, file types, app shape, sizes, and framework symlinks."""
    windows = platform_name == "Windows"
    if platform_name not in ASSET_NAMES:
        raise AppUpdateError("Automatic app installation supports macOS and Windows.")
    with zipfile.ZipFile(archive) as zipped:
        members = zipped.infolist()
        if not members or len(members) > MAX_ENTRIES:
            raise AppUpdateError("The update archive has an unexpected number of files.")
        size = sum(member.file_size for member in members)
        if size > MAX_UNPACKED or any(member.file_size > MAX_DOWNLOAD for member in members):
            raise AppUpdateError("The update archive expands beyond its allowed size.")
        paths = {}
        links = {}
        for member in members:
            parts = _zip_parts(member.filename, windows)
            key = tuple(part.casefold() for part in parts) if windows else parts
            if key in paths:
                raise AppUpdateError("The update archive contains duplicate file paths.")
            paths[key] = (parts, member)
            mode = (member.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                if windows or member.file_size > 4096:
                    raise AppUpdateError("The Windows update archive contains a symbolic link.")
                try:
                    target = zipped.read(member).decode("utf-8")
                except (UnicodeError, RuntimeError) as exc:
                    raise AppUpdateError("The update archive contains an unreadable symbolic link.") from exc
                if not target or target.startswith("/") or "\\" in target or any(ord(char) < 32 for char in target):
                    raise AppUpdateError("An update archive symbolic link escapes the app.")
                # Resolve parent symlinks before processing '..'. Lexically
                # normalizing first would miss a nested link escaping through
                # another link that points to a shallower directory.
                links[parts] = tuple(target.split("/"))
            elif mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise AppUpdateError("The update archive contains a special file.")
            if member.flag_bits & 1:
                raise AppUpdateError("Encrypted app update archives are not supported.")
        actual = [parts for parts, member in paths.values() if not parts[0] == "__MACOSX"]
        if windows:
            root = (APP_NAME,)
            if not all(parts[:1] == root for parts in actual):
                raise AppUpdateError("The Windows archive must contain one complete app folder.")
            allowed_dirs = {"app", "bin", "python", "licenses"}
            allowed_files = {APP_NAME + ".exe", "READ ME.txt", "THIRD_PARTY_NOTICES.txt", "component-manifest.json", "windows-static-inspection.json", "cacert.pem", "release.json"}
            for parts in actual:
                if len(parts) > 1 and parts[1] not in allowed_dirs | allowed_files:
                    raise AppUpdateError("The Windows update contains an unexpected top-level file.")
                if len(parts) > 2 and parts[1] in allowed_files:
                    raise AppUpdateError("A Windows update top-level file was used as a folder.")
            required = {root + (APP_NAME + ".exe",), root + ("python", "pythonw.exe"), root + ("python", "python.exe"),
                        root + ("app", "harbor.py"), root + ("app", "app_updates.py"), root + ("app", "release.json"), root + ("app", "static", "index.html"),
                        *{root + ("bin", name) for name in ("yt-dlp.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe")}}
            names = {parts for parts, _ in paths.values()}
            if not required.issubset(names):
                raise AppUpdateError("The Windows update is missing required app files.")
            for parts, member in paths.values():
                if parts in required and (member.is_dir() or not member.file_size):
                    raise AppUpdateError("The Windows update contains an empty or invalid required app file.")
        else:
            app_plists = [parts for parts in actual if len(parts) >= 3 and parts[-3:] == (APP_NAME + ".app", "Contents", "Info.plist")]
            if len(app_plists) != 1:
                raise AppUpdateError("The macOS archive must contain exactly one youtube download gui app.")
            root = app_plists[0][:-2]
            wrapper = root[:-1]
            extras = {"READ ME.txt", "THIRD_PARTY_NOTICES.txt", "component-manifest.json", "release.json"}
            for parts in actual:
                if parts[:len(root)] == root or parts == wrapper:
                    continue
                if parts[:len(wrapper)] == wrapper and len(parts) == len(wrapper) + 1 and parts[-1] in extras:
                    continue
                raise AppUpdateError("The macOS archive contains files outside the expected app.")
            for source in links:
                resolved = _resolve_link(source, links)
                if source[:len(root)] != root or resolved[:len(root)] != root:
                    raise AppUpdateError("An update archive symbolic link escapes the app bundle.")
        # A non-directory entry may not be the parent of another entry. This
        # prevents conflicting file/directory paths during actual extraction.
        for parts, member in paths.values():
            for count in range(1, len(parts)):
                prefix = parts[:count]
                key = tuple(part.casefold() for part in prefix) if windows else prefix
                if key in paths:
                    parent = paths[key][1]
                    mode = (parent.external_attr >> 16) & 0o170000
                    if mode == stat.S_IFLNK:
                        raise AppUpdateError("The update archive writes files through a symbolic-link folder.")
                    if not parent.is_dir() and mode != stat.S_IFLNK:
                        raise AppUpdateError("The update archive has conflicting file and folder paths.")
        return {"app_relative": str(PurePosixPath(*root)), "unpacked_size": size}


def _unpack_windows(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            parts = _zip_parts(member.filename, True)
            target = destination.joinpath(*parts)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zipped.open(member) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output, 1024 ** 2)


def _result_command(config: dict, status: str, message: str) -> str:
    value = json.dumps({"status": status, "version": config["version"], "message": message, "backup": config["backup"]})
    return "printf '%s\\n' " + shlex.quote(value) + ' > "$report.tmp" && /bin/mv -f "$report.tmp" "$report"'


def posix_apply_script(config: dict) -> str:
    """Create a system-shell helper; also used by harmless apply/rollback tests."""
    restart = config.get("restart_command") or ["/usr/bin/open", "-n", config["install"]]
    lines = ["#!/bin/sh", "set -u", "umask 077",
             "parent_pid=" + str(int(config["parent_pid"])),
             "install=" + shlex.quote(config["install"]), "candidate=" + shlex.quote(config["candidate"]),
             "backup=" + shlex.quote(config["backup"]), "report=" + shlex.quote(config["report"]),
             "printf '%s\\n' ready > " + shlex.quote(config.get("ready", str(Path(config["report"]).with_name("helper-ready")))) + " || exit 1",
             "count=0", 'while kill -0 "$parent_pid" 2>/dev/null; do',
             '  count=$((count + 1))', '  if [ "$count" -ge 600 ]; then',
             "    " + _result_command(config, "error", "The app did not quit in time. Your current app was kept; retry the update."),
             "    exit 1", "  fi", "  /bin/sleep 1", "done",
             'if ! /bin/mv "$install" "$backup"; then',
             "  " + _result_command(config, "error", "The app folder could not be replaced. Move it to a writable folder and try again."),
             "  exit 1", "fi",
             'if ! /bin/mv "$candidate" "$install"; then',
             '  if /bin/mv "$backup" "$install"; then',
             "    " + _result_command(config, "error", "The update could not be applied. The previous app was restored."),
             "  else", "    " + _result_command(config, "error", "The update could not be applied. Your previous app is retained at the backup path in this report."),
             "  fi", "  exit 1", "fi",
             _result_command(config, "applied", "The verified app update was applied. The previous app is retained as a backup."),
             "if ! " + " ".join(shlex.quote(part) for part in restart) + "; then",
             '  /bin/mv "$install" "$candidate" 2>/dev/null || true',
             '  /bin/mv "$backup" "$install" 2>/dev/null || true',
             "  " + _result_command(config, "error", "The updated app could not launch. The previous app was restored when possible; inspect the retained backup if needed."),
             "  " + " ".join(shlex.quote(part) for part in restart) + " >/dev/null 2>&1 || true",
             "  exit 1", "fi",
             _result_command(config, "applied", "The verified app update was applied. The previous app is retained as a backup."), "exit 0", ""]
    return "\n".join(lines)


WINDOWS_HELPER = r'''param([Parameter(Mandatory=$true)][string]$ConfigPath)
$ErrorActionPreference = 'Stop'
$config = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
$oldMoved = $false
$newMoved = $false
[IO.File]::WriteAllText($config.ready, 'ready')
function Save-Result([string]$status, [string]$message) {
    $value = @{status=$status; version=$config.version; message=$message; backup=$config.backup} | ConvertTo-Json -Compress
    [IO.File]::WriteAllText(($config.report + '.tmp'), $value, (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath ($config.report + '.tmp') -Destination $config.report -Force
}
function Move-WithRetry([string]$source, [string]$destination) {
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    while ($true) {
        try { [IO.Directory]::Move($source, $destination); return }
        catch { if ([DateTime]::UtcNow -ge $deadline) { throw }; Start-Sleep -Milliseconds 500 }
    }
}
try {
    $deadline = [DateTime]::UtcNow.AddMinutes(10)
    while (Get-Process -Id $config.parent_pid -ErrorAction SilentlyContinue) {
        if ([DateTime]::UtcNow -ge $deadline) { throw 'The app did not quit in time. Your current app was kept.' }
        Start-Sleep -Milliseconds 500
    }
    # Wait for bundled download-engine children too. This helper is running
    # from Windows' own PowerShell, outside the folder being replaced.
    $prefix = $config.install.TrimEnd('\') + '\'
    $deadline = [DateTime]::UtcNow.AddSeconds(120)
    do {
        $busy = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            try { $_.Path -and $_.Path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) } catch { $false }
        })
        if ($busy.Count -eq 0) { break }
        if ([DateTime]::UtcNow -ge $deadline) { throw 'A bundled tool is still open. The previous app was kept; close it and retry.' }
        Start-Sleep -Milliseconds 500
    } while ($true)
    Move-WithRetry $config.install $config.backup
    $oldMoved = $true
    Move-WithRetry $config.candidate $config.install
    $newMoved = $true
    Save-Result 'applied' 'The verified app update was applied. The previous app is retained as a backup.'
    $process = Start-Process -FilePath (Join-Path $config.install 'youtube download gui.exe') -WorkingDirectory $config.install -PassThru
    if ($process.WaitForExit(3500) -and $process.ExitCode -ne 0) { throw 'The new app launcher reported a startup failure.' }
    Save-Result 'applied' 'The verified app update was applied. The previous app is retained as a backup.'
} catch {
    $detail = $_.Exception.Message
    try {
        if ($newMoved -and [IO.Directory]::Exists($config.install)) { Move-WithRetry $config.install $config.candidate }
        if ($oldMoved -and [IO.Directory]::Exists($config.backup) -and -not [IO.Directory]::Exists($config.install)) {
            Move-WithRetry $config.backup $config.install
        }
        Save-Result 'error' ('The update could not be applied. The previous app was kept or restored. ' + $detail)
        if ($oldMoved -and [IO.Directory]::Exists($config.install)) {
            Start-Process -FilePath (Join-Path $config.install 'youtube download gui.exe') -WorkingDirectory $config.install | Out-Null
        }
    } catch {
        Save-Result 'error' ('The update could not be applied. Your previous app is retained at the backup path in this report. ' + $detail)
    }
    exit 1
}
'''


def _detect_install_dir(platform_name: str) -> Path | None:
    if platform_name == "Darwin":
        for path in Path(sys.executable).resolve().parents:
            if path.name == APP_NAME + ".app" and (path / "Contents" / "Info.plist").is_file():
                return path
    elif platform_name == "Windows":
        value = os.environ.get("YTDLP_GUI_BUNDLE_DIR")
        if value and (Path(value) / (APP_NAME + ".exe")).is_file():
            return Path(value).resolve()
    return None


def _clean_env() -> dict:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("_PYI_") or key in {"_MEIPASS2", "YTDLP_GUI_BUNDLE_DIR", "DYLD_LIBRARY_PATH", "DYLD_FRAMEWORK_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_FALLBACK_LIBRARY_PATH"}:
            env.pop(key, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


class AppUpdater:
    def __init__(self, current_version, repository, data_dir: Path, install_dir: Path | None = None, on_ready=None):
        self.current_version = current_version.removeprefix("v")
        version_key(self.current_version)
        self.repository = repository or ""
        self.data_dir = Path(data_dir).resolve()
        self.platform_name = platform.system()
        self.install_dir = Path(install_dir).resolve() if install_dir is not None else _detect_install_dir(self.platform_name)
        self.on_ready = on_ready
        self.lock = threading.RLock()
        self._release = None
        self._state = {"current_version": self.current_version, "repository": self.repository,
                       "checking": False, "available": False, "latest_version": None,
                       "release_url": None, "notes": "", "installing": False, "downloaded": False,
                       "error": None, "message": "Check for a new app version.", "restart_required": False}
        report = self.data_dir / "updates" / "last-result.json"
        try:
            result = json.loads(report.read_text(encoding="utf-8"))
            if result.get("status") == "applied" and result.get("version") == self.current_version:
                self._state["message"] = "Updated to version " + self.current_version + "."
            elif result.get("status") == "error":
                self._state["error"] = str(result.get("message", "The last app update did not finish."))
                self._state["message"] = self._state["error"]
        except (OSError, ValueError, AttributeError):
            pass

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self._state)

    def _set(self, **values):
        with self.lock:
            self._state.update(values)

    def _get_release(self):
        repository = validate_repository(self.repository)
        raw = _read_https(f"https://api.github.com/repos/{repository}/releases/latest")
        try:
            release = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise AppUpdateError("GitHub returned unreadable app release information.") from exc
        if not isinstance(release, dict) or not isinstance(release.get("assets"), list) or release.get("draft") or release.get("prerelease"):
            raise AppUpdateError("No stable published app release is available.")
        latest = release.get("tag_name", "")
        version_key(latest)
        latest = latest.removeprefix("v")
        release_url = release.get("html_url", "")
        if not isinstance(release_url, str) or not release_url.lower().startswith(f"https://github.com/{repository}/releases/tag/".lower()):
            raise AppUpdateError("The app release page is outside the configured repository.")
        self._release = release
        available = version_key(latest) > version_key(self.current_version)
        self._set(latest_version=latest, available=available, release_url=release_url,
                  notes=str(release.get("body") or "")[:10000], error=None,
                  message=("Version " + latest + " is available.") if available else "You have the latest app version.")
        return release

    def check(self):
        with self.lock:
            if self._state["checking"] or self._state["installing"] or self._state["restart_required"]:
                return self.snapshot()
            self._state.update(checking=True, error=None, message="Checking for app updates…")
        threading.Thread(target=self._check_worker, name="app-update-check", daemon=True).start()
        return self.snapshot()

    def _check_worker(self):
        try:
            self._get_release()
        except Exception as exc:
            self._set(error=str(exc), message=str(exc))
        finally:
            self._set(checking=False)

    def install(self):
        with self.lock:
            if self._state["checking"]:
                raise AppUpdateError("Wait for the app update check to finish.")
            if self._state["installing"] or self._state["restart_required"]:
                return self.snapshot()
            if self.platform_name not in ASSET_NAMES or self.install_dir is None:
                raise AppUpdateError("Automatic app installation is available in the standalone macOS or Windows app.")
            self._state.update(installing=True, error=None, downloaded=False, message="Preparing the app update…")
        threading.Thread(target=self._install_worker, name="app-update-install", daemon=True).start()
        return self.snapshot()

    def _validate_installed_shape(self):
        assert self.install_dir is not None
        if self.install_dir.is_symlink():
            raise AppUpdateError("Move the actual app to a writable folder before updating; its install path is a symbolic link.")
        if self.platform_name == "Darwin":
            try:
                info = plistlib.loads((self.install_dir / "Contents" / "Info.plist").read_bytes())
            except (OSError, ValueError) as exc:
                raise AppUpdateError("The current macOS app bundle is incomplete.") from exc
            if info.get("CFBundleIdentifier") != BUNDLE_ID:
                raise AppUpdateError("The installed app has an unexpected bundle identifier.")
        elif not (self.install_dir / (APP_NAME + ".exe")).is_file() or not (self.install_dir / "python" / "pythonw.exe").is_file():
            raise AppUpdateError("The Windows app folder is incomplete. Extract the complete standalone ZIP before updating.")

    def _validate_candidate(self, candidate: Path, version: str):
        if self.platform_name == "Darwin":
            info = plistlib.loads((candidate / "Contents" / "Info.plist").read_bytes())
            if info.get("CFBundleIdentifier") != BUNDLE_ID or info.get("CFBundleShortVersionString") != version:
                raise AppUpdateError("The downloaded macOS app identity or version does not match this release.")
            executable = info.get("CFBundleExecutable")
            if executable != APP_NAME or not (candidate / "Contents" / "MacOS" / executable).is_file():
                raise AppUpdateError("The downloaded macOS app has no expected launcher.")
            try:
                metadata = json.loads((candidate / "Contents" / "Resources" / "release.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AppUpdateError("The macOS app update has no readable release metadata.") from exc
            if metadata.get("version") != version or metadata.get("repository", "").casefold() != self.repository.casefold():
                raise AppUpdateError("The downloaded macOS app release metadata does not match this repository and version.")
            result = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(candidate)], capture_output=True, timeout=180, env=_clean_env())
            if result.returncode:
                raise AppUpdateError("The downloaded macOS app failed code-signature verification. Your current app was kept.")
        else:
            try:
                metadata = json.loads((candidate / "app" / "release.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AppUpdateError("The Windows app update has no readable release metadata.") from exc
            if metadata.get("version") != version or metadata.get("repository", "").casefold() != self.repository.casefold():
                raise AppUpdateError("The downloaded Windows app version or repository does not match this release.")
            for relative in (APP_NAME + ".exe", "python/pythonw.exe", "python/python.exe", "bin/yt-dlp.exe", "bin/ffmpeg.exe", "bin/ffprobe.exe", "bin/deno.exe"):
                with (candidate / relative).open("rb") as stream:
                    if stream.read(2) != b"MZ":
                        raise AppUpdateError("The downloaded Windows app contains an invalid executable.")

    def _self_test(self, candidate: Path, staging: Path):
        self._set(message="Checking the downloaded app and bundled tools…")
        report = staging / "candidate-self-test.json"
        env = _clean_env()
        resources = candidate / "Contents" / "Resources" / "bundled" if self.platform_name == "Darwin" else candidate
        env.update(YTDLP_GUI_STANDALONE="1", YTDLP_GUI_BUNDLE_DIR=str(resources), YTDLP_GUI_DATA_DIR=str(staging / "validation-data"))
        if (resources / "cacert.pem").is_file():
            env["SSL_CERT_FILE"] = str(resources / "cacert.pem")
        if self.platform_name == "Darwin":
            command = [str(candidate / "Contents" / "MacOS" / APP_NAME)]
        else:
            command = [str(candidate / "python" / "python.exe"), "-B", str(candidate / "app" / "harbor.py")]
        result = subprocess.run(command + ["--self-test", "--self-test-report", str(report)], capture_output=True, timeout=240, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise AppUpdateError("The downloaded app did not pass its bundled-tool startup check. Your current app was kept.")
        if not report.is_file():
            raise AppUpdateError("The downloaded app did not produce its startup-check report. Your current app was kept.")
        try:
            if report.stat().st_size > 2 * 1024 ** 2:
                raise ValueError("Oversized startup-check report")
            health = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError) as exc:
            raise AppUpdateError("The downloaded app produced an unreadable startup-check report. Your current app was kept.") from exc
        if not isinstance(health, dict) or health.get("ok") is not True or health.get("standalone") is not True:
            raise AppUpdateError("The downloaded app did not confirm that its standalone startup checks passed. Your current app was kept.")

    def _install_worker(self):
        staging = None
        sibling = None
        helper_started = False
        process = None
        try:
            self._validate_installed_shape()
            release = self._get_release()
            version = release["tag_name"].removeprefix("v")
            if version_key(version) <= version_key(self.current_version):
                raise AppUpdateError("You already have the latest app version.")
            filename = ASSET_NAMES[self.platform_name]
            asset = next((entry for entry in release["assets"] if isinstance(entry, dict) and entry.get("name") == filename), None)
            if asset is None:
                raise AppUpdateError("This release has no standalone download for your platform yet.")
            url = _asset_url(asset, self.repository)
            expected = _checksum(release, asset, self.repository)
            updates = self.data_dir / "updates"
            updates.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix="release-", dir=updates))
            assert self.install_dir is not None
            try:
                sibling = Path(tempfile.mkdtemp(prefix=".youtube-download-gui-update-", dir=self.install_dir.parent))
            except OSError as exc:
                raise AppUpdateError("The app's install folder is not writable. Move the app to a folder you own, then retry the update. Administrator access is not requested automatically.") from exc
            archive = staging / filename
            def progress(done, total):
                message = f"Downloading app update… {done // (1024 ** 2)} MB"
                if total:
                    message += f" of {total // (1024 ** 2)} MB"
                self._set(message=message)
            actual = _read_https(url, limit=MAX_DOWNLOAD, destination=archive, progress=progress)
            if actual != expected:
                raise AppUpdateError("The app download failed SHA256 verification. Your current app was kept; try again.")
            self._set(downloaded=True, message="Verifying the downloaded app…")
            shape = validate_zip(archive, self.platform_name)
            if shutil.disk_usage(sibling).free < shape["unpacked_size"] + 64 * 1024 ** 2:
                raise AppUpdateError("There is not enough free space beside the app to stage its update.")
            extraction = staging / "extracted"
            extraction.mkdir()
            if self.platform_name == "Darwin":
                result = subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(extraction)], capture_output=True, timeout=300, env=_clean_env())
                if result.returncode:
                    raise AppUpdateError("The verified macOS archive could not be unpacked. Your current app was kept.")
            else:
                _unpack_windows(archive, extraction)
            extracted_app = extraction / shape["app_relative"]
            candidate = sibling / self.install_dir.name
            if self.platform_name == "Darwin":
                result = subprocess.run(["/usr/bin/ditto", str(extracted_app), str(candidate)], capture_output=True, timeout=300, env=_clean_env())
                if result.returncode:
                    raise AppUpdateError("The downloaded app could not be staged beside your current app.")
            else:
                shutil.copytree(extracted_app, candidate)
            self._validate_candidate(candidate, version)
            self._self_test(candidate, staging)
            # The candidate is now self-contained beside the installed app.
            # Retain the small helper/log directory and one recovery backup,
            # rather than accumulating another full archive and extraction.
            archive.unlink()
            shutil.rmtree(extraction)
            shutil.rmtree(staging / "validation-data", ignore_errors=True)
            backup = self.install_dir.with_name(self.install_dir.name + ".previous-" + uuid.uuid4().hex[:8])
            config = {"parent_pid": os.getpid(), "install": str(self.install_dir), "candidate": str(candidate), "backup": str(backup),
                      "report": str(updates / "last-result.json"), "version": version,
                      "ready": str(staging / "helper-ready")}
            helper_env = _clean_env()
            if self.platform_name == "Darwin":
                helper = staging / "apply-update.sh"
                helper.write_text(posix_apply_script(config), encoding="utf-8")
                helper.chmod(0o700)
                command = ["/bin/sh", str(helper)]
                kwargs = {"start_new_session": True}
            else:
                helper = staging / "apply-update.ps1"
                helper.write_text(WINDOWS_HELPER, encoding="utf-8-sig")
                config_file = staging / "apply-config.json"
                config_file.write_text(json.dumps(config), encoding="utf-8")
                system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
                powershell = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
                if not powershell.is_file():
                    raise AppUpdateError("Windows PowerShell is unavailable, so the verified app update could not be applied automatically.")
                command = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(helper), "-ConfigPath", str(config_file)]
                kwargs = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
            with (staging / "apply-helper.log").open("ab") as log:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=helper_env, cwd=str(staging), **kwargs)
            deadline = time.monotonic() + 30
            while not Path(config["ready"]).is_file():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise AppUpdateError("The app replacement helper could not start. Your current app was kept.")
                time.sleep(0.05)
            helper_started = True
            self._set(installing=False, restart_required=True, error=None,
                      message=("Update verified. Restarting to apply version " + version + ".") if self.on_ready else "Update verified. Quit the app to finish installing; it will reopen automatically.")
            if self.on_ready:
                try:
                    self.on_ready()
                except Exception as exc:
                    self._set(error="The app could not close automatically. Quit it to finish the verified update.", message="Quit the app to finish installing the verified update.")
        except Exception as exc:
            self._set(installing=False, error=str(exc), message=str(exc), restart_required=False)
        finally:
            if not helper_started:
                if process is not None and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                if sibling is not None:
                    shutil.rmtree(sibling, ignore_errors=True)
                if staging is not None:
                    shutil.rmtree(staging, ignore_errors=True)
