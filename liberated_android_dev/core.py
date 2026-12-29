from __future__ import annotations

import base64
import calendar
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

from pathlib import Path
from typing import Optional


APP_NAME = "Liberated Android Dev"
WORKFLOW_REL = Path(".github/workflows/android.yml")
STATE_DIR = Path.home() / ".config" / "liberated-android-dev"
STATE_FILE = STATE_DIR / "projects.json"
LOCAL_BIN = Path.home() / ".local" / "bin"
ANDROID_CLI_PAGE = "https://developer.android.com/tools/agents/android-cli"
ANDROID_CLI_INSTALLER = (
    "https://dl.google.com/android/cli/latest/linux_x86_64/install.sh"
)
DEVICE_LOGIN_URL = "https://github.com/login/device"
VISIBILITIES = ("private", "public", "internal")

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


# ---------------------------------------------------------------------------
# Process handling
# ---------------------------------------------------------------------------

_active: set = set()
_cancel = threading.Event()


def _child_env(extra=None) -> dict:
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
            env=_child_env(env),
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
    for process in list(_active):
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
            env=_child_env(env),
        )
    except FileNotFoundError:
        raise DevError(f"Required command not found: {args[0]}")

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


# ---------------------------------------------------------------------------
# compileSdk detection (the same source is embedded in the cloud workflow)
# ---------------------------------------------------------------------------

_SDK_PARSER = r'''import re
from pathlib import Path


def compile_sdk(root):
    """Return (major, minor) from the Gradle configuration, or None."""
    root = Path(root)

    def read(name):
        path = root / name
        if not path.is_file():
            return ""
        text = path.read_text(errors="ignore")
        return re.sub(
            r'("(?:\\.|[^"\\\n])*")|/\*[\s\S]*?\*/|//[^\n]*',
            lambda m: m.group(1) or "",
            text,
        )

    text = read("app/build.gradle.kts") or read("app/build.gradle")
    m = re.search(
        r"\bcompileSdk\b[^\n{]*(?:\{[^}]*?)?\brelease\s*\(\s*(\d+)\s*\)"
        r"(?:\s*\{[^}]*?minorApiLevel\s*=?\s*(\d+))?",
        text,
    )
    if m:
        return int(m.group(1)), int(m.group(2) or 0)
    m = re.search(r"\bcompileSdk(?:Version)?\b\s*[=(]?\s*(\d+)(?:\.(\d+))?", text)
    if m:
        return int(m.group(1)), int(m.group(2) or 0)
    m = re.search(r"\bcompileSdk[\s\S]{0,120}?libs\.versions\.([\w.]+?)\.get\(", text)
    if m:
        catalog = read("gradle/libs.versions.toml")
        for key, value in re.findall(r'(?m)^\s*([\w.-]+)\s*=\s*"(\d+)"', catalog):
            if re.sub(r"[-_]", ".", key) == re.sub(r"[-_]", ".", m.group(1)):
                return int(value), 0
    m = re.search(
        r"\bcompileSdk(?:Version)?\b\s*[=(]?\s*(?:rootProject\.ext\.|project\.)?"
        r"([A-Za-z_]\w*)", text)
    if m:
        for name in ("gradle.properties", "build.gradle", "build.gradle.kts"):
            found = re.search(
                rf"\b{m.group(1)}\b\s*=\s*[\"']?(\d+)", read(name))
            if found:
                return int(found.group(1)), 0
    return None
'''

_parser_namespace: dict = {}
exec(_SDK_PARSER, _parser_namespace)


def _project_compile_sdk(project: Path) -> Optional[int]:
    found = _parser_namespace["compile_sdk"](project)
    return found[0] if found else None


# ---------------------------------------------------------------------------
# Android environment detection and new-project creation
# ---------------------------------------------------------------------------

_PACKAGE_LINE = re.compile(
    r"^\s*([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)(?:\s|$)"
)


def _sdk_section_packages(output: str, section_name: str) -> set[str]:
    """Extract package IDs from an Android CLI SDK-list section."""
    match = re.search(
        rf"(?ms)^{re.escape(section_name)}\s*\n(.*?)(?=^[^\s].*packages:\s*$|\Z)",
        output,
    )
    return _all_packages(match.group(1)) if match else set()


def _all_packages(output: str) -> set[str]:
    return {
        m.group(1)
        for m in map(_PACKAGE_LINE.match, output.splitlines())
        if m
    }


def _android_sdk_from_info(output: str) -> Optional[Path]:
    match = re.search(r"(?m)^\s*sdk:\s*(.+?)\s*$", output)
    if match:
        return Path(match.group(1).strip().strip("\"'")).expanduser()
    return None


def _installed_on_disk(sdk: Optional[Path]) -> set[str]:
    found = set()
    if not sdk or not sdk.is_dir():
        return found
    for folder, marker in (("platforms", "android.jar"), ("build-tools", "aapt")):
        for child in (sdk / folder).glob("*"):
            if (child / marker).exists() or (child / "package.xml").exists():
                found.add(f"{folder}/{child.name}")
    if (sdk / "platform-tools" / "adb").exists():
        found.add("platform-tools")
    return found


def _java_major(java) -> Optional[int]:
    try:
        result = run([java, "-version"], check=False, timeout=30)
    except (DevError, OSError):
        return None
    text = (result.stderr or "") + (result.stdout or "")
    m = re.search(r'version\s+"?(\d+)', text, re.IGNORECASE)
    return int(m.group(1)) if m else None


def find_jdk() -> tuple[Optional[Path], Optional[int]]:
    """Find a JDK (java and javac), preferring one that is version 17+."""
    homes = []
    if os.environ.get("JAVA_HOME"):
        homes.append(Path(os.environ["JAVA_HOME"]))
    javac = which("javac")
    if javac:
        homes.append(Path(javac).resolve().parent.parent)
    homes += sorted(Path("/usr/lib/jvm").glob("*"), reverse=True)

    fallback = (None, None)
    for home in homes:
        if (home / "bin/java").exists() and (home / "bin/javac").exists():
            major = _java_major(home / "bin/java")
            if major and major >= 17:
                return home, major
            if major and not fallback[0]:
                fallback = (home, major)
    return fallback


def _version_key(value: str):
    main, _, suffix = value.partition("-")
    numbers = tuple(int(x) for x in re.findall(r"\d+", main))
    pre = re.findall(r"\d+", suffix)
    return numbers, 0 if suffix else 1, int(pre[0]) if pre else 0


def _platform_key(package: str):
    m = re.search(r"android-(\d+)(?:\.(\d+))?$", package)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (-1, -1)


SETTINGS_FILE = STATE_DIR / "settings.json"


def _settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def set_sdk_path(path: str | Path) -> Path:
    """Remember the Android SDK folder chosen by the user."""
    path = Path(path).expanduser().resolve()
    if not any((path / name).is_dir() for name in
               ("platforms", "build-tools", "platform-tools", "cmdline-tools")):
        raise DevError(
            f"{path} does not look like an Android SDK folder. Choose the "
            "folder that contains 'platforms' or 'build-tools'.")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data = _settings()
    data["sdk_path"] = str(path)
    SETTINGS_FILE.write_text(json.dumps(data, indent=2))
    return path


def _sdk_candidates(info_path: Optional[Path]):
    """Places where an SDK may be configured, most authoritative first."""
    if info_path:
        yield info_path
    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(key):
            yield Path(os.environ[key]).expanduser()
    # Desktop launchers do not load shell start-up files, so read them.
    pattern = (r"(?m)^\s*(?:(?:export\s+)?ANDROID_(?:HOME|SDK_ROOT)=|--sdk=)"
               r"(.+?)\s*$")
    for name in (".androidrc", ".bashrc", ".profile", ".bash_profile", ".zshrc"):
        try:
            text = (Path.home() / name).read_text(errors="ignore")
        except OSError:
            continue
        for value in re.findall(pattern, text):
            value = value.strip("\"'").replace("${HOME}", str(Path.home()))
            yield Path(value.replace("$HOME", str(Path.home()))).expanduser()
    for project in _load_state():
        found = _local_properties_sdk(Path(project))
        if found:
            yield found
    yield Path.home() / "Android" / "Sdk"


def _local_properties_sdk(project: Path) -> Optional[Path]:
    try:
        text = (project / "local.properties").read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(r"(?m)^sdk\.dir=(.*)$", text)
    if not m:
        return None
    return Path(re.sub(r"\\(.)", r"\1", m.group(1).strip()))


def _sdk_score(path: Path) -> int:
    return sum(p.startswith(("platforms/", "build-tools/"))
               for p in _installed_on_disk(path))


def find_sdk() -> Optional[Path]:
    """The user's chosen SDK, else the known SDK with the most installed."""
    saved = _settings().get("sdk_path")
    if saved and Path(saved).is_dir():
        return Path(saved)
    info_path = None
    if which("android"):
        r = run(["android", "info"], check=False, timeout=120)
        info_path = _android_sdk_from_info(r.stdout or "")
    found = [p for p in _sdk_candidates(info_path) if p.is_dir()]
    return max(found, key=_sdk_score) if found else info_path


def _android(sdk: Optional[Path], *args) -> list:
    """An Android CLI command aimed at the SDK this application uses."""
    return ["android", *([f"--sdk={sdk}"] if sdk else []), *args]


def _android_cli_state():
    """Return (info text, sdk path, installed, available, error)."""
    info = run(["android", "info"], check=False, timeout=120)
    sdk_path = find_sdk()

    listed = run(_android(sdk_path, "sdk", "list"), check=False, timeout=300)
    output = listed.stdout or ""
    error = ""
    if listed.returncode:
        error = (listed.stderr or output).strip()
        output = ""
    if "packages:" in output:
        installed = _sdk_section_packages(output, "Installed packages:")
        available = _sdk_section_packages(output, "Available packages:")
    else:
        installed, available = _all_packages(output), set()

    everything = run(
        _android(sdk_path, "sdk", "list", "--all"), check=False, timeout=300
    )
    if not everything.returncode:
        available |= _all_packages(everything.stdout or "")
    return info.stdout or "", sdk_path, installed, available - installed, error


