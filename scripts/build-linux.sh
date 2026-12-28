
#!/usr/bin/env bash
set -Eeuo pipefail

# --------------------------------------------------
# Liberated Android Dev - Automated Linux Build
# --------------------------------------------------

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

VENV_DIR="$PROJECT_ROOT/.build-venv"
DIST_DIR="$PROJECT_ROOT/dist"

echo ""
echo "=========================================="
echo "  Liberated Android Dev - Linux Builder"
echo "=========================================="
echo ""

# 1. Check Python
if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: Python 3 is not installed."
    echo "Please install Python 3 and run this script again."
    exit 1
fi

# 2. Detect missing system dependencies
MISSING_PACKAGES=()

if ! python3 -c "import tkinter" >/dev/null 2>&1; then
    MISSING_PACKAGES+=("python3-tk")
fi

if ! python3 -c "import venv" >/dev/null 2>&1; then
    MISSING_PACKAGES+=("python3-venv")
fi

# 3. Automatically install missing dependencies
if (( ${#MISSING_PACKAGES[@]} > 0 )); then

    echo "Missing system build dependencies detected:"
    printf '  - %s\n' "${MISSING_PACKAGES[@]}"
    echo ""

    if ! command -v apt-get >/dev/null 2>&1; then
        echo "ERROR: Automatic installation is currently supported"
        echo "only on Debian/Ubuntu-based Linux distributions."
        exit 1
    fi

    echo "Preparing automatic installation..."

    sudo -v

    sudo apt-get update
    sudo apt-get install -y "${MISSING_PACKAGES[@]}"

    echo ""
    echo "System dependencies installed."
fi

# 4. Verify prerequisites
if ! python3 -c "import tkinter, venv" >/dev/null 2>&1; then
    echo "ERROR: Required Python modules are still unavailable."
    exit 1
fi

# 5. Create isolated build environment
if [[ ! -d "$VENV_DIR" ]]; then
    echo "Creating isolated build environment..."
    python3 -m venv "$VENV_DIR"
fi

PYTHON="$VENV_DIR/bin/python"
PYINSTALLER="$VENV_DIR/bin/pyinstaller"

# 6. Verify Tkinter is accessible inside build environment
if ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
    echo "Recreating build environment..."
    rm -rf "$VENV_DIR"
    python3 -m venv "$VENV_DIR"
fi

if ! "$PYTHON" -c "import tkinter" >/dev/null 2>&1; then
    echo "ERROR: Tkinter cannot be accessed inside the build environment."
    exit 1
fi

# 7. Install/update build dependencies
echo ""
echo "Preparing Python build dependencies..."

"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install -r requirements-build.txt

# 8. Build GUI executable
echo ""
echo "Building standalone GUI..."

"$PYINSTALLER" \
    --noconfirm \
    --clean \
    --name LiberatedAndroidDev \
    --windowed \
    --onefile \
    main.py

# 9. Build CLI executable
echo ""
echo "Building standalone CLI..."

"$PYINSTALLER" \
    --noconfirm \
    --clean \
    --name android-dev \
    --console \
    --onefile \
    cli_entry.py

# 10. Report results
echo ""
echo "=========================================="
echo "           BUILD SUCCESSFUL"
echo "=========================================="
echo ""
echo "GUI: $DIST_DIR/LiberatedAndroidDev"
echo "CLI: $DIST_DIR/android-dev"
echo ""
echo "Both applications are standalone executables."
echo "They do not require Python or pip on the target machine."
echo ""

