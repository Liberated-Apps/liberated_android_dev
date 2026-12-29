from __future__ import annotations

import json
import os
import tempfile
import threading
import time

from pathlib import Path

from .process import DevError, SETTINGS_FILE, STATE_DIR, STATE_FILE

_storage_lock = threading.Lock()


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _settings() -> dict:
    with _storage_lock:
        return _read_json(SETTINGS_FILE)


def preference(key: str, default=None):
    return _settings().get(key, default)


def set_preference(key: str, value):
    with _storage_lock:
        data = _read_json(SETTINGS_FILE)
        data[key] = value
        _write_json(SETTINGS_FILE, data)


def clear_sdk_path():
    """Return to automatic SDK detection."""
    with _storage_lock:
        data = _read_json(SETTINGS_FILE)
        if data.pop("sdk_path", None) is not None:
            _write_json(SETTINGS_FILE, data)


def set_projects_folder(path: str) -> str:
    if path.strip():
        folder = Path(path.strip()).expanduser().resolve()
        if not folder.is_dir():
            raise DevError(f"Projects folder does not exist: {folder}")
        path = str(folder)
    set_preference("projects_folder", path.strip())
    return path.strip()


def _pending(project: Path, add=None, remove=None) -> list[str]:
    with _storage_lock:
        data = _read_json(SETTINGS_FILE)
        everything = data.setdefault("pending", {})
        branches = list(everything.get(str(project), []))
        if add:
            branches = [*branches, add]
        if remove:
            branches = [b for b in branches if b != remove]
        if add or remove:
            everything[str(project)] = branches
            _write_json(SETTINGS_FILE, data)
        return branches


def _load_state() -> dict:
    with _storage_lock:
        return _read_json(STATE_FILE)


def project_settings(path: Path) -> dict:
    return _load_state().get(str(path.resolve()), {})


def save_project(path: Path, **extra):
    resolved = str(path.resolve())
    with _storage_lock:
        data = _read_json(STATE_FILE)
        entry = data.get(resolved, {})
        entry.update(name=path.name, last_opened=int(time.time()), **extra)
        data[resolved] = entry
        _write_json(STATE_FILE, data)


def recent_projects(limit: int = 10) -> list[dict]:
    """Return recently opened Android projects that still exist on disk."""
    items = []
    for raw_path, entry in _load_state().items():
        if not isinstance(entry, dict):
            continue
        p = Path(raw_path)
        if not p.is_dir():
            continue
        items.append({
            "path": raw_path,
            "name": entry.get("name") or p.name,
            "last_opened": int(entry.get("last_opened") or 0),
        })
    items.sort(key=lambda x: x["last_opened"], reverse=True)
    return items[:limit]