def check_android_environment() -> dict:
    """
    Check the tools needed to generate an Android project.

    GitHub CLI and ADB are deliberately not required here:
    they are only needed for other Liberated Android Dev features.
    Failed checks may carry a "fix" describing an installable remedy.
    """
    checks = []
    sdk_path = None
    installed: set = set()
    available: set = set()
    android_info = ""
    list_error = ""

    def add(name, ok, detail, required=True, fix=None):
        checks.append({
            "name": name,
            "ok": bool(ok),
            "detail": str(detail),
            "required": bool(required),
            "fix": None if ok else fix,
        })

    android = which("android")
    add(
        "Android CLI",
        android,
        android or "Not found. Google's Android CLI is needed.",
        fix={"type": "android_cli"},
    )

    jdk, java_version = find_jdk()
    java = which("java")
    if not java_version and java:
        java_version = _java_major(java)
    jdk_fix = {"type": "apt", "package": "openjdk-21-jdk"}
    add(
        "Java runtime",
        java_version and java_version >= 17,
        f"Java {java_version} detected." if java_version
        else "Java was not found. Java 17 or newer is required.",
        fix=jdk_fix,
        required=False,
    )
    add(
        "Java compiler (JDK)",
        jdk and java_version and java_version >= 17,
        f"{jdk}" if jdk else "No JDK with javac was found.",
        fix=jdk_fix,
        required=False,
    )

    if android:
        android_info, sdk_path, installed, available, list_error = (
            _android_cli_state()
        )

    sdk_path = sdk_path or find_sdk()
    # Only what really exists in the selected folder counts as installed.
    if sdk_path and sdk_path.is_dir():
        installed = {p for p in installed
                     if not p.startswith(("platforms/", "build-tools/"))}
    installed |= _installed_on_disk(sdk_path)
    available -= installed

    add(
        "Android SDK location",
        sdk_path and sdk_path.is_dir(),
        sdk_path if sdk_path and sdk_path.is_dir()
        else "The SDK folder could not be detected or does not exist yet.",
        required=False,
    )
    add(
        "Android project templates",
        "build/templates" in installed,
        "Installed." if "build/templates" in installed
        else (f"Could not list SDK packages: {list_error}" if list_error
              else "The build/templates package is missing."),
        fix={"type": "sdk", "package": "build/templates"} if android else None,
        required=False,
    )

    for label, prefix, ordering in (
        ("Android platform packages", "platforms/android-", _platform_key),
        ("Android build-tools packages", "build-tools/",
         lambda p: _version_key(p.split("/", 1)[1])),
    ):
        have = sorted((p for p in installed if p.startswith(prefix)), key=ordering)
        stable = [
            p for p in available
            if p.startswith(prefix) and "rc" not in p
            and (prefix == "build-tools/" or _platform_key(p)[0] >= 0)
        ]
        add(
            label,
            have,
            ", ".join(have) if have else "None installed.",
            required=False,
            fix={"type": "sdk", "package": max(stable, key=ordering)}
            if stable else None,
        )

    git = which("git")
    add(
        "Git",
        git,
        git or "Needed later for version control and GitHub.",
        required=False,
        fix={"type": "apt", "package": "git"},
    )

    return {
        "ready": all(c["ok"] for c in checks if c["required"]),
        "checks": checks,
        "sdk_path": str(sdk_path) if sdk_path else None,
        "installed_packages": sorted(installed),
        "available_packages": sorted(available),
        "java_version": java_version,
        "android_info": android_info,
        "sdk_output": list_error,
    }


def install_sdk_package(package: str, progress=None):
    if not which("android"):
        raise DevError("The Android CLI is required to install SDK packages.")
    _reporter(progress)(f"Installing Android package: {package}")
    stream(_android(find_sdk(), "sdk", "install", package), on_line=progress, timeout=1800)


def install_system_package(package: str, progress=None):
    """Install an OS package; Linux shows its own administrator prompt."""
    if not which("pkexec") or not which("apt-get"):
        raise DevError(
            f"Automatic installation is not available on this system. "
            f"Install '{package}' with your software manager, then retry."
        )
    candidates = [package]
    if package == "openjdk-21-jdk":
        candidates.append("openjdk-17-jdk")
    report = _reporter(progress)
    last = None
    for index, name in enumerate(candidates):
        try:
            report(f"Installing {name} (approve the password prompt)…")
            stream(["pkexec", "apt-get", "install", "-y", name],
                   on_line=progress, timeout=1800)
            return
        except Cancelled:
            raise
        except DevError as exc:
            last = exc
            if index == 0 and "locate package" in str(exc):
                stream(["pkexec", "apt-get", "update"], on_line=progress)
    raise DevError(f"Installation failed:\n{last}")


def _download(url: str, target: Path):
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            with target.open("wb") as out:
                shutil.copyfileobj(response, out)
    except OSError as exc:
        raise DevError(f"Download failed ({url}): {exc}")


def install_android_cli(progress=None):
    """Run Google's official installer (with the user's consent in the GUI)."""
    if not which("pkexec"):
        raise DevError(f"Install the Android CLI from {ANDROID_CLI_PAGE}")
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "install.sh"
        _reporter(progress)("Downloading Google's Android CLI installer…")
        _download(ANDROID_CLI_INSTALLER, script)
        stream(["pkexec", "bash", script], on_line=progress, timeout=1800)


def missing_local_components(project: Path) -> list[str]:
    """SDK packages a local build of this project lacks. Installs nothing."""
    installed = _installed_on_disk(android_sdk(project))
    found = _parser_namespace["compile_sdk"](project)
    missing = []
    if found:
        major, minor = found
        if not any(p.startswith("platforms/") and _platform_key(p) == found
                   for p in installed):
            suffix = f".{minor}" if minor or major >= 37 else ""
            missing.append(f"platforms/android-{major}{suffix}")
    return missing


_ACTIVITY_COMPOSE = """package {package}

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier

class MainActivity : ComponentActivity() {{
    override fun onCreate(savedInstanceState: Bundle?) {{
        super.onCreate(savedInstanceState)
        setContent {{
            MaterialTheme {{
                Surface(modifier = Modifier.fillMaxSize()) {{
                    Box(contentAlignment = Alignment.Center) {{
                        Text("Hello Android")
                    }}
                }}
            }}
        }}
    }}
}}
"""

_ACTIVITY_PLAIN = """package {package}

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.TextView

class MainActivity : Activity() {{
    override fun onCreate(savedInstanceState: Bundle?) {{
        super.onCreate(savedInstanceState)
        setContentView(TextView(this).apply {{
            text = "Hello Android"
            textSize = 24f
            gravity = Gravity.CENTER
        }})
    }}
}}
"""


def ensure_hello_android(project: Path) -> bool:
    """
    Make a freshly generated app show "Hello Android". Only for new projects:
    this replaces MainActivity.kt unless it already contains that text.
    """
    found = sorted((project / "app/src/main").rglob("MainActivity.kt"))
    if not found:
        return False
    source = found[0].read_text(errors="ignore")
    if "Hello Android" in source:
        return True
    package = re.search(r"(?m)^package\s+([\w.]+)", source)
    if not package:
        return False
    gradle = "".join(
        (project / name).read_text(errors="ignore")
        for name in ("app/build.gradle.kts", "app/build.gradle")
        if (project / name).exists())
    compose = "compose" in gradle and "material3" in gradle
    template = _ACTIVITY_COMPOSE if compose else _ACTIVITY_PLAIN
    found[0].write_text(template.format(package=package.group(1)),
                        encoding="utf-8")
    return True


def create_android_project(
    name: str,
    application_id: str,
    min_sdk: int,
    destination: str | Path,
    progress=None,
) -> dict:
    """Generate and validate a new Android app using Google's Android CLI."""
    name = name.strip()
    application_id = application_id.strip()
    destination = Path(destination).expanduser().resolve()

    if not name:
        raise DevError("App name cannot be empty.")
    if not re.fullmatch(
        r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+",
        application_id,
    ):
        raise DevError(
            "Invalid application ID. Use a package name such as "
            "com.example.myapp."
        )
    try:
        min_sdk = int(min_sdk)
    except (TypeError, ValueError):
        raise DevError("Minimum SDK must be a whole number.")
    if min_sdk < 23 or min_sdk > 100:
        raise DevError("Minimum SDK must be between 23 and 100.")

    if not which("android"):
        raise DevError("Google's Android CLI is needed to create a project.")

    if destination.exists():
        if not destination.is_dir():
            raise DevError("The destination exists but is not a folder.")
        if any(destination.iterdir()):
            raise DevError(
                f"The destination folder is not empty:\n{destination}\n\n"
                "Choose an empty or new folder. Existing files will not "
                "be overwritten."
            )
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)

    report = _reporter(progress)
    report("Generating Android project from the empty-activity template…")
    sdk = find_sdk()

    def create(id_option, sdk_option):
        run(
            _android(
                sdk, "create", "empty-activity",
                "--name", name,
                id_option, application_id,
                "--namespace", application_id,
                sdk_option, str(min_sdk),
                "--output", destination,
            ),
            timeout=1800,
            env=_build_env(None),
        )

    try:
        create("--application-id", "--min-sdk")
    except DevError as exc:
        # Some Android CLI releases spell these options in camelCase.
        if "unknown option" not in str(exc).lower():
            raise
        create("--applicationId", "--minSdk")

    report("Checking the generated Android project…")
    try:
        detect_project(destination)
    except DevError as exc:
        raise DevError(
            f"The Android CLI created files, but project validation failed "
            f"at {destination}:\n{exc}"
        )

    hello = ensure_hello_android(destination)
    if hello:
        report("The start screen shows 'Hello Android'.")
    if ensure_signing_config(destination):
        report("Configured automatic keystore signing (debug & release) and versionCode.")
    missing = missing_local_components(destination)
    warnings = [
        f"{', '.join(missing)} is not installed. This only matters for local "
        "builds; GitHub Actions builds do not need it."
    ] if missing else []
    if not hello:
        warnings.append("MainActivity.kt was not found, so 'Hello Android' "
                        "was not added.")

    details = detect_project(destination)
    save_project(destination)
    report("New Android app is ready.")

    return {
        "path": str(destination),
        "name": details["name"],
        "application_id": application_id,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Project detection and Git
# ---------------------------------------------------------------------------

def detect_project_files(p: Path):
    """Raise unless the folder looks like an Android project root."""
    if not p.is_dir():
        raise DevError(f"Folder does not exist: {p}")
    wrapper = p / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if not wrapper.exists():
        raise DevError(
            "No Gradle wrapper found in this folder. "
            "Select the Android project root."
        )
    if not any((p / x).exists() for x in
               ("settings.gradle.kts", "settings.gradle")):
        raise DevError("No settings.gradle or settings.gradle.kts found.")
    if not any((p / x).exists() for x in
               ("app/build.gradle.kts", "app/build.gradle")):
        raise DevError(
            "No app module found at app/build.gradle(.kts). "
            "This version expects a conventional :app module."
        )


def detect_project(path: str | Path) -> dict:
    p = Path(path).expanduser().resolve()
    detect_project_files(p)

    remote = branch = ""
    if (p / ".git").exists() and which("git"):
        r = run(["git", "remote", "get-url", "origin"], p, check=False)
        remote = r.stdout.strip() if r.returncode == 0 else ""
        branch = run(
            ["git", "branch", "--show-current"], p, check=False
        ).stdout.strip()

    return {
        "path": str(p),
        "name": p.name,
        "remote": remote,
        "branch": branch,
        "git": (p / ".git").exists(),
    }


_IGNORE = [
    "**/build/", ".gradle/", "local.properties", ".idea/",
    "*.jks", "*.keystore", "keystore.properties", ".env",
    ".github/workflows/*.bak*",
]


def ensure_gitignore(project: Path):
    f = project / ".gitignore"
    lines = f.read_text(errors="ignore").splitlines() if f.exists() else []
    missing = [item for item in _IGNORE if item not in lines]
    if missing:
        f.write_text("\n".join(lines + missing).rstrip() + "\n")


def _require_git():
    if not which("git"):
        raise DevError("Git is not installed.")


def _enclosing_repository(project: Path) -> Optional[Path]:
    if (project / ".git").exists():
        return None
    r = run(["git", "rev-parse", "--show-toplevel"], project, check=False)
    return Path(r.stdout.strip()) if r.returncode == 0 else None


def init_git(project: Path):
    _require_git()
    if not (project / ".git").exists():
        parent = _enclosing_repository(project)
        if parent:
            raise DevError(
                f"This folder is inside another Git repository ({parent}). "
                "Move the project to its own folder first."
            )
        if run(["git", "init", "-b", "main"], project, check=False).returncode:
            run(["git", "init"], project)
            run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], project)
    ensure_gitignore(project)


