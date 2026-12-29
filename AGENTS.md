# Repo Map: liberated-android-dev

Desktop tool for creating and building Android projects. It is a Python app,
not an Android app: there is no Gradle build here.

## Layout
- `liberated_android_dev/core/`: all logic (modular package). No UI code.
- `liberated_android_dev/gui/`: Tkinter UI only (`app.py`, `dialogs.py`, `theme.py`). Calls core.
- `liberated_android_dev/cli.py`: terminal front end. Calls core.
- `main.py`: GUI entry point. `cli_entry.py`: CLI entry point. `README.md`: user documentation.
- `scripts/build-linux.sh`: PyInstaller build. Do not run it directly; use release.sh.

## Rules
- Python 3.10+, standard library only. Add no third-party dependencies.
- Business logic goes in core. GUI and CLI must not duplicate it.
- Subprocess calls use argument lists, never shell strings. Paths may contain spaces.
- Tkinter widgets are updated only on the main thread (via `App.post`).
- Changes to behaviour must be reflected in README.md.

## Token-saving workflow
- Verify with `scripts/check.sh`. It prints nothing on success and only the
  failing output otherwise.
- Do not paste whole files or long logs. Use `grep -n` and `sed -n 'a,bp'`.
- On failure, read the last 40 lines of the output, not the whole log.

## Git
- Create a branch before editing: `feat/<name>` or `fix/<name>`.
- Use Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`).

## Confirm with the user before
- Pushing to GitHub, creating or changing a repository, or creating a release.
- Deleting files or rewriting history.
- Anything that changes the GitHub account or repository settings.
