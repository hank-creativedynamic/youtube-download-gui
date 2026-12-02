"""Atomic updates of the official self-contained yt-dlp executable."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen

RELEASE_API = 'https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest'
PREFIX = 'https://github.com/yt-dlp/yt-dlp/releases/download/'


def read_https(url, limit=5 * 1024 * 1024, destination=None):
    if not url.startswith('https://'):
        raise ValueError('Updates require HTTPS.')
    digest = hashlib.sha256()
    content = bytearray()
    with urlopen(Request(url, headers={'User-Agent': 'youtube-download-gui/1.1'}), timeout=30) as response:
        if not response.geturl().startswith('https://'):
            raise ValueError('The update redirected away from HTTPS.')
        output = open(destination, 'wb') if destination else None
        try:
            size = 0
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ValueError('The update exceeded its size limit.')
                digest.update(chunk)
                if output:
                    output.write(chunk)
                else:
                    content.extend(chunk)
            if output:
                output.flush()
                os.fsync(output.fileno())
        finally:
            if output:
                output.close()
    return digest.hexdigest() if destination else bytes(content)


def update_engine(root, env):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    filename = 'yt-dlp.exe' if os.name == 'nt' else 'yt-dlp_macos'
    release = json.loads(read_https(RELEASE_API))
    assets = release.get('assets', [])
    asset = next((a for a in assets if a.get('name') == filename), None)
    if not asset or not asset.get('browser_download_url', '').startswith(PREFIX):
        raise ValueError('No official engine download was found for this platform.')
    digest = asset.get('digest', '')
    if re.fullmatch(r'sha256:[0-9a-fA-F]{64}', digest):
        checksum = digest.split(':', 1)[1].lower()
    else:
        sums = next((a for a in assets if a.get('name') == 'SHA2-256SUMS'), None)
        if not sums or not sums.get('browser_download_url', '').startswith(PREFIX):
            raise ValueError('The official update has no SHA256 checksum.')
        matches = re.findall(r'^([a-fA-F0-9]{64})\s+\*?' + re.escape(filename) + r'\s*$', read_https(sums['browser_download_url']).decode('ascii'), re.MULTILINE)
        if not matches:
            raise ValueError('No checksum matched this engine download.')
        checksum = matches[0].lower()
    with tempfile.TemporaryDirectory(prefix='.engine-update-', dir=root) as staging:
        candidate = Path(staging) / filename
        actual = read_https(asset['browser_download_url'], limit=300 * 1024 * 1024, destination=candidate)
        if actual != checksum:
            raise ValueError('Engine checksum verification failed. The previous engine was kept.')
        candidate.chmod(0o755)
        result = subprocess.run([str(candidate), '--version'], capture_output=True, text=True, timeout=45, env=env,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode or not re.fullmatch(r'\d{4}\.\d{2}\.\d{2}(?:[\w.-]*)?', result.stdout.strip()):
            raise ValueError('The new engine could not run. The previous engine was kept.')
        os.replace(candidate, root / filename)
        return {'path': str(root / filename), 'version': result.stdout.strip()}
