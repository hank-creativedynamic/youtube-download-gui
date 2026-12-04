#!/usr/bin/env python3
"""youtube download gui: a loopback-only, persistent yt-dlp download queue. Python 3.11+."""
from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import importlib.util
import ipaddress
import json
import math
import os
import platform
from pathlib import Path
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = Path(__file__).resolve().parent
APP_NAME = 'youtube download gui'
try:
    RELEASE = json.loads((APP_DIR / 'release.json').read_text(encoding='utf-8'))
except (OSError, ValueError):
    RELEASE = {'version': '1.2.0', 'repository': 'hank-creativedynamic/youtube-download-gui'}
APP_VERSION = RELEASE['version']


def is_standalone():
    return bool(getattr(sys, 'frozen', False) or os.environ.get('YTDLP_GUI_STANDALONE') == '1')


def bundle_dir():
    override = os.environ.get('YTDLP_GUI_BUNDLE_DIR')
    return Path(override).resolve() if override else (APP_DIR / 'bundled' if getattr(sys, 'frozen', False) else APP_DIR)


def user_data_dir():
    override = os.environ.get('YTDLP_GUI_DATA_DIR')
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / APP_NAME
    if os.name == 'nt' or sys.platform == 'win32':
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / APP_NAME
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / APP_NAME


def default_data_dir():
    return user_data_dir() / 'data' if is_standalone() else APP_DIR / 'data'


def default_download_dir():
    return Path.home() / 'Downloads' / APP_NAME if is_standalone() else APP_DIR / 'downloads'


def runtime_dir():
    return user_data_dir() / 'runtime' if is_standalone() else APP_DIR / '.runtime'


def bundled_tool(name):
    filename = name + ('.exe' if os.name == 'nt' else '')
    arch = 'arm64' if platform.machine().lower() in ('arm64', 'aarch64') else 'x86_64'
    for path in (bundle_dir() / 'bin' / arch / filename, bundle_dir() / 'bin' / filename):
        if path.is_file():
            return str(path)
    return None


def find_tool(name):
    if name == 'deno':
        updated = runtime_dir() / 'bin' / ('deno.exe' if os.name == 'nt' else 'deno')
        if updated.is_file():
            return str(updated)
    return bundled_tool(name) or shutil.which(name)