def has_commits(project: Path) -> bool:
    return (project / ".git").exists() and run(
        ["git", "rev-parse", "--verify", "-q", "HEAD"], project, check=False
    ).returncode == 0


def changed_files(project: Path) -> list[str]:
    """Paths with uncommitted or untracked changes."""
    if not (project / ".git").exists():
        return []
    out = run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"], project
    ).stdout.split("\0")
    paths, index = [], 0
    while index < len(out):
        entry = out[index]
        if entry:
            paths.append(entry[3:])
            if entry[0] in "RC":
                index += 1
        index += 1
    return paths


def files_for_first_commit(project: Path) -> list[str]:
    """Preview the initial commit without touching the project."""
    _require_git()
    excludes = [f"--exclude={x}" for x in _IGNORE]
    with tempfile.TemporaryDirectory() as folder:
        run(["git", "init", "-q", folder])
        git_dir = (project / ".git") if (project / ".git").exists() \
            else Path(folder) / ".git"
        return run(
            ["git", f"--git-dir={git_dir}", f"--work-tree={project}",
             "ls-files", "--cached", "--others", "--exclude-standard",
             *excludes],
            project,
        ).stdout.splitlines()


def get_git_identity(project: Optional[Path] = None) -> tuple[str, str]:
    _require_git()
    cwd = project if project and project.is_dir() else None
    return tuple(
        run(["git", "config", "--get", key], cwd, check=False).stdout.strip()
        for key in ("user.name", "user.email")
    )


def github_identity() -> tuple[str, str]:
    data = json.loads(_gh(None, "api", "user").stdout)
    login = data["login"]
    return (data.get("name") or login,
            f"{data['id']}+{login}@users.noreply.github.com")


def set_git_identity(project: Path, name: str, email: str):
    """Fill in only the missing values, in this project's configuration."""
    init_git(project)
    current = get_git_identity(project)
    for key, old, new in zip(("user.name", "user.email"), current, (name, email)):
        if not old:
            run(["git", "config", "--local", key, new], project)


def create_initial_commit(project: Path, message="Initial commit"):
    init_git(project)
    if has_commits(project):
        raise DevError("This repository already has commits.")
    return git_commit(project, message)


def git_status(project: Path):
    if not (project / ".git").exists():
        return "Not a Git repository."
    return run(["git", "status", "--short", "--branch"], project).stdout.strip()


def git_commit(project: Path, message: str, all_changes=True):
    if not message.strip():
        raise DevError("Commit message cannot be empty.")
    _require_git()
    if not (project / ".git").exists():
        raise DevError("Initialise Git first.")
    if not all(get_git_identity(project)):
        raise DevError("Git author name and email are not configured.")
    if not changed_files(project):
        raise DevError("There are no changes to commit.")
    if all_changes:
        run(["git", "add", "-A"], project)
    run(["git", "commit", "-m", message], project)
    return run(["git", "rev-parse", "HEAD"], project).stdout.strip()


def _current_branch(project: Path) -> str:
    return run(["git", "branch", "--show-current"], project).stdout.strip()


def _branch_exists(project: Path, name: str) -> bool:
    return run(
        ["git", "show-ref", "--verify", "-q", f"refs/heads/{name}"],
        project, check=False,
    ).returncode == 0


def _git_net(project: Path, *args, check=True):
    """Git network command, using GitHub CLI's login for github.com HTTPS."""
    helper = []
    if which("gh"):
        key = "credential.https://github.com.helper"
        helper = ["-c", f"{key}=", "-c", f"{key}=!gh auth git-credential"]
    return run(["git", *helper, *args], project, check=check, timeout=600)


def start_branch(project: Path, name: str):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name)
        or run(["git", "check-ref-format", "--branch", name],
               check=False).returncode
    ):
        raise DevError("Invalid branch name.")
    if not has_commits(project):
        raise DevError("Create the initial commit before creating a branch.")
    if changed_files(project):
        raise DevError("Commit or stash your changes before creating a branch.")
    if _branch_exists(project, name):
        raise DevError(f"Branch '{name}' already exists.")

    previous = _current_branch(project)
    run(["git", "switch", "main"], project)
    if run(["git", "remote", "get-url", "origin"],
           project, check=False).returncode == 0:
        pulled = _git_net(
            project, "pull", "--ff-only", "origin", "main", check=False)
        if pulled.returncode and "diverg" in pulled.stderr.lower():
            run(["git", "switch", previous], project)
            raise DevError(
                "Local main and GitHub main have diverged; no branch was "
                "created.\n" + pulled.stderr.strip()
            )
    run(["git", "switch", "-c", name], project)
    return name


# ---------------------------------------------------------------------------
# GitHub Actions workflow
# ---------------------------------------------------------------------------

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


def configure_cloud(project: Path, replace_custom=True):
    """Write the workflow; a custom file is always backed up before changes."""
    wf = project / WORKFLOW_REL
    state = workflow_state(project)
    if state == "current" or (state == "custom" and not replace_custom):
        return wf
    wf.parent.mkdir(parents=True, exist_ok=True)

    if state == "custom":
        content = wf.read_bytes()
        backups = list(wf.parent.glob(wf.name + ".bak*"))
        if not any(b.read_bytes() == content for b in backups):
            backup = wf.with_name(wf.name + ".bak")
            number = 1
            while backup.exists():
                backup = wf.with_name(f"{wf.name}.bak{number}")
                number += 1
            shutil.copy2(wf, backup)

    wf.write_text(workflow_text(), encoding="utf-8")
    return wf


# ---------------------------------------------------------------------------
# GitHub CLI: installation, authentication, publishing
# ---------------------------------------------------------------------------

def _gh(project: Optional[Path], *args, check=True):
    if not which("gh"):
        raise DevError("GitHub CLI (gh) is not installed. Use 'Sign in to "
                       "GitHub' to install it and sign in.")
    return run(["gh", *args], project, check=check, timeout=600,
               env={"GH_PROMPT_DISABLED": "1", "GH_HOST": "github.com"})


def install_gh(progress=None) -> str:
    """Install the official GitHub CLI release for this user (no root)."""
    report = _reporter(progress)
    machine = os.uname().machine
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine)
    if not arch:
        raise DevError(f"No automatic GitHub CLI install for {machine}.")
    with tempfile.TemporaryDirectory() as folder:
        folder = Path(folder)
        report("Finding the latest GitHub CLI release…")
        _download("https://api.github.com/repos/cli/cli/releases/latest",
                  folder / "release.json")
        release = json.loads((folder / "release.json").read_text())
        assets = {a["name"]: a["browser_download_url"]
                  for a in release["assets"]}
        version = release["tag_name"].lstrip("v")
        name = f"gh_{version}_linux_{arch}.tar.gz"
        sums = f"gh_{version}_checksums.txt"
        if name not in assets or sums not in assets:
            raise DevError("The expected GitHub CLI download was not found.")
        report(f"Downloading GitHub CLI {version}…")
        _download(assets[name], folder / name)
        _download(assets[sums], folder / sums)
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        if f"{digest}  {name}" not in (folder / sums).read_text():
            raise DevError("GitHub CLI checksum verification failed.")
        with tarfile.open(folder / name) as archive:
            member = archive.getmember(f"gh_{version}_linux_{arch}/bin/gh")
            LOCAL_BIN.mkdir(parents=True, exist_ok=True)
            partial = LOCAL_BIN / "gh.part"
            with archive.extractfile(member) as source, partial.open("wb") as out:
                shutil.copyfileobj(source, out)
        partial.chmod(0o755)
        partial.replace(LOCAL_BIN / "gh")
    return str(LOCAL_BIN / "gh")


def github_status() -> dict:
    status = {"installed": bool(which("gh")), "authenticated": False,
              "login": "", "workflow_scope": None, "orgs": [], "error": ""}
    if not status["installed"]:
        return status
    r = _gh(None, "api", "-i", "user", check=False)
    if r.returncode:
        status["error"] = (r.stderr or r.stdout).strip()
        return status
    headers, _, body = r.stdout.replace("\r\n", "\n").partition("\n\n")
    try:
        status["login"] = json.loads(body)["login"]
    except (ValueError, KeyError):
        status["error"] = "Unexpected response from GitHub."
        return status
    status["authenticated"] = True
    scopes = re.search(r"(?im)^x-oauth-scopes:[ \t]*(.*)$", headers)
    if scopes and scopes.group(1).strip():
        status["workflow_scope"] = "workflow" in scopes.group(1)
    orgs = _gh(None, "api", "user/orgs", "--jq", ".[].login", check=False)
    if not orgs.returncode:
        status["orgs"] = orgs.stdout.split()
    return status


def github_login(on_code, refresh=False, progress=None, scope="workflow"):
    """
    GitHub CLI's browser/device flow. on_code(code, url) receives the one-time
    code. The 'workflow' permission is requested because GitHub requires it
    to push files under .github/workflows.
    """
    if not which("gh"):
        raise DevError("GitHub CLI is not installed.")
    if refresh:
        args = ["gh", "auth", "refresh", "-h", "github.com", "-s", scope]
    else:
        args = ["gh", "auth", "login", "--hostname", "github.com",
                "--git-protocol", "https", "--web", "-s", "workflow"]

    def line(text):
        found = re.search(r"\b([0-9A-F]{4}-[0-9A-F]{4})\b", text)
        if found:
            on_code(found.group(1), DEVICE_LOGIN_URL)
        elif progress:
            progress(text)

    stream(args, on_line=line, timeout=960)


