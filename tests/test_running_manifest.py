"""`dev-platform bazel` and `deps` find the manifest of the release that runs, installed or checked out."""

import json
import tempfile
import unittest
from pathlib import Path

from dev_platform import __version__, cli
from dev_platform.errors import ConfigError

MANIFEST = json.loads((Path(__file__).resolve().parents[1] / "toolchains" / "manifest.json").read_text())


class RunningManifest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def test_checkout_manifest(self) -> None:
        (self.tmp / "toolchains").mkdir()
        (self.tmp / "toolchains" / "manifest.json").write_text(json.dumps(MANIFEST))
        self.assertEqual(cli.running_manifest(None, self.tmp)["profiles"].keys(), MANIFEST["profiles"].keys())

    def test_installed_release_manifest(self) -> None:
        """An installed release (store or Homebrew libexec) holds src/, release.json and the SBOM, no toolchains/."""
        doc = {"platform": {"name": "dev-platform", "version": __version__}, "toolchains": MANIFEST}
        (self.tmp / "release.json").write_text(json.dumps(doc))
        self.assertEqual(cli.running_manifest(None, self.tmp)["profiles"].keys(), MANIFEST["profiles"].keys())

    def test_another_release_is_refused(self) -> None:
        doc = {"platform": {"name": "dev-platform", "version": "0.0.1"}, "toolchains": MANIFEST}
        (self.tmp / "release.json").write_text(json.dumps(doc))
        with self.assertRaisesRegex(ConfigError, "not the release that is running"):
            cli.running_manifest(None, self.tmp)

    def test_neither(self) -> None:
        with self.assertRaisesRegex(ConfigError, "pass --manifest"):
            cli.running_manifest(None, self.tmp)

    def test_explicit_missing(self) -> None:
        with self.assertRaisesRegex(ConfigError, "no toolchain manifest"):
            cli.running_manifest(self.tmp / "m.json", self.tmp)


if __name__ == "__main__":
    unittest.main()
