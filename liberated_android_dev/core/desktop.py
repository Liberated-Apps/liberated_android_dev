from __future__ import annotations

import base64
import os
import re
import sys

from pathlib import Path
from typing import Optional

from .process import APP_ID, APP_NAME, DevError, WINDOW_CLASS, run, which

ICON_PNG_BASE64 = (
    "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"
)


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME")
                or Path.home() / ".local" / "share")


def _gui_command() -> Optional[list]:
    if getattr(sys, "frozen", False):
        program = Path(sys.executable).resolve()
        if program.name.startswith("liberated-android-dev-cli"):   # called from the CLI
            for candidate in ("Liberated-Android-Dev-Linux", "liberated-android-dev-gui"):
                sibling = program.with_name(candidate)
                if sibling.exists():
                    return [sibling]
            return None
        return [program] if program.exists() else None
    script = Path(__file__).resolve().parent.parent.parent / "main.py"
    return [Path(sys.executable), script] if script.exists() else None


def _exec_argument(value) -> str:
    """Quote one Exec= argument according to the desktop entry rules."""
    text = re.sub(r'(["`$\\])', r"\\\1", str(value)).replace("%", "%%")
    return f'"{text}"'.replace("\\", "\\\\")


def _desktop_files() -> tuple[Path, Path, str]:
    data = _data_home()
    entry = data / "applications" / f"{APP_ID}.desktop"
    icon = data / "icons/hicolor/128x128/apps" / f"{APP_ID}.png"
    command = _gui_command() or []
    text = "\n".join([
        "[Desktop Entry]", "Type=Application", f"Name={APP_NAME}",
        "Comment=Create, build and test Android apps",
        "Exec=" + " ".join(map(_exec_argument, command)),
        f"Icon={icon}", "Terminal=false", "Categories=Development;",
        f"StartupWMClass={WINDOW_CLASS}", "",
    ])
    return entry, icon, text


def desktop_state() -> str:
    """'unsupported', 'missing', 'outdated' or 'current'."""
    if not sys.platform.startswith("linux") or not _gui_command():
        return "unsupported"
    entry, icon, text = _desktop_files()
    if entry.exists():
        current = entry.read_text(errors="ignore") == text and icon.exists()
        return "current" if current else "outdated"
    # The user may already have made their own launcher for this program.
    program = str(_gui_command()[-1])
    for folder in (entry.parent, Path("/usr/share/applications")):
        for other in folder.glob("*.desktop"):
            if re.search(rf"(?m)^Exec=.*{re.escape(program)}",
                         other.read_text(errors="ignore")):
                return "current"
    return "missing"


def install_desktop_entry() -> Path:
    """Add the application, with its icon, to this user's menu."""
    if desktop_state() == "unsupported":
        raise DevError("A menu entry can only be added on Linux, for the "
                       "built application or a source folder with main.py.")
    entry, icon, text = _desktop_files()
    for folder in (entry.parent, icon.parent):
        folder.mkdir(parents=True, exist_ok=True)
    icon.write_bytes(base64.b64decode(ICON_PNG_BASE64))
    entry.write_text(text, encoding="utf-8")
    entry.chmod(0o755)
    if which("update-desktop-database"):
        run(["update-desktop-database", entry.parent], check=False, timeout=30)
    return entry