def validate_repository(owner: str, repo: str, visibility: str):
    owner, repo = owner.strip(), repo.strip()
    if repo.endswith(".git"):
        repo = repo[:-4]
    visibility = visibility.strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner):
        raise DevError("Enter a valid GitHub username or organisation.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo) or repo in (".", ".."):
        raise DevError("Repository names may use letters, numbers, . _ and -")
    if visibility not in VISIBILITIES:
        raise DevError("Choose private, public or internal visibility.")
    return owner, repo, visibility


def parse_github_remote(url: str) -> Optional[str]:
    m = re.match(
        r"(?:https://(?:[^/@]+@)?github\.com/|git@github\.com:|"
        r"ssh://git@github\.com/)([^/]+)/([^/]+?)(?:\.git)?/?$",
        url.strip(),
    )
    return f"{m.group(1)}/{m.group(2)}" if m else None


def check_repository(full_name: str) -> Optional[dict]:
    """Return repository details, or None only if GitHub says it is absent."""
    r = _gh(None, "repo", "view", full_name, "--json",
            "nameWithOwner,url,visibility,isEmpty,viewerPermission", check=False)
    if r.returncode == 0:
        return json.loads(r.stdout)
    if "Could not resolve to a Repository" in r.stderr:
        return None
    raise DevError(f"Could not check {full_name}:\n{r.stderr.strip()}")


def publish_plan(project: Path, owner: str, repo: str, visibility: str) -> dict:
    """Inspect local and GitHub state. Changes nothing in the project files."""
    owner, repo, visibility = validate_repository(owner, repo, visibility)
    detect_project(project)
    _require_git()
    status = github_status()
    if not status["authenticated"]:
        raise DevError(status["error"] or "Sign in to GitHub first.")

    full_name = f"{owner}/{repo}"
    blockers, warnings, actions = [], [], []
    is_git = (project / ".git").exists()
    commits = has_commits(project)
    origin, source = "", "main"

    if not is_git:
        parent = _enclosing_repository(project)
        if parent:
            blockers.append(f"The project is inside another repository: {parent}")
        actions.append("Initialise a local Git repository (branch main)")
    else:
        origin = run(["git", "remote", "get-url", "origin"],
                     project, check=False).stdout.strip()
        if (project / ".git/MERGE_HEAD").exists():
            blockers.append("A merge is in progress. Finish or abort it first.")

    workflow = workflow_state(project)
    setup, other = [], []
    if commits:
        managed = {".gitignore"}
        for path in changed_files(project):
            (setup if path in managed else other).append(path)
        if other:
            blockers.append(
                "Uncommitted changes must be reviewed and committed (use "
                "'Commit changes') or stashed before publishing:\n  "
                + "\n  ".join(other[:20])
            )
        current = _current_branch(project)
        if _branch_exists(project, "main"):
            if current != "main":
                actions.append("Switch to the main branch")
        else:
            source = "master" if _branch_exists(project, "master") else current
            if source:
                actions.append(f"Rename branch '{source}' to 'main'")
            else:
                blockers.append("The repository is in a detached HEAD state.")
        if run(["git", "ls-files", "local.properties"], project).stdout.strip():
            warnings.append("local.properties is tracked by Git and will be "
                            "published. It normally should not be.")

    account = _gh(None, "api", f"users/{owner}", "--jq", ".type", check=False)
    if account.returncode:
        blockers.append(f"GitHub account '{owner}' was not found or is not "
                        "accessible.")
    elif visibility == "internal" and account.stdout.strip() != "Organization":
        blockers.append("Internal visibility is only available for eligible "
                        "organisations.")

    remote = check_repository(full_name)
    if remote:
        if remote.get("viewerPermission") not in ("ADMIN", "MAINTAIN", "WRITE"):
            blockers.append("You do not have permission to push to this "
                            "repository.")
        if remote.get("visibility", "").lower() != visibility:
            warnings.append(
                f"The repository already exists and stays "
                f"{remote.get('visibility', '').lower()}.")
        if not remote.get("isEmpty"):
            url = f"https://github.com/{full_name}.git"
            refs = _git_net(project, "ls-remote", "--heads", url).stdout \
                if is_git else ""
            compatible = False
            if commits and "refs/heads/main" in refs and source:
                _git_net(project, "fetch", "--no-tags", url, "main")
                compatible = run(
                    ["git", "merge-base", "--is-ancestor", "FETCH_HEAD", source],
                    project, check=False).returncode == 0
            if not compatible:
                blockers.append(
                    "The GitHub repository already contains history that is "
                    "not part of this project. Nothing will be overwritten; "
                    "choose another repository name.")
        actions.append(f"Connect to the existing repository {full_name}")
    else:
        actions.append(f"Create the {visibility} repository {full_name}")

    other_remote = bool(origin) and (
        (parse_github_remote(origin) or "").lower() != full_name.lower())
    if other_remote:
        actions.append("Replace the 'origin' remote (the old URL is kept as "
                       "'previous-origin')")
    elif not origin:
        actions.append("Add the 'origin' remote")

    preview = []
    if not commits and not blockers:
        preview = files_for_first_commit(project)
        actions.append(f"Create the initial commit ({len(preview)} existing "
                       "files, plus .gitignore)")
    elif commits:
        actions.append("If needed, commit only the updated .gitignore")
    actions.append("Push main to GitHub")

    secrets = [p for p in preview if re.search(
        r"(?i)(secret|token|credential|\.pem$|\.p12$)", p)]
    if secrets:
        warnings.append("Check these possibly sensitive files: "
                        + ", ".join(secrets[:10]))

    return {
        "full_name": full_name, "owner": owner, "repo": repo,
        "visibility": visibility, "account": status["login"],
        "exists": bool(remote), "origin": origin,
        "needs_replace_remote": other_remote,
        "has_commits": commits, "source_branch": source,
        "setup_changes": setup, "workflow_state": workflow,
        "workflow_scope": status["workflow_scope"],
        "needs_identity": not all(get_git_identity(project)),
        "files_preview": preview, "actions": actions,
        "warnings": warnings, "blockers": blockers,
    }


def publish_project(
    project: Path, owner: str, repo: str, visibility: str, *,
    connect_existing=False, replace_remote=False, confirm_commit=False,
    replace_workflow=False, progress=None, template="",
) -> dict:
    """Publish safely. Every risky step requires an explicit consent flag."""
    report = _reporter(progress)
    report("Checking local and GitHub state…")
    plan = publish_plan(project, owner, repo, visibility)
    full_name = plan["full_name"]

    if plan["blockers"]:
        raise DevError("\n\n".join(plan["blockers"]))
    if plan["workflow_scope"] is False:
        raise DevError("Your GitHub login lacks the 'workflow' permission. "
                       "Press 'Sign in to GitHub' to grant it, then retry.")
    if plan["exists"] and not connect_existing:
        raise DevError(f"{full_name} already exists; confirm connecting to it.")
    if plan["needs_replace_remote"] and not replace_remote:
        raise DevError("Replacing the existing 'origin' needs your consent.")
    if not confirm_commit:
        raise DevError("Publishing needs your consent to create commits.")
    if plan["needs_identity"]:
        raise DevError("Git author name and email are not configured.")

    with tempfile.TemporaryDirectory() as folder:
        # Download first, so a failure leaves the project untouched.
        kit = None
        if template:
            report(f"Downloading {template}…")
            kit = _fetch_template(template, Path(folder))

        commits = plan["has_commits"]
        if not commits:
            init_git(project)
        else:
            source = plan["source_branch"]
            if source != "main":
                run(["git", "branch", "-m", source, "main"], project)
            if _current_branch(project) != "main":
                run(["git", "switch", "main"], project)
            ensure_gitignore(project)

        added = []
        if kit:
            added, skipped = _apply_template(project, kit)
            report(f"Added {len(added)} agent kit file(s).")
            if skipped:
                report("Kept your own / left out: " + ", ".join(skipped))

        if not commits:
            # HEAD may be unborn on another branch name in an empty repo.
            run(["git", "symbolic-ref", "HEAD", "refs/heads/main"], project)
            report("Creating the initial commit…")
            git_commit(project, "Initial commit")
        else:
            _commit_files(project, [".gitignore", *added],
                          "Add agent kit" if added else "Update .gitignore",
                          report)

    if not plan["exists"]:
        report(f"Creating {full_name} on GitHub…")
        _gh(None, "repo", "create", full_name, f"--{plan['visibility']}")

    url = f"https://github.com/{full_name}.git"
    if not plan["origin"]:
        run(["git", "remote", "add", "origin", url], project)
    elif plan["needs_replace_remote"]:
        if run(["git", "remote", "get-url", "previous-origin"],
               project, check=False).returncode:
            run(["git", "remote", "add", "previous-origin", plan["origin"]],
                project)
        else:
            report(f"Previous origin was: {plan['origin']}")
        run(["git", "remote", "set-url", "origin", url], project)

    report("Pushing main to GitHub…")
    _git_net(project, "push", "-u", "origin", "main")

    web = f"https://github.com/{full_name}"
    save_project(project, github={
        "owner": plan["owner"], "repo": plan["repo"],
        "visibility": plan["visibility"]})
    return {"url": web, "full_name": full_name}


# ---------------------------------------------------------------------------
# Builds, installation and merging
# ---------------------------------------------------------------------------

def android_sdk(project: Optional[Path]) -> Optional[Path]:
    local = _local_properties_sdk(project) if project else None
    if local and local.is_dir() and _sdk_score(local):
        return local
    return find_sdk() or local


def _sync_local_properties(project: Path, progress=None):
    """local.properties overrides ANDROID_HOME; repair it if it is useless."""
    local, sdk = _local_properties_sdk(project), android_sdk(project)
    if local and sdk and local != sdk:
        f = project / "local.properties"
        value = str(sdk).replace("\\", "\\\\").replace(":", "\\:")
        lines = [x for x in f.read_text(errors="ignore").splitlines()
                 if not x.startswith("sdk.dir=")]
        f.write_text("\n".join(lines + [f"sdk.dir={value}"]) + "\n")
        _reporter(progress)(f"local.properties now points to {sdk}")


def _build_env(project: Optional[Path]) -> dict:
    env = {}
    sdk = android_sdk(project)
    if sdk:
        env["ANDROID_HOME"] = str(sdk)
        env["ANDROID_SDK_ROOT"] = str(sdk)
    jdk, major = find_jdk()
    if jdk and major >= 17:
        env["JAVA_HOME"] = str(jdk)
    return env


def _wrapper(project: Path) -> Path:
    wrapper = project / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if os.name != "nt":
        wrapper.chmod(wrapper.stat().st_mode | 0o111)
    return wrapper


def stop_gradle(project: Path, progress=None):
    """'gradlew --stop': stops the Gradle daemons of this Gradle version."""
    result = run([_wrapper(project), "--stop"], project, check=False,
                 timeout=120, env=_build_env(project))
    _reporter(progress)((result.stdout or result.stderr).strip()
                        or "Gradle daemons stopped.")


_SIGNING_HEADER = """\
val keystoreProps = Properties().apply {
    val configuredPath = providers.gradleProperty("keystorePropertiesFile").orNull
        ?.takeIf { it.isNotBlank() }
        ?: System.getenv("ANDROID_KEYSTORE_PROPERTIES")?.takeIf { it.isNotBlank() }
    val candidates = listOfNotNull(
        rootProject.file("keystore.properties"),
        configuredPath?.let { file(it) }
    )
    candidates.firstOrNull { it.isFile }?.inputStream()?.use { load(it) }
}

fun signingProp(propKey: String, envKey: String): String? =
    keystoreProps.getProperty(propKey)?.takeIf { it.isNotBlank() }
        ?: System.getenv(envKey)?.takeIf { it.isNotBlank() }

val releaseStorePath = signingProp("storeFile", "ANDROID_KEYSTORE_PATH")
    ?: "${System.getProperty("user.home")}/release.keystore"
val releaseStoreFile = file(releaseStorePath)
val releaseStorePassword = signingProp("storePassword", "ANDROID_KEYSTORE_PASSWORD")
val releaseKeyAlias = signingProp("keyAlias", "ANDROID_KEY_ALIAS")
val releaseKeyPassword = signingProp("keyPassword", "ANDROID_KEY_PASSWORD")
val hasReleaseSigning = releaseStoreFile.exists() &&
    !releaseStorePassword.isNullOrBlank() &&
    !releaseKeyAlias.isNullOrBlank() &&
    !releaseKeyPassword.isNullOrBlank()

// Automatically increases every 10 seconds without manual edits or git history.
val autoVersionCode = (System.currentTimeMillis() / 10_000L).toInt()
"""

_SIGNING_CONFIG_BLOCK = """\
    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                storeFile = releaseStoreFile
                storePassword = releaseStorePassword
                keyAlias = releaseKeyAlias
                keyPassword = releaseKeyPassword
            }
        }
    }
"""


def ensure_signing_config(project: Path) -> bool:
    """
    Add shared keystore signing (for both debug and release builds, including
    Android Studio's Run button) and automatic versionCode to app/build.gradle.kts.
    Leaves files alone if signing is already configured or unsupported.
    """
    gradle = project / "app/build.gradle.kts"
    if not gradle.is_file():
        return False
    text = gradle.read_text(encoding="utf-8")
    if "hasReleaseSigning" in text or "signingConfigs" in text:
        return False
    if "android {" not in text or "buildTypes {" not in text:
        return False

    if "import java.util.Properties" not in text:
        text = "import java.util.Properties\n\n" + text

    text = re.sub(
        r"\nandroid\s*\{",
        "\n" + _SIGNING_HEADER + "\nandroid {",
        text,
        count=1,
    )
    text = re.sub(
        r"\bversionCode\s*=\s*\d+",
        "versionCode = autoVersionCode",
        text,
        count=1,
    )
    text = re.sub(
        r"(?m)^(\s*)buildTypes\s*\{",
        _SIGNING_CONFIG_BLOCK + "\n\\1buildTypes {",
        text,
        count=1,
    )
    if re.search(r"(?m)^\s*debug\s*\{", text):
        text = re.sub(
            r"(?m)^(\s*debug\s*\{)",
            "\\1\n            if (hasReleaseSigning) {\n"
            "                signingConfig = signingConfigs.getByName(\"release\")\n"
            "            }",
            text,
            count=1,
        )
    else:
        text = re.sub(
            r"(?m)^(\s*buildTypes\s*\{)",
            "\\1\n        debug {\n"
            "            if (hasReleaseSigning) {\n"
            "                signingConfig = signingConfigs.getByName(\"release\")\n"
            "            }\n        }",
            text,
            count=1,
        )
    text = re.sub(
        r"(?m)^(\s*release\s*\{)",
        "\\1\n            if (hasReleaseSigning) {\n"
        "                signingConfig = signingConfigs.getByName(\"release\")\n"
        "            }",
        text,
        count=1,
    )
    gradle.write_text(text, encoding="utf-8")
    return True


def _read_properties(path: Path) -> dict[str, str]:
    props: dict[str, str] = {}
    if not path.is_file():
        return props
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        props[key.strip()] = val.strip()
    return props


def read_signing_config(project: Path) -> Optional[dict]:
    """
    Read release signing credentials from:
      1. project/keystore.properties
      2. ANDROID_KEYSTORE_PROPERTIES environment variable
      3. keystorePropertiesFile in ~/.gradle/gradle.properties
      4. ANDROID_KEYSTORE_* environment variables
    Returns None if incomplete.
    """
    candidates: list[tuple[Path, str]] = [
        (project / "keystore.properties", "keystore.properties"),
    ]
    env_props = os.environ.get("ANDROID_KEYSTORE_PROPERTIES", "").strip()
    if env_props:
        candidates.append(
            (Path(env_props).expanduser(), "ANDROID_KEYSTORE_PROPERTIES")
        )
    gradle_user_props = _read_properties(Path.home() / ".gradle/gradle.properties")
    gradle_ks = gradle_user_props.get("keystorePropertiesFile", "").strip()
    if gradle_ks:
        candidates.append(
            (Path(gradle_ks).expanduser(), "~/.gradle/gradle.properties")
        )

    props: dict[str, str] = {}
    source = "environment"
    props_dir = project
    for candidate, label in candidates:
        if candidate.is_file():
            props = _read_properties(candidate)
            source = label
            props_dir = candidate.parent
            break

    def pick(prop_key: str, env_key: str) -> str:
        val = props.get(prop_key, "").strip()
        return val if val else os.environ.get(env_key, "").strip()

    store_raw = pick("storeFile", "ANDROID_KEYSTORE_PATH")
    if not store_raw:
        default_store = Path.home() / "release.keystore"
        if default_store.is_file():
            store_raw = str(default_store)
    store_password = pick("storePassword", "ANDROID_KEYSTORE_PASSWORD")
    key_alias = pick("keyAlias", "ANDROID_KEY_ALIAS")
    key_password = pick("keyPassword", "ANDROID_KEY_PASSWORD")
    if not (store_raw and store_password and key_alias and key_password):
        return None

    store_file = Path(store_raw).expanduser()
    if not store_file.is_absolute():
        store_file = (props_dir / store_file).resolve()
    if not store_file.is_file():
        return None

    return {
        "store_file": store_file,
        "store_password": store_password,
        "key_alias": key_alias,
        "key_password": key_password,
        "source": source,
    }


def latest_apk(project: Path) -> Optional[Path]:
    """Return the built APK to install/show, preferring release when present."""
    release_apk = project / "app/build/outputs/apk/release/app-release.apk"
    debug_apk = project / "app/build/outputs/apk/debug/app-debug.apk"
    if read_signing_config(project) and release_apk.exists():
        return release_apk
    candidates = [p for p in (release_apk, debug_apk) if p.exists()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def local_build(project: Path, progress=None, keep_minutes: int = 0):
    """
    Build here. Uses :app:assembleRelease when a release keystore is configured
    (keystore.properties, ~/keystore.properties, or ANDROID_KEYSTORE_* env
    vars), else assembleDebug. If an older project produces an unsigned release
    APK, it is signed automatically with the configured release keystore.
    keep_minutes=0 stops Gradle straight afterwards; otherwise its daemon stays
    for faster rebuilds and expires when idle that long.
    """
    _sync_local_properties(project, progress)
    signing = read_signing_config(project)
    task = ":app:assembleRelease" if signing else ":app:assembleDebug"
    apk = project / (
        "app/build/outputs/apk/release/app-release.apk" if signing
        else "app/build/outputs/apk/debug/app-debug.apk"
    )
    if signing:
        _reporter(progress)(
            f"Release keystore found ({signing['source']}, alias "
            f"'{signing['key_alias']}'); building signed release APK."
        )
    # Kotlin compiles inside Gradle, so no separate daemon lingers.
    args = [_wrapper(project), "--console=plain",
            "-Pkotlin.compiler.execution.strategy=in-process"]
    if keep_minutes > 0:
        args += ["--daemon",
                 f"-Dorg.gradle.daemon.idletimeout={keep_minutes * 60000}"]
    else:
        args += ["--no-daemon"]
    args.append(task)
    env = _build_env(project)
    try:
        if progress:
            stream(args, project, on_line=progress, env=env)
        else:
            run(args, project, capture=False, env=env)
    finally:
        if keep_minutes <= 0:
            stop_gradle(project, progress)

    if signing and not apk.exists():
        unsigned = apk.parent / "app-release-unsigned.apk"
        if unsigned.exists():
            shutil.copy2(unsigned, apk)
            signed_with = resign_with_local_key(apk, project, signing)
            if signed_with:
                _reporter(progress)(f"Signed with {signed_with}.")
    if not apk.exists():
        raise DevError("Gradle completed but the expected APK was not found.")
    return apk


def _runs(project, branch, sha, fields):
    r = _gh(project, "run", "list", "--workflow", "android.yml",
            "--branch", branch, "--commit", sha, "--limit", "20",
            "--json", fields, check=False)
    if r.returncode:
        return []
    try:
        return [x for x in json.loads(r.stdout or "[]")
                if x.get("headSha") == sha]
    except (ValueError, TypeError, AttributeError):
        return []


def _pause(seconds):
    if _cancel.wait(seconds):
        raise Cancelled("Stopped waiting. The build may continue on GitHub.")


BUILD_PREFIX = "cloud-build/"
CLOUD_WORKFLOW = ".github/workflows/liberated-cloud-build.yml"


def _snapshot_commit(project: Path) -> str:
    """
    A parentless commit of the current files, made through a temporary index.
    The user's branches, index, history and working files are not touched.
    """
    with tempfile.TemporaryDirectory() as folder:
        env = {
            "GIT_INDEX_FILE": str(Path(folder) / "index"),
            "GIT_AUTHOR_NAME": APP_NAME, "GIT_COMMITTER_NAME": APP_NAME,
            "GIT_AUTHOR_EMAIL": "cloud-build@localhost",
            "GIT_COMMITTER_EMAIL": "cloud-build@localhost",
        }

        def git(*args):
            return run(["git", *args], project, env=env).stdout.strip()

        if has_commits(project):
            git("read-tree", "HEAD")
        secrets = [f":(exclude,glob)**/{x}" for x in
                   ("*.jks", "*.keystore", "keystore.properties", ".env",
                    "local.properties")]
        git("add", "-A", "--", ".", *secrets)
        # Only the build workflow may run for this snapshot.
        git("rm", "-r", "-f", "-q", "--cached", "--ignore-unmatch",
            ".github/workflows", "local.properties")
        source = Path(folder) / "workflow.yml"
        source.write_text(workflow_text(), encoding="utf-8")
        blob = git("hash-object", "-w", source)
        git("update-index", "--add", "--cacheinfo",
            f"100644,{blob},{CLOUD_WORKFLOW}")
        tree = git("write-tree")
        return git("commit-tree", tree, "-m", "Temporary cloud build")


def _pending(project: Path, add=None, remove=None) -> list[str]:
    data = _settings()
    everything = data.setdefault("pending", {})
    branches = everything.get(str(project), [])
    if add:
        branches = [*branches, add]
    if remove:
        branches = [b for b in branches if b != remove]
    if add or remove:
        everything[str(project)] = branches
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(data, indent=2))
    return branches


def _runs_on(project, repo, branch):
    r = _gh(project, "run", "list", "-R", repo, "--branch", branch,
            "--limit", "10", "--json", "databaseId,status,url", check=False)
    if r.returncode:
        return None
    return json.loads(r.stdout or "[]")


def _remove_cloud_build(project: Path, repo: str, branch: str, report) -> bool:
    """Delete the run (with its logs and APK) and the temporary branch."""
    clean = True
    runs = _runs_on(project, repo, branch)
    if runs is None:
        clean = False
    for item in runs or []:
        api = f"repos/{repo}/actions/runs/{item['databaseId']}"
        if item.get("status") != "completed":
            _gh(project, "api", "-X", "POST", f"{api}/cancel", check=False)
        # A run can only be deleted once it has finished.
        for _ in range(30):
            if not _gh(project, "api", "-X", "DELETE", api,
                       check=False).returncode:
                break
            time.sleep(2)
        else:
            clean = False
    gone = _git_net(project, "push", "origin", "--delete", branch, check=False)
    if gone.returncode and "remote ref does not exist" not in gone.stderr:
        clean = False
    if clean:
        _pending(project, remove=branch)
        report("Temporary branch, run, logs and artifact removed from GitHub.")
    else:
        report(f"WARNING: clean-up of {branch} was incomplete. It will be "
               f"retried next time; or check https://github.com/{repo}/actions")
    return clean


def _failure_summary(log: str) -> str:
    lines = [re.sub(r"^.*?\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", x)
             for x in log.splitlines()]
    for index, line in enumerate(lines):
        if "What went wrong" in line:
            picked = []
            for item in lines[index + 1:]:
                if "* Try:" in item:
                    break
                if item.strip():
                    picked.append(item)
            return "\n".join(picked[:12])
    return "\n".join(lines[-15:])


def resign_with_local_key(
    apk: Path, project: Path, signing: Optional[dict] = None
) -> Optional[str]:
    """
    Re-sign a cloud-built APK with the project's release keystore when
    configured (keystore.properties or ANDROID_KEYSTORE_* env vars), else with
    this computer's debug keystore. Returns a description of the key used, or
    None when build-tools or JDK are missing.
    """
    sdk = android_sdk(project)
    jdk, _ = find_jdk()
    if not sdk or not jdk:
        return None
    tools = sorted((sdk / "build-tools").glob("*/apksigner"),
                   key=lambda p: _version_key(p.parent.name))
    if not tools:
        return None
    env = {"JAVA_HOME": str(jdk),
           "PATH": f"{jdk / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"}
    if signing:
        env["_LAD_KS_PASS"] = signing["store_password"]
        env["_LAD_KEY_PASS"] = signing["key_password"]
        run([tools[-1], "sign", "--ks", signing["store_file"],
             "--ks-pass", "env:_LAD_KS_PASS",
             "--key-pass", "env:_LAD_KEY_PASS",
             "--ks-key-alias", signing["key_alias"],
             apk], env=env, timeout=300)
        return (f"your release keystore ({signing['source']}, alias "
                f"'{signing['key_alias']}')")

    store = Path.home() / ".android" / "debug.keystore"
    if not store.exists():
        store.parent.mkdir(parents=True, exist_ok=True)
        run([jdk / "bin/keytool", "-genkeypair", "-keystore", store,
             "-storepass", "android", "-keypass", "android",
             "-alias", "androiddebugkey", "-keyalg", "RSA", "-keysize", "2048",
             "-validity", "10000", "-dname", "CN=Android Debug,O=Android,C=US"],
            env=env)
    run([tools[-1], "sign", "--ks", store, "--ks-pass", "pass:android",
         "--key-pass", "pass:android", "--ks-key-alias", "androiddebugkey",
         apk], env=env, timeout=300)
    return "this computer's debug key"


def cloud_build(project: Path, progress=None):
    """
    Build the current files (committed or not) on GitHub Actions, download the
    APK, then delete everything the build created on GitHub.
    """
    report = _reporter(progress)
    detect_project(project)
    if not (project / ".git").exists():
        raise DevError("Publish the project to GitHub first.")
    origin = run(["git", "remote", "get-url", "origin"], project, check=False)
    repo = parse_github_remote(origin.stdout)
    if not repo:
        raise DevError("No GitHub repository is connected. Publish the "
                       "project to GitHub first.")
    status = github_status()
    if not status["authenticated"]:
        raise DevError("Sign in to GitHub first.")
    if status["workflow_scope"] is False:
        raise DevError("Your GitHub login lacks the 'workflow' permission. "
                       "Use 'Grant permission' in the GitHub panel.")

    for old in _pending(project):
        report(f"Cleaning up an earlier cloud build ({old})…")
        _remove_cloud_build(project, repo, old, report)

    report("Taking a snapshot of your current files…")
    sha = _snapshot_commit(project)
    branch = f"{BUILD_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-{sha[:7]}"
    signing = read_signing_config(project)
    dest = project / (
        "app/build/outputs/apk/release" if signing
        else "app/build/outputs/apk/debug"
    )

    _pending(project, add=branch)
    try:
        report("Uploading the snapshot to a temporary branch…")
        _git_net(project, "push", "origin", f"{sha}:refs/heads/{branch}")

        runs = []
        for _ in range(45):
            runs = _runs_on(project, repo, branch)
            if runs:
                break
            _pause(2)
        if not runs:
            raise DevError("No build started. Check that GitHub Actions is "
                           "enabled for this repository.")
        run_id = str(runs[0]["databaseId"])

        report("Building in the cloud (usually a few minutes)…")
        last, failures = "", 0
        deadline = time.time() + 3600
        while True:
            r = _gh(project, "run", "view", run_id, "-R", repo, "--json",
                    "status,conclusion,jobs", check=False)
            if r.returncode:
                failures += 1
                if failures > 10:
                    raise DevError(f"Lost contact with GitHub:\n{r.stderr}")
            else:
                failures = 0
                data = json.loads(r.stdout)
                current = ", ".join(
                    s["name"] for j in data.get("jobs", [])
                    for s in j.get("steps", [])
                    if s.get("status") == "in_progress") or data["status"]
                if current != last:
                    report(current)
                    last = current
                if data["status"] == "completed":
                    break
            if time.time() > deadline:
                raise DevError("The cloud build took longer than an hour.")
            _pause(5)

        _report_cloud_cost(project, repo, run_id, report)

        if data.get("conclusion") != "success":
            log = _gh(project, "run", "view", run_id, "-R", repo,
                      "--log-failed", check=False).stdout
            saved = project / "app/build/cloud-build.log"
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_text(log, encoding="utf-8")
            raise DevError(f"The build failed:\n{_failure_summary(log)}\n\n"
                           f"Full log: {saved}")

        report("Downloading the APK…")
        dest.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as temp:
            _gh(project, "run", "download", run_id, "-R", repo, "--dir", temp)
            apks = sorted(Path(temp).rglob("*.apk"))
            if not apks:
                raise DevError("The build produced no APK.")
            target = dest / ("app-release.apk" if signing else "app-debug.apk")
            shutil.copy2(apks[0], target)
    finally:
        _remove_cloud_build(project, repo, branch, report)

    try:
        signed_with = resign_with_local_key(target, project, signing)
        if signed_with:
            report(f"Signed with {signed_with}.")
        else:
            report("Note: build-tools or JDK missing, so the cloud's signing "
                   "key was kept. Updating an installed app may fail.")
    except DevError as exc:
        report(f"Note: could not re-sign the APK: {exc}")
    return target


def find_adb(project: Optional[Path] = None) -> Optional[str]:
    if which("adb"):
        return which("adb")
    sdk = android_sdk(project)
    adb = sdk / "platform-tools/adb" if sdk else None
    return str(adb) if adb and adb.exists() else None


class SignatureMismatch(DevError):
    pass


class DeviceUnauthorized(DevError):
    pass


def stop_adb(project: Optional[Path] = None):
    """Stop the background ADB server (it otherwise runs indefinitely)."""
    adb = find_adb(project)
    if adb:
        run([adb, "kill-server"], check=False, timeout=60)


def install_apk(project: Path, apk: Optional[Path] = None, reinstall=False):
    """Install and launch, then stop the ADB server."""
    keep_server = False
    try:
        return _install_apk(project, apk, reinstall)
    except DeviceUnauthorized:
        # The phone's approval prompt disappears if the server stops.
        keep_server = True
        raise
    finally:
        if not keep_server:
            stop_adb(project)


def _install_apk(project: Path, apk: Optional[Path], reinstall: bool):
    adb = find_adb(project)
    if not adb:
        raise DevError("ADB was not found. Install Android platform-tools.")
    apk = apk or latest_apk(project)
    if not apk or not apk.exists():
        raise DevError("APK not found. Build the app first.")

    run([adb, "start-server"], project, timeout=60)
    lines = run([adb, "devices"], project, timeout=60).stdout.splitlines()[1:]
    devices = [x.split() for x in lines if len(x.split()) >= 2]
    ready = [x[0] for x in devices if x[1] == "device"]
    if not ready:
        if any(x[1] == "unauthorized" for x in devices):
            raise DeviceUnauthorized(
                "Unlock your phone and approve the USB debugging prompt, "
                "then try again.")
        raise DevError("No Android device found. Connect your phone by USB, "
                       "enable Developer options and USB debugging, then retry.")
    if len(ready) > 1:
        raise DevError("More than one Android device is connected. "
                       "Disconnect the extras and retry.")

    device = [adb, "-s", ready[0]]
    package = ""
    sdk = android_sdk(project)
    if sdk:
        tools = sorted((sdk / "build-tools").glob("*/aapt"),
                       key=lambda p: _version_key(p.parent.name))
        if tools:
            out = run([tools[-1], "dump", "badging", apk],
                      project, check=False).stdout
            m = re.search(r"(?m)^package: name='([^']+)'", out)
            package = m.group(1) if m else ""

    if reinstall and package:
        run([*device, "uninstall", package], project, check=False, timeout=120)
    try:
        run([*device, "install", "-r", apk], project, timeout=600)
    except DevError as exc:
        if "UPDATE_INCOMPATIBLE" in str(exc) and package and not reinstall:
            raise SignatureMismatch(
                "The app on your phone was signed with a different key.")
        raise
    if not package:
        raise DevError("The APK was installed, but its package name could not "
                       "be read. Open the app from your phone.")

    run([*device, "shell", "monkey", "-p", package, "-c",
         "android.intent.category.LAUNCHER", "1"],
        project, check=False, timeout=60)
    return package


def successful_build_exists(project: Path, branch: str, sha: str):
    return any(
        x.get("status") == "completed" and x.get("conclusion") == "success"
        for x in _runs(project, branch, sha, "headSha,status,conclusion")
    )


def project_status(project: Path) -> dict:
    """Local state for the interface. No network access."""
    info = detect_project(project)
    info.update(branches=[], changes=0, ahead=None, behind=0,
                commits=False, old_workflow=False)
    info["apk"] = latest_apk(project) is not None
    signing = read_signing_config(project)
    info["signing"] = signing["source"] if signing else None
    if info["git"] and which("git"):
        info["commits"] = has_commits(project)
        info["changes"] = len(changed_files(project))
        info["branches"] = run(
            ["git", "for-each-ref", "--format=%(refname:short)", "refs/heads"],
            project).stdout.split()
        counts = run(["git", "rev-list", "--left-right", "--count",
                      "@{upstream}...HEAD"], project, check=False)
        if not counts.returncode:
            info["behind"], info["ahead"] = map(int, counts.stdout.split())
        info["old_workflow"] = bool(run(
            ["git", "ls-files", WORKFLOW_REL.as_posix()], project
        ).stdout.strip()) and workflow_state(project) in ("current", "outdated")
    return info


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


def push_current(project: Path):
    branch = _current_branch(project)
    if not branch or not has_commits(project):
        raise DevError("Commit something before pushing.")
    result = _git_net(project, "push", "-u", "origin", branch, check=False)
    if result.returncode:
        if "rejected" in result.stderr:
            raise DevError("GitHub has newer commits. Press Pull, then Push.")
        raise DevError(result.stderr.strip())
    return branch


def pull_current(project: Path):
    branch = _current_branch(project)
    result = _git_net(project, "pull", "--ff-only", "origin", branch,
                      check=False)
    if result.returncode:
        raise DevError("Could not pull without merging:\n"
                       + result.stderr.strip())
    return branch


def switch_branch(project: Path, name: str):
    result = run(["git", "switch", name], project, check=False)
    if result.returncode:
        raise DevError(result.stderr.strip())
    return name


def merge_branch(project: Path, delete_branch=True):
    """Merge the current branch into main, push, and optionally delete it."""
    branch = _current_branch(project)
    if not branch or branch == "main":
        raise DevError("Switch to the branch you want to merge first.")
    if changed_files(project):
        raise DevError("Commit your changes before merging.")
    online = run(["git", "remote", "get-url", "origin"],
                 project, check=False).returncode == 0
    run(["git", "switch", "main"], project)
    merged = False
    try:
        if online:
            _git_net(project, "pull", "--ff-only", "origin", "main")
        run(["git", "merge", "--no-ff", branch,
             "-m", f"Merge branch '{branch}'"], project)
        merged = True
        if online:
            _git_net(project, "push", "origin", "main")
    except DevError as exc:
        # Undo only what this function did, then return to the branch.
        if merged:
            run(["git", "reset", "--keep", "ORIG_HEAD"], project, check=False)
        else:
            run(["git", "merge", "--abort"], project, check=False)
        run(["git", "switch", branch], project, check=False)
        raise DevError(f"Merge was not completed.\n{exc}")
    if delete_branch:
        run(["git", "branch", "-d", branch], project)
        if online:
            _git_net(project, "push", "origin", "--delete", branch,
                     check=False)
    return branch


# ---------------------------------------------------------------------------
# Memory and processor use
# ---------------------------------------------------------------------------

def _describe(comm: str, command: str) -> Optional[str]:
    if comm == "adb":
        return "ADB server"
    # Only Java processes: an editor or shell may merely mention these names,
    # and "Stop now" must never end one of those.
    if comm != "java":
        return None
    if "GradleDaemon" in command:
        return "Gradle daemon (Java)"
    if "KotlinCompileDaemon" in command:
        return "Kotlin daemon (Java)"
    if "GradleWorkerMain" in command:
        return "Gradle worker (Java)"
    if "GradleWrapperMain" in command or "gradle-wrapper" in command:
        return "Gradle launcher (Java)"
    return None


def process_snapshot() -> list[dict]:
    """
    This app, everything it started, and Gradle/Kotlin daemons and ADB
    servers of this user (they detach from whatever started them).
    """
    table = {}
    hertz = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            stat = Path(entry.path, "stat").read_text()
            command = Path(entry.path, "cmdline").read_bytes().replace(
                b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        comm = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        table[int(entry.name)] = {
            "pid": int(entry.name), "parent": int(fields[1]), "comm": comm,
            "command": command,
            "seconds": (int(fields[11]) + int(fields[12])) / hertz,
            "bytes": int(fields[21]) * page,
        }

    own = {os.getpid()}
    parent = os.getppid()
    if (getattr(sys, "frozen", False) and parent in table
            and table[parent]["comm"] == table.get(os.getpid(), {}).get("comm")):
        own.add(parent)          # the PyInstaller launcher process
    family = set(own)
    grown = True
    while grown:
        children = {p for p, v in table.items() if v["parent"] in family}
        grown = not children <= family
        family |= children

    found = []
    for pid, item in table.items():
        name = _describe(item["comm"], item["command"])
        if pid in own:
            name = "This app"
        elif pid in family:
            name = name or item["comm"]
        if name:
            found.append({"pid": pid, "name": name,
                          "seconds": item["seconds"], "bytes": item["bytes"]})
    return found


def total_memory() -> int:
    m = re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())
    return int(m.group(1)) * 1024 if m else 0


def daemon_pids() -> list[int]:
    return [p["pid"] for p in process_snapshot()
            if p["name"] in ("Gradle daemon (Java)", "Kotlin daemon (Java)")]


def kill_daemons() -> int:
    """Stop every Gradle and Kotlin daemon this user is running."""
    pids = daemon_pids()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    return len(pids)


# ---------------------------------------------------------------------------
# GitHub Actions usage
# ---------------------------------------------------------------------------

PLAN_MINUTES = {"free": 2000, "pro": 3000, "team": 3000, "enterprise": 50000}


class UsagePermission(DevError):
    pass


def preference(key: str, default=None):
    return _settings().get(key, default)


def set_preference(key: str, value):
    data = _settings()
    data[key] = value
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(data, indent=2))


