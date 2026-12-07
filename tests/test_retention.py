import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from dev_platform import bazelconf, retention
from dev_platform.errors import ConfigError

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "toolchains" / "manifest.json").read_text())
APACHE = (
    b"                                 Apache License\n                           Version 2.0, January 2004\n"
)


def archive(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def source(
    data: bytes, retain: dict | None = None, url: str = "https://codeload.github.com/o/r/tar.gz/c"
) -> dict:
    src: dict = {"url": url, "sha256": hashlib.sha256(data).hexdigest()}
    if retain is not None:
        src["retain"] = retain
    return src


RETAIN = {"license": "Apache-2.0", "license_file": "LICENSE", "release": "0.18.0"}


class Policy(unittest.TestCase):
    def test_the_manifest_satisfies_the_policy(self):
        self.assertEqual(retention.problems(MANIFEST), [])

    def test_every_commit_archive_of_the_manifest_is_retained(self):
        found = [s for _, s in retention.sources(MANIFEST) if retention.unstable(s["url"])]
        self.assertTrue(found)
        self.assertTrue(all("retain" in s for s in found))

    def test_a_published_file_needs_no_retention(self):
        src = source(b"x", url="https://github.com/o/r/releases/download/v1/x.tar.gz")
        self.assertEqual(retention.problems({"t": {"source": {"h": src}}}), [])

    def test_an_unretained_commit_archive_is_refused(self):
        for url in ("https://codeload.github.com/o/r/tar.gz/c", "https://github.com/o/r/archive/c.tar.gz"):
            errs = retention.problems({"t": {"source": {"h": source(b"x", url=url)}}})
            self.assertTrue(any("must be retained" in e for e in errs), errs)

    def test_a_licence_outside_the_policy_is_refused(self):
        errs = retention.problems({"t": {"source": {"h": source(b"x", dict(RETAIN, license="Proprietary"))}}})
        self.assertTrue(any("not one the policy redistributes" in e for e in errs), errs)

    def test_retain_records_are_complete_and_well_formed(self):
        for bad in (
            {"license": "Apache-2.0", "release": "0.18.0"},
            dict(RETAIN, release="next"),
            dict(RETAIN, license_file="sub/LICENSE"),
            dict(RETAIN, extra=1),
        ):
            self.assertTrue(retention.problems({"t": {"source": {"h": source(b"x", bad)}}}), bad)

    def test_profiles_refuse_an_unretained_commit_archive(self):
        m = json.loads(json.dumps(MANIFEST))
        pname = "rust-aarch64-none-verify-bazel-9.3"
        for src in m["profiles"][pname]["tools"]["leanpkg-qq"]["source"].values():
            del src["retain"]
        errs = bazelconf.validate_profile(m, pname)
        self.assertTrue(any("leanpkg-qq" in e and "must be retained" in e for e in errs), errs)


class Urls(unittest.TestCase):
    def test_upstream_first_then_the_releases_copy(self):
        src = source(b"x", RETAIN)
        self.assertEqual(
            retention.urls(src),
            [
                src["url"],
                f"https://github.com/syncom-systems/dev-platform/releases/download/v0.18.0/upstream-{src['sha256']}.tar.gz",
            ],
        )
        self.assertEqual(retention.urls(source(b"x")), [source(b"x")["url"]])

    def test_lean_packages_are_rendered_with_both_urls(self):
        prof = MANIFEST["profiles"]["rust-aarch64-none-verify-bazel-9.3"]
        text = bazelconf.verify_declaration(prof, "//x:verify.bzl")
        src = prof["tools"]["leanpkg-mathlib"]["source"]["darwin-arm64"]
        self.assertIn(f"urls = {json.dumps(retention.urls(src))}", text)
        self.assertNotIn(" url = ", text.split("verify.lean_package", 1)[1])


class Collect(unittest.TestCase):
    def manifest(self, data: bytes, **retain) -> dict:
        src = source(data, dict(RETAIN, **retain))
        return {"profiles": {"p": {"tools": {"a": {"source": {"h1": src, "h2": dict(src)}}}}}}

    def fetcher(self, data: bytes):
        def fetch(_url, sha, dest):
            if hashlib.sha256(data).hexdigest() != sha:
                raise ConfigError(["hash mismatch"])
            Path(dest).write_bytes(data)

        return fetch

    def test_collects_one_copy_and_its_provenance(self):
        data = archive({"r-c/LICENSE": APACHE, "r-c/A.lean": b"theorem t : True := trivial\n"})
        m = self.manifest(data)
        with tempfile.TemporaryDirectory() as td:
            rec = retention.collect(m, "0.18.0", Path(td), fetch=self.fetcher(data))
            sha = hashlib.sha256(data).hexdigest()
            self.assertEqual([e["sha256"] for e in rec["artifacts"]], [sha])
            e = rec["artifacts"][0]
            self.assertEqual(len(e["pinned_by"]), 2)
            self.assertEqual(e["license_file_sha256"], hashlib.sha256(APACHE).hexdigest())
            self.assertEqual((Path(td) / e["asset"]).read_bytes(), data)
            on_disk = json.loads((Path(td) / "dev-platform-0.18.0.retained.json").read_text())
            self.assertEqual(on_disk, rec)
            self.assertEqual(retention.check_record(m, "0.18.0", rec, {e["asset"]: sha}), [])
            self.assertTrue(retention.check_record(m, "0.18.0", rec, {e["asset"]: "0" * 64}))
            self.assertTrue(retention.check_record(m, "0.18.0", {**rec, "artifacts": []}, {e["asset"]: sha}))
            forged = {**rec, "artifacts": [dict(e, license="MIT")]}
            self.assertTrue(
                any("license" in x for x in retention.check_record(m, "0.18.0", forged, {e["asset"]: sha}))
            )
            bare = {**rec, "artifacts": [{k: v for k, v in e.items() if k != "license_file_sha256"}]}
            self.assertTrue(retention.check_record(m, "0.18.0", bare, {e["asset"]: sha}))

    def test_another_releases_artifacts_are_not_collected(self):
        data = archive({"r-c/LICENSE": APACHE})
        with tempfile.TemporaryDirectory() as td:
            rec = retention.collect(
                self.manifest(data, release="0.17.0"), "0.18.0", Path(td), self.fetcher(data)
            )
            self.assertEqual(rec["artifacts"], [])

    def test_a_licence_file_that_is_not_the_declared_licence_is_refused(self):
        data = archive({"r-c/LICENSE": b"All rights reserved.\n"})
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ConfigError) as cm:
            retention.collect(self.manifest(data), "0.18.0", Path(td), fetch=self.fetcher(data))
        self.assertIn("is not the Apache-2.0 licence", str(cm.exception))

    def test_an_archive_without_its_licence_file_is_refused(self):
        data = archive({"r-c/README": b"x"})
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ConfigError) as cm:
            retention.collect(self.manifest(data), "0.18.0", Path(td), fetch=self.fetcher(data))
        self.assertIn("no top-level LICENSE", str(cm.exception))

    def test_the_same_bytes_with_different_retention_are_refused(self):
        data = archive({"r-c/LICENSE": APACHE})
        m = self.manifest(data)
        m["profiles"]["p"]["tools"]["a"]["source"]["h2"]["retain"] = dict(RETAIN, license="MIT")
        with self.assertRaises(ConfigError):
            retention.retained(m)


if __name__ == "__main__":
    unittest.main()