def sanitized_child_env(environ=None, frozen=None):
    env = dict(os.environ if environ is None else environ)
    frozen = bool(getattr(sys, 'frozen', False)) if frozen is None else frozen
    for key in list(env):
        if key.startswith('_PYI_') or key == '_MEIPASS2':
            env.pop(key, None)
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    if frozen:
        if 'LD_LIBRARY_PATH_ORIG' in env:
            env['LD_LIBRARY_PATH'] = env['LD_LIBRARY_PATH_ORIG']
        else:
            env.pop('LD_LIBRARY_PATH', None)
        for key in ('DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH', 'DYLD_INSERT_LIBRARIES', 'DYLD_FALLBACK_LIBRARY_PATH'):
            env.pop(key, None)
    env.update(PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8')
    return env


ACTIVE = {'preparing', 'downloading', 'processing', 'retrying'}
BROWSERS = {'none', 'brave', 'chrome', 'firefox', 'safari', 'edge'}
MODES = {'video', 'audio'}
QUALITIES = {'best', '1080', '720', '480', '2160-h264'}
PLAYLIST_LIMIT = 500
LISTING_SLOTS = threading.BoundedSemaphore(2)
CREATE_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
if is_standalone() and (bundle_dir() / 'cacert.pem').is_file():
    # The frozen interpreter must not depend on this build machine's CA path.
    os.environ['SSL_CERT_FILE'] = str(bundle_dir() / 'cacert.pem')
ENV = sanitized_child_env()
_arch = 'arm64' if platform.machine().lower() in ('arm64', 'aarch64') else 'x86_64'
ENV['PATH'] = os.pathsep.join([str(runtime_dir() / 'bin'), str(bundle_dir() / 'bin' / _arch), str(bundle_dir() / 'bin'), '/opt/homebrew/bin', '/usr/local/bin', ENV.get('PATH', '')])
os.environ['PATH'] = ENV['PATH']


def validate_url(value):
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('Enter a valid HTTP or HTTPS link without control characters.')
    value = value.strip()
    try:
        url = urllib.parse.urlsplit(value)
        host = (url.hostname or '').lower().rstrip('.')
        _ = url.port
    except ValueError as exc:
        raise ValueError('The link is malformed.') from exc
    if url.scheme not in ('http', 'https') or not host or url.username is not None or url.password is not None or '\\' in value:
        raise ValueError('Use a complete HTTP or HTTPS link without embedded passwords.')
    if host == 'localhost' or host.endswith(('.localhost', '.local')) or '%' in host:
        raise ValueError('Use a public video link, rather than a local network address.')
    try:
        if not ipaddress.ip_address(host).is_global:
            raise ValueError('Local and private network addresses are not accepted.')
    except ValueError as exc:
        if 'addresses are not accepted' in str(exc):
            raise
    return value


def browser_cookie_error(text):
    s = str(text).lower()
    if 'dpapi' in s and any(p in s for p in ('decrypt', 'cryptunprotectdata')):
        return True
    if any(p in s for p in ('unable to extract browser cookies', 'failed to extract cookies', 'failed to load cookies', 'keychain access denied')):
        return True
    return 'cookie' in s and any(p in s for p in ('failed to decrypt', 'could not decrypt', 'could not copy', 'could not find', 'permission denied', 'access is denied', 'database is locked', 'app-bound encryption'))


def browser_cookie_message(text):
    s = str(text).lower()
    if 'dpapi' in s or 'app-bound encryption' in s:
        return 'Windows could not decrypt the selected browser login. For videos that need sign-in, sign in to YouTube in Firefox and choose Firefox in Preferences, then test access.'
    if 'macos denied access' in s:
        return 'macOS denied access to the browser profile. Open Privacy & Security > Files & Folders > youtube download gui and allow the selected browser, then reopen the app and test access.'
    return 'The selected browser login could not be read. Check the browser/profile and system permission prompts. If its cookie database is locked, fully quit that browser. Firefox is another supported login source.'


PUBLIC_LOGIN_FALLBACK = 'The browser login could not be read. Public results are shown without it. Your saved login choice is unchanged; sign-in-required downloads need a readable browser login, such as Firefox.'


def classify_error(text):
    s = text.lower()
    if any(x in s for x in ('no space left', 'disk full', 'not enough space')):
        return 'disk', 'Free disk space, then retry. Partial files are kept.', False
    if browser_cookie_error(text):
        return 'authentication', browser_cookie_message(text), False
    if any(x in s for x in ('permission denied', 'access is denied', 'read-only file system')):
        return 'permission', 'Make this download folder writable, or choose a new destination in Settings and add the link again.', False
    if any(x in s for x in ('sign in', 'login required', 'cookies', 'age-restricted', 'private video', 'video is private', 'authentication', 'confirm you', 'members-only')):
        return 'authentication', 'If you have access, sign in in your browser and opt in to that browser in Settings, then retry.', False
    if any(x in s for x in ('drm', 'geo restricted', 'not available in your country', 'copyright', 'video unavailable', 'video has been removed', 'video is unavailable', 'has been deleted', 'unsupported url', 'does not exist')):
        return 'unavailable', 'Check the link and access in your browser. Removed, restricted, unsupported, or DRM-protected media may not be downloadable.', False
    if any(x in s for x in ('ffmpeg', 'ffprobe', 'javascript runtime', 'ejs', 'signature extraction', 'nsig extraction', 'requested format is not available')):
        return 'dependency', 'Open Engine status. Update yt-dlp and check FFmpeg and the JavaScript runtime; try Best quality.', False
    if any(x in s for x in ('timed out', 'timeout', 'connection', 'network', 'temporary failure', 'remote end closed', 'http error 429', 'http error 500', 'http error 502', 'http error 503', 'http error 504', 'unable to download', 'incomplete', 'fragment', 'stalled')):
        return 'network', 'Check your connection. youtube download gui retries temporary failures and keeps resumable partial files.', True
    if '403' in s or 'forbidden' in s:
        return 'blocked', 'The site refused access. Update the engine, check the link in your browser, then retry; use browser login only if needed.', False
    return 'unknown', 'Open the download log for details. Check the source link and Engine status, then retry.', False


def auth_issue_from_error(text, url):
    s = str(text).lower().replace('\u2019', "'").replace('\u2018', "'")
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    youtube = host == 'youtu.be' or host == 'youtube.com' or host.endswith('.youtube.com')
    if youtube and ('not a bot' in s or 'confirm you\'re not' in s or 'confirm you are not' in s):
        return {'kind': 'youtube_login', 'title': 'YouTube sign-in needed',
                'message': 'YouTube asked for a sign-in check. Sign in and play this video in your browser, choose that browser in Preferences, then test access. The queue is paused to prevent more failures.', 'url': url, 'can_retry': False}
    if youtube and ('http error 429' in s or 'too many requests' in s or "this content isn't available, try again later" in s or 'rate limit' in s):
        return {'kind': 'rate_limit', 'title': 'YouTube needs a break',
                'message': 'YouTube has temporarily limited requests. Keep the queue paused, wait, then test access before retrying. Downloads are spaced out to reduce repeated failures.', 'url': url, 'can_retry': False}
    if browser_cookie_error(text):
        return {'kind': 'browser_cookies', 'title': 'Browser login could not be read',
                'message': browser_cookie_message(text), 'url': url, 'can_retry': False}
    return None


def job_auth_issue(job):
    error = job.get('error') or ''
    issue = auth_issue_from_error(error, job['url'])
    if issue is None and not job.get('auth_recovered') and (not error.strip() or classify_error(error)[0] == 'unknown'):
        issue = auth_issue_from_error('\n'.join(job.get('logs', [])[-30:]), job['url'])
    return issue


def engine_prefix():
    if is_standalone():
        filename = 'yt-dlp.exe' if os.name == 'nt' else 'yt-dlp_macos'
        updated = user_data_dir() / 'engine' / filename
        if updated.is_file():
            return [str(updated)]
        included = bundle_dir() / 'bin' / filename
        return [str(included)] if included.is_file() else []
    root = APP_DIR / '.engine'
    try:
        release = json.loads((root / 'current.json').read_text(encoding='utf-8'))['release']
        if re.fullmatch(r'[a-f0-9]{16}', release):
            py = root / 'releases' / release / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            if py.is_file():
                return [str(py), '-m', 'yt_dlp']
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if importlib.util.find_spec('yt_dlp'):
        return [sys.executable, '-m', 'yt_dlp']
    executable = shutil.which('yt-dlp')
    return [executable] if executable else []


def javascript_runtime():
    for name, minimum in (('deno', (2, 3)), ('node', (22, 0))):
        candidates = [find_tool(name)]
        if name == 'node' and sys.platform == 'darwin':
            candidates.append('/opt/homebrew/opt/node@22/bin/node')
        for path in filter(None, candidates):
            try:
                p = subprocess.run([path, '--version'], capture_output=True, text=True, timeout=10, env=ENV, creationflags=CREATE_FLAGS)
                m = re.search(r'(\d+)\.(\d+)', p.stdout)
                if p.returncode == 0 and m and tuple(map(int, m.groups())) >= minimum:
                    return {'ok': True, 'name': name, 'path': path, 'version': p.stdout.splitlines()[0]}
            except (OSError, subprocess.SubprocessError):
                pass
    return {'ok': False, 'name': 'Deno 2.3+ or Node.js 22+', 'path': None}


def ensure_browser_access(settings):
    if sys.platform == 'darwin' and settings.get('browser') == 'brave':
        brave_root = Path.home() / 'Library' / 'Application Support' / 'BraveSoftware' / 'Brave-Browser'
        if brave_root.is_dir():
            try:
                # Detect macOS privacy denial without opening a cookie database.
                next(brave_root.iterdir(), None)
            except PermissionError as exc:
                raise ValueError('Unable to extract browser cookies: macOS denied access to Brave\'s profile. Allow browser-data access for youtube download gui in macOS Privacy & Security, then reopen the app and test access again.') from exc


def common_command(settings, engine=None):
    cmd = list(engine if engine is not None else engine_prefix())
    if not cmd:
        raise ValueError('yt-dlp is missing. Open Engine status and click Update engine.')
    cmd += ['--ignore-config', '--no-plugin-dirs', '--no-colors', '--encoding', 'utf-8', '--socket-timeout', '20']
    runtime = javascript_runtime()
    if runtime['ok']:
        cmd += ['--js-runtimes', runtime['name'] + ':' + runtime['path']]
    browser = settings.get('browser', 'none')
    if browser != 'none':
        if browser not in BROWSERS:
            raise ValueError('Unsupported browser.')
        profile = settings.get('browser_profile', '').strip()
        if profile and (len(profile) > 80 or not re.fullmatch(r'[\w .-]+', profile)):
            raise ValueError('Use a profile name such as Default or Profile 1, without a path.')
        cmd += ['--cookies-from-browser', browser + (':' + profile if profile else '')]
    return cmd


def build_command(job, settings, engine=None):
    cmd = common_command(settings, engine)
    output_template = '%(title).110B [%(id)s].%(ext)s'
    if job.get('playlist_url'):
        # Shared folders must not mistake an earlier quality preset for this job.
        preset = 'audio-mp3' if job['mode'] == 'audio' else 'video-' + job.get('quality', 'best') + ('p' if job.get('quality', '').isdigit() else '')
        output_template = '%(title).100B [%(id)s] [' + preset + '].%(ext)s'
    cmd += ['--no-playlist', '--no-simulate', '--newline', '--progress', '--progress-delta', '0.5',
            '--sleep-requests', '1', '--sleep-interval', '5', '--max-sleep-interval', '10',
            '--continue', '--part', '--no-overwrites', '--abort-on-error', '--abort-on-unavailable-fragments',
            '--retries', '3', '--fragment-retries', '3', '--extractor-retries', '2', '--file-access-retries', '2',
            '--retry-sleep', 'http:exp=1:8', '--retry-sleep', 'fragment:exp=1:8',
            '--concurrent-fragments', '1', '--windows-filenames', '--trim-filenames', '160',
            '--paths', str(job['output_dir']), '--output', output_template,
            '--progress-template', 'download:__HARBOR_PROGRESS__%(progress)j',
            '--progress-template', 'postprocess:__HARBOR_PROCESSING__%(progress.status)j',
            '--print', 'before_dl:__HARBOR_TITLE__%(title)j',
            '--print', 'after_move:__HARBOR_FILE__%(filepath)j']
    ffmpeg = find_tool('ffmpeg')
    if ffmpeg:
        cmd += ['--ffmpeg-location', str(Path(ffmpeg).parent)]
    if job['mode'] == 'audio':
        cmd += ['--format', 'bestaudio/best', '--extract-audio', '--audio-format', 'mp3', '--audio-quality', '0']
    else:
        height = job.get('quality', 'best')
        if height == '2160-h264':
            height = '2160'
        selector = 'bv*+ba/b' if height == 'best' else f'bv*[height<={int(height)}]+ba/b[height<={int(height)}]'
        # MKV can merge a wider range of source codecs without a lossy re-encode.
        cmd += ['--format', selector, '--merge-output-format', 'mkv']
    return cmd + ['--', job['url']]


def verify_outputs(files, output_dir):
    root = Path(output_dir).resolve()
    verified = []
    for item in dict.fromkeys(files):
        path = Path(item).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size <= 0 or path.suffix in ('.part', '.ytdl'):
            raise ValueError('The engine did not produce a nonempty final file in this download folder.')
        verified.append(str(path))
    if not verified:
        raise ValueError('The engine exited without a verified final file. Open the log and retry.')
    return verified


def probe_media(path):
    probe = find_tool('ffprobe')
    if not probe:
        raise ValueError('FFprobe is missing from the app. Reinstall the standalone app.')
    result = subprocess.run([probe, '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(path)],
                            capture_output=True, text=True, timeout=60, env=ENV, creationflags=CREATE_FLAGS)
    if result.returncode:
        raise ValueError('The media file could not be inspected: ' + clean_log(result.stderr[-1500:]))
    return json.loads(result.stdout)


def h264_compatible(info, require_mp4=False, require_audio=False):
    videos = [s for s in info.get('streams', []) if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')]
    audio = [s for s in info.get('streams', []) if s.get('codec_type') == 'audio']
    if not videos:
        return False
    video = videos[0]
    width, height = video.get('width', 0), video.get('height', 0)
    if not (video.get('codec_name') == 'h264' and video.get('pix_fmt') == 'yuv420p' and 0 < width <= 3840 and 0 < height <= 2160 and width % 2 == 0 and height % 2 == 0):
        return False
    if (require_audio and not audio) or any(s.get('codec_name') != 'aac' for s in audio):
        return False
    return not require_mp4 or 'mp4' in info.get('format', {}).get('format_name', '').split(',')


def clean_log(line):
    line = re.sub(r'https?://[^\s<>\x1b]+', lambda m: m.group(0).split('?')[0] + ('?[query hidden]' if '?' in m.group(0) else ''), line)
    return ''.join(c for c in line if ord(c) >= 32 or c == '\t')[:3000]


def run_listing(target, settings, timeout=90, limit=10):
    if not LISTING_SLOTS.acquire(blocking=False):
        raise ValueError('Two searches or playlists are already loading. Wait for one to finish.')
    try:
        try:
            return _run_listing(target, settings, timeout, limit)
        except ValueError as exc:
            if settings.get('browser', 'none') == 'none' or not browser_cookie_error(str(exc)):
                raise
            # Public listings can work even when the opted-in login is unreadable.
            anonymous = dict(settings, browser='none', browser_profile='')
            data = _run_listing(target, anonymous, timeout, limit)
            data['_cookie_fallback'] = True
            return data
    finally:
        LISTING_SLOTS.release()


def _run_listing(target, settings, timeout=90, limit=10):
    ensure_browser_access(settings)
    cmd = common_command(settings) + ['--flat-playlist', '--dump-single-json', '--skip-download', '--no-warnings',
            '--playlist-end', str(limit), '--extractor-retries', '2', '--retries', '2', '--', target]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                           env=ENV, creationflags=CREATE_FLAGS)
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Search timed out. Check your connection and try again.') from exc
    if p.returncode:
        if browser_cookie_error(p.stderr):
            # Keep a private classification marker, never the repeated engine traceback.
            raise ValueError('Unable to extract browser cookies. ' + browser_cookie_message(p.stderr))
        lines = list(dict.fromkeys(clean_log(line).strip() for line in p.stderr[-5000:].splitlines() if line.strip()))
        errors = [line for line in lines if line.upper().startswith('ERROR:')]
        message = '\n'.join((errors or lines)[-2:]) or f'Engine exited with code {p.returncode}.'
        _, recovery, _ = classify_error(message)
        raise ValueError(message[-1200:] + '\n' + recovery)
    try:
        data = json.loads(p.stdout)
        if not isinstance(data, dict):
            raise ValueError('Expected a listing object.')
        return data
    except (ValueError, TypeError) as exc:
        raise ValueError('The engine returned unreadable results. Update the engine and try again.') from exc


def normalize_entry(entry, kind='video'):
    ident = str(entry.get('id') or '')
    url = entry.get('webpage_url') or entry.get('url') or ''
    if not url.startswith(('https://', 'http://')):
        url = ('https://www.youtube.com/playlist?list=' if kind == 'playlist' else 'https://www.youtube.com/watch?v=') + urllib.parse.quote(ident)
    validate_url(url)
    if kind == 'video' and 'youtube.com/watch' in url:
        # Search entries must remain individual videos even if the source includes a list parameter.
        video_id = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('v', [ident])[0]
        url = 'https://www.youtube.com/watch?v=' + urllib.parse.quote(video_id)
    thumbs = entry.get('thumbnails') or []
    thumb = entry.get('thumbnail') or (thumbs[-1].get('url') if thumbs else None)
    if thumb and urllib.parse.urlsplit(thumb).scheme != 'https':
        thumb = None
    return {'id': ident, 'title': str(entry.get('title') or 'Untitled'), 'url': url, 'kind': kind, 'thumbnail': thumb,
            'channel': str(entry.get('channel') or entry.get('uploader') or ''), 'duration': entry.get('duration'),
            'count': entry.get('playlist_count') or entry.get('n_entries')}


def search(query, kind, settings):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 300 or any(ord(c) < 32 for c in query):
        raise ValueError('Enter a search between 1 and 300 characters.')
    if kind not in ('videos', 'playlists'):
        raise ValueError('Choose Videos or Playlists.')
    query = query.strip()
    target = 'ytsearch10:' + query if kind == 'videos' else 'https://www.youtube.com/results?' + urllib.parse.urlencode({'search_query': query, 'sp': 'EgIQAw=='})
    data = run_listing(target, settings)
    results = []
    for entry in data.get('entries', []):
        if entry:
            try:
                item = normalize_entry(entry, 'playlist' if kind == 'playlists' else 'video')
                # Ignore channels and shelves if a search provider returns mixed content.
                if kind == 'playlists' and not is_playlist(item['url']):
                    continue
                results.append(item)
            except ValueError:
                continue
        if len(results) == 10:
            break
    result = {'results': results, 'query': query, 'kind': kind}
    if data.get('_cookie_fallback'):
        result.update(cookie_fallback=True, warning=PUBLIC_LOGIN_FALLBACK)
    return result


def is_playlist(url):
    p = urllib.parse.urlsplit(url)
    return p.hostname in ('youtube.com', 'www.youtube.com', 'music.youtube.com') and p.path.rstrip('/') == '/playlist'


def playlist_folder_name(title):
    """One readable folder component that is legal on both Windows and macOS."""
    title = unicodedata.normalize('NFC', str(title or 'Playlist'))
    title = ''.join('_' if c in '<>:"/\\|?*' or unicodedata.category(c) == 'Cc' else c for c in title)
    title = re.sub(r'\s+', ' ', title).strip().rstrip(' .')
    if not title:
        title = 'Playlist'
    device = title.split('.')[0].rstrip(' ').upper()
    if device in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'} or re.fullmatch(r'(COM|LPT)[1-9¹²³]', device):
        title = '_' + title
    return title.encode('utf-8')[:120].decode('utf-8', errors='ignore').rstrip(' .') or 'Playlist'


def playlist_identity(url):
    ident = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('list', [''])[0]
    canonical = 'https://www.youtube.com/playlist?' + urllib.parse.urlencode({'list': ident}) if ident else url
    return ident, canonical


def expand_playlist(url, settings):
    data = run_listing(url, settings, timeout=120, limit=PLAYLIST_LIMIT + 1)
    raw = data.get('entries', [])
    entries = []
    seen = set()
    for entry in raw[:PLAYLIST_LIMIT]:
        if not entry:
            continue
        item = normalize_entry(entry)
        if item['url'] not in seen:
            seen.add(item['url'])
            entries.append(item)
    result = {'title': data.get('title') or 'Playlist', 'entries': entries,
              'truncated': len(raw) > PLAYLIST_LIMIT, 'limit': PLAYLIST_LIMIT}
    if data.get('_cookie_fallback'):
        result.update(cookie_fallback=True, warning=PUBLIC_LOGIN_FALLBACK)
    return result


class Manager:
    def __init__(self, data_dir, default_output, start_worker=True):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.state_path = self.data_dir / 'state.json'
        self.lock = threading.RLock()
        self.jobs = []
        self.playlist_folders = []
        self.settings = {'output_dir': str(Path(default_output).resolve()), 'browser': 'none', 'browser_profile': '', 'max_attempts': 3}
        self.paused = False
        self.auth_issue = None
        self._auth_verified = False
        self._auth_testing = False
        self.state_warning = None
        self.health_cache = None
        self.health_time = 0
        self.updating = False
        self.installing_runtime = False
        self.runtime_error = None
        self.update_error = None
        self.update_log = []
        self._processes = {}
        self._running_id = None
        self._clearing = False
        self._queue_epoch = 0
        self._stop_flags = {}
        self._closed = threading.Event()
        self._wake = threading.Event()
        self._load()
        if self.auth_issue:
            try:
                self._save()
            except OSError:
                self.state_warning = 'Queue recovery could not be saved. Check disk space and permissions.'
        self.worker = None
        if start_worker:
            self.worker = threading.Thread(target=self._loop, name='download-queue', daemon=True)
            self.worker.start()

    def _load(self):
        if not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding='utf-8'))
            if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('jobs'), list) or not isinstance(data.get('settings'), dict):
                raise ValueError('Invalid state structure')
            self.settings.update(data['settings'])
            if self.settings.get('browser') not in BROWSERS or type(self.settings.get('max_attempts')) is not int or not 1 <= self.settings['max_attempts'] <= 5:
                raise ValueError('Invalid saved settings')
            if not isinstance(self.settings.get('output_dir'), str):
                raise ValueError('Invalid saved folder')
            self.paused = bool(data.get('paused', False))
            self.jobs = data['jobs']
            for job in self.jobs:
                if not isinstance(job, dict) or not re.fullmatch(r'[a-f0-9]{12}', job.get('id', '')) or job.get('mode') not in MODES or job.get('quality') not in QUALITIES or job.get('status') not in (ACTIVE | {'queued', 'paused', 'failed', 'completed', 'cancelled'}):
                    raise ValueError('Invalid saved queue')
                validate_url(job['url'])
                if job['status'] in ACTIVE:
                    job.update(status='paused', error=None, recovery='Interrupted download recovered. Resume to continue from partial files.')
                issue = job_auth_issue(job) if job['status'] == 'failed' else None
                if issue:
                    job.update(auth_blocked=True, error_kind=issue['kind'])
                    self.auth_issue = issue
            # Folder assignments outlive queue clearing, keeping name collisions stable.
            assignments = data.get('playlist_folders', [])
            if isinstance(assignments, list):
                for item in assignments:
                    if (isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ('root', 'url', 'name'))
                            and Path(item['root']).is_absolute() and item['name'] == playlist_folder_name(item['name'])
                            and is_playlist(item['url'])):
                        self.playlist_folders.append({k: item[k] for k in ('root', 'url', 'name')})
            saved_issue = data.get('auth_issue')
            if self.auth_issue is None and isinstance(saved_issue, dict) and saved_issue.get('kind') in {'youtube_login', 'rate_limit', 'browser_cookies'}:
                self.auth_issue = dict(saved_issue, can_retry=False)
            if self.auth_issue:
                self.paused = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            backup = self.data_dir / f'state.corrupt-{time.time_ns()}.json'
            shutil.copy2(self.state_path, backup)
            self.jobs = []
            self.playlist_folders = []
            self.settings = {'output_dir': str(default_download_dir()), 'browser': 'none', 'browser_profile': '', 'max_attempts': 3}
            self.state_warning = f'Queue state was unreadable. A copy was preserved at {backup}. ({exc})'

    def _save(self):
        payload = {'version': 1, 'jobs': self.jobs, 'playlist_folders': self.playlist_folders, 'settings': self.settings, 'paused': self.paused, 'auth_issue': dict(self.auth_issue, can_retry=False) if self.auth_issue else None}
        fd, name = tempfile.mkstemp(prefix='.state-', dir=self.data_dir)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.state_path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def health(self, force=False):
        with self.lock:
            if self.health_cache and not force and time.monotonic() - self.health_time < 30:
                result = copy.deepcopy(self.health_cache)
                result.update(updating=self.updating, update_error=self.update_error, installing_runtime=self.installing_runtime, runtime_error=self.runtime_error)
                return result
        prefix = engine_prefix()
        engine = {'ok': False, 'version': None, 'path': prefix[0] if prefix else None}
        ejs = {'ok': False}
        if prefix:
            try:
                p = subprocess.run(prefix + ['--version'], capture_output=True, text=True, timeout=40, env=ENV, creationflags=CREATE_FLAGS)
                engine.update(ok=p.returncode == 0, version=p.stdout.strip()[:100])
                if '-m' in prefix:
                    p = subprocess.run([prefix[0], '-c', 'import importlib.util; print(bool(importlib.util.find_spec("yt_dlp_ejs")))'], capture_output=True, text=True, timeout=5, env=ENV, creationflags=CREATE_FLAGS)
                    ejs['ok'] = p.stdout.strip() == 'True'
                else:
                    ejs['ok'] = True if is_standalone() else None  # Official standalone engines include EJS.
            except (OSError, subprocess.SubprocessError):
                pass
        health = {'yt_dlp': engine, 'ffmpeg': {'ok': bool(find_tool('ffmpeg') and find_tool('ffprobe')), 'path': find_tool('ffmpeg')},
                  'javascript': javascript_runtime(), 'ejs': ejs}
        with self.lock:
            self.health_cache, self.health_time = health, time.monotonic()
        return dict(health, updating=self.updating, update_error=self.update_error, installing_runtime=self.installing_runtime, runtime_error=self.runtime_error)

    def snapshot(self):
        health = self.health()
        with self.lock:
            return {'jobs': copy.deepcopy(self.jobs), 'settings': dict(self.settings), 'health': health,
                    'paused': self.paused, 'warning': self.state_warning, 'clearing': self._clearing, 'auth_issue': copy.deepcopy(self.auth_issue)}

    def set_settings(self, values):
        with self.lock:
            setting = dict(self.settings)
            if set(values) - set(setting):
                raise ValueError('Unknown setting.')
            setting.update(values)
            if setting['browser'] not in BROWSERS:
                raise ValueError('Choose a supported browser.')
            profile = setting.get('browser_profile', '')
            if not isinstance(profile, str) or len(profile) > 80 or (profile and not re.fullmatch(r'[\w .-]+', profile)):
                raise ValueError('Use a browser profile name such as Default or Profile 1, without a path.')
            if setting['browser'] != self.settings['browser'] or profile != self.settings.get('browser_profile', ''):
                self._auth_verified = False
                if self.auth_issue:
                    self.auth_issue['can_retry'] = False
            if type(setting['max_attempts']) is not int or not 1 <= setting['max_attempts'] <= 5:
                raise ValueError('Attempts must be a whole number from 1 to 5.')
            folder = setting['output_dir']
            if not isinstance(folder, str) or not folder.strip() or any(ord(c) < 32 for c in folder):
                raise ValueError('Choose a valid destination folder.')
            path = Path(folder).expanduser()
            if not path.is_absolute():
                raise ValueError('Enter a full, absolute folder path.')
            path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path):
                pass
            setting['output_dir'] = str(path.resolve())
            self.settings = setting
            self._save()
            return dict(setting)

    def add_jobs(self, urls, mode='video', quality='best', playlists=False, titles=None):
        with self.lock:
            if self._clearing:
                raise ValueError('The queue is being cleared. Wait a moment before adding downloads.')
            queue_epoch = self._queue_epoch
        if not isinstance(urls, list) or not 1 <= len(urls) <= 100:
            raise ValueError('Add between 1 and 100 links at a time.')
        if mode not in MODES or quality not in QUALITIES:
            raise ValueError('Choose a supported format and quality.')
        validated = list(dict.fromkeys(validate_url(url) for url in urls))
        if titles is not None and (not isinstance(titles, dict) or any(not isinstance(k, str) or not isinstance(v, str) or len(v) > 1000 for k, v in titles.items())):
            raise ValueError('Invalid video titles.')
        titles = titles or {}
        entries, notices = [], []
        for url in validated:
            if is_playlist(url):
                if not playlists:
                    raise ValueError('This is a playlist. Search Playlists and explicitly select it to queue its videos.')
                expanded = expand_playlist(url, dict(self.settings))
                playlist_id, playlist_url = playlist_identity(url)
                playlist_title = str(expanded.get('title') or titles.get(url) or 'Playlist')
                entries.extend(dict(entry, playlist_id=playlist_id, playlist_url=playlist_url, playlist_title=playlist_title)
                               for entry in expanded['entries'])
                if expanded.get('cookie_fallback'):
                    notices.append(PUBLIC_LOGIN_FALLBACK)
                if expanded['truncated']:
                    notices.append(f'Only the first {PLAYLIST_LIMIT} entries of {expanded["title"]} were queued.')
            else:
                entries.append({'url': url, 'title': titles.get(url) or urllib.parse.urlsplit(url).hostname})
        if not entries:
            raise ValueError('No accessible video entries were returned.')
        with self.lock:
            if self._clearing or queue_epoch != self._queue_epoch:
                raise ValueError('The queue was cleared while these links were loading. Add them again if needed.')
            if len(self.jobs) + len(entries) > 5000:
                raise ValueError('The queue has reached 5,000 entries. Start a fresh data folder to create another queue.')
            # Avoid duplicate active selections. Completed files may be intentionally downloaded again.
            active_urls = {(j['url'], j['mode'], j['quality'], j.get('playlist_url')) for j in self.jobs if j['status'] not in {'cancelled', 'completed', 'failed'}}
            added = []
            assignments = list(self.playlist_folders)
            for entry in entries:
                key = (entry['url'], mode, quality, entry.get('playlist_url'))
                if key in active_urls:
                    continue
                ident = secrets.token_hex(6)
                output_dir = Path(self.settings['output_dir']) / ident
                if entry.get('playlist_url'):
                    output_dir = self._playlist_output_dir(entry, assignments)
                job = {'id': ident, 'url': entry['url'], 'title': entry['title'], 'status': 'queued', 'mode': mode, 'quality': quality,
                       'progress': None, 'downloaded_bytes': 0, 'total_bytes': None, 'speed': None, 'eta': None, 'attempt': 0,
                       'error': None, 'recovery': None, 'files': [], 'logs': [], 'created_at': time.time(),
                       'output_dir': str(output_dir)}
                if entry.get('playlist_url'):
                    job.update({k: entry[k] for k in ('playlist_id', 'playlist_title', 'playlist_url')})
                added.append(job)
                active_urls.add(key)
            self.jobs.extend(added)
            self.playlist_folders = assignments
            self._save()
            self._wake.set()
            return {'jobs': copy.deepcopy(added), 'notices': notices}

    def _playlist_output_dir(self, entry, assignments):
        root = Path(self.settings['output_dir']).resolve()
        url = entry['playlist_url']
        assignment = next((p for p in assignments if p['root'] == str(root) and p['url'] == url), None)
        if assignment is None:
            name = playlist_folder_name(entry['playlist_title'])
            used = {p['name'].casefold() for p in assignments if p['root'] == str(root)}
            if name.casefold() in used or ((root / name).exists() and not (root / name).is_dir()):
                suffix = ' [' + hashlib.sha256(url.encode('utf-8')).hexdigest()[:8] + ']'
                name = playlist_folder_name(name.encode('utf-8')[:100].decode('utf-8', errors='ignore') + suffix)
                counter = 2
                while name.casefold() in used or ((root / name).exists() and not (root / name).is_dir()):
                    name = playlist_folder_name(entry['playlist_title']).encode('utf-8')[:90].decode('utf-8', errors='ignore') + suffix + f' ({counter})'
                    counter += 1
            assignment = {'root': str(root), 'url': url, 'name': name}
            assignments.append(assignment)
        folder = root / assignment['name']
        if folder.is_symlink() or folder.resolve().parent != root:
            raise ValueError('The playlist folder points outside the download destination. Choose another destination in Preferences.')
        return folder

    def _job(self, ident):
        for job in self.jobs:
            if job['id'] == ident:
                return job
        raise ValueError('Download not found.')

    def action(self, ident, action):
        with self.lock:
            if self._clearing:
                raise ValueError('The queue is being cleared. Wait for it to finish.')
            job = self._job(ident)
            if action in ('pause', 'cancel'):
                if job['status'] == 'completed':
                    raise ValueError('This download is already completed.')
                target = 'paused' if action == 'pause' else 'cancelled'
                self._stop_flags[ident] = target
                job.update(status=target, speed=None, eta=None)
                process = self._processes.get(ident)
                if process:
                    terminate_process(process)
            elif action in ('retry', 'resume'):
                if job.get('auth_blocked') and self.auth_issue:
                    raise ValueError('Use Test YouTube access, then Retry affected downloads to recover the paused queue.')
                if ident in self._processes or self._running_id == ident:
                    raise ValueError('The previous download is still stopping. Try again in a moment.')
                if job['status'] not in ('failed', 'paused', 'cancelled'):
                    raise ValueError('Only a stopped download can be retried.')
                self._stop_flags.pop(ident, None)
                job.update(status='queued', attempt=0, error=None, recovery=None, speed=None, eta=None)
            else:
                raise ValueError('Unknown download action.')
            self._save()
            self._wake.set()
            return copy.deepcopy(job)

    def pause_queue(self, paused):
        with self.lock:
            if self._clearing:
                raise ValueError('The queue is being cleared. Wait for it to finish.')
            if not paused and self.auth_issue:
                raise ValueError('YouTube access needs attention. Test access, then retry the affected downloads before resuming.')
            self.paused = paused
            self._save()
            self._wake.set()
        return {'paused': paused}

    def clear_queue(self, timeout=15):
        with self.lock:
            if self._clearing:
                raise ValueError('The queue is already being cleared.')
            self._clearing = True
            self._queue_epoch += 1
            was_paused = self.paused
            self.paused = True
            for job in self.jobs:
                if job['status'] in ACTIVE or job['status'] == 'queued':
                    self._stop_flags[job['id']] = 'cancelled'
                    job.update(status='cancelled', speed=None, eta=None)
            processes = list(self._processes.values())
            try:
                self._save()
            except Exception:
                self.paused = was_paused
                self._clearing = False
                raise
        try:
            for process in processes:
                terminate_process(process)
            deadline = time.monotonic() + timeout
            while True:
                with self.lock:
                    stopped = self._running_id is None and not self._processes
                if stopped:
                    break
                if time.monotonic() >= deadline:
                    raise ValueError('A download is still stopping. The entries and files were kept; try Clear queue again in a moment.')
                time.sleep(0.1)
            with self.lock:
                count = len(self.jobs)
                previous = self.jobs
                previous_auth = self.auth_issue
                self.jobs = []
                self.auth_issue = None
                self._auth_verified = False
                self.paused = was_paused
                try:
                    self._save()
                except Exception:
                    self.jobs = previous
                    self.auth_issue = previous_auth
                    raise
                self._stop_flags.clear()
                return {'cleared': count}
        finally:
            with self.lock:
                self.paused = was_paused
                self._clearing = False
                try:
                    self._save()
                except OSError:
                    self.state_warning = 'Queue state could not be saved. Check disk space and permissions.'
                self._wake.set()

    def _loop(self):
        while not self._closed.is_set():
            ident = None
            with self.lock:
                if not self.paused and not self.updating and not self.installing_runtime and not self._clearing and not self._auth_testing:
                    ident = next((j['id'] for j in self.jobs if j['status'] == 'queued'), None)
            if ident:
                try:
                    self._run_job(ident)
                except Exception as exc:
                    with self.lock:
                        job = next((j for j in self.jobs if j['id'] == ident), None)
                        if job is None:
                            continue
                        if ident in self._stop_flags:
                            job.update(status=self._stop_flags[ident], speed=None, eta=None)
                        else:
                            self._record_failure(job, clean_log(str(exc)))
                        try:
                            self._save()
                        except OSError:
                            self.state_warning = 'Queue state could not be saved. Check disk space and permissions.'
            else:
                self._wake.wait(1)
                self._wake.clear()

    def _run_job(self, ident):
        with self.lock:
            if self.updating or self.installing_runtime or self._clearing or self._auth_testing or not any(j['id'] == ident for j in self.jobs):
                return
            self._running_id = ident
        try:
            return self._run_job_inner(ident)
        finally:
            with self.lock:
                self._running_id = None

    def _run_job_inner(self, ident):
        with self.lock:
            job = self._job(ident)
            if job['status'] != 'queued' or self._closed.is_set():
                return
            settings = dict(self.settings)
        attempt = 0
        cookie_fallback = False
        while attempt < settings['max_attempts']:
            attempt += 1
            with self.lock:
                if ident in self._stop_flags or self._closed.is_set():
                    return
                job.update(status='preparing', attempt=attempt, error=None, recovery=None, speed=None, eta=None)
                self._save()
            health = self.health()
            if not health['yt_dlp']['ok']:
                raise ValueError('yt-dlp is missing or cannot run. Open Engine status and update the engine.')
            if not health['ffmpeg']['ok']:
                raise ValueError('FFmpeg and ffprobe are required. Install them and reopen youtube download gui, then retry.')
            try:
                ensure_browser_access(settings)
            except ValueError as exc:
                if not cookie_fallback and settings.get('browser', 'none') != 'none' and browser_cookie_error(str(exc)):
                    settings = dict(settings, browser='none', browser_profile='')
                    cookie_fallback = True
                    attempt -= 1
                    with self.lock:
                        job.update(browser_login_fallback=True, auth_recovered=True)
                        job['logs'].append('Browser login could not be read. Trying this download once without a browser login; saved preferences are unchanged.')
                    continue
                raise
            Path(job['output_dir']).mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(job['output_dir']).free < 64 * 1024 * 1024:
                raise OSError('Not enough space: less than 64 MB free in the destination.')
            command = build_command(job, settings)
            lines = queue.Queue()
            run_logs = []
            cookie_error_text = ''
            files = []
            last_activity = time.monotonic()
            saved_at = 0
            stalled = False
            with self.lock:
                if ident in self._stop_flags or self._closed.is_set():
                    return
                process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                           text=True, encoding='utf-8', errors='replace', bufsize=1, env=ENV,
                                           start_new_session=os.name != 'nt', creationflags=CREATE_FLAGS)
                self._processes[ident] = process
            def read_lines():
                try:
                    for line in process.stdout:
                        lines.put(line.rstrip('\r\n'))
                finally:
                    lines.put(None)
            reader = threading.Thread(target=read_lines, daemon=True)
            reader.start()
            try:
                while True:
                    try:
                        line = lines.get(timeout=0.5)
                    except queue.Empty:
                        if self._closed.is_set() or ident in self._stop_flags:
                            terminate_process(process)
                        idle_limit = 1800 if job['status'] == 'processing' else 180
                        if time.monotonic() - last_activity > idle_limit:
                            stalled = True
                            terminate_process(process)
                        if process.poll() is not None and not reader.is_alive():
                            break
                        continue
                    if line is None:
                        break
                    last_activity = time.monotonic()
                    with self.lock:
                        if line.startswith('__HARBOR_PROGRESS__'):
                            try:
                                p = json.loads(line[len('__HARBOR_PROGRESS__'):])
                                downloaded = p.get('downloaded_bytes') or 0
                                total = p.get('total_bytes') or p.get('total_bytes_estimate')
                                progress = min(100, 100 * downloaded / total) if total and total > 0 else None
                                job.update(status='downloading', downloaded_bytes=downloaded, total_bytes=total,
                                           progress=progress, speed=p.get('speed'), eta=p.get('eta'))
                                if p.get('status') == 'finished':
                                    job.update(status='processing', speed=None, eta=None)
                            except (ValueError, TypeError, ZeroDivisionError):
                                pass
                        elif line.startswith('__HARBOR_TITLE__'):
                            try:
                                job['title'] = str(json.loads(line[len('__HARBOR_TITLE__'):]))
                            except ValueError:
                                pass
                        elif line.startswith('__HARBOR_FILE__'):
                            try:
                                files.append(json.loads(line[len('__HARBOR_FILE__'):]))
                            except ValueError:
                                pass
                        elif line.startswith('__HARBOR_PROCESSING__'):
                            job['status'] = 'processing'
                        else:
                            if browser_cookie_error(line):
                                cookie_error_text = clean_log(line)
                            run_logs.append(clean_log(line))
                            run_logs = run_logs[-12:]
                            job['logs'].append(run_logs[-1])
                            job['logs'] = job['logs'][-300:]
                        # A stop request wins over any late progress from the dying process.
                        if ident in self._stop_flags:
                            job['status'] = self._stop_flags[ident]
                        if time.monotonic() - saved_at > 1:
                            self._save()
                            saved_at = time.monotonic()
                returncode = process.wait(timeout=10)
            finally:
                if process.poll() is None:
                    terminate_process(process)
                with self.lock:
                    self._processes.pop(ident, None)
                if process.stdout:
                    process.stdout.close()
                reader.join(timeout=2)
            if returncode == 0 and job.get('quality') == '2160-h264' and job['mode'] == 'video':
                try:
                    inputs = verify_outputs(files, job['output_dir'])
                    files = [self._convert_h264(ident, Path(path)) for path in inputs]
                except Exception as exc:
                    with self.lock:
                        run_logs.append('H.264 MP4 conversion failed: ' + clean_log(str(exc)))
                        job['logs'].append(run_logs[-1])
                    returncode = 1
            with self.lock:
                if ident in self._stop_flags or self._closed.is_set():
                    job.update(status=self._stop_flags.get(ident, 'paused'), speed=None, eta=None)
                    self._save()
                    return
                error = None
                if returncode == 0:
                    try:
                        job['files'] = verify_outputs(files, job['output_dir'])
                    except (ValueError, OSError, TypeError) as exc:
                        error = str(exc)
                    else:
                        job.update(status='completed', progress=100, speed=None, eta=None, error=None, recovery=None)
                        self._save()
                        return
                error = error or ('Download stalled without output. Partial files were kept.' if stalled else '\n'.join(run_logs[-12:]) or f'Engine exited with code {returncode}.')
                if returncode != 0 and cookie_error_text and cookie_error_text not in error:
                    error = cookie_error_text + '\n' + error
                if not cookie_fallback and settings.get('browser', 'none') != 'none' and browser_cookie_error(error):
                    settings = dict(settings, browser='none', browser_profile='')
                    cookie_fallback = True
                    attempt -= 1
                    job.update(browser_login_fallback=True, auth_recovered=True)
                    job['logs'].append('Browser login could not be read. Trying this download once without a browser login; saved preferences are unchanged.')
                    self._save()
                    continue
                _, recovery, retryable = classify_error(error)
                job.update(error=error, recovery=recovery, speed=None, eta=None)
                if auth_issue_from_error(error, job['url']) or not retryable or attempt >= settings['max_attempts']:
                    self._record_failure(job, error, recovery)
                    self._save()
                    return
                job['status'] = 'retrying'
                job['logs'].append(f'youtube download gui will retry attempt {attempt + 1}/{settings["max_attempts"]}; partial files are kept.')
                self._save()
            # Interruptible backoff. No infinite retry loops.
            deadline = time.monotonic() + min(30, 2 ** attempt)
            while time.monotonic() < deadline:
                if self._closed.wait(0.2) or ident in self._stop_flags:
                    return

    def _record_failure(self, job, error, recovery=None):
        kind, suggested, _ = classify_error(error)
        job.update(status='failed', error=error, recovery=recovery or suggested, error_kind=kind)
        issue = auth_issue_from_error(error, job['url'])
        if issue:
            job.update(auth_blocked=True, auth_recovered=False, error_kind=issue['kind'], recovery=issue['message'])
            self.auth_issue = issue
            self.paused = True
            self._auth_verified = False

    def test_auth(self, url=None):
        with self.lock:
            if self._auth_testing or self._running_id or self._processes or self._clearing or self.updating or self.installing_runtime:
                raise ValueError('Wait for active downloads or setup tasks to stop before testing access.')
            if not url:
                url = self.auth_issue.get('url') if self.auth_issue else None
            if not url:
                raise ValueError('Choose a video to test first.')
            url = validate_url(url)
            settings = dict(self.settings)
            if settings.get('browser', 'none') == 'none' and self.auth_issue and self.auth_issue['kind'] in {'youtube_login', 'browser_cookies'}:
                raise ValueError('Choose your signed-in browser in Preferences first. No browser login was read.')
            self._auth_testing = True
            self._auth_verified = False
            if self.auth_issue:
                self.auth_issue['can_retry'] = False
            epoch = self._queue_epoch
        try:
            ensure_browser_access(settings)
            command = common_command(settings) + ['--simulate', '--no-playlist', '--dump-single-json', '--no-warnings', '--retries', '1', '--extractor-retries', '1', '--', url]
            try:
                process = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=100, env=ENV, creationflags=CREATE_FLAGS)
                if process.returncode:
                    issue = auth_issue_from_error(process.stderr, url)
                    message = issue['message'] if issue else classify_error(process.stderr)[1]
                    ok = False
                else:
                    metadata = json.loads(process.stdout)
                    ok = isinstance(metadata, dict) and bool(metadata.get('id')) and bool(metadata.get('formats') or metadata.get('url'))
                    message = 'YouTube access check passed. You can now retry the affected downloads.' if ok else 'The access check returned no downloadable formats. Check the video in your browser.'
                    issue = None
            except (subprocess.TimeoutExpired, ValueError):
                ok, issue = False, None
                message = 'The access check timed out or returned unreadable results. Check the video and any browser permission prompt, then try again.'
            with self.lock:
                unchanged = epoch == self._queue_epoch and settings.get('browser') == self.settings.get('browser') and settings.get('browser_profile', '') == self.settings.get('browser_profile', '')
                if not unchanged:
                    return {'ok': False, 'message': 'The queue or login setting changed during the test. Test access again.'}
                self._auth_verified = ok
                if ok:
                    self._auth_verified_at = time.monotonic()
                if issue:
                    self.auth_issue = issue
                    self.paused = True
                if self.auth_issue:
                    self.auth_issue['can_retry'] = ok
                self._save()
            # Full metadata (including signed URLs and headers) is deliberately discarded.
            return {'ok': ok, 'message': message}
        finally:
            with self.lock:
                self._auth_testing = False
                self._wake.set()

    def retry_auth_affected(self, resume=True):
        with self.lock:
            if self._running_id or self._processes or self._auth_testing or self._clearing:
                raise ValueError('Wait for the current task to stop before recovering the queue.')
            if not self._auth_verified or time.monotonic() - getattr(self, '_auth_verified_at', 0) > 600:
                raise ValueError('Run Test YouTube access successfully before retrying these downloads.')
            count = 0
            for job in self.jobs:
                issue = job_auth_issue(job) if job['status'] == 'failed' else None
                if job['status'] == 'failed' and (job.get('auth_blocked') or issue):
                    job.update(status='queued', attempt=0, error=None, recovery=None, auth_blocked=False, auth_recovered=True, error_kind=None, progress=None, speed=None, eta=None)
                    count += 1
            self.auth_issue = None
            self._auth_verified = False
            self.paused = not bool(resume)
            self._save()
            self._wake.set()
            return {'requeued': count}

    def _convert_h264(self, ident, source):
        info = probe_media(source)
        has_audio = any(s.get('codec_type') == 'audio' for s in info.get('streams', []))
        if source.suffix.lower() == '.mp4' and h264_compatible(info, require_mp4=True, require_audio=has_audio):
            return str(source)
        with self.lock:
            grouped = bool(self._job(ident).get('playlist_url'))
        # Playlist filenames retain their video ID and preset in the shared folder.
        final = source.with_name((source.stem if grouped else source.stem[:100]) + ' [H264].mp4')
        if final.is_file() and final.stat().st_size:
            try:
                if h264_compatible(probe_media(final), require_mp4=True, require_audio=has_audio):
                    return str(final)
            except (OSError, ValueError):
                pass
        staging = source.with_name('.h264-' + secrets.token_hex(6) + '.mp4')
        command = [find_tool('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', str(source),
                   '-map', '0:v:0', '-map', '0:a:0?', '-sn', '-dn']
        if h264_compatible(info):
            command += ['-c:v', 'copy']
        else:
            command += ['-c:v', 'libx264', '-preset', 'fast', '-crf', '20', '-pix_fmt', 'yuv420p',
                        '-vf', "scale=w='min(3840,iw)':h='min(2160,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"]
        audio = [s for s in info.get('streams', []) if s.get('codec_type') == 'audio']
        command += ['-c:a', 'copy'] if not audio or audio[0].get('codec_name') == 'aac' else ['-c:a', 'aac', '-b:a', '192k']
        command += ['-movflags', '+faststart', '-progress', 'pipe:1', '-nostats', str(staging)]
        try:
            duration = float(info.get('format', {}).get('duration', 0) or 0)
        except (TypeError, ValueError):
            duration = 0
        with self.lock:
            if ident in self._stop_flags or self._closed.is_set():
                raise ValueError('Conversion was stopped. Original files were kept.')
            job = self._job(ident)
            job.update(status='processing', progress=0, speed=None, eta=None)
            self._save()
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                       text=True, encoding='utf-8', errors='replace', env=ENV,
                                       start_new_session=os.name != 'nt', creationflags=CREATE_FLAGS)
            self._processes[ident] = process
        try:
            for line in process.stdout:
                line = line.strip()
                with self.lock:
                    if ident in self._stop_flags or self._closed.is_set():
                        terminate_process(process)
                    if line.startswith('out_time_us=') and duration:
                        try:
                            job['progress'] = min(99.9, 100 * float(line.split('=', 1)[1]) / 1_000_000 / duration)
                        except ValueError:
                            pass
                    elif '=' not in line:
                        job['logs'].append(clean_log(line))
                        job['logs'] = job['logs'][-300:]
            code = process.wait(timeout=10)
            if code or ident in self._stop_flags or self._closed.is_set():
                raise ValueError('FFmpeg stopped before conversion finished. Original and partial files were kept.')
            if not staging.is_file() or not staging.stat().st_size or not h264_compatible(probe_media(staging), require_mp4=True, require_audio=has_audio):
                raise ValueError('The converted file did not pass H.264/AAC MP4 verification. The original was kept.')
            with self.lock:
                if ident in self._stop_flags or self._closed.is_set():
                    raise ValueError('Conversion was stopped. Original files were kept.')
                os.replace(staging, final)
            return str(final)
        finally:
            if process.poll() is None:
                terminate_process(process)
            with self.lock:
                self._processes.pop(ident, None)
            process.stdout.close()

    def start_update(self):
        with self.lock:
            if self.updating or self.installing_runtime:
                raise ValueError('A setup task is already running.')
            if self._running_id or self._processes or any(j['status'] in ACTIVE for j in self.jobs):
                raise ValueError('Pause active downloads before updating the engine.')
            self.updating, self.update_error = True, None
        def update():
            try:
                if is_standalone():
                    from standalone_tools import update_engine
                    result = update_engine(user_data_dir() / 'engine', ENV)
                    self.update_log = ['Installed verified official yt-dlp ' + result['version']]
                    return
                root = APP_DIR / '.engine'
                release = secrets.token_hex(8)
                destination = root / 'releases' / release
                py = destination / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
                p = subprocess.run([sys.executable, '-m', 'venv', str(destination)], capture_output=True, text=True, timeout=120, env=ENV, creationflags=CREATE_FLAGS)
                if p.returncode:
                    raise ValueError(p.stderr[-1500:] or 'Could not create the isolated Python environment.')
                p = subprocess.run([str(py), '-m', 'pip', 'install', '--disable-pip-version-check', '--upgrade', 'yt-dlp[default,curl-cffi]'],
                                   capture_output=True, text=True, timeout=300, env=ENV, creationflags=CREATE_FLAGS)
                self.update_log = (p.stdout + p.stderr).splitlines()[-100:]
                if p.returncode:
                    raise ValueError(clean_log(p.stderr[-2000:]) or 'Engine installation failed. Check your internet connection.')
                subprocess.run([str(py), '-m', 'yt_dlp', '--version'], check=True, capture_output=True, timeout=10, env=ENV, creationflags=CREATE_FLAGS)
                # Switch only after success. A failed update leaves the previous engine selected.
                pending = root / ('current-' + release + '.json')
                pending.write_text(json.dumps({'release': release}), encoding='utf-8')
                os.replace(pending, root / 'current.json')
            except Exception as exc:
                self.update_error = str(exc)
            finally:
                with self.lock:
                    self.updating = False
                    self.health_cache = None
                    self._wake.set()
        threading.Thread(target=update, name='engine-update', daemon=True).start()
        return {'updating': True}

    def start_runtime_install(self):
        with self.lock:
            if self.updating or self.installing_runtime:
                raise ValueError('A setup task is already running.')
            if self._running_id or self._processes:
                raise ValueError('Pause active downloads before installing a runtime.')
            self.installing_runtime, self.runtime_error = True, None
        def install():
            try:
                from runtime_setup import install_runtime
                install_runtime(runtime_dir())
            except Exception as exc:
                self.runtime_error = str(exc)
            finally:
                with self.lock:
                    self.installing_runtime = False
                    self.health_cache = None
                    self._wake.set()
        threading.Thread(target=install, name='runtime-install', daemon=True).start()
        return {'installing_runtime': True}

    def diagnostics(self):
        health = self.health()
        return json.dumps({'app': APP_NAME + ' ' + APP_VERSION, 'standalone': is_standalone(), 'platform': sys.platform, 'python': sys.version.split()[0], 'health': health,
                           'queue_count': len(self.jobs), 'warning': self.state_warning, 'update_log': self.update_log,
                           'runtime_help': 'Install Deno 2.3+ from https://deno.com/ or Node.js 22+ from https://nodejs.org/. Restart youtube download gui after installation.',
                           'ffmpeg_help': 'Install FFmpeg and ffprobe from https://ffmpeg.org/download.html and add their bin folder to PATH.'}, indent=2)

    def shutdown(self):
        self._closed.set()
        self._wake.set()
        with self.lock:
            for ident, process in list(self._processes.items()):
                self._stop_flags[ident] = 'paused'
                self._job(ident)['status'] = 'paused'
                terminate_process(process)
            self._save()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=8)


