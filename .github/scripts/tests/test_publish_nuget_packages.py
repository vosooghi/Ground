from __future__ import annotations

import importlib.util
import tempfile
import unittest
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "publish-nuget-packages.py"
SPEC = importlib.util.spec_from_file_location("publish_nuget_packages", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class PublishNuGetPackagesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.artifacts = Path(self.temp.name)
        self.package_path = self.artifacts / "Ground.Sample.10.0.3.nupkg"
        nuspec = """<?xml version="1.0"?>
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>Ground.Sample</id>
    <version>10.0.3</version>
    <authors>Test</authors>
    <description>Sample package</description>
  </metadata>
</package>"""
        with zipfile.ZipFile(self.package_path, "w") as archive:
            archive.writestr("Ground.Sample.nuspec", nuspec)
            archive.writestr("lib/net10.0/Ground.Sample.dll", b"test")
        self.packages = MODULE.load_packages(self.artifacts, "10.0.3")

    def tearDown(self):
        self.temp.cleanup()

    def test_dry_run_does_not_push(self):
        with patch.object(MODULE, "push_package") as push:
            results = MODULE.process_packages(
                self.packages, "10.0.3", True, None,
                MODULE.DEFAULT_SOURCE, 10,
            )
        push.assert_not_called()
        self.assertEqual(results[0].status, "Dry run")

    def test_existing_package_is_skipped(self):
        with patch.object(MODULE, "get_flat_container_base", return_value="https://flat"), \
             patch.object(MODULE, "package_exists", return_value=True), \
             patch.object(MODULE, "push_package") as push:
            results = MODULE.process_packages(
                self.packages, "10.0.3", False, "secret",
                MODULE.DEFAULT_SOURCE, 10,
            )
        push.assert_not_called()
        self.assertEqual(results[0].status, "Already present")

    def test_successful_push_is_reported(self):
        with patch.object(MODULE, "get_flat_container_base", return_value="https://flat"), \
             patch.object(MODULE, "package_exists", return_value=False), \
             patch.object(MODULE, "push_package", return_value=(True, "accepted")):
            results = MODULE.process_packages(
                self.packages, "10.0.3", False, "secret",
                MODULE.DEFAULT_SOURCE, 10,
            )
        self.assertEqual(results[0].status, "Published")

    def test_failed_push_is_reported_when_package_remains_absent(self):
        with patch.object(MODULE, "get_flat_container_base", return_value="https://flat"), \
             patch.object(MODULE, "package_exists", side_effect=[False, False]), \
             patch.object(MODULE, "push_package", return_value=(False, "unauthorized")):
            results = MODULE.process_packages(
                self.packages, "10.0.3", False, "secret",
                MODULE.DEFAULT_SOURCE, 10,
            )
        self.assertEqual(results[0].status, "Failed")

    def test_failed_push_but_package_now_exists_is_reported_as_present(self):
        with patch.object(MODULE, "get_flat_container_base", return_value="https://flat"), \
             patch.object(MODULE, "package_exists", side_effect=[False, True]), \
             patch.object(MODULE, "push_package", return_value=(False, "conflict")):
            results = MODULE.process_packages(
                self.packages, "10.0.3", False, "secret",
                MODULE.DEFAULT_SOURCE, 10,
            )
        self.assertEqual(results[0].status, "Already present")

    def test_all_packages_are_attempted_after_one_failure(self):
        second_path = self.artifacts / "Ground.Other.10.0.3.nupkg"
        nuspec = """<?xml version="1.0"?>
<package xmlns="http://schemas.microsoft.com/packaging/2013/05/nuspec.xsd">
  <metadata>
    <id>Ground.Other</id>
    <version>10.0.3</version>
    <authors>Test</authors>
    <description>Other sample package</description>
  </metadata>
</package>"""
        with zipfile.ZipFile(second_path, "w") as archive:
            archive.writestr("Ground.Other.nuspec", nuspec)
            archive.writestr("lib/net10.0/Ground.Other.dll", b"test")

        packages = MODULE.load_packages(self.artifacts, "10.0.3")
        attempted = []

        def fake_push(package, api_key, source, timeout):
            attempted.append(package.package_id)
            if package.package_id == "Ground.Sample":
                return False, "simulated failure"
            return True, "accepted"

        with patch.object(MODULE, "get_flat_container_base", return_value="https://flat"), \
             patch.object(MODULE, "package_exists", side_effect=[False, False, False, False]), \
             patch.object(MODULE, "push_package", side_effect=fake_push):
            results = MODULE.process_packages(
                packages, "10.0.3", False, "secret",
                MODULE.DEFAULT_SOURCE, 10,
            )

        self.assertEqual(attempted, ["Ground.Other", "Ground.Sample"])
        self.assertEqual(len(results), 2)
        self.assertIn("Failed", [result.status for result in results])
        self.assertIn("Published", [result.status for result in results])

    def test_missing_api_key_marks_every_package_failed(self):
        results = MODULE.process_packages(
            self.packages, "10.0.3", False, None,
            MODULE.DEFAULT_SOURCE, 10,
        )
        self.assertEqual(results[0].status, "Failed")
        self.assertIn("NUGET_API_KEY is missing", results[0].details)

    def test_summary_contains_counts_and_failure(self):
        results = [
            MODULE.Result("Ground.A", "10.0.3", "A.nupkg", "Published", "ok"),
            MODULE.Result("Ground.B", "10.0.3", "B.nupkg", "Failed", "denied"),
        ]
        report = MODULE.write_summary(results, "10.0.3", "Publish", None)
        self.assertIn("Published:** 1", report)
        self.assertIn("Failed:** 1", report)
        self.assertIn("Outcome: FAILED", report)


if __name__ == "__main__":
    unittest.main()
