#!/usr/bin/env python3
"""Create the tiny, local macOS launcher bundle alongside youtube download gui's source."""

from pathlib import Path
import plistlib


ROOT = Path(__file__).resolve().parent


def build() -> Path:
    bundle = ROOT / "youtube download gui.app"
    contents = bundle / "Contents"
    macos = contents / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    (contents / "Resources").mkdir(exist_ok=True)
    info = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleExecutable": "youtube download gui",
        "CFBundleIdentifier": "local.youtubedownloadgui.downloader",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "youtube download gui",
        "CFBundleDisplayName": "youtube download gui",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundleVersion": "1",
        "LSMinimumSystemVersion": "10.15",
        "NSHighResolutionCapable": True,
    }
    with (contents / "Info.plist").open("wb") as stream:
        plistlib.dump(info, stream, sort_keys=True)
    executable = macos / "youtube download gui"
    executable.write_text(
        '#!/bin/bash\n'
        'set -u\n'
        'HARBOR_ROOT="$(cd "$(dirname "$0")/../../.." && pwd -P)"\n'
        'export HARBOR_BACKGROUND=1\n'
        'if [ ! -f "$HARBOR_ROOT/Launch youtube download gui.command" ]; then\n'
        '  /usr/bin/osascript -e \'display dialog "Keep youtube download gui.app inside the complete youtube download gui folder." with title "youtube download gui could not start" buttons {"OK"} default button "OK" with icon caution\'\n'
        '  exit 1\n'
        'fi\n'
        'exec /bin/bash "$HARBOR_ROOT/Launch youtube download gui.command"\n',
        encoding="utf-8",
    )
    executable.chmod(0o755)
    (ROOT / "Launch youtube download gui.command").chmod(0o755)
    return bundle


if __name__ == "__main__":
    print(build())
