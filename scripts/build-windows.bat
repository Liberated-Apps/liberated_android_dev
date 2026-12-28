@echo off
rem Build the Windows app and CLI. Must be run on Windows.
setlocal
pushd "%~dp0.."

set "PYTHON=python"
where py >nul 2>nul && set "PYTHON=py -3"

%PYTHON% -c "import sys, tkinter; sys.exit(sys.version_info < (3, 10))"
if errorlevel 1 (
    echo Python 3.10+ with Tkinter is required. Install it from python.org.
    goto fail
)

%PYTHON% -m venv build\venv-windows
if errorlevel 1 goto fail
set "PY=build\venv-windows\Scripts\python.exe"

if exist requirements-build.txt (
    "%PY%" -m pip install -r requirements-build.txt
) else (
    "%PY%" -m pip install pyinstaller
)
if errorlevel 1 goto fail

if not exist cli_entry.py (
    echo from liberated_android_dev.cli import main> cli_entry.py
    echo raise SystemExit^(main^(^)^)>> cli_entry.py
)

"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name LiberatedAndroidDev main.py
if errorlevel 1 goto fail
"%PY%" -m PyInstaller --noconfirm --clean --onefile --console --name android-dev cli_entry.py
if errorlevel 1 goto fail

echo Built dist\LiberatedAndroidDev.exe and dist\android-dev.exe
popd
pause
exit /b 0

:fail
echo BUILD FAILED.
popd
pause
exit /b 1
