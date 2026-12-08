"""Release qualification (ADR 0030): criteria authority, verdict derivation, verification, the harness's
judgement and inspections. The qualification code imports nothing from dev_platform."""

import contextlib
import copy
import io
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qualification"))

import check_criteria  # noqa: E402
import harness  # noqa: E402
import verdict  # noqa: E402
import verify_qualification  # noqa: E402

CRITERIA = json.loads((ROOT / "qualification" / "criteria.json").read_text())
ADR = (ROOT / "docs" / "adr" / "0030-automated-release-qualification.md").read_text()
IDENTITY = {
    "version": "0.18.0",
    "state": "verified",
    "git_tag": "v0.18.0",
    "archive": "dev-platform-0.18.0.tar.gz",
    "source_revision": "a" * 40,
    "archive_sha256": "b" * 64,
    "tree_digest_pin": "c" * 64,
}
RESOLVED = {
    "identity": IDENTITY,
    "trial": False,
    "qualification": {"commit": "d" * 40, "tree": "e" * 40},
    "trigger": {
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
    },
}


def bundle(cell: dict, outcome: str = "pass", **over: object) -> dict:
    cases = {c["id"]: {"outcome": outcome} for c in CRITERIA["every_cell"]}
    for c in CRITERIA["cases"]:
        if c["group"] == cell["group"] and cell["host"] in c["hosts"]:
            cases[c["id"]] = {"outcome": outcome}
    b = {
        "schema": harness.BUNDLE_SCHEMA,
        "cell": cell,
        "release": {k: IDENTITY[k] for k in verdict.RELEASE_KEYS},
        "trial": False,
        "qualification": RESOLVED["qualification"],
        "runner": {"run_id": "7", "run_attempt": "1"},
        "cases": cases,
    }
    b.update(over)
    return b


def all_bundles(outcome: str = "pass") -> dict:
    return {c["cell"]: bundle(c, outcome) for c in harness.cells(CRITERIA)}