def actions_usage(owner: str) -> dict:
    """
    Minutes GitHub has recorded this month. GitHub reports no balance, so
    "remaining" is the plan's included minutes (or the user's figure) less use.
    """
    kind = _gh(None, "api", f"users/{owner}", "--jq", ".type").stdout.strip()
    organisation = kind == "Organization"
    root = "organizations" if organisation else "users"
    now = time.gmtime()
    r = _gh(None, "api", "-H", "X-GitHub-Api-Version: 2026-03-10",
            f"{root}/{owner}/settings/billing/usage/summary"
            f"?year={now.tm_year}&month={now.tm_mon}&product=Actions",
            check=False)
    if r.returncode:
        raise UsagePermission(
            f"GitHub did not allow reading usage for {owner}.")
    used = sum(
        float(item.get("grossQuantity", 0))
        for item in json.loads(r.stdout).get("usageItems", [])
        if item.get("product", "").lower() == "actions"
        and item.get("unitType", "").lower().startswith("minute"))
    allowance = preference("allowance", {}).get(owner)
    if not allowance:
        path = f"orgs/{owner}" if organisation else f"users/{owner}"
        plan = _gh(None, "api", path, "--jq", ".plan.name // empty",
                   check=False)
        allowance = PLAN_MINUTES.get(plan.stdout.strip().lower())
    return {"owner": owner, "organisation": organisation, "used": used,
            "allowance": allowance}


