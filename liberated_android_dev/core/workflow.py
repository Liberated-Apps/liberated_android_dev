from __future__ import annotations

import hashlib

from pathlib import Path

from .git_ops import get_git_identity
from .process import DevError, WORKFLOW_REL, _reporter, run
from .sdk import _SDK_PARSER

_MARKER = "# Managed by Liberated Android Dev. checksum: "


def workflow_text() -> str:
    script = _SDK_PARSER + '''
import subprocess

found = compile_sdk(".")
if found:
    major, minor = found
    suffix = f".{minor}" if minor or major >= 37 else ""
    subprocess.run(
        ["sdkmanager", f"platforms;android-{major}{suffix}"], check=True)
else:
    print("::warning::compileSdk not detected; Gradle will resolve the SDK.")
'''
    indented = "".join(
        " " * 10 + line + "\n" if line else "\n"
        for line in script.splitlines()
    )
    body = """name: Android Cloud Build

on:
  push:
    branches:
      - 'cloud-build/**'

permissions:
  contents: read

jobs:
  build:
    name: Build Debug APK
    runs-on: ubuntu-latest
    steps:
      - name: Checkout source code
        uses: actions/checkout@v7
      - name: Set up Java
        uses: actions/setup-java@v6
        with:
          distribution: temurin
          java-version: '21'
      - name: Set up Android SDK
        uses: android-actions/setup-android@v4
      - name: Setup Gradle (with dependency caching)
        uses: gradle/actions/setup-gradle@v4
      - name: Install the project's compileSdk platform
        run: |
          python3 - <<'PY'
""" + indented + """          PY
      - name: Build Android APK
        run: |
          chmod +x gradlew
          ./gradlew --no-daemon :app:assembleDebug
      - name: Upload APK
        uses: actions/upload-artifact@v7
        with:
          name: android-debug-apk-${{ github.run_id }}
          path: app/build/outputs/apk/debug/*.apk
          if-no-files-found: error
          retention-days: 1
"""
    digest = hashlib.sha256(body.encode()).hexdigest()
    return f"{_MARKER}{digest}\n{body}"


def workflow_state(project: Path) -> str:
    """'missing', 'current', 'outdated' (ours, unedited) or 'custom'."""
    wf = project / WORKFLOW_REL
    if not wf.exists():
        return "missing"
    text = wf.read_text(encoding="utf-8", errors="replace")
    if text == workflow_text():
        return "current"
    first, _, body = text.partition("\n")
    if first == _MARKER + hashlib.sha256(body.encode()).hexdigest():
        return "outdated"
    return "custom"


def remove_old_workflow(project: Path, progress=None):
    """Remove the workflow an earlier version added (it ran on every push)."""
    if workflow_state(project) not in ("current", "outdated"):
        raise DevError("The workflow has been edited, so it was left alone.")
    path = WORKFLOW_REL.as_posix()
    if not all(get_git_identity(project)):
        raise DevError("Git author name and email are not configured.")
    run(["git", "rm", "-q", "--", path], project)
    run(["git", "commit", "-q", "-m", "Remove automatic build workflow",
         "--", path], project)
    _reporter(progress)("Removed the old workflow in its own commit. "
                        "Press Push to apply it on GitHub.")