class Criteria(unittest.TestCase):
    def test_the_criteria_meet_the_ratified_table(self) -> None:
        table = check_criteria.ratified_table(ADR)
        self.assertEqual(len(table), 11)
        self.assertEqual(table["mobile"], {"macos", "linux"})
        self.assertEqual(check_criteria.check_ratified(CRITERIA, table), [])
        self.assertEqual(check_criteria.check_shape(CRITERIA, ROOT / "qualification" / "consumers"), [])

    def test_a_missing_ratified_criterion_or_host_is_refused(self) -> None:
        table = check_criteria.ratified_table(ADR)
        c = copy.deepcopy(CRITERIA)
        c["criteria"] = [x for x in c["criteria"] if x["id"] != "retention"]
        self.assertIn(
            "ratified criterion retention is not in criteria.json", check_criteria.check_ratified(c, table)
        )
        c = copy.deepcopy(CRITERIA)
        next(x for x in c["criteria"] if x["id"] == "mobile")["hosts"] = ["macos"]
        self.assertTrue(any("lack ratified" in p for p in check_criteria.check_ratified(c, table)))

    def test_a_criterion_without_a_case_on_a_host_is_refused(self) -> None:
        c = copy.deepcopy(CRITERIA)
        c["cases"] = [x for x in c["cases"] if "deps-update" not in x["criteria"]]
        problems = check_criteria.check_ratified(c, check_criteria.ratified_table(ADR))
        self.assertIn("criterion deps-update on linux: no case", problems)

    def test_weakenings(self) -> None:
        base = CRITERIA
        self.assertEqual(check_criteria.weakenings(base, base), {})
        new = copy.deepcopy(base)
        new["cases"] = [c for c in new["cases"] if c["id"] != "android-aar"]
        self.assertEqual(check_criteria.weakenings(base, new), {"android-aar": ["case removed"]})
        new = copy.deepcopy(base)
        case = next(c for c in new["cases"] if c["id"] == "app-host-tests")
        case["hosts"] = ["linux"]
        case["steps"][0]["expect"]["tests_passed"] = 4
        w = check_criteria.weakenings(base, new)["app-host-tests"]
        self.assertTrue(any("hosts removed" in x for x in w) and any("tests_passed" in x for x in w), w)
        new = copy.deepcopy(base)
        case = next(c for c in new["cases"] if c["id"] == "cargo-repo-env")
        del case["steps"][0]["expect"]["output"]
        self.assertIn("cargo-repo-env", check_criteria.weakenings(base, new))
        new = copy.deepcopy(base)
        case = next(c for c in new["cases"] if c["id"] == "cargo-repo-env")
        case["steps"][0]["args"] = ["build", "//:plain"]
        self.assertIn("cargo-repo-env", check_criteria.weakenings(base, new))

    def test_additions_are_not_weakenings(self) -> None:
        new = copy.deepcopy(CRITERIA)
        case = next(c for c in new["cases"] if c["id"] == "cargo-control")
        case["steps"][0]["expect"]["tests_passed"] = 0
        case["steps"].append({"name": "more", "do": "dp", "args": ["doctor"], "expect": {"exit": 0}})
        new["cases"].append(copy.deepcopy(case) | {"id": "another"})
        self.assertEqual(check_criteria.weakenings(CRITERIA, new), {})

    def test_qualification_code_is_independent(self) -> None:
        self.assertEqual(check_criteria.check_imports(ROOT / "qualification"), [])
        probe = (
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import harness, verdict, verify_qualification, check_criteria; "
            "sys.exit(any(m.split('.')[0] == 'dev_platform' for m in sys.modules))"
        )
        r = subprocess.run(
            [sys.executable, "-I", "-c", probe, str(ROOT / "qualification")], cwd=tempfile.mkdtemp()
        )
        self.assertEqual(r.returncode, 0)

    def test_the_workflow_runs_every_cell(self) -> None:
        wf = (ROOT / ".github" / "workflows" / "qualify-release.yml").read_text()
        self.assertEqual(check_criteria.check_workflow(CRITERIA, wf), [])
        self.assertTrue(
            check_criteria.check_workflow(CRITERIA, wf.replace("- {cell: models-macos", "- {cell: x"))
        )

    def test_the_checker_passes_on_this_tree(self) -> None:
        r = subprocess.run(
            [sys.executable, "-I", str(ROOT / "qualification" / "check_criteria.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class Verdict(unittest.TestCase):
    def test_qualified_only_when_every_required_case_passes(self) -> None:
        v = verdict.derive(CRITERIA, RESOLVED, all_bundles())
        self.assertEqual((v["state"], v["complete"], v["recordable"]), ("qualified", True, True))
        self.assertTrue(all(c["state"] == "pass" for c in v["criteria"].values()))

    def test_a_failure_is_not_qualified(self) -> None:
        b = all_bundles()
        b["app-linux"]["cases"]["android-aar"] = {"outcome": "fail"}
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual((v["state"], v["complete"]), ("not-qualified", True))
        self.assertEqual(v["criteria"]["mobile"]["state"], "fail")

    def test_an_error_or_missing_cell_is_incomplete_never_a_pass(self) -> None:
        b = all_bundles()
        b["app-linux"]["cases"]["android-aar"] = {"outcome": "error"}
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual((v["state"], v["complete"]), ("incomplete", False))
        b = all_bundles()
        del b["models-macos"]
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual(v["state"], "incomplete")
        self.assertEqual(v["criteria"]["retention"]["state"], "incomplete")
        b = all_bundles()
        del b["cargo-linux"]["cases"]["crate-universe"]
        self.assertEqual(verdict.derive(CRITERIA, RESOLVED, b)["state"], "incomplete")

    def test_failure_and_incompleteness_stay_distinct(self) -> None:
        b = all_bundles()
        b["app-linux"]["cases"]["android-aar"] = {"outcome": "fail"}
        del b["models-macos"]
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual((v["state"], v["complete"]), ("not-qualified", False))

    def test_root_failures_are_told_from_dependents_without_changing_the_verdict(self) -> None:
        b = all_bundles()
        b["app-linux"]["cases"]["consumer-setup"] = {"outcome": "fail"}
        b["app-linux"]["cases"]["android-aar"] = {"outcome": "fail", "blocked_by": "setup:app"}
        b["app-linux"]["cases"]["ios"] = {
            "outcome": "pass",
            "blocked_by": "setup:app",
        }  # it passed: not a failure
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual((v["state"], v["complete"]), ("not-qualified", True))
        self.assertEqual(v["criteria"]["mobile"]["state"], "fail")  # a dependent still never passes
        f = v["failures"]
        self.assertEqual(f["roots"], [{"case": "consumer-setup", "cell": "app-linux", "outcome": "fail"}])
        self.assertEqual(
            f["dependent"],
            [{"case": "android-aar", "cell": "app-linux", "outcome": "fail",
              "root": {"case": "consumer-setup", "cell": "app-linux"}}],
        )  # fmt: skip

    def test_a_failure_without_a_failed_prerequisite_is_a_root(self) -> None:
        b = all_bundles()
        b["app-linux"]["cases"]["android-aar"] = {"outcome": "fail"}
        f = verdict.derive(CRITERIA, RESOLVED, b)["failures"]
        self.assertEqual((len(f["roots"]), f["dependent"]), (1, []))

    def test_a_preflight_failure_is_one_root_for_its_cell(self) -> None:
        b = all_bundles()
        for cid, c in b["cargo-linux"]["cases"].items():
            b["cargo-linux"]["cases"][cid] = {"outcome": "error", "blocked_by": "preflight"}
        f = verdict.derive(CRITERIA, RESOLVED, b)["failures"]
        self.assertEqual(f["roots"], [{"case": "preflight", "cell": "cargo-linux", "outcome": "error"}])
        self.assertTrue(f["dependent"])

    def test_foreign_bundles_are_rejected(self) -> None:
        for over in (
            {"release": {**{k: IDENTITY[k] for k in verdict.RELEASE_KEYS}, "archive_sha256": "f" * 64}},
            {"runner": {"run_id": "8", "run_attempt": "1"}},
            {"trial": True},
            {"qualification": {"commit": "0" * 40, "tree": "e" * 40}},
        ):
            b = all_bundles()
            b["app-linux"] = bundle(b["app-linux"]["cell"], **over)
            v = verdict.derive(CRITERIA, RESOLVED, b)
            self.assertEqual(v["state"], "incomplete", over)
            self.assertIn("app-linux", v["rejected_bundles"])
        b = all_bundles()
        b["app-linux"] = b["app-macos"]
        self.assertIn("app-linux", verdict.derive(CRITERIA, RESOLVED, b)["rejected_bundles"])

    def test_diagnostic_bundles_never_count_toward_a_recordable_verdict(self) -> None:
        b = all_bundles()
        b["app-linux"] = bundle(b["app-linux"]["cell"], diagnostic=["manifest"])
        v = verdict.derive(CRITERIA, RESOLVED, b)
        self.assertEqual(v["state"], "incomplete")
        self.assertIn("app-linux", v["rejected_bundles"])

    def test_a_trial_is_not_recordable(self) -> None:
        resolved = {**RESOLVED, "trial": True}
        b = {k: {**x, "trial": True} for k, x in all_bundles().items()}
        self.assertFalse(verdict.derive(CRITERIA, resolved, b)["recordable"])


class Verify(unittest.TestCase):
    def package(self, outcome: str = "pass") -> Path:
        d = Path(tempfile.mkdtemp())
        (d / "resolved.json").write_text(json.dumps(RESOLVED))
        for cell, b in all_bundles(outcome).items():
            (d / "cells" / cell / "logs").mkdir(parents=True)
            (d / "cells" / cell / "cell.json").write_text(json.dumps(b))
            (d / "cells" / cell / "logs" / "001.log").write_text("output\n")
        out = d / "verdict.json"
        with contextlib.redirect_stdout(io.StringIO()):
            verdict.main(
                ["--resolved", str(d / "resolved.json"), "--bundles", str(d / "cells"), "--out", str(out)]
            )
        return d

    def verify(self, d: Path) -> list[str]:
        return verify_qualification.verify(
            d, IDENTITY, ROOT / "qualification" / "criteria.json", "o/r", False
        )[1]

    def test_a_recorded_verdict_verifies(self) -> None:
        d = self.package()
        self.assertEqual(self.verify(d), [])
        self.assertEqual(json.loads((d / "verdict.json").read_text())["state"], "qualified")

    def test_tampered_evidence_is_refused(self) -> None:
        d = self.package()
        (d / "cells" / "app-linux" / "logs" / "001.log").write_text("edited\n")
        self.assertIn("app-linux: files differ from the verdict's digests", self.verify(d))
        d = self.package()
        (d / "cells" / "app-linux" / "logs" / "extra.log").write_text("added\n")
        self.assertIn("app-linux: files differ from the verdict's digests", self.verify(d))

    def test_a_changed_outcome_is_refused(self) -> None:
        d = self.package()
        v = json.loads((d / "verdict.json").read_text())
        v["required"][0]["outcome"] = "fail"
        (d / "verdict.json").write_text(json.dumps(v))
        self.assertIn("re-derived required differs from the recorded verdict", self.verify(d))

    def test_another_identity_and_a_trial_are_refused(self) -> None:
        d = self.package()
        p = verify_qualification.verify(
            d,
            {**IDENTITY, "tree_digest_pin": "0" * 64},
            ROOT / "qualification" / "criteria.json",
            "o/r",
            False,
        )[1]
        self.assertIn("the verdict's release is not releases/<version>/identity.json", p)
        d = Path(tempfile.mkdtemp())
        (d / "resolved.json").write_text(json.dumps({**RESOLVED, "trial": True}))
        (d / "cells").mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            verdict.main(
                [
                    "--resolved",
                    str(d / "resolved.json"),
                    "--bundles",
                    str(d / "cells"),
                    "--out",
                    str(d / "verdict.json"),
                ]
            )
        self.assertIn("a trial run (pull request) is never recorded", self.verify(d))


class Resolve(unittest.TestCase):
    def test_only_main_qualifies(self) -> None:
        root = ROOT
        _, trial, _ = harness.choose_version({"GITHUB_EVENT_NAME": "pull_request"}, {}, root, None)
        self.assertTrue(trial)
        env = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main"}
        self.assertEqual(harness.choose_version(env, {}, root, "0.18.0")[:2], ("0.18.0", False))
        with self.assertRaises(harness.Refused):
            harness.choose_version(env | {"GITHUB_REF": "refs/heads/x"}, {}, root, "0.18.0")
        with self.assertRaises(harness.Refused):
            harness.choose_version(env, {}, root, "latest")
        push = {"GITHUB_EVENT_NAME": "push", "GITHUB_REF": "refs/heads/main"}
        ev = {"commits": [{"added": ["releases/0.19.0/identity.json", "releases/0.19.0/README.md"]}]}
        self.assertEqual(harness.choose_version(push, ev, root, None)[0], "0.19.0")
        self.assertIsNone(harness.choose_version(push, {"commits": [{"added": ["x"]}]}, root, None)[0])
        two = {"commits": [{"added": ["releases/0.19.0/identity.json", "releases/0.19.1/identity.json"]}]}
        with self.assertRaises(harness.Refused):
            harness.choose_version(push, two, root, None)

    def test_a_merge_commit_that_adds_a_record_is_found_by_the_comparison(self) -> None:
        ev = {"before": "a" * 40, "after": "b" * 40, "commits": [{"added": []}]}
        cmp = {"files": [{"filename": "releases/0.19.0/identity.json", "status": "added"},
                         {"filename": "releases/0.18.0/identity.json", "status": "modified"}]}  # fmt: skip
        with mock.patch.object(harness, "_gh_json", return_value=cmp) as gh:
            self.assertEqual(harness.versions_added(ev, "o/r"), ["0.19.0"])
        self.assertIn(f"repos/o/r/compare/{'a' * 40}...{'b' * 40}", gh.call_args[0][0][1])
        with mock.patch.object(harness, "_gh_json") as gh:
            self.assertEqual(harness.versions_added({"commits": []}, "o/r"), [])  # no revisions: no call
        gh.assert_not_called()

    def test_identity_checks(self) -> None:
        self.assertEqual(harness.check_identity(IDENTITY, "0.18.0"), [])
        self.assertTrue(harness.check_identity({**IDENTITY, "state": "failed"}, "0.18.0"))
        self.assertTrue(harness.check_identity(IDENTITY, "0.18.1"))
        real = json.loads((ROOT / "releases" / "0.18.0" / "identity.json").read_text())
        self.assertEqual(harness.check_identity(real, "0.18.0"), [])

    def test_cells(self) -> None:
        cells = {c["cell"]: c for c in harness.cells(CRITERIA)}
        self.assertEqual(cells["app-macos"]["runs_on"], "xcode-27")
        self.assertTrue(cells["verify-linux"]["user_namespaces"])
        self.assertFalse(cells["verify-macos"]["user_namespaces"])
        self.assertTrue(cells["app-linux"]["user_namespaces"])


class Judge(unittest.TestCase):
    def test_expectations(self) -> None:
        rec = {"verified": True, "cargo_invocations": []}
        self.assertEqual(
            harness.judge({"exit": 0, "verified": True, "cargo_invocations": 0}, 0, "", rec, {}), []
        )
        self.assertTrue(harness.judge({"exit": 0}, 1, "", rec, {}))
        self.assertTrue(harness.judge({"exit": "nonzero"}, 0, "", rec, {}))
        self.assertTrue(harness.judge({"verified": True}, 0, "", None, {}))
        two = {"verified": False, "cargo_invocations": [{}, {}]}
        self.assertEqual(harness.judge({"cargo_invocations": {"min": 2}}, 1, "", two, {}), [])
        self.assertTrue(harness.judge({"cargo_invocations": {"min": 3}}, 1, "", two, {}))
        self.assertEqual(
            harness.judge({"tests_passed": 2}, 0, "//a PASSED in 1s\n//b PASSED in 2s", rec, {}), []
        )
        self.assertTrue(harness.judge({"output": "refused"}, 1, "fine", rec, {}))
        self.assertTrue(harness.judge({"not_output": "reachable"}, 1, "network was reachable", rec, {}))
        self.assertTrue(harness.judge({"bogus": 1}, 0, "", rec, {}))
        x = {"verified": True, "xcode": {"developer_dir": "/A", "build": "27B52"}}
        self.assertEqual(harness.judge({"xcode_pinned": True}, 0, "", x, {"xcode_pin_build": "27B52"}), [])
        self.assertTrue(harness.judge({"xcode_pinned": True}, 0, "", x, {"xcode_pin_build": "27C1"}))

    def test_the_lock_edit(self) -> None:
        lock = json.dumps(
            {
                "crates": [
                    {"name": "itoa", "version": "1.0.19", "sha256": "3" * 64},
                    {"name": "x", "sha256": "4" * 64},
                ]
            },
            indent=1,
            sort_keys=True,
        )
        edited = json.loads(harness._corrupt(lock, "itoa", "sha256"))
        self.assertEqual(edited["crates"][0]["sha256"], "1" + "3" * 63)
        self.assertEqual(edited["crates"][1]["sha256"], "4" * 64)
        self.assertEqual(
            json.loads(harness._corrupt(lock, "itoa", "version"))["crates"][0]["version"], "0.0.1"
        )
        self.assertEqual(harness._corrupt(lock, "absent", "sha256"), lock)


def elf(machine: int, aligns: list[int]) -> bytes:
    """A minimal ELF64 little-endian header with LOAD program headers."""
    ph = b"".join(struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 0, 0, a) for a in aligns)
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", head, 18, machine)
    struct.pack_into("<Q", head, 32, 64)
    struct.pack_into("<HH", head, 54, 56, len(aligns))
    return bytes(head) + ph


def macho(platform: int) -> bytes:
    cmd = struct.pack("<IIIIII", 0x32, 24, platform, 0, 0, 0)
    return b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", 0, 0, 0, 1, len(cmd), 0, 0) + cmd


def ar(*members: bytes) -> bytes:
    out = b"!<arch>\n"
    for i, m in enumerate(members):
        out += f"o{i}.o/".ljust(16).encode() + b" " * 32 + str(len(m)).ljust(10).encode() + b"`\n" + m
        out += b"\n" if len(m) % 2 else b""
    return out


class Inspect(unittest.TestCase):
    def test_elf(self) -> None:
        f = harness.elf_facts(elf(183, [16384, 16384]))
        self.assertEqual((f["machine"], f["load_align"]), ("aarch64", [16384, 16384]))
        d = Path(tempfile.mkdtemp())
        (d / "a.so").write_bytes(elf(183, [16384]))
        self.assertTrue(
            harness.inspect_files(
                "elf", [d / "a.so"], {"files": 1, "machine": "aarch64", "page_size": 16384}
            )[0]
        )
        (d / "a.so").write_bytes(elf(183, [4096]))
        self.assertFalse(
            harness.inspect_files(
                "elf", [d / "a.so"], {"files": 1, "machine": "aarch64", "page_size": 16384}
            )[0]
        )
        (d / "a.so").write_bytes(elf(62, [16384]))
        self.assertFalse(
            harness.inspect_files(
                "elf", [d / "a.so"], {"files": 1, "machine": "aarch64", "page_size": 16384}
            )[0]
        )

    def test_macho(self) -> None:
        self.assertEqual(harness.macho_platforms(macho(2)), [2])
        self.assertEqual(harness.macho_platforms(ar(macho(7), macho(7))), [7])
        self.assertEqual(harness.macho_platforms(ar(macho(2), macho(7))), [2, 7])
        d = Path(tempfile.mkdtemp())
        (d / "lib.a").write_bytes(ar(macho(2)))
        self.assertTrue(harness.inspect_files("macho", [d / "lib.a"], {"files": 1, "platform": 2})[0])
        self.assertFalse(harness.inspect_files("macho", [d / "lib.a"], {"files": 1, "platform": 7})[0])

    def test_jnilibs(self) -> None:
        d = Path(tempfile.mkdtemp()) / "jniLibs"
        for abi, m in (("arm64-v8a", 183), ("x86_64", 62)):
            (d / abi).mkdir(parents=True)
            (d / abi / "libarith.so").write_bytes(elf(m, [16384]))
        want = {
            "abis": {"arm64-v8a": "aarch64", "x86_64": "x86_64"},
            "soname": "libarith.so",
            "page_size": 16384,
        }
        self.assertTrue(harness.inspect_files("jnilibs", [d], want)[0])
        (d / "x86_64" / "libarith.so").write_bytes(elf(183, [16384]))
        self.assertFalse(harness.inspect_files("jnilibs", [d], want)[0])

    def test_aar(self) -> None:
        import zipfile

        d = Path(tempfile.mkdtemp())
        with zipfile.ZipFile(d / "a.aar", "w") as z:
            for n in ("AndroidManifest.xml", "jni/arm64-v8a/libarith.so"):
                z.writestr(n, b"x")
        want = {"entries": ["AndroidManifest.xml", "jni/arm64-v8a/libarith.so", "jni/x86_64/libarith.so"]}
        self.assertFalse(harness.inspect_files("aar", [d / "a.aar"], want)[0])
        self.assertFalse(harness.inspect_files("aar", [], want)[0])


if __name__ == "__main__":
    unittest.main()
