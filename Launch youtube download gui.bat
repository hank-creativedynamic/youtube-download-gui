@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0harbor.py" (
    echo Keep this launcher, harbor.py, and the static folder together in the youtube download gui folder.
    pause
    exit /b 1
)

set "HARBOR_PYTHON="
py -3 -c "import sys; raise SystemExit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 set "HARBOR_PYTHON=py -3"
if defined HARBOR_PYTHON goto start
python -c "import sys; raise SystemExit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 set "HARBOR_PYTHON=python"
if defined HARBOR_PYTHON goto start
python3 -c "import sys; raise SystemExit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 set "HARBOR_PYTHON=python3"
if defined HARBOR_PYTHON goto start

echo youtube download gui requires Python 3.11 or newer.
echo Install Python from python.org with the Python launcher enabled, then open youtube download gui again.
pause
exit /b 1

:start
echo Starting youtube download gui. Your browser will open automatically.
echo Keep this window open while downloading. Press Control-C to stop youtube download gui.
echo.
%HARBOR_PYTHON% "%~dp0harbor.py" --open
set "HARBOR_RESULT=%ERRORLEVEL%"
if not "%HARBOR_RESULT%"=="0" pause
exit /b %HARBOR_RESULT%
