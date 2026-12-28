#!/usr/bin/env bash
# Quiet check: prints nothing when everything passes.
set -euo pipefail
cd "$(dirname "$0")/.."
fail() { echo "CHECK FAILED: $1"; exit 1; }

python3 -m py_compile liberated_android_dev/*.py main.py >/tmp/ladev-check.log 2>&1 \
  || { tail -n 40 /tmp/ladev-check.log; fail "syntax"; }

python3 - >/tmp/ladev-check.log 2>&1 <<'PY' || { tail -n 40 /tmp/ladev-check.log; fail "imports"; }
import importlib
for name in ("core", "cli", "gui"):
    importlib.import_module(f"liberated_android_dev.{name}")
PY

python3 -m liberated_android_dev --help >/tmp/ladev-check.log 2>&1 \
  || { tail -n 40 /tmp/ladev-check.log; fail "CLI help"; }
