# Liberated Android Dev
 
Bug reports via Issues are welcome; pull requests are not currently accepted!

Create, build and test Android apps from a desktop app or the command line.
Both use the same engine (`liberated_android_dev/core/`).
 
> **Supported platform:** Developed and tested on **Linux (x86_64, Linux Mint)**.
> Experimental **Windows** (`Liberated-Android-Dev-Windows.exe`) and **macOS**
> (`Liberated-Android-Dev-macOS`) builds are generated and smoke-tested via
> GitHub Actions, but have not yet been fully desktop-tested.

| Dark theme | Light theme |
|---|---|
| ![Liberated Android Dev (Dark)](docs/screenshots/app-dark.png) | ![Liberated Android Dev (Light)](docs/screenshots/app-light.png) |

## Download and run

You do **not** need the source code or Python to use the app. Download the
file for your operating system from the
[**Releases**](https://github.com/Liberated-Apps/liberated_android_dev/releases)
page:

### Linux (recommended)
1. Download **`Liberated-Android-Dev-Linux`** (desktop app).
   *(If you also want the optional terminal tool, download `liberated-android-dev-cli-linux`.)*
2. Move it to a folder where you want to keep it (for example `~/Applications/`).
3. Allow it to run:
   - **File manager (e.g. Linux Mint):** right-click the file → **Properties** →
     **Permissions** → tick **Allow executing file as program**.
   - **Or in a terminal:** `chmod +x Liberated-Android-Dev-Linux`
4. Double-click **`Liberated-Android-Dev-Linux`** to launch it.
5. *(Recommended)* Click **Add to app menu** in the app so it appears in your
   application menu and panel with its proper app icon.

### Windows & macOS (experimental)
- **Windows:** Download **`Liberated-Android-Dev-Windows.exe`** and run it
  (Windows SmartScreen may ask you to confirm since it is unsigned).
- **macOS:** Download **`Liberated-Android-Dev-macOS`**, run `chmod +x Liberated-Android-Dev-macOS`,
  and launch it (you may need to allow it under System Settings → Privacy & Security).
 
## What you need
 
| Tool | Needed for | If missing |
|---|---|---|
| Google Android CLI | creating apps | the app offers to run Google's installer |
| Git | version control and cloud builds | offered through `apt` |
| GitHub CLI (`gh`) | GitHub | installed into `~/.local/bin` |
| JDK 17+ and Android SDK | building on this computer | offered when needed |
| ADB (`platform-tools`) | installing on a phone | offered when needed |
 
Nothing is installed without asking. A cloud build needs no local JDK or SDK.
If the wrong SDK is detected, use **Choose SDK folder…** in the new-app window,
or `liberated-android-dev-cli sdk "/path/to/Android SDK"`.
 
## Everyday workflow
 
1. **New app…** (shows "Hello Android"), **Open…**, or pick from **Recent**.
2. **Show code** opens the folder with your Kotlin files.
3. Sign in to GitHub and **Publish** once.
4. Edit, then **Build APK in the cloud** or **Build locally**. You can also run
   **Run tests** (`:app:testDebugUnitTest`) and **Run lint** (`:app:lintDebug`).
   An indicator shows when the APK was built and warns if source files changed.
5. **Install on phone** (prompts to pick a device if multiple are connected)
   and check **App logs…** (on-demand Logcat snapshot) when debugging.
6. When the work is worth keeping: **Commit** (with per-file diff preview and
   optional Conventional Commit prefixes), inspect **History…**, then **Push**.
 
Building and version control are separate. Branches are optional;
**Merge into main** can delete the branch afterwards.

### Desktop shortcuts & UI tips

- Shortcuts: `Ctrl+N` (New app), `Ctrl+O` (Open project), `Ctrl+B` (Build),
  `Ctrl+K` (Commit), `Ctrl+,` (Settings), `Esc` (close dialogs).
- Drag the divider between the control cards and **Activity** to resize panes.
- **Activity** auto-scrolls only when you are already at the bottom, includes
  **Copy** and **Save…** buttons, and opens scrollable, copyable error dialogs.
 
## Settings
 
**Settings…** holds the Android SDK folder (empty means automatic), your
projects folder (**Open…** then lists what is in it), the agent kit template,
**Appearance** (Light or Dark theme), and **Reopen last project on startup**.
From a terminal: `liberated-android-dev-cli config`.
 
## Agent kit
 
Any GitHub repository you can read can be the template (`owner/repository`).
 
- New repository: tick **Add agent kit** in the publish review window.
- Existing project: **Agent kit…** adds it on a new branch, which you can keep
  for review, or merge into main and then delete or keep.
 
Only missing files are copied; yours are never overwritten. Workflow files are
left out, and no script from the template is run. Check the template before
adding it to a public repository.
 
## Cloud builds
 
- Your current files, committed or not, are uploaded as a snapshot to a
  temporary `cloud-build/…` branch. Ignored files and common secret files
  (`.env`, keystores) that are not already tracked are left out.
- Your local branches, history and staged files are not changed.
- The APK is downloaded, then the branch, run, logs and artifact are deleted,
  also after a failure or **Stop**. GitHub may still keep unreferenced data for
  a while and record the activity.
- The APK is re-signed locally when a JDK and build-tools are present: with
  your release keystore if configured (see below), or with this computer's
  debug key otherwise, so it can update an earlier install.
 
The result is `app/build/outputs/apk/release/app-release.apk` when a release
keystore is configured, or `app/build/outputs/apk/debug/app-debug.apk` otherwise.
 
### Release keystore signing
 
If a project has a `keystore.properties` file, or you point to a shared one
using `keystorePropertiesFile=/path/to/keystore.properties` in
`~/.gradle/gradle.properties` (or the `ANDROID_KEYSTORE_PROPERTIES` environment
variable), or set `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`,
`ANDROID_KEY_PASSWORD` (and optional `ANDROID_KEYSTORE_PATH`):
 
- **New apps** created with **New app…** automatically include shared signing
  for both `debug` (Android Studio's Run button) and `release` builds, plus an
  automatic timestamp-based `versionCode` so you never need to bump it manually.
- **Build locally** runs `:app:assembleRelease` and outputs a signed
  `app-release.apk` (also re-signing `app-release-unsigned.apk` for older
  projects without a `signingConfigs` block).
- **Build APK in the cloud** still leaves `*.keystore` and `keystore.properties`
  out of the uploaded snapshot, then re-signs the downloaded APK locally with
  your release keystore (passing passwords via environment variables, never
  command-line arguments).
- **Install on phone** and **Show APK** automatically use `app-release.apk`.
 
### Actions usage
 
You are shown this month's usage and the previous build's minutes, and asked to
continue, before each cloud build. Public repositories are free.
 
GitHub reports minutes used, not a balance, so "left" is an estimate based on
your plan's included minutes (click the usage line to correct it). Reading
usage needs the GitHub `user` permission, which also allows editing your
profile. It is optional. Organisation usage may only be visible to owners.
 
## Local builds and background processes
 
- **Keep Gradle running** `0` stops Gradle after each build. A higher number
  keeps it for faster rebuilds until it has been idle that many minutes.
- **Stop now** ends all your Gradle and Kotlin daemons, including those of
  Android Studio or other projects.
- The ADB server is stopped after installing (this also affects other tools
  using ADB).
- The collapsible bar under **Activity** shows RAM and CPU for the app and
  related processes (click to expand or collapse the per-process breakdown).
 
## Add to the application menu
 
Press **Add to app menu**, or run `./liberated-android-dev-cli-linux desktop`
(with `Liberated-Android-Dev-Linux` in the same folder). This writes
`~/.local/share/applications/liberated-android-dev.desktop` and an icon.
Keep the program where it is; if you move it, use **Update menu entry**.
 
## Command line
 
Run in the project folder, or add `--project PATH` before the command.
 
| Command | Purpose |
|---|---|
| `check-env`, `sdk PATH` | check tools, choose the SDK |
| `create --name N --application-id ID --output DIR` | new app |
| `detect`, `code [--print]` | check project, open code folder |
| `login`, `publish --owner O --repo R [--visibility V]` | GitHub |
| `build [--mode cloud\|local] [--keep-gradle MIN] [--yes]` | build |
| `test [--keep-gradle MIN]`, `lint [--keep-gradle MIN]` | run unit tests or Android Lint |
| `devices`, `install [--reinstall] [--device SERIAL]` | list devices, install on phone |
| `logcat [--device SERIAL] [--lines N]` | capture recent app logs |
| `usage [--grant]` | Actions usage |
| `stop-daemons` | stop Gradle and Kotlin daemons |
| `init`, `status`, `diff [PATH]`, `log [-n N]` | Git inspect |
| `commit -m MSG [--push]`, `push`, `pull` | Git save & sync |
| `start NAME`, `switch NAME`, `merge [--keep-branch]` | branches |
| `config [--projects-folder DIR] [--template O/R] [--sdk DIR]` | settings |
| `kit [--mode branch\|merge\|merge-keep]`, `publish --agent-kit` | agent kit |
| `desktop` | add to application menu |
 
Changes from earlier versions: `init` no longer creates a workflow, and `merge`
no longer requires a cloud build and deletes the branch unless told not to.
 
## Project requirements
 
A conventional Android project with a Gradle wrapper, `settings.gradle(.kts)`
and an `app/` module. New apps need a minimum SDK of 23 or newer.

## Build from source

Only needed if you want to run or package the Python source yourself
(Python 3.10+ with Tkinter, no third-party runtime packages):

```bash
python3 main.py
python3 -m liberated_android_dev --help
```

To build standalone Linux executables into `dist/`:

```bash
./scripts/build-linux.sh
./dist/Liberated-Android-Dev-Linux            # desktop app
./dist/liberated-android-dev-cli-linux --help # command line
```

Experimental build scripts for other platforms (not officially supported yet):

- **macOS**: `./scripts/build-macos.sh`
- **Windows**: `scripts\build-windows.bat`
 
## Safety
 
- No commit is made to your project without an action or confirmation from you.
- Existing GitHub history is never force-pushed over.
- This is not a backup. Commit and push work you want to keep.
 
