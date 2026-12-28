#!/usr/bin/env bash
set -euo pipefail
python3 -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean --name LiberatedAndroidDev --windowed --onefile main.py
pyinstaller --noconfirm --clean --name android-dev --console --onefile cli_entry.py
echo "Built files are in dist/. Run on macOS to create macOS executables."
