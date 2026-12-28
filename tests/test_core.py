import json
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
                mock.patch.object(core, "STATE_DIR", state_dir),
                mock.patch.object(core, "SETTINGS_FILE", settings_file),
                mock.patch.object(core, "STATE_FILE", state_file),
            ):
                core.set_preference("gradle_keep_minutes", 15)
                self.assertEqual(core.preference("gradle_keep_minutes"), 15)
                core.save_project(proj, last_cloud_minutes=2)
                saved = core.project_settings(proj)
                self.assertEqual(saved["name"], "MyApp")
                self.assertEqual(saved["last_cloud_minutes"], 2)
                self.assertTrue(json.loads(settings_file.read_text()))


if __name__ == "__main__":
    unittest.main()
