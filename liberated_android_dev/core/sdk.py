from __future__ import annotations

import os
import re
import sys
import tempfile

from pathlib import Path
from typing import Optional

from .process import (
    ANDROID_CLI_INSTALLER,
    ANDROID_CLI_PAGE,
    Cancelled,
    DevError,
    SETTINGS_FILE,
    _download,
    _reporter,
    run,
    stream,
    which,
)
from .storage import (
    _load_state,
    _read_json,
    _settings,
    _storage_lock,
    _write_json,
)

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
    exe = ".exe" if os.name == "nt" else ""
    for folder, marker in (("platforms", "android.jar"), ("build-tools", f"aapt{exe}")):
        for child in (sdk / folder).glob("*"):
            if (child / marker).exists() or (child / "package.xml").exists():
                found.add(f"{folder}/{child.name}")
    if (sdk / "platform-tools" / f"adb{exe}").exists():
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
    exe = ".exe" if os.name == "nt" else ""
    homes = []
    if os.environ.get("JAVA_HOME"):
        homes.append(Path(os.environ["JAVA_HOME"]))
    javac = which("javac")
    if javac:
        homes.append(Path(javac).resolve().parent.parent)
    if sys.platform == "darwin":
        homes += sorted(Path("/Library/Java/JavaVirtualMachines").glob("*/Contents/Home"),
                        reverse=True)
    elif os.name == "nt":
        for root in (os.environ.get("ProgramFiles", r"C:\Program Files"),):
            for vendor in ("Java", "Eclipse Adoptium", "Microsoft", "Android"):
                homes += sorted((Path(root) / vendor).glob("*"), reverse=True)
    else:
        homes += sorted(Path("/usr/lib/jvm").glob("*"), reverse=True)

    fallback = (None, None)
    for home in homes:
        java_bin = home / "bin" / f"java{exe}"
        javac_bin = home / "bin" / f"javac{exe}"
        if java_bin.exists() and javac_bin.exists():
            major = _java_major(java_bin)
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


def set_sdk_path(path: str | Path) -> Path:
    """Remember the Android SDK folder chosen by the user."""
    path = Path(path).expanduser().resolve()
    if not any((path / name).is_dir() for name in
               ("platforms", "build-tools", "platform-tools", "cmdline-tools")):
        raise DevError(
            f"{path} does not look like an Android SDK folder. Choose the "
            "folder that contains 'platforms' or 'build-tools'.")
    with _storage_lock:
        data = _read_json(SETTINGS_FILE)
        data["sdk_path"] = str(path)
        _write_json(SETTINGS_FILE, data)
    return path


def _local_properties_sdk(project: Path) -> Optional[Path]:
    try:
        text = (project / "local.properties").read_text(errors="ignore")
    except OSError:
        return None
    m = re.search(r"(?m)^sdk\.dir=(.*)$", text)
    if not m:
        return None
    return Path(re.sub(r"\\(.)", r"\1", m.group(1).strip()))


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
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        yield Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk"
    if sys.platform == "darwin":
        yield Path.home() / "Library" / "Android" / "sdk"
    yield Path.home() / "Android" / "Sdk"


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


def android_sdk(project: Optional[Path]) -> Optional[Path]:
    local = _local_properties_sdk(project) if project else None
    if local and local.is_dir() and _sdk_score(local):
        return local
    return find_sdk() or local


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


def install_android_cli(progress=None):
    """Run Google's official installer (with the user's consent in the GUI)."""
    if not sys.platform.startswith("linux") or not which("pkexec"):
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
