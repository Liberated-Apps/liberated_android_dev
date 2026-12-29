from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time

from pathlib import Path
from typing import Optional

from .git_ops import (
    _git_net,
    changed_files,
    detect_project,
    has_commits,
)
from .github import _gh, github_status, parse_github_remote
from .process import (
    APP_NAME,
    BUILD_PREFIX,
    CLOUD_WORKFLOW,
    DevError,
    DeviceUnauthorized,
    PACKAGE_RE,
    SignatureMismatch,
    WORKFLOW_REL,
    _pause,
    _reporter,
    run,
    stream,
    which,
)
from .sdk import (
    _android,
    _local_properties_sdk,
    _version_key,
    android_sdk,
    find_jdk,
    find_sdk,
    missing_local_components,
)
from .storage import _pending, save_project
from .usage import _report_cloud_cost
from .workflow import workflow_state, workflow_text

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


def validate_new_project(
    name: str,
    application_id: str,
    min_sdk: int | str,
    destination: str | Path,
) -> tuple[str, str, int, Path]:
    """Validate new Android project parameters and return normalized values."""
    name = str(name).strip()
    application_id = str(application_id).strip()
    dest_str = str(destination).strip()

    if not name:
        raise DevError("App name cannot be empty.")
    if not re.fullmatch(PACKAGE_RE, application_id):
        raise DevError(
            "Invalid application ID. Use a package name such as "
            "com.example.myapp."
        )
    try:
        min_sdk_int = int(str(min_sdk).strip())
    except (TypeError, ValueError):
        raise DevError("Minimum SDK must be a whole number.")
    if min_sdk_int < 23 or min_sdk_int > 100:
        raise DevError("Minimum SDK must be between 23 and 100.")
    if not dest_str:
        raise DevError("Choose a destination folder.")
    return name, application_id, min_sdk_int, Path(dest_str).expanduser().resolve()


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


