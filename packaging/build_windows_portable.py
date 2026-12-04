#!/usr/bin/env python3
"""Assemble the Windows x64 app on any host; no installed target Python needed.

Input assets directory:
  python.zip, yt-dlp.exe, deno.zip (or deno.exe), ffmpeg.zip,
  manifest.json: {"artifacts": [{"filename", "sha256", "url", ...}, ...]}
The manifest pins downloaded artifacts. Preserve it with official release
metadata and licenses when distributing the package. Nothing is downloaded by
this builder, and Windows execution is deliberately not claimed on other hosts.

Example:
  python packaging/build_windows_portable.py --assets /path/to/assets \
      --output /path/to/windows-folder --zig /path/to/zig
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile
import zipfile


APP_NAME = "youtube download gui"
SOURCE = Path(__file__).resolve().parent.parent
REQUIRED_BINARIES = ("yt-dlp.exe", "ffmpeg.exe", "ffprobe.exe", "deno.exe")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def verify_assets(assets: Path) -> tuple[dict, dict[str, Path]]:
    manifest = json.loads((assets / "manifest.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("artifacts"), list):
        raise ValueError("The assets manifest must contain an artifacts list.")
    checked: dict[str, Path] = {}
    for artifact in manifest["artifacts"]:
        name = artifact.get("filename", "")
        expected = artifact.get("sha256", "")
        if not isinstance(name, str) or Path(name).name != name or not name:
            raise ValueError("Each asset filename must be a simple filename.")
        if not isinstance(expected, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected):
            raise ValueError(f"The asset {name} has no SHA256 checksum.")
        if name in checked:
            raise ValueError(f"The asset {name} is listed more than once.")
        path = assets / name
        if not path.is_file() or path.is_symlink() or sha256(path) != expected.lower():
            raise ValueError(f"The asset {name} is missing or failed SHA256 verification.")
        checked[name] = path
    for name in ("python.zip", "yt-dlp.exe", "ffmpeg.zip"):
        if name not in checked:
            raise ValueError(f"The verified asset {name} is required.")
    if "deno.zip" not in checked and "deno.exe" not in checked:
        raise ValueError("A verified deno.zip or deno.exe is required.")
    return manifest, checked


def _copy_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, target: Path) -> None:
    if member.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        return
    mode = (member.external_attr >> 16) & 0o170000
    if mode not in (0, 0o100000):
        raise ValueError(f"Archive member {member.filename} is not a regular file.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(member) as source, target.open("wb") as destination:
        shutil.copyfileobj(source, destination)


def _safe_parts(name: str) -> tuple[str, ...]:
    if "\\" in name or ":" in name:
        raise ValueError(f"Unsafe ZIP path: {name}")
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsafe ZIP path: {name}")
    return path.parts


def unpack_python(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True)
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            parts = _safe_parts(member.filename)
            if parts:
                _copy_member(zipped, member, destination.joinpath(*parts))
    for name in ("python.exe", "pythonw.exe"):
        if not (destination / name).is_file():
            raise ValueError(f"The Python archive does not contain {name}.")
    path_files = list(destination.glob("python*._pth"))
    if len(path_files) != 1:
        raise ValueError("The embedded Python archive must contain exactly one ._pth file.")
    # Isolated mode ignores user Python installations and global site packages.
    # The sibling app directory must be explicit because _pth disables normal
    # script-directory discovery. Standard-library paths are retained verbatim.
    content = path_files[0].read_text(encoding="utf-8")
    if "../app" not in content.splitlines():
        path_files[0].write_text(content.rstrip() + "\n../app\n", encoding="utf-8")


def unpack_ffmpeg(archive: Path, bundle: Path) -> list[str]:
    binaries: list[str] = []
    with zipfile.ZipFile(archive) as zipped:
        for member in zipped.infolist():
            parts = _safe_parts(member.filename)
            if member.is_dir() or not parts:
                continue
            name = parts[-1]
            lowered = [part.lower() for part in parts]
            if "bin" in lowered and (name.lower() in {"ffmpeg.exe", "ffprobe.exe"} or name.lower().endswith(".dll")):
                target = bundle / "bin" / name
                if target.exists():
                    raise ValueError(f"FFmpeg ZIP contains duplicate binary {name}.")
                _copy_member(zipped, member, target)
                binaries.append(name)
            elif any(part in {"doc", "docs", "licenses", "license"} for part in lowered) or any(key in name.lower() for key in ("license", "copying", "readme")):
                _copy_member(zipped, member, bundle / "licenses" / "ffmpeg" / Path(*parts))
    if not {"ffmpeg.exe", "ffprobe.exe"}.issubset({name.lower() for name in binaries}):
        raise ValueError("The FFmpeg ZIP must include ffmpeg.exe and ffprobe.exe.")
    return binaries


def unpack_deno(archive: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive) as zipped:
        members = [member for member in zipped.infolist() if member.filename == "deno.exe" and not member.is_dir()]
        if len(members) != 1:
            raise ValueError("The Deno ZIP must contain exactly one deno.exe.")
        _copy_member(zipped, members[0], destination)


def build_launcher(zig: str, output: Path, cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    # Static global buffers avoid compiler-generated stack-probe/runtime calls.
    # Only kernel32/user32, supplied by Windows itself, are linked.
    environment = dict(__import__("os").environ)
    environment["ZIG_GLOBAL_CACHE_DIR"] = str(cache)
    zig_library = Path(zig).resolve().parent / "lib"
    command = [zig, "cc", "-target", "x86_64-windows-gnu", "-Os", "-nostdlib",
               "-isystem", str(zig_library / "include"),
               "-isystem", str(zig_library / "libc" / "include" / "any-windows-any"),
               "-fno-stack-protector", "-fno-builtin", "-fno-sanitize=all",
               "-Wl,--subsystem,windows", "-Wl,-e,mainCRTStartup", str(SOURCE / "packaging" / "windows_launcher.c"),
               "-lkernel32", "-luser32", "-o", str(output)]
    subprocess.run(command, env=environment, check=True)
    data = output.read_bytes()
    if data[:2] != b"MZ":
        raise ValueError("The Windows launcher is not a PE executable.")
    offset = int.from_bytes(data[0x3c:0x40], "little")
    if data[offset:offset + 4] != b"PE\0\0" or data[offset + 4:offset + 6] != b"d\x86":
        raise ValueError("The Windows launcher has an unexpected executable architecture.")


def build(assets: Path, output: Path, zig: str, cache: Path) -> dict:
    assets, output = assets.resolve(), output.resolve()
    manifest, checked = verify_assets(assets)
    if output.exists():
        raise ValueError("The output directory already exists. Choose a new directory to preserve previous builds.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".windows-package-", dir=output.parent) as temporary:
        bundle = Path(temporary) / APP_NAME
        (bundle / "bin").mkdir(parents=True)
        (bundle / "app").mkdir()
        unpack_python(checked["python.zip"], bundle / "python")
        for name in ("harbor.py", "runtime_setup.py", "standalone_tools.py", "app_updates.py", "release.json"):
            shutil.copy2(SOURCE / name, bundle / "app" / name)
        shutil.copytree(SOURCE / "static", bundle / "app" / "static", ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
        shutil.copy2(checked["yt-dlp.exe"], bundle / "bin" / "yt-dlp.exe")
        if "deno.zip" in checked:
            unpack_deno(checked["deno.zip"], bundle / "bin" / "deno.exe")
        else:
            shutil.copy2(checked["deno.exe"], bundle / "bin" / "deno.exe")
        ffmpeg_files = unpack_ffmpeg(checked["ffmpeg.zip"], bundle)
        if (assets / "licenses").is_dir():
            shutil.copytree(assets / "licenses", bundle / "licenses", dirs_exist_ok=True)
        if (assets / "cacert.pem").is_file():
            shutil.copy2(assets / "cacert.pem", bundle / "cacert.pem")
        # Keep any source archives alongside their license notices when supplied.
        for name, path in checked.items():
            if "source" in name.lower():
                destination = bundle / "licenses" / "sources" / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
        (bundle / "component-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        if (SOURCE / "packaging" / "THIRD_PARTY_NOTICES.txt").is_file():
            shutil.copy2(SOURCE / "packaging" / "THIRD_PARTY_NOTICES.txt", bundle / "THIRD_PARTY_NOTICES.txt")
        (bundle / "READ ME.txt").write_text(
            "youtube download gui\n\n"
            "Extract the entire ZIP, then double-click youtube download gui.exe.\n"
            "Python, yt-dlp, FFmpeg, FFprobe, and Deno are included. No separate installations are required.\n"
            "Keep the app, bin, and python folders beside the executable.\n"
            "Settings and queue: %LOCALAPPDATA%\\youtube download gui\n"
            "Your default browser displays the local interface. Internet access is required to search and download.\n"
            "Playlist videos share a folder named after the playlist inside your download folder; unsupported filename characters are cleaned up.\n"
            "If YouTube asks you to sign in, open Preferences > Use a browser login and choose the browser where you use YouTube; Brave is supported.\n"
            "Sign in and complete any YouTube verification in that browser, then use Test YouTube access and Retry affected downloads in the app.\n"
            "Optional browser profile accepts a folder name such as Default or Profile 1; leave it blank for the most recently used profile.\n"
            "If Windows reports a locked cookie database, display this interface in another browser before fully quitting the signed-in browser; keep that browser closed during downloads. Firefox is another supported login source.\n"
            "A DPAPI or cookie decryption error means the saved browser session could not be read. Public searches, playlist listings, and downloads try public access without that login; your saved browser/profile choice stays unchanged.\n"
            "For downloads that require sign-in, sign in to YouTube in Firefox, select Firefox in Preferences, and test access again. Test YouTube access always checks the selected login directly.\n"
            "Windows 10/11 x64. This build was assembled on macOS and requires verification on Windows.\n"
            "Read component-manifest.json and licenses for bundled component provenance.\n", encoding="utf-8")
        build_launcher(zig, bundle / (APP_NAME + ".exe"), cache.resolve())
        for name in REQUIRED_BINARIES:
            if not (bundle / "bin" / name).is_file():
                raise ValueError(f"The package is missing {name}.")
        bundle.rename(output)
    return {"output": str(output), "launcher": str(output / (APP_NAME + ".exe")),
            "ffmpeg_files": ffmpeg_files, "windows_executed": False}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--zig", default=shutil.which("zig"))
    parser.add_argument("--cache", type=Path, default=Path(tempfile.gettempdir()) / "youtube-download-gui-zig-cache")
    args = parser.parse_args()
    if not args.zig:
        parser.error("A Zig compiler is required to cross-compile the native Windows launcher.")
    print(json.dumps(build(args.assets, args.output, args.zig, args.cache), indent=2))


if __name__ == "__main__":
    main()
