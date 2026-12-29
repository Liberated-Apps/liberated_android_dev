import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from liberated_android_dev import core


class TestCompileSdk(unittest.TestCase):
    def _write(self, root: Path, rel: str, text: str):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_kotlin_dsl_integer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "app/build.gradle.kts", "android { compileSdk = 35 }")
            self.assertEqual(core._project_compile_sdk(root), 35)

    def test_release_minor_api_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "app/build.gradle.kts",
                "android { compileSdk { release(36) { minorApiLevel = 1 } } }",
            )
            found = core._parser_namespace["compile_sdk"](root)
            self.assertEqual(found, (36, 1))

    def test_version_catalog_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "app/build.gradle.kts",
                "android { compileSdk = libs.versions.compile.sdk.get().toInt() }",
            )
            self._write(
                root,
                "gradle/libs.versions.toml",
                '[versions]\ncompile-sdk = "34"\n',
            )
            self.assertEqual(core._project_compile_sdk(root), 34)

    def test_gradle_properties_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(root, "app/build.gradle", "android { compileSdkVersion rootProject.ext.sdkVer }")
            self._write(root, "gradle.properties", "sdkVer=33\n")
            self.assertEqual(core._project_compile_sdk(root), 33)

    def test_ignores_comments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write(
                root,
                "app/build.gradle.kts",
                "// compileSdk = 30\n/* compileSdk = 31 */\ncompileSdk = 35\n",
            )
            self.assertEqual(core._project_compile_sdk(root), 35)


class TestParsingAndValidation(unittest.TestCase):
    def test_parse_github_remote(self):
        self.assertEqual(
            core.parse_github_remote("https://github.com/Owner/Repo.git"),
            "Owner/Repo",
        )
        self.assertEqual(
            core.parse_github_remote("git@github.com:Owner/Repo.git"),
            "Owner/Repo",
        )
        self.assertEqual(
            core.parse_github_remote("ssh://git@github.com/Owner/Repo"),
            "Owner/Repo",
        )
        self.assertIsNone(core.parse_github_remote("https://gitlab.com/a/b.git"))

    def test_validate_repository(self):
        self.assertEqual(
            core.validate_repository(" alice ", "my-app.git", "PRIVATE"),
            ("alice", "my-app", "private"),
        )
        with self.assertRaises(core.DevError):
            core.validate_repository("-bad", "repo", "private")
        with self.assertRaises(core.DevError):
            core.validate_repository("alice", "..", "private")
        with self.assertRaises(core.DevError):
            core.validate_repository("alice", "repo", "secret")

    def test_parse_template(self):
        self.assertEqual(core.parse_template(""), "")
        self.assertEqual(core.parse_template("Org/Kit"), "Org/Kit")
        self.assertEqual(
            core.parse_template("https://github.com/Org/Kit.git"),
            "Org/Kit",
        )
        with self.assertRaises(core.DevError):
            core.parse_template("not-a-valid-template")

    def test_version_and_platform_keys(self):
        self.assertLess(core._version_key("34.0.0-rc1"), core._version_key("34.0.0"))
        self.assertLess(core._version_key("34.0.0"), core._version_key("35.0.1"))
        self.assertLess(
            core._platform_key("platforms/android-35"),
            core._platform_key("platforms/android-36.1"),
        )
        self.assertEqual(core._platform_key("platforms/android-Tiramisu"), (-1, -1))


class TestUsageAndWorkflow(unittest.TestCase):
    def test_usage_line_public(self):
        line = core.usage_line(
            {"public": True, "usage": None, "last_minutes": 3}
        )
        self.assertIn("free", line)
        self.assertIn("last build: 3 min", line)

    def test_usage_line_private_with_allowance(self):
        line = core.usage_line(
            {
                "public": False,
                "usage": {"owner": "u", "used": 250.0, "allowance": 2000},
                "last_minutes": None,
            }
        )
        self.assertIn("250 of 2,000 min used", line)
        self.assertIn("1,750 left", line)
        self.assertIn("no earlier build recorded", line)

    def test_workflow_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            self.assertEqual(core.workflow_state(project), "missing")
            wf = project / core.WORKFLOW_REL
            wf.parent.mkdir(parents=True, exist_ok=True)
            wf.write_text(core.workflow_text(), encoding="utf-8")
            self.assertEqual(core.workflow_state(project), "current")
            wf.write_text("name: custom\n", encoding="utf-8")
            self.assertEqual(core.workflow_state(project), "custom")

    def test_failure_summary(self):
        log = (
            "2026-01-01T00:00:00.000Z > Task :app:compileDebugKotlin FAILED\n"
            "2026-01-01T00:00:01.000Z * What went wrong:\n"
            "2026-01-01T00:00:01.000Z Execution failed for task ':app:compileDebugKotlin'.\n"
            "2026-01-01T00:00:01.000Z * Try:\n"
            "2026-01-01T00:00:01.000Z Run with --stacktrace\n"
        )
        summary = core._failure_summary(log)
        self.assertIn("Execution failed for task", summary)
        self.assertNotIn("--stacktrace", summary)


