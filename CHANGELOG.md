# Changelog

All notable changes to Liberated Android Dev will be documented in this file.

## [0.1.0] - 2026-12-29

### Added
- Desktop GUI (`Liberated-Android-Dev-Linux`) with Light and Dark themes, keyboard shortcuts, resizable panes, live resource monitor, and Activity log (copy/save).
- Command-line interface (`liberated-android-dev-cli-linux`) sharing the same modular `liberated_android_dev/core/` engine, including `--version`.
- Create new Android apps, open existing projects, and manage recent projects.
- Local builds (`:app:assembleDebug` / `:app:assembleRelease`) and cloud builds via temporary GitHub Actions snapshots with Gradle caching and automatic cleanup.
- Portable release keystore signing (per-project `keystore.properties`, shared `keystorePropertiesFile`, or environment variables) with automatic `versionCode` for new apps.
- Developer tools: local unit tests (`test`), Android Lint (`lint`), multi-device ADB install (`devices`, `install`), on-demand Logcat viewer (`logcat`), Git diff preview, commit history, and branch management.
- Optional Agent Kit template support for new and existing repositories.
- Linux desktop application menu installer (`Add to app menu` / `liberated-android-dev-cli-linux desktop`) and matching app icons in build specs.
- Experimental Windows (`scripts/build-windows.bat`) and macOS (`scripts/build-macos.sh`) build scripts.
