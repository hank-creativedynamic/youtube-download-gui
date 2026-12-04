# youtube download gui

A simple local interface for yt-dlp on Mac and Windows. Search YouTube, select videos or playlists, and download video or MP3 audio. The interface uses black and white controls, a sans-serif font, and color thumbnails.

## Download and open

| Platform | Download | Open after extracting |
| --- | --- | --- |
| Mac — Apple Silicon and Intel, macOS 11+ | [Mac universal app](https://github.com/hank-creativedynamic/youtube-download-gui/releases/latest/download/youtube-download-gui-macOS-universal.zip) | `youtube download gui.app` |
| Windows 10/11 — x64 | [Windows portable app](https://github.com/hank-creativedynamic/youtube-download-gui/releases/latest/download/youtube-download-gui-Windows-x64.zip) | `youtube download gui.exe` |

Python, yt-dlp, FFmpeg, FFprobe, and Deno are included. **You do not need to install Python or FFmpeg.** Extract the ZIP before opening the app. Keep the complete Windows folder together, including its `app`, `bin`, and `python` folders.

Your default browser displays the interface. Downloads run on your computer. Internet access is needed for searches, downloads, and updates.

The Mac app is locally signed but is not Apple-notarized, so macOS may block its first launch. The Windows app is unsigned and may trigger SmartScreen. Review the download before allowing it to run. Keep the app in a folder you can write to if you want to install updates from the interface.

[All releases and release notes](https://github.com/hank-creativedynamic/youtube-download-gui/releases)

## Use it

1. Enter a search and choose **Videos** or **Playlists**. Up to 10 results appear.
2. Select the results you want. Choose **Video** and a quality, or **MP3**.
3. Click **Download selected**. Selected playlists expand into individual queue items after confirmation; each playlist is limited to its first 500 entries, with truncation reported.

Playlist videos share a folder named after the playlist inside your download folder; unsupported filename characters are cleaned up.

**Paste links** also accepts direct links from sites supported by yt-dlp. **Preferences** lets you change the download folder, retry limit, and optional browser login.

Downloads can be paused, resumed, retried, or cancelled. **Details** shows the log and recovery guidance. **Clear queue** stops current downloads and removes all queue records after confirmation. Downloaded files and partial files stay on disk.

### When YouTube asks you to sign in

Opening this interface in Brave does not automatically share your Brave sign-in with the downloader. Browser login is off until you choose it.

1. Use **Open video** to check the affected video in your browser. Sign in to YouTube there and complete any verification it requests.
2. Open **Preferences**, choose the browser where you signed in under **Use a browser login**—including **Brave**—then choose **Save preferences**.
3. Choose **Test YouTube access**. If access succeeds, choose **Retry affected downloads** to resume those queue items.

If YouTube is signed in under another profile, fill in **Optional browser profile** with its folder name, such as `Default` or `Profile 1`. Leave it blank to use the most recently used profile.

The queue pauses when YouTube requires sign-in so the same problem does not keep failing later downloads. Retrying affected items keeps their existing destinations and partial files. Other failed jobs and completed downloads are retained.

On macOS, reading Brave's session may show a Keychain permission prompt. If macOS denies access to Brave's profile, allow browser-data access for **youtube download gui** in **Privacy & Security**, reopen the app, then test access again. The app reports that permission failure explicitly.

On Windows, a browser can lock its cookie database. If that error appears, display the interface in another browser before fully quitting the signed-in browser; keep the signed-in browser closed while downloading. A **DPAPI** or cookie decryption error means the downloader could not read that browser's saved session. For downloads that need sign-in, sign in to YouTube in **Firefox**, select **Firefox** in Preferences, and test access again.

If a selected browser login cannot be read, public searches, playlist listings, and downloads try public access without that login. The saved browser and profile choice stay unchanged. **Test YouTube access** still tests the selected login directly, so it can identify a login that needs attention. A public attempt can still fail when the site requires sign-in or verification. Use the error guidance in **Details** for browser or system access problems.

A valid browser session can still encounter YouTube verification or request limits; it does not guarantee access to every video. See yt-dlp's [cookie guidance](https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp) and [YouTube session guidance](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies).

### 4K UHD H.264 MP4

Choose **4K UHD · H.264 MP4** for video up to 2160p, saved as an H.264/AAC MP4. Compatible streams are kept when possible; software conversion runs when required. Lower-resolution sources are preserved without upscaling. Conversion can take longer than the download, especially for 4K video.

Other video quality options preserve source codecs. Separate video and audio streams may be merged into MKV. **MP3** extracts and converts the audio.

## App and engine updates

Open **Updates**, then **Check for updates**. App releases come from this public GitHub repository. **Install update** downloads the release for your platform, verifies its SHA256 checksum, and stages the replacement. When prompted, use **Quit to finish update** so the running app can be replaced and restarted. The app folder must be writable.

App updates preserve your settings, queue, and downloaded files. Those records live outside the standalone app folder:

| Data | Location |
| --- | --- |
| Mac settings, queue, and local tool updates | `~/Library/Application Support/youtube download gui/` |
| Windows settings, queue, and local tool updates | `%LOCALAPPDATA%\youtube download gui\` |
| Default downloads | Your `Downloads/youtube download gui` folder |

Changing the destination affects new jobs. Retrying a job keeps its original folder so partial files can be resumed.

**App health** separately checks dependencies and can update the download engine or Deno runtime. These tool updates are stored in the app's user-data folder and do not install global packages. Closing the browser tab leaves the downloader running; use **Quit** to stop the app.

## Reliability and validation

The app keeps its queue across launches, preserves partial downloads, retries temporary errors with bounded attempts, and checks completed outputs. Removed or private content, site changes, login requirements, network failures, and storage errors can still prevent a download. Logs explain failures and suggest a next step.

Earlier standalone Mac builds were exercised on Apple Silicon and through Intel execution under Rosetta. The Windows portable package has been assembled and inspected on macOS; its graphical executable has not yet been run on Windows. The test workflow checks Python logic on both operating systems, which is separate from testing the complete packaged app. See release notes and workflow results for the checks completed for a particular release.

## Run the source

These steps are for developers. The standalone downloads above include their runtimes.

Source use requires Python 3.11+, FFmpeg and FFprobe on `PATH`, and a supported JavaScript runtime for full YouTube support: Deno 2.3+ or Node.js 22+. The FFmpeg build must include the `libx264` encoder for the H.264 MP4 option.

```sh
git clone https://github.com/hank-creativedynamic/youtube-download-gui.git
cd youtube-download-gui
python3 -m venv .venv
.venv/bin/python -m pip install "yt-dlp[default,curl-cffi]"
.venv/bin/python harbor.py --open
```

On Windows, create the environment with `py -3 -m venv .venv`, then use `.\.venv\Scripts\python.exe` in place of `.venv/bin/python`.

The local server and regression tests use Python's standard library. The source launchers (`.command` and `.bat`) use an installed Python; they are different from the self-contained release apps. Source mode keeps its queue in `data/` and its default downloads in `downloads/` beside the source files.

### Checks

Run from the repository root using your Python environment:

```sh
python -m unittest discover -s tests -v
node --check static/app.js
```

The regression suite uses local fixtures and mocked external downloads. It does not require downloading a real video. GitHub Actions runs the suite with Python 3.11 and 3.13 on macOS and Windows, plus the JavaScript syntax check. It does not build or publish the release apps.

## Packaging and third-party components

See [packaging/README.md](packaging/README.md) for standalone build inputs and commands. Bundled components retain their own licenses; notices, corresponding media-tool sources, and build details are described in [packaging/THIRD_PARTY_NOTICES.txt](packaging/THIRD_PARTY_NOTICES.txt).