class TestTemplateAndProjects(unittest.TestCase):
    def test_apply_template_never_overwrites_or_copies_workflows(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root / "project"
            source = root / "template"
            (project / "AGENTS.md").parent.mkdir(parents=True, exist_ok=True)
            (project / "AGENTS.md").write_text("existing", encoding="utf-8")

            (source / "AGENTS.md").parent.mkdir(parents=True, exist_ok=True)
            (source / "AGENTS.md").write_text("template", encoding="utf-8")
            (source / "scripts").mkdir(parents=True, exist_ok=True)
            (source / "scripts/helper.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (source / ".github/workflows").mkdir(parents=True, exist_ok=True)
            (source / ".github/workflows/ci.yml").write_text("name: CI\n", encoding="utf-8")

            added, skipped = core._apply_template(project, source)
            self.assertEqual(added, ["scripts/helper.sh"])
            self.assertIn("AGENTS.md", skipped)
            self.assertIn(".github/workflows/ci.yml", skipped)
            self.assertEqual((project / "AGENTS.md").read_text(), "existing")
            self.assertTrue((project / "scripts/helper.sh").exists())
            self.assertFalse((project / ".github/workflows/ci.yml").exists())

    def test_detect_project_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            with self.assertRaises(core.DevError):
                core.detect_project_files(p)
            (p / "gradlew").write_text("#!/bin/sh\n")
            (p / "gradlew.bat").write_text("@echo off\r\n")
            (p / "settings.gradle.kts").write_text("")
            (p / "app").mkdir()
            (p / "app/build.gradle.kts").write_text("")
            core.detect_project_files(p)

    def test_state_and_settings_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "cfg"
            settings_file = state_dir / "settings.json"
            state_file = state_dir / "projects.json"
            proj = Path(tmp) / "MyApp"
            proj.mkdir()
            with (
                mock.patch.object(core.storage, "STATE_DIR", state_dir),
                mock.patch.object(core.storage, "SETTINGS_FILE", settings_file),
                mock.patch.object(core.storage, "STATE_FILE", state_file),
            ):
                core.set_preference("gradle_keep_minutes", 15)
                self.assertEqual(core.preference("gradle_keep_minutes"), 15)
                core.save_project(proj, last_cloud_minutes=2)
                saved = core.project_settings(proj)
                self.assertEqual(saved["name"], "MyApp")
                self.assertEqual(saved["last_cloud_minutes"], 2)
                self.assertTrue(json.loads(settings_file.read_text()))
                recents = core.recent_projects()
                self.assertEqual(len(recents), 1)
                self.assertEqual(recents[0]["name"], "MyApp")

    def test_validate_new_project(self):
        name, pkg, sdk, dest = core.validate_new_project(
            " Demo ", " com.example.demo ", "26", "/tmp/demo"
        )
        self.assertEqual((name, pkg, sdk), ("Demo", "com.example.demo", 26))
        self.assertEqual(dest, Path("/tmp/demo").resolve())
        with self.assertRaises(core.DevError):
            core.validate_new_project("", "com.example.demo", 26, "/tmp/demo")
        with self.assertRaises(core.DevError):
            core.validate_new_project("Demo", "badpkg", 26, "/tmp/demo")
        with self.assertRaises(core.DevError):
            core.validate_new_project("Demo", "com.example.demo", 20, "/tmp/demo")

    def test_find_apk_and_freshness(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            self.assertIsNone(core.find_apk(proj))
            flavor_apk = proj / "app/build/outputs/apk/free/debug/app-free-debug.apk"
            flavor_apk.parent.mkdir(parents=True, exist_ok=True)
            flavor_apk.write_bytes(b"apk")
            self.assertEqual(core.find_apk(proj), flavor_apk)
            fresh = core.apk_freshness(proj)
            self.assertEqual(fresh["path"], flavor_apk)
            self.assertFalse(fresh["stale"])
            src = proj / "app/src/main/java/MainActivity.kt"
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text("class MainActivity", encoding="utf-8")
            # Bump source mtime ahead of APK mtime
            apk_mtime = flavor_apk.stat().st_mtime
            import os
            os.utime(src, (apk_mtime + 10, apk_mtime + 10))
            self.assertTrue(core.apk_freshness(proj)["stale"])

    def test_workflow_includes_gradle_cache(self):
        self.assertIn("gradle/actions/setup-gradle@v4", core.workflow_text())

    def test_git_diff_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp)
            core.init_git(proj)
            core.set_git_identity(proj, "Test User", "test@example.com")
            f = proj / "hello.txt"
            f.write_text("line1\n", encoding="utf-8")
            self.assertIn("+++ new file: hello.txt", core.git_diff(proj, "hello.txt"))
            core.git_commit(proj, "feat: add hello")
            commits = core.git_log(proj)
            self.assertEqual(len(commits), 1)
            self.assertEqual(commits[0]["subject"], "feat: add hello")
            self.assertIn("feat: add hello", core.git_show_commit(proj, commits[0]["hash"]))
            f.write_text("line1\nline2\n", encoding="utf-8")
            self.assertIn("+line2", core.git_diff(proj, "hello.txt"))

    def test_list_adb_devices_parses_models(self):
        sample = (
            "List of devices attached\n"
            "emulator-5554          device product:sdk_gphone model:Pixel_8 device:emu\n"
            "ABC12345               unauthorized usb:1-1\n"
        )
        fake_res = mock.Mock(returncode=0, stdout=sample, stderr="")
        with (
            mock.patch.object(core.build, "find_adb", return_value="/usr/bin/adb"),
            mock.patch.object(core.build, "run", return_value=fake_res),
            mock.patch.object(core.build, "stop_adb"),
        ):
            devices = core.list_adb_devices()
            self.assertEqual(len(devices), 2)
            self.assertEqual(devices[0]["serial"], "emulator-5554")
            self.assertEqual(devices[0]["model"], "Pixel 8")
            self.assertEqual(devices[1]["state"], "unauthorized")

    def test_ensure_signing_config_and_read_signing_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "app_proj"
            gradle = proj / "app/build.gradle.kts"
            gradle.parent.mkdir(parents=True)
            gradle.write_text(
                "plugins {\n    alias(libs.plugins.android.application)\n}\n\n"
                "android {\n    defaultConfig {\n        versionCode = 1\n    }\n"
                "    buildTypes {\n        release {\n            isMinifyEnabled = false\n        }\n    }\n}\n",
                encoding="utf-8",
            )
            self.assertTrue(core.ensure_signing_config(proj))
            text = gradle.read_text(encoding="utf-8")
            self.assertIn("import java.util.Properties", text)
            self.assertIn("versionCode = autoVersionCode", text)
            self.assertIn('providers.gradleProperty("keystorePropertiesFile")', text)
            self.assertEqual(text.count('signingConfig = signingConfigs.getByName("release")'), 2)
            self.assertFalse(core.ensure_signing_config(proj))

            ks_dir = root / "My Data/Android"
            ks_dir.mkdir(parents=True)
            ks = ks_dir / "release.keystore"
            ks.write_bytes(b"dummy")
            ks_props = ks_dir / "keystore.properties"
            ks_props.write_text(
                f"storeFile={ks}\nstorePassword=pw\nkeyAlias=liberated-apps\nkeyPassword=pw\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"ANDROID_KEYSTORE_PROPERTIES": str(ks_props)}, clear=False):
                cfg = core.read_signing_config(proj)
                self.assertIsNotNone(cfg)
                self.assertEqual(cfg["key_alias"], "liberated-apps")
                self.assertEqual(cfg["store_file"], ks)
                dbg = proj / "app/build/outputs/apk/debug/app-debug.apk"
                rel = proj / "app/build/outputs/apk/release/app-release.apk"
                dbg.parent.mkdir(parents=True)
                rel.parent.mkdir(parents=True)
                dbg.write_bytes(b"d")
                rel.write_bytes(b"r")
                self.assertEqual(core.find_apk(proj), rel)


if __name__ == "__main__":
    unittest.main()