def terminate_process(process):
    if process.poll() is not None:
        return
    try:
        if os.name == 'nt':
            # Include FFmpeg child processes on Windows.
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, timeout=5, creationflags=CREATE_FLAGS)
        else:
            os.killpg(process.pid, signal.SIGTERM)
        def finish():
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    if os.name != 'nt':
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except OSError:
                    pass
        threading.Thread(target=finish, daemon=True).start()
    except (OSError, subprocess.SubprocessError):
        try:
            process.kill()
        except OSError:
            pass


def open_folder(path, reveal=False):
    p = Path(path).resolve()
    if sys.platform == 'darwin':
        subprocess.Popen(['/usr/bin/open'] + (['-R'] if reveal else []) + [str(p)], env=ENV, creationflags=CREATE_FLAGS)
    elif os.name == 'nt':
        if reveal:
            subprocess.Popen(['explorer.exe', '/select,' + str(p)], env=ENV, creationflags=CREATE_FLAGS)
        else:
            os.startfile(str(p))
    else:
        subprocess.Popen(['xdg-open', str(p.parent if reveal else p)], env=ENV)


def pick_folder():
    if sys.platform == 'darwin':
        p = subprocess.run(['/usr/bin/osascript', '-e', 'POSIX path of (choose folder with prompt "Choose youtube download gui download folder")'], capture_output=True, text=True, timeout=120, env=ENV)
        return p.stdout.strip() if p.returncode == 0 else None
    if os.name == 'nt':
        script = 'Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description = "Choose youtube download gui download folder"; if ($d.ShowDialog() -eq "OK") { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Write-Output $d.SelectedPath }'
        p = subprocess.run(['powershell.exe', '-NoProfile', '-STA', '-Command', script], capture_output=True, text=True, encoding='utf-8', timeout=120, env=ENV, creationflags=CREATE_FLAGS)
        return p.stdout.strip() or None
    raise ValueError('Enter the full destination path in Settings.')


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False


