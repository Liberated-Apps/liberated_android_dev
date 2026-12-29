@echo off
REM Experimental: Windows is not officially supported yet.
cd /d "%~dp0\.."
echo NOTE: Windows builds are experimental.
python -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean liberated-android-dev-gui.spec
pyinstaller --noconfirm --clean liberated-android-dev-cli.spec
echo Built files are in dist. Run on Windows to create Windows executables.
pause
