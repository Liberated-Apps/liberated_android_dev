#!/usr/bin/env bash
# Build the macOS app and CLI. Must be run on a Mac.
set -euo pipefail
cd "$(dirname "$0")/.."

[ "$(uname -s)" = "Darwin" ] || { echo "Run this script on macOS."; exit 1; }
python3 -c 'import sys, tkinter; sys.exit(sys.version_info < (3, 10))' || {
  echo "Python 3.10+ with Tkinter is required (python.org installer, or"
  echo "Homebrew: brew install python python-tk)."
  exit 1
}

# A private environment: Homebrew's Python refuses system-wide pip installs.
python3 -m venv build/venv-macos
PY=build/venv-macos/bin/python
if [ -f requirements-build.txt ]; then
  "$PY" -m pip install -r requirements-build.txt
else
  "$PY" -m pip install pyinstaller
fi

[ -f cli_entry.py ] || printf '%s\n' \
  'from liberated_android_dev.cli import main' \
  'raise SystemExit(main())' > cli_entry.py

# No --onefile for the windowed app: macOS .app bundles do not support it well.
"$PY" -m PyInstaller --noconfirm --clean --windowed \
  --name LiberatedAndroidDev main.py
"$PY" -m PyInstaller --noconfirm --clean --onefile --console \
  --name android-dev cli_entry.py

echo "Built dist/LiberatedAndroidDev.app and dist/android-dev"
