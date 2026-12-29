from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import threading
import urllib.request
import webbrowser

from pathlib import Path


APP_NAME = "Liberated Android Dev"
APP_ID = "liberated-android-dev"
WINDOW_CLASS = "Liberatedandroiddev"   # as Tk capitalises it
WORKFLOW_REL = Path(".github/workflows/android.yml")
STATE_DIR = Path.home() / ".config" / "liberated-android-dev"
STATE_FILE = STATE_DIR / "projects.json"
SETTINGS_FILE = STATE_DIR / "settings.json"
LOCAL_BIN = Path.home() / ".local" / "bin"
ANDROID_CLI_PAGE = "https://developer.android.com/tools/agents/android-cli"
ANDROID_CLI_INSTALLER = (
    "https://dl.google.com/android/cli/latest/linux_x86_64/install.sh"
)
DEVICE_LOGIN_URL = "https://github.com/login/device"
VISIBILITIES = ("private", "public", "internal")
PACKAGE_RE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+"
BUILD_PREFIX = "cloud-build/"
CLOUD_WORKFLOW = ".github/workflows/liberated-cloud-build.yml"
KIT_MODES = ("branch", "merge", "merge-keep")
PLAN_MINUTES = {"free": 2000, "pro": 3000, "team": 3000, "enterprise": 50000}

# Desktop launchers often omit ~/.local/bin, where the Android CLI and a
# per-user GitHub CLI live.
if str(LOCAL_BIN) not in os.environ.get("PATH", "").split(os.pathsep):
    os.environ["PATH"] = os.pathsep.join(
        filter(None, [os.environ.get("PATH", ""), str(LOCAL_BIN)])
    )


class DevError(RuntimeError):
    pass


class Cancelled(DevError):
    pass


class SignatureMismatch(DevError):
    pass


class DeviceUnauthorized(DevError):
    pass


class UsagePermission(DevError):
    pass


_active: set = set()
_active_lock = threading.Lock()
_cancel = threading.Event()


def child_env(extra=None) -> dict:
    env = dict(os.environ)
    # A PyInstaller executable changes LD_LIBRARY_PATH, which can break
    # system programs such as git, gh and java. Restore the original.
    if getattr(sys, "frozen", False):
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if original is not None:
            env["LD_LIBRARY_PATH"] = original
        else:
            env.pop("LD_LIBRARY_PATH", None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        for key, value in extra.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = str(value)
    return env


_child_env = child_env


def open_external(target: str | Path) -> bool:
    """Open a URL or folder using the desktop handler without terminal noise."""
    target_str = str(target)
    try:
        if sys.platform.startswith("win"):
            os.startfile(target_str)  # type: ignore[attr-defined]
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen(
            [opener, target_str],
            env=child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        if target_str.startswith(("http://", "https://")):
            return bool(webbrowser.open(target_str))
        return False


def run(args, cwd=None, check=True, capture=True, timeout=None, env=None):
    """Run a command safely, preserving paths containing spaces."""
    args = [str(x) for x in args]
    try:
        p = subprocess.run(
            args,
            cwd=str(cwd) if cwd else None,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL if capture else None,
            stdout=subprocess.PIPE if capture else None,
            stderr=subprocess.PIPE if capture else None,
            timeout=timeout,
            env=child_env(env),
        )
    except FileNotFoundError:
        raise DevError(f"Required command not found: {args[0]}")
    except subprocess.TimeoutExpired:
        raise DevError(f"Command timed out: {' '.join(args)}")

    if check and p.returncode:
        detail = (p.stderr or p.stdout or "").strip()
        raise DevError(
            detail or f"Command failed ({p.returncode}): {' '.join(args)}"
        )
    return p


def _kill(process):
    try:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
    except (OSError, ProcessLookupError):
        pass


def cancel_running():
    """Stop the current cancellable operation (login or build)."""
    _cancel.set()
    with _active_lock:
        running = list(_active)
    for process in running:
        _kill(process)


def reset_cancel():
    _cancel.clear()


def stream(args, cwd=None, on_line=None, timeout=3600, env=None):
    """Run a long command, reporting each output line. Cancellable."""
    args = [str(x) for x in args]
    try:
        process = subprocess.Popen(
            args,
            cwd=str(cwd) if cwd else None,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            env=child_env(env),
        )
    except FileNotFoundError:
        raise DevError(f"Required command not found: {args[0]}")

    with _active_lock:
        _active.add(process)
    timed_out = threading.Event()

    def expire():
        timed_out.set()
        _kill(process)

    timer = threading.Timer(timeout, expire)
    timer.start()
    tail = []
    try:
        for line in process.stdout:
            line = line.rstrip()
            if line:
                tail = (tail + [line])[-40:]
                if on_line:
                    on_line(line)
        code = process.wait()
    finally:
        timer.cancel()
        with _active_lock:
            _active.discard(process)
        process.stdout.close()

    if _cancel.is_set():
        raise Cancelled("Operation cancelled.")
    if timed_out.is_set():
        raise DevError(f"Command timed out: {' '.join(args)}")
    if code:
        raise DevError("\n".join(tail) or f"Command failed ({code}).")
    return "\n".join(tail)


def which(name):
    return shutil.which(name)


def _reporter(progress):
    def report(message):
        if progress:
            progress(message)
    return report


def _pause(seconds):
    if _cancel.wait(seconds):
        raise Cancelled("Stopped waiting. The build may continue on GitHub.")


def _download(url: str, target: Path):
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            with target.open("wb") as out:
                shutil.copyfileobj(response, out)
    except OSError as exc:
        raise DevError(f"Download failed ({url}): {exc}")