def usage_summary(usage: dict) -> str:
    text = (f"{usage['owner']}: {usage['used']:.0f} Actions minutes recorded "
            "this month (GitHub's figures can lag).")
    if usage["allowance"]:
        left = max(usage["allowance"] - usage["used"], 0)
        text += (f" About {left:.0f} of {usage['allowance']} included minutes "
                 "left (estimate).")
    else:
        text += " Set your included minutes under 'Usage…' to see what is left."
    return text


def _seconds_between(start, end) -> int:
    try:
        first, last = (calendar.timegm(time.strptime(
            x[:19], "%Y-%m-%dT%H:%M:%S")) for x in (start, end))
    except (TypeError, ValueError):
        return 0
    return max(last - first, 0)


def _report_cloud_cost(project: Path, repo: str, run_id: str, report):
    """Step timings and minutes used. Informative only; never fails a build."""
    try:
        jobs = json.loads(_gh(
            project, "api", f"repos/{repo}/actions/runs/{run_id}/jobs"
        ).stdout)["jobs"]
        billed = 0
        report("Time spent on GitHub:")
        for job in jobs:
            queued = _seconds_between(job.get("created_at"),
                                      job.get("started_at"))
            report(f"   waiting for a machine: {queued} s")
            for step in job.get("steps", []):
                spent = _seconds_between(step.get("started_at"),
                                         step.get("completed_at"))
                if spent:
                    report(f"   {step['name']}: {spent} s")
            spent = _seconds_between(job.get("started_at"),
                                     job.get("completed_at"))
            billed += -(-spent // 60)
        save_project(project, last_cloud_minutes=billed)
        private = _gh(project, "api", f"repos/{repo}", "--jq",
                      ".private").stdout.strip() == "true"
        if not private:
            report(f"About {billed} runner minute(s). Public repository: free, "
                   "and not taken from your included minutes.")
            return
        report(f"This build used about {billed} of your Actions minute(s).")
        report(usage_summary(actions_usage(repo.split("/")[0])))
    except UsagePermission as exc:
        report(f"{exc} Extra permission is needed (app: click the usage line "
               "under the build button; CLI: 'usage --grant').")
    except (DevError, ValueError, KeyError) as exc:
        report(f"Usage details unavailable: {exc}")


def cloud_usage(project: Path) -> dict:
    """What a cloud build of this project costs. Never raises for lookups."""
    info = {"public": False, "usage": None, "problem": "", "owner": "",
            "last_minutes": project_settings(project).get("last_cloud_minutes")}
    try:
        origin = run(["git", "remote", "get-url", "origin"], project,
                     check=False).stdout
        repo = parse_github_remote(origin)
        if not repo:
            info["problem"] = "No GitHub repository is connected."
            return info
        info["owner"] = repo.split("/")[0]
        private = _gh(None, "api", f"repos/{repo}", "--jq", ".private").stdout
        if private.strip() == "false":
            info["public"] = True
        else:
            info["usage"] = actions_usage(info["owner"])
    except (DevError, ValueError) as exc:
        info["problem"] = str(exc)
    return info


def usage_line(info: dict) -> str:
    usage = info["usage"]
    if info["public"]:
        text = "Public repository: cloud builds are free"
    elif not usage:
        text = "Monthly usage not available"
    elif usage["allowance"]:
        left = max(usage["allowance"] - usage["used"], 0)
        text = (f"This month: {usage['used']:.0f} of {usage['allowance']:,} "
                f"min used, about {left:,.0f} left")
    else:
        text = f"This month: {usage['used']:.0f} min used"
    last = info["last_minutes"]
    return text + (f" · last build: {last} min" if last is not None
                   else " · no earlier build recorded")


# ---------------------------------------------------------------------------
# Source folder, icon and application-menu entry
# ---------------------------------------------------------------------------

def source_folder(project: Path) -> Path:
    """The folder holding the app's Kotlin/Java code."""
    main = project / "app/src/main"
    activity = sorted(main.rglob("MainActivity.kt")) or sorted(
        main.rglob("MainActivity.java"))
    if activity:
        return activity[0].parent
    sources = [*main.rglob("*.kt"), *main.rglob("*.java")]
    if sources:
        return Path(os.path.commonpath([str(f.parent) for f in sources]))
    return main if main.is_dir() else project


APP_ID = "liberated-android-dev"
WINDOW_CLASS = "Liberatedandroiddev"   # as Tk capitalises it
ICON_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAIAAAACACAMAAAD04JH5AAAAwFBMVEUfYMMhX8YQZ7ofYcQ3"
    "i5FQpZkgXr3a4/Eva8UmZ5NVqv++0ewfYL5We7IAqv9VVap8odoeXr4WSZX8/f4AAAAjY8MO"
    "V65g3IwAAP8eXcAgYL7E0uZXh84lVpxc1oweYMIcU5Vk5IsAf/8AVf8NPJMdXLwAP78eXr4e"
    "Xb0eXr4/f79UxY2uxegeYMMA//8jV7YfYMIAf39Ge8rc5vUeXb0gX78tdpJGqI9ymteKqdcA"
    "AH8eXr0eXsAdas8fYMMgXLwlOb1FAAAAQHRSTlOoIgxU//9f/+f/A/+i/wMD//7//wD+Cf8B"
    "Qf//////9///AgP/MQTSZrEE///WARCNAv//Qv7/////Aof2D2QpK6SRSgAABI9JREFUeNrt"
    "m217mjAUhoPM6tq9MXMi09ZUVFydr7Wu2qr9//9qAdQKpZzAILl2jfOh/QBybk6SE9DnIVRz"
    "kKSDdl6RAcBxXSe/23R6I2anAHBc/x/bsVxiZ/iX6zFJADaldGTsCRlyK5fgFiGmsfMYJAAW"
    "Ir0xn3AQ4f/5+wguw4kpSsAwAMFoEvEJK/cQDJP9jDp2EoC4/QEpIvuRYWJGixACEIfE3VsF"
    "BgBh4ZlAQvkZKTS9jzAZUDcewKUDKDy/V4SfdBQHwNTkF6tSEPTeAjiq8kcIjgBP9owryu8R"
    "PJzWAjkNwJ2y/GIe8Bl9CgF8pRcy+VctmZAhuHPYOYBDX/gW+1BLdo4A4AxwcZgGRwB8ACBo"
    "pxLhndhCB4FN7RMAow9YflFYWI+XDYmoXW3qAW8iwTP9cgLACyAObxopYgwYgSiB/6REghbA"
    "sfzQbqSK5T1KcEErB4ARfU4+uZU6vwiMAIYL5wBgz4bIuVb6/I0GWIkzccVfvF4gAJ7EGlwl"
    "599kyN9oYyXwNyXijYAJyAA0MsV1MgHc0Usf4BKZAmCtswGMEYChMfUBsEUI1jgbQC15FoA1"
    "o7YAsKcscQ6KEVhmA0AWAvABXXgAlFlQxBTAJ8EP0YO1AjykBNjcSEa1mAps+t8lo/+5EICb"
    "7/LR1g1Q++8rUAKUACVACVACFA5w+3jT1wvQbH7QC9Dpdqsf+zoBmp1uQhFUADQ7ze6v332N"
    "AAJBjINWgKAIOgH8Ijze6gRodjrdzgedAP44VKNtSSmANw7RIigG8CdjqC2pBvCK0KxqBYi0"
    "JQ0AhxXZ1whwviL1AHjD8KhzCM6Wgg6A0PasYRmGO4FygGgvVN2K3+wGajcjcfu/Ne6GsU8E"
    "Ch9I4p+JlAFE9iDlD6XRXVgxQMKbgZIXE2/t6XwxiXsWVfpuGPc0rhAg/n1E4RcUt+VXNCVA"
    "CVAClAAlwP8IUJX/8bpVjH7gsyxAq12QgKFda0vFP6OgKAFOANt/sALtekRGOc6uorErGEAt"
    "TqMUjWVqAD6gTiDlGkJqMR9E9aXxJyVLuZgv5aKX9BNs06r5xtGzvr095woTs3miTl/Od4HI"
    "+epxms13ms9ZrFE5Hzuo6RBJaUY53dKyknWSR0EjtgzemYZ/uwiDOehrSr1JgJTgPn3+NSpq"
    "rRxlvbiuOQPBGpX1Pp9kvXTqDlECuEo1/teotFqMwNMRoIdr68Xx67HsTBivW7i0+y6wGATi"
    "9kVlKCEut+D+WibAwqXlnL/YzisAk7EXyDtAAFboKc8heb+kwWIlJ++XcDjAxDhYrg4AtlOZ"
    "KLR48KAHnHtMHPoCXBmAaIJu1ObToz+VEcDcbwERo1NFGYHI/+q5O7N6jQQBqMl/5v88N7u5"
    "YjEWb3bjZshzSMJuR0YKRvDMds77hkfRG/ZQIALw+Sxk9ntj+bSndDbnxSB4ttMBpQ5iehVF"
    "mJl136e6za/xeJerzw1xeRu1/dpejzb2ZLK1IKfgvE72hrguW0gZn+0Ac2eYDz/yCLOy8zee"
    "3kLe+u24vXw97sxlqc3vtsPyCjuj+15F/AEZRsJzsBXT3AAAAABJRU5ErkJggg=="
)


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME")
                or Path.home() / ".local" / "share")