class Handler(BaseHTTPRequestHandler):
    server_version = 'YouTubeDownloadGUI/1.0'

    def log_message(self, *args):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _allowed(self, api=True):
        host = '127.0.0.1:' + str(self.server.server_port)
        if self.headers.get('Host') != host:
            self._json({'error': 'Invalid host.'}, 403)
            return False
        origin = self.headers.get('Origin')
        if origin and origin != 'http://' + host:
            self._json({'error': 'Cross-origin requests are not accepted.'}, 403)
            return False
        if api and not hmac.compare_digest(self.headers.get('X-Harbor-Token', ''), self.server.token):
            self._json({'error': 'Open youtube download gui from its launcher to reconnect securely.'}, 401)
            return False
        return True

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if not self._allowed(path.startswith('/api/')):
            return
        manager = self.server.manager
        if path == '/api/state':
            state = manager.snapshot()
            if getattr(self.server, 'app_updater', None):
                state['app_update'] = self.server.app_updater.snapshot()
            self._json(state)
        elif path == '/api/app-update':
            self._json(self.server.app_updater.snapshot())
        elif path == '/api/diagnostics':
            self._json({'text': manager.diagnostics()})
        elif re.fullmatch(r'/api/jobs/[a-f0-9]{12}/log', path):
            try:
                with manager.lock:
                    job = manager._job(path.split('/')[3])
                    self._json({'log': '\n'.join(job['logs']) + ('\n' + job['error'] if job.get('error') else '')})
            except ValueError as exc:
                self._json({'error': str(exc)}, 404)
        else:
            names = {'/': ('index.html', 'text/html'), '/index.html': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/style.css': ('style.css', 'text/css'), '/styles.css': ('styles.css', 'text/css')}
            if path not in names:
                self._json({'error': 'Not found.'}, 404)
                return
            filename, mime = names[path]
            file = APP_DIR / 'static' / filename
            if not file.is_file():
                self._json({'error': 'Interface file missing.'}, 404)
                return
            body = file.read_bytes()
            self.send_response(200)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(body)

    def do_POST(self):
        if not self._allowed():
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 <= length <= 65536:
                raise ValueError('Request is too large.')
            if length and self.headers.get_content_type() != 'application/json':
                raise ValueError('Send JSON data.')
            body = json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(body, dict):
                raise ValueError('Expected a JSON object.')
            manager = self.server.manager
            path = urllib.parse.urlsplit(self.path).path
            if path == '/api/jobs':
                self._json(manager.add_jobs(body.get('urls'), body.get('mode', 'video'), body.get('quality', 'best'), body.get('playlists') is True, body.get('titles')))
            elif path == '/api/auth/test':
                self._json(manager.test_auth(body.get('url')))
            elif path == '/api/auth/retry':
                self._json(manager.retry_auth_affected(body.get('resume') is True))
            elif path == '/api/auth/open-video':
                with manager.lock:
                    url = manager.auth_issue.get('url') if manager.auth_issue else None
                if not url:
                    raise ValueError('No affected video is available to open.')
                open_interface(validate_url(url))
                self._json({'ok': True})
            elif path == '/api/queue/clear':
                self._json(manager.clear_queue())
            elif path == '/api/app-update/check':
                self._json(self.server.app_updater.check())
            elif path == '/api/app-update/install':
                with manager.lock:
                    if manager.updating or manager.installing_runtime or manager._clearing or manager._running_id or manager._processes:
                        raise ValueError('Pause active downloads and wait for them to stop before installing an app update.')
                    manager.updating = True
                try:
                    result = self.server.app_updater.install()
                except Exception:
                    with manager.lock:
                        manager.updating = False
                    raise
                def finish_install():
                    while self.server.app_updater.snapshot().get('installing'):
                        time.sleep(0.3)
                    if not self.server.app_updater.snapshot().get('restart_required'):
                        with manager.lock:
                            manager.updating = False
                            manager._wake.set()
                threading.Thread(target=finish_install, daemon=True).start()
                self._json(result)
            elif re.fullmatch(r'/api/jobs/[a-f0-9]{12}/(pause|retry|resume|cancel|reveal)', path):
                ident, action = path.split('/')[3:5]
                if action == 'reveal':
                    with manager.lock:
                        job = manager._job(ident)
                        if job['status'] == 'completed' and job['files']:
                            path_to_open = job['files'][0]
                            reveal = True
                        else:
                            path_to_open, reveal = job['output_dir'], False
                        if not Path(path_to_open).exists():
                            raise ValueError('This download has not created a folder yet.')
                    open_folder(path_to_open, reveal)
                    self._json({'ok': True})
                else:
                    self._json(manager.action(ident, action))
            elif path in ('/api/queue/pause', '/api/queue/resume'):
                self._json(manager.pause_queue(path.endswith('pause')))
            elif path == '/api/settings':
                self._json(manager.set_settings(body))
            elif path == '/api/search':
                self._json(search(body.get('query'), body.get('kind', 'videos'), dict(manager.settings)))
            elif path == '/api/playlist':
                self._json(expand_playlist(validate_url(body.get('url')), dict(manager.settings)))
            elif path == '/api/folder-picker':
                self._json({'path': pick_folder()})
            elif path == '/api/open-folder':
                folder = Path(manager.settings['output_dir'])
                folder.mkdir(parents=True, exist_ok=True)
                open_folder(folder)
                self._json({'ok': True})
            elif path == '/api/runtime-install':
                self._json(manager.start_runtime_install())
            elif path == '/api/update':
                self._json(manager.start_update())
            elif path == '/api/shutdown':
                self._json({'ok': True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._json({'error': 'Not found.'}, 404)
        except (ValueError, TypeError, OSError, subprocess.SubprocessError) as exc:
            self._json({'error': clean_log(str(exc))}, 400)
        except Exception as exc:
            self._json({'error': 'An unexpected error occurred: ' + clean_log(str(exc))}, 500)


def open_interface(url):
    if sys.platform == 'darwin':
        return subprocess.Popen(['/usr/bin/open', url], env=ENV)
    if os.name == 'nt':
        return os.startfile(url)
    return webbrowser.open(url)


def configure_stdio(data_dir):
    if sys.stdout is None or sys.stderr is None:
        data_dir.mkdir(parents=True, exist_ok=True)
        log = open(data_dir / 'application.log', 'a', encoding='utf-8', buffering=1)
        if sys.stdout is None:
            sys.stdout = log
        if sys.stderr is None:
            sys.stderr = log
    if os.name == 'nt' and getattr(sys, 'frozen', False):
        import ctypes
        ctypes.windll.kernel32.SetDllDirectoryW(None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    opening = parser.add_mutually_exclusive_group()
    opening.add_argument('--open', dest='open', action='store_true', default=is_standalone(), help='Open the interface in the default browser')
    opening.add_argument('--no-open', dest='open', action='store_false')
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--data-dir', type=Path, default=default_data_dir())
    parser.add_argument('--output-dir', type=Path, default=default_download_dir())
    parser.add_argument('--self-test', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--self-test-report', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    configure_stdio(args.data_dir)
    if args.self_test:
        import ssl
        manager = Manager(args.data_dir, args.output_dir, start_worker=False)
        report = manager.health(force=True)
        report['standalone'] = is_standalone()
        report['tls'] = {'cafile': ssl.get_default_verify_paths().cafile, 'roots': ssl.create_default_context().cert_store_stats().get('x509_ca', 0)}
        report['tools'] = {}
        for tool in ('ffmpeg', 'ffprobe'):
            path = find_tool(tool)
            try:
                process = subprocess.run([path, '-version'], capture_output=True, text=True, timeout=15, env=ENV, creationflags=CREATE_FLAGS)
                report['tools'][tool] = {'ok': process.returncode == 0, 'path': path, 'version': process.stdout.splitlines()[0] if process.stdout else ''}
            except (OSError, subprocess.SubprocessError, TypeError) as exc:
                report['tools'][tool] = {'ok': False, 'error': str(exc)}
        ffmpeg_path = find_tool('ffmpeg')
        try:
            encoders = subprocess.run([ffmpeg_path, '-hide_banner', '-encoders'], capture_output=True, text=True, timeout=20, env=ENV, creationflags=CREATE_FLAGS)
            decoders = subprocess.run([ffmpeg_path, '-hide_banner', '-decoders'], capture_output=True, text=True, timeout=20, env=ENV, creationflags=CREATE_FLAGS)
            report['media_support'] = {'h264': encoders.returncode == 0 and 'libx264' in encoders.stdout,
                                       'av1': decoders.returncode == 0 and 'libdav1d' in decoders.stdout}
        except (OSError, subprocess.SubprocessError, TypeError):
            report['media_support'] = {'h264': False, 'av1': False}
        report['version'] = APP_VERSION
        report['ok'] = bool(report['yt_dlp']['ok'] and report['javascript']['ok'] and all(t['ok'] for t in report['tools'].values()) and all(report['media_support'].values()))
        payload = json.dumps(report, indent=2)
        if args.self_test_report:
            args.self_test_report.write_text(payload, encoding='utf-8')
        print(payload, flush=True)
        raise SystemExit(0 if report['ok'] else 1)
    # Hold an OS lock for the entire server lifetime; two launchers cannot corrupt queue state.
    lockfile = open(args.data_dir / 'instance.lock', 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt
            lockfile.seek(0)
            lockfile.write(b'0')
            lockfile.flush()
            lockfile.seek(0)
            msvcrt.locking(lockfile.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lockfile, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            instance = json.loads((args.data_dir / 'instance.json').read_text(encoding='utf-8'))
            url = instance['url']
            req = urllib.request.Request(url + 'api/state', headers={'X-Harbor-Token': instance['token']})
            with urllib.request.urlopen(req, timeout=3) as response:
                if response.status != 200:
                    raise ValueError('Existing instance did not respond.')
            if args.open:
                open_interface(url + '#' + instance['token'])
            print('youtube download gui is already running at ' + url)
            return
        except Exception:
            raise SystemExit('youtube download gui is already starting or running. Wait a moment and launch it again.')
    server = Server(('127.0.0.1', args.port), Handler)
    manager = Manager(args.data_dir, args.output_dir)
    server.manager, server.token = manager, secrets.token_urlsafe(32)
    from app_updates import AppUpdater
    install_dir = None
    if is_standalone():
        install_dir = Path(sys.executable).resolve().parents[2] if sys.platform == 'darwin' else bundle_dir()
    def update_ready():
        threading.Thread(target=server.shutdown, daemon=True).start()
    server.app_updater = AppUpdater(APP_VERSION, RELEASE.get('repository'),
                                    user_data_dir() if is_standalone() else manager.data_dir,
                                    install_dir=install_dir, on_ready=update_ready)
    url = f'http://127.0.0.1:{server.server_port}/'
    instance_file = args.data_dir / 'instance.json'
    instance_file.write_text(json.dumps({'url': url, 'token': server.token, 'pid': os.getpid()}), encoding='utf-8')
    if os.name != 'nt':
        instance_file.chmod(0o600)
    print('youtube download gui is ready at ' + url, flush=True)
    print('Use the launcher to open a secure session. Press Ctrl+C to stop.', flush=True)
    if args.open:
        open_interface(url + '#' + server.token)
    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        manager.shutdown()
        server.server_close()
        instance_file.unlink(missing_ok=True)
        lockfile.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        if is_standalone():
            message = 'youtube download gui could not start: ' + str(exc)
            if sys.platform == 'darwin':
                subprocess.run(['/usr/bin/osascript', '-e', 'on run argv\ndisplay dialog (item 1 of argv) buttons {"OK"} with title "youtube download gui"\nend run', message], env=ENV, capture_output=True)
            elif os.name == 'nt':
                import ctypes
                ctypes.windll.user32.MessageBoxW(None, message, APP_NAME, 0x10)
        raise
