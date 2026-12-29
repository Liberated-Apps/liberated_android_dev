#!/usr/bin/env bash
# Experimental: macOS is not officially supported yet.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "NOTE: macOS builds are experimental."
python3 -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean LiberatedAndroidDev.spec
pyinstaller --noconfirm --clean android-dev.spec
echo "Built files are in dist/. Run on macOS to create macOS executables."