def _gui_command() -> Optional[list]:
    if getattr(sys, "frozen", False):
        program = Path(sys.executable).resolve()
        if program.name.startswith("android-dev"):   # called from the CLI
            program = program.with_name("LiberatedAndroidDev")
        return [program] if program.exists() else None
    script = Path(__file__).resolve().parent.parent / "main.py"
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
    return entry


# ---------------------------------------------------------------------------
# Settings, project list and the agent kit template
# ---------------------------------------------------------------------------

def clear_sdk_path():
    """Return to automatic SDK detection."""
    data = _settings()
    if data.pop("sdk_path", None) is not None:
        SETTINGS_FILE.write_text(json.dumps(data, indent=2))


def set_projects_folder(path: str) -> str:
    if path.strip():
        folder = Path(path.strip()).expanduser().resolve()
        if not folder.is_dir():
            raise DevError(f"Projects folder does not exist: {folder}")
        path = str(folder)
    set_preference("projects_folder", path.strip())
    return path.strip()


def list_projects(folder: str | Path) -> list[Path]:
    """Android projects up to two levels down, newest first."""
    def children(path):
        try:
            return [p for p in path.iterdir()
                    if p.is_dir() and not p.name.startswith(".")]
        except OSError:
            return []

    found = []
    for child in children(Path(folder)):
        for path in [child, *children(child)]:
            try:
                detect_project_files(path)
            except (DevError, OSError):
                continue
            found.append(path)
    return sorted(set(found), key=lambda p: p.stat().st_mtime, reverse=True)


