#!/bin/bash
# youtube download gui uses the system Python only for its standard-library local server.
# Engine updates stay in youtube download gui's own .engine environment.
set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin:$PATH"
HARBOR_ROOT="$(cd "$(dirname "$0")" && pwd -P)"

report_error() {
    if [ "${HARBOR_BACKGROUND:-0}" = "1" ]; then
        /usr/bin/osascript - "$1" <<'APPLESCRIPT'
on run argv
    display dialog (item 1 of argv) with title "youtube download gui could not start" buttons {"OK"} default button "OK" with icon caution
end run
APPLESCRIPT
    else
        printf '\n%s\n\n' "$1" >&2
        printf 'Press Return to close this window. ' >&2
        read -r unused
    fi
    exit 1
}

[ -f "$HARBOR_ROOT/harbor.py" ] || report_error "Keep youtube download gui.app, Launch youtube download gui.command, harbor.py, and the static folder together in the youtube download gui folder."

shopt -s nullglob
HARBOR_CANDIDATES=()
if command -v python3 >/dev/null 2>&1; then
    HARBOR_CANDIDATES+=("$(command -v python3)")
fi
HARBOR_CANDIDATES+=(/opt/homebrew/bin/python3 /usr/local/bin/python3)
HARBOR_CANDIDATES+=(/Library/Frameworks/Python.framework/Versions/3.*/bin/python3)
HARBOR_PYTHON=""
for candidate in "${HARBOR_CANDIDATES[@]}"; do
    if [ -x "$candidate" ] && "$candidate" -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        HARBOR_PYTHON="$candidate"
        break
    fi
done
[ -n "$HARBOR_PYTHON" ] || report_error "youtube download gui requires Python 3.11 or newer. Install Python from python.org, then open youtube download gui again."

cd "$HARBOR_ROOT" || exit 1
if [ "${HARBOR_BACKGROUND:-0}" = "1" ]; then
    mkdir -p "$HARBOR_ROOT/data" || report_error "youtube download gui needs permission to write in its own folder. Move the whole youtube download gui folder to a writable location and try again."
    nohup "$HARBOR_PYTHON" "$HARBOR_ROOT/harbor.py" --open >"$HARBOR_ROOT/data/launcher.log" 2>&1 </dev/null &
    HARBOR_PID=$!
    sleep 1
    if ! kill -0 "$HARBOR_PID" 2>/dev/null; then
        # A second launch may successfully hand off to an existing instance.
        wait "$HARBOR_PID"
        HARBOR_RESULT=$?
        [ "$HARBOR_RESULT" = "0" ] || report_error "youtube download gui stopped while starting. Open data/launcher.log in the youtube download gui folder for details, or use Launch youtube download gui.command to see the error."
    fi
    exit 0
fi

printf 'Starting youtube download gui. Your browser will open automatically.\n'
printf 'Keep this window open while downloading. Press Control-C to stop youtube download gui.\n\n'
exec "$HARBOR_PYTHON" "$HARBOR_ROOT/harbor.py" --open
