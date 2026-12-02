# Standalone packaging

Release packages include Python, yt-dlp, FFmpeg, FFprobe, Deno, the local server, and the interface. End users extract and open the app; they do not install a Python environment or media tools.

The scripts in this folder assemble releases from prepared, verified vendor assets. They do not fetch every build input automatically. GitHub Actions runs regression checks; it does not build, sign, or publish releases.

## Build inputs

Keep vendor assets outside the source checkout. Record exact upstream versions, download URLs, SHA256 hashes, licenses, and corresponding sources in the asset manifests. Do not package development environments, user queues, browser cookies, logs, or downloaded media.

The app version and public update repository are set in `release.json`. The release updater expects these case-sensitive asset names:

- `youtube-download-gui-macOS-universal.zip`
- `youtube-download-gui-Windows-x64.zip`

Release checksum metadata must match the uploaded files. Verify the update flow against those exact assets before publishing a release.

## Mac universal app

Build on macOS with Xcode Command Line Tools, a universal2 Python, and PyInstaller. The media tools also need Meson, Ninja, and NASM for their build; these are not app runtime dependencies. The Python and PyInstaller bootloader used for packaging must support both `arm64` and `x86_64`; a universal FFmpeg alone does not make the whole app universal.

Expected asset layout:

```text
macos-assets/
  common/
    bin/yt-dlp_macos
    cacert.pem
  runtimes/
    arm64/deno
    x86_64/deno
  universal2/
    bin/ffmpeg
    bin/ffprobe
    lib/...
  licenses/...
  sources/...
  vendor-manifest.json
```

The media-tool build script verifies its source archive hashes and builds FFmpeg, FFprobe, LAME, dav1d software AV1 decoding, and software H.264 support separately for each architecture:

```sh
./packaging/build_ffmpeg_macos.sh \
  /path/to/media-sources \
  /tmp/ydg-media-tools \
  /tmp/ydg-media-build
```

The verified build uses Meson 1.12.1 and Ninja 1.13.2; install these in a build-only environment and set `MESON_BINARY` and `NINJA_BINARY` when they are not on `PATH`. Use `NASM_BINARY` for a private Intel assembler. dav1d is built with 8-bit and high-bit-depth software decoding, so AV1 input conversion does not depend on a hardware decoder.

Use output and build paths without spaces. The source folder must contain the exact FFmpeg, LAME, x264, dav1d, and build-tool archives named by the script. Keep its patches, licenses, hashes, and configure reports with the matching sources. This software H.264 build includes GPL components; use the notices for the actual build rather than assuming that every FFmpeg build is LGPL-only.

Combine matching architecture slices with `lipo -create`, preserving the `bin`/`lib` layout, relative load commands, and dylib symlinks. Sign modified Mach-O files after combining them. Verify that each executable and shared library has both slices and no dependency on a developer's Homebrew or build folder.

Assemble the app using the packaging environment's universal2 Python:

```sh
python packaging/build_macos_standalone.py \
  --assets /path/to/macos-assets \
  --output /tmp/ydg-macos-dist \
  --work /tmp/ydg-macos-build
```

The builder keeps independent vendor executables and their signatures in the app's bundled resources. It includes the Python server and static interface and applies the local app signature. This build process does not perform Apple Developer ID signing or notarization.

Before release, check app startup, queue recovery, a real download, MP3 conversion, and H.264 MP4 output. Exercise the native Apple Silicon code and the Intel slice, using Rosetta or an Intel Mac. Inspect the final signature and library paths after all resource copies are complete. Archive the complete `.app` while preserving executable permissions and symlinks.

## Windows portable app

`build_windows_portable.py` can assemble the x64 package on another host. Its native launcher is built with Zig and uses Windows system libraries; Python is supplied by the official embedded distribution.

Expected inputs include:

```text
windows-assets/
  manifest.json
  python.zip
  yt-dlp.exe
  deno.zip              # or deno.exe
  ffmpeg.zip
  cacert.pem
  licenses/...
```

`manifest.json` records each input's SHA256 checksum. The builder verifies inputs, safely extracts the Python/runtime/media-tool files, preserves the FFmpeg DLLs and notices, and copies the server and interface.

```sh
python packaging/build_windows_portable.py \
  --assets /path/to/windows-assets \
  --output /tmp/ydg-windows-dist \
  --zig /path/to/zig
```

Use a new output directory. Keep `youtube download gui.exe`, `app/`, `bin/`, and `python/` together in the release ZIP. A successful build on macOS validates assembly and structure; it does not establish that the Windows executable runs correctly. Test the extracted package on Windows before describing its runtime behavior as verified. The current launcher is not Authenticode-signed.

## Release checks

Run the unit suite and JavaScript syntax check from the repository root:

```sh
python -m unittest discover -s tests -v
node --check static/app.js
```

For both packages, inspect component provenance, license/source completeness, archive paths, executable permissions, app version, included update code, and final SHA256 checksums. Exercise app installation from a staged release and confirm that settings, queue records, and media files remain intact. Upload the two canonical ZIPs and the checksum metadata required by the updater to the same public GitHub release.