def create_android_project(
    name: str,
    application_id: str,
    min_sdk: int,
    destination: str | Path,
    progress=None,
) -> dict:
    """Generate and validate a new Android app using Google's Android CLI."""
    name, application_id, min_sdk, destination = validate_new_project(
        name, application_id, min_sdk, destination
    )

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
    Add portable keystore signing (for both debug and release builds, including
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


def find_apk(project: Path) -> Optional[Path]:
    """Return the built APK, preferring release when a keystore is configured."""
    release_apk = project / "app/build/outputs/apk/release/app-release.apk"
    debug_apk = project / "app/build/outputs/apk/debug/app-debug.apk"
    if read_signing_config(project) and release_apk.is_file():
        return release_apk
    if debug_apk.is_file():
        return debug_apk
    apk_root = project / "app/build/outputs/apk"
    if not apk_root.is_dir():
        return None
    candidates = [p for p in apk_root.rglob("*.apk") if p.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def apk_freshness(project: Path) -> dict:
    """Return APK path, build timestamp, and whether source files are newer."""
    apk = find_apk(project)
    if not apk:
        return {"path": None, "mtime": None, "stale": False}
    try:
        apk_mtime = apk.stat().st_mtime
    except OSError:
        return {"path": None, "mtime": None, "stale": False}
    stale = False
    roots = [project / "app/src"]
    extra_files = [
        project / "app/build.gradle.kts",
        project / "app/build.gradle",
        project / "gradle/libs.versions.toml",
    ]
    for path in extra_files:
        try:
            if path.is_file() and path.stat().st_mtime > apk_mtime:
                stale = True
                break
        except OSError:
            continue
    if not stale:
        for base in roots:
            if not base.is_dir():
                continue
            for item in base.rglob("*"):
                if item.suffix in (".kt", ".java", ".xml", ".kts", ".gradle"):
                    try:
                        if item.stat().st_mtime > apk_mtime:
                            stale = True
                            break
                    except OSError:
                        continue
            if stale:
                break
    return {"path": apk, "mtime": apk_mtime, "stale": stale}


def run_gradle_task(
    project: Path,
    task: str,
    progress=None,
    keep_minutes: int = 0,
):
    """Run a local Gradle task cleanly, respecting keep_minutes daemon policy."""
    _sync_local_properties(project, progress)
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
            return stream(args, project, on_line=progress, env=env)
        return run(args, project, capture=False, env=env).stdout or ""
    finally:
        if keep_minutes <= 0:
            stop_gradle(project, progress)


def local_build(project: Path, progress=None, keep_minutes: int = 0):
    """
    Build here. Uses :app:assembleRelease when a release keystore is configured,
    else :app:assembleDebug. Re-signs app-release-unsigned.apk automatically for
    older projects without a signingConfigs block.
    keep_minutes=0 stops Gradle straight afterwards; otherwise its daemon stays
    for faster rebuilds and expires when idle that long.
    """
    signing = read_signing_config(project)
    task = ":app:assembleRelease" if signing else ":app:assembleDebug"
    expected = project / (
        "app/build/outputs/apk/release/app-release.apk" if signing
        else "app/build/outputs/apk/debug/app-debug.apk"
    )
    if signing:
        _reporter(progress)(
            f"Release keystore found ({signing['source']}, alias "
            f"'{signing['key_alias']}'); building signed release APK."
        )
    run_gradle_task(
        project, task, progress=progress,
        keep_minutes=keep_minutes,
    )
    if signing and not expected.is_file():
        unsigned = expected.parent / "app-release-unsigned.apk"
        if unsigned.is_file():
            shutil.copy2(unsigned, expected)
            signed_with = resign_with_local_key(expected, project, signing)
            if signed_with:
                _reporter(progress)(f"Signed with {signed_with}.")
    apk = expected if expected.is_file() else find_apk(project)
    if not apk:
        raise DevError("Gradle completed but the expected APK was not found.")
    return apk


def run_tests(project: Path, progress=None, keep_minutes: int = 0) -> str:
    """Run local debug unit tests (:app:testDebugUnitTest)."""
    return run_gradle_task(
        project, ":app:testDebugUnitTest", progress=progress,
        keep_minutes=keep_minutes,
    )


def run_lint(project: Path, progress=None, keep_minutes: int = 0) -> str:
    """Run Android Lint (:app:lintDebug)."""
    return run_gradle_task(
        project, ":app:lintDebug", progress=progress,
        keep_minutes=keep_minutes,
    )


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
    configured, else with this computer's debug keystore. Returns a description
    of the key used, or None when build-tools or JDK are missing.
    """
    sdk = android_sdk(project)
    jdk, _ = find_jdk()
    if not sdk or not jdk:
        return None
    apksigner_name = "apksigner.bat" if os.name == "nt" else "apksigner"
    tools = sorted((sdk / "build-tools").glob(f"*/{apksigner_name}"),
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
        keytool_name = "keytool.exe" if os.name == "nt" else "keytool"
        run([jdk / "bin" / keytool_name, "-genkeypair", "-keystore", store,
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
    adb_name = "adb.exe" if os.name == "nt" else "adb"
    adb = sdk / "platform-tools" / adb_name if sdk else None
    return str(adb) if adb and adb.exists() else None


def stop_adb(project: Optional[Path] = None):
    """Stop the background ADB server (it otherwise runs indefinitely)."""
    adb = find_adb(project)
    if adb:
        run([adb, "kill-server"], check=False, timeout=60)


def list_adb_devices(project: Optional[Path] = None, keep_server: bool = False) -> list[dict]:
    """Return connected ADB devices as [{'serial', 'state', 'model'}]."""
    adb = find_adb(project)
    if not adb:
        raise DevError("ADB was not found. Install Android platform-tools.")
    try:
        run([adb, "start-server"], project, timeout=60)
        lines = run([adb, "devices", "-l"], project, timeout=60).stdout.splitlines()[1:]
        found = []
        for line in lines:
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            model = ""
            for token in parts[2:]:
                if token.startswith("model:"):
                    model = token.split(":", 1)[1].replace("_", " ")
                    break
            found.append({"serial": serial, "state": state, "model": model})
        return found
    finally:
        if not keep_server:
            stop_adb(project)


def apk_package_name(project: Path, apk: Optional[Path] = None) -> str:
    """Extract the Android package name from an APK via aapt2/aapt."""
    apk = apk or find_apk(project)
    if not apk or not apk.exists():
        return ""
    sdk = android_sdk(project)
    if not sdk:
        return ""
    suffix = ".exe" if os.name == "nt" else ""
    for tool_name in ("aapt2", "aapt"):
        tools = sorted((sdk / "build-tools").glob(f"*/{tool_name}{suffix}"),
                       key=lambda p: _version_key(p.parent.name))
        if tools:
            out = run([tools[-1], "dump", "badging", apk],
                      project, check=False).stdout
            m = re.search(r"(?m)^package: name='([^']+)'", out)
            if m:
                return m.group(1)
    return ""


def _resolve_device(adb: str, project: Path, serial: Optional[str]) -> str:
    run([adb, "start-server"], project, timeout=60)
    lines = run([adb, "devices"], project, timeout=60).stdout.splitlines()[1:]
    devices = [x.split() for x in lines if len(x.split()) >= 2]
    ready = [x[0] for x in devices if x[1] == "device"]
    if serial:
        if serial in ready:
            return serial
        raise DevError(f"Device '{serial}' is not connected or not ready.")
    if not ready:
        if any(x[1] == "unauthorized" for x in devices):
            raise DeviceUnauthorized(
                "Unlock your phone and approve the USB debugging prompt, "
                "then try again.")
        raise DevError("No Android device found. Connect your phone by USB, "
                       "enable Developer options and USB debugging, then retry.")
    if len(ready) > 1:
        raise DevError("More than one Android device is connected. "
                       "Specify a device (--device) or disconnect extras.")
    return ready[0]


def install_apk(
    project: Path,
    apk: Optional[Path] = None,
    reinstall: bool = False,
    serial: Optional[str] = None,
):
    """Install and launch, then stop the ADB server."""
    keep_server = False
    try:
        return _install_apk(project, apk, reinstall, serial)
    except DeviceUnauthorized:
        # The phone's approval prompt disappears if the server stops.
        keep_server = True
        raise
    finally:
        if not keep_server:
            stop_adb(project)


def _install_apk(
    project: Path,
    apk: Optional[Path],
    reinstall: bool,
    serial: Optional[str],
):
    adb = find_adb(project)
    if not adb:
        raise DevError("ADB was not found. Install Android platform-tools.")
    apk = apk or find_apk(project)
    if not apk or not apk.exists():
        raise DevError("APK not found. Build the app first.")

    target = _resolve_device(adb, project, serial)
    device = [adb, "-s", target]
    package = apk_package_name(project, apk)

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


def read_app_logs(
    project: Path,
    serial: Optional[str] = None,
    lines: int = 200,
) -> str:
    """Capture recent logcat lines for the app (and crashes), then stop ADB."""
    adb = find_adb(project)
    if not adb:
        raise DevError("ADB was not found. Install Android platform-tools.")
    keep_server = False
    try:
        target = _resolve_device(adb, project, serial)
        device = [adb, "-s", target]
        package = apk_package_name(project)
        pid = ""
        if package:
            r = run([*device, "shell", "pidof", "-s", package],
                    project, check=False, timeout=30)
            pid = (r.stdout or "").strip().split()[0] if r.stdout.strip() else ""
        if pid.isdigit():
            out = run(
                [*device, "logcat", "-d", "-v", "time", f"--pid={pid}",
                 "-t", str(int(lines))],
                project, check=False, timeout=60,
            ).stdout
            header = f"Logcat for {package} (PID {pid}):\n"
            return header + (out.strip() or "(No log lines for this process yet.)")
        raw = run(
            [*device, "logcat", "-d", "-v", "time", "-t", str(max(int(lines), 400))],
            project, check=False, timeout=60,
        ).stdout
        if package:
            filtered = [
                ln for ln in raw.splitlines()
                if package in ln or "AndroidRuntime" in ln or "FATAL EXCEPTION" in ln
            ]
            if filtered:
                return (f"Logcat filtered for {package} / crashes:\n"
                        + "\n".join(filtered[-int(lines):]))
        return "\n".join(raw.splitlines()[-int(lines):]) or "(Logcat is empty.)"
    except DeviceUnauthorized:
        keep_server = True
        raise
    finally:
        if not keep_server:
            stop_adb(project)


def project_status(project: Path) -> dict:
    """Local state for the interface. No network access."""
    info = detect_project(project)
    info.update(branches=[], changes=0, ahead=None, behind=0,
                commits=False, old_workflow=False)
    freshness = apk_freshness(project)
    info["apk"] = bool(freshness["path"])
    info["apk_path"] = str(freshness["path"]) if freshness["path"] else None
    info["apk_mtime"] = freshness["mtime"]
    info["apk_stale"] = freshness["stale"]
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