def parse_template(value: str) -> str:
    """Accept 'owner/repo' or a GitHub address; '' means no template."""
    value = value.strip().rstrip("/")
    if not value:
        return ""
    full = parse_github_remote(value) or re.sub(r"\.git$", "", value)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+", full):
        raise DevError("Enter the template as owner/repository.")
    return full


def _fetch_template(template: str, folder: Path) -> Path:
    target = folder / "kit"
    url = f"https://github.com/{parse_template(template)}.git"
    try:
        _git_net(folder, "clone", "--quiet", "--depth", "1", url, target)
    except DevError as exc:
        raise DevError(f"Could not download the template {template}. Check "
                       f"the name and your access.\n{exc}")
    return target


def _apply_template(project: Path, source: Path) -> tuple[list, list]:
    """Copy template files that the project lacks. Never overwrites."""
    added, skipped = [], []
    for item in sorted(source.rglob("*")):
        relative = item.relative_to(source)
        if relative.parts[0] == ".git" or item.is_dir():
            continue
        name = relative.as_posix()
        target = project / relative
        # Workflows are left out: they could start builds on every push.
        inside = project.resolve() in target.resolve().parents
        if (item.is_symlink() or name.startswith(".github/workflows/")
                or target.exists() or target.is_symlink() or not inside
                or any(p.is_file() for p in target.parents)):
            skipped.append(name)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        added.append(name)
    return added, skipped


def _commit_files(project: Path, paths: list, message: str, report) -> bool:
    paths = [p for p in paths if run(
        ["git", "check-ignore", "-q", "--", p], project,
        check=False).returncode]
    changed = set(changed_files(project))
    paths = [p for p in paths if p in changed]
    if paths:
        report("Committing: " + ", ".join(paths))
        run(["git", "add", "--", *paths], project)
        run(["git", "commit", "-q", "-m", message], project)
    return bool(paths)


def repository_is_public(project: Path) -> bool:
    repo = parse_github_remote(run(
        ["git", "remote", "get-url", "origin"], project, check=False).stdout)
    if not repo or not which("gh"):
        return False
    r = _gh(None, "api", f"repos/{repo}", "--jq", ".private", check=False)
    return r.stdout.strip() == "false"


KIT_MODES = ("branch", "merge", "merge-keep")


def add_agent_kit(project: Path, template: str, mode: str = "branch",
                  progress=None) -> dict:
    """
    Add the template's files to an existing project on a new branch.
    mode: 'branch' (stay there), 'merge' (merge into main and delete the
    branch) or 'merge-keep' (merge and keep it).
    """
    report = _reporter(progress)
    if mode not in KIT_MODES or not parse_template(template):
        raise DevError("Choose an agent kit template and what to do with it.")
    if not has_commits(project):
        raise DevError("Commit the project first, or add the kit when "
                       "publishing.")
    if changed_files(project):
        raise DevError("Commit or stash your changes first.")
    if not all(get_git_identity(project)):
        raise DevError("Git author name and email are not configured.")
    online = run(["git", "remote", "get-url", "origin"],
                 project, check=False).returncode == 0
    previous = _current_branch(project)

    with tempfile.TemporaryDirectory() as folder:
        report(f"Downloading {template}…")
        source = _fetch_template(template, Path(folder))
        name, number = "agent-kit", 2
        while _branch_exists(project, name):
            name, number = f"agent-kit-{number}", number + 1
        start_branch(project, name)
        added = []
        try:
            added, skipped = _apply_template(project, source)
            if skipped:
                report("Kept your own / left out: " + ", ".join(skipped))
            committed = _commit_files(project, added, "Add agent kit", report)
        except (DevError, OSError):
            for path in added:
                (project / path).unlink(missing_ok=True)
            run(["git", "switch", previous], project, check=False)
            run(["git", "branch", "-d", name], project, check=False)
            raise

    if not committed:
        run(["git", "switch", previous], project)
        run(["git", "branch", "-d", name], project)
        report("The project already has every file in the kit.")
        return {"branch": None, "added": []}
    if online and mode != "merge":
        _git_net(project, "push", "-u", "origin", name)
    if mode != "branch":
        merge_branch(project, delete_branch=mode == "merge")
    return {"branch": name, "added": added}


# ---------------------------------------------------------------------------
# Saved settings
# ---------------------------------------------------------------------------

def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def project_settings(path: Path) -> dict:
    return _load_state().get(str(path.resolve()), {})


def save_project(path: Path, **extra):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    data = _load_state()
    entry = data.get(str(path.resolve()), {})
    entry.update(name=path.name, last_opened=int(time.time()), **extra)
    data[str(path.resolve())] = entry
    STATE_FILE.write_text(json.dumps(data, indent=2))

