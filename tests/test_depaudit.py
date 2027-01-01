"""`deps audit`, `deps inventory` and the lock's dependency submission (ADR 0035 decision 7), against invented
advisory and index answers. A finding has no off switch: the tests pin that there is none."""

import json
import unittest

from dev_platform import depaudit as A
from dev_platform import deps, pydeps
from dev_platform.errors import ConfigError

LOCK = {
    "roots": [{"id": "serde 1.0.0"}],
    "crates": [
        {"id": "serde 1.0.0", "name": "serde", "version": "1.0.0", "sha256": "a" * 64, "source": "https://static.crates.io/serde-1.0.0.crate"},
        {"id": "old 0.1.0", "name": "old", "version": "0.1.0", "sha256": "b" * 64, "source": "https://static.crates.io/old-0.1.0.crate"},
    ],
    "python": {
        "roots": [{"id": "idna 3.0"}],
        "distributions": [
            {"id": "idna 3.0", "name": "idna", "version": "3.0",
             "wheels": {"any": {"filename": "idna-3.0-py3-none-any.whl", "sha256": "c" * 64, "url": "https://files.pythonhosted.org/idna-3.0-py3-none-any.whl"}}},
        ],
    },
    "npm": {
        "directories": {
            "web": {
                "roots": [{"id": "@scope/tool@2.0.0"}],
                "packages": [
                    {"id": "@scope/tool@2.0.0", "name": "@scope/tool", "version": "2.0.0", "integrity": "sha512-x", "tarball": "https://registry.npmjs.org/@scope/tool/-/tool-2.0.0.tgz"},
                    {"id": "leftpad@1.0.0", "name": "leftpad", "version": "1.0.0", "integrity": "sha512-y", "tarball": "https://registry.npmjs.org/leftpad/-/leftpad-1.0.0.tgz", "deprecated": "use String.prototype.padStart"},
                ],
            },
            "tools": {
                "roots": [],
                "packages": [
                    {"id": "leftpad@1.0.0", "name": "leftpad", "version": "1.0.0", "integrity": "sha512-y", "tarball": "https://registry.npmjs.org/leftpad/-/leftpad-1.0.0.tgz", "deprecated": "use String.prototype.padStart"},
                ],
            },
        }
    },
}  # fmt: skip


class Sources:
    """OSV and the package indexes, invented. `vulns`: (ecosystem, name) -> advisory documents."""

    def __init__(self, vulns=None, yanked_crates=(), yanked_wheels=(), down=()):
        self.vulns, self.yanked_crates, self.yanked_wheels, self.down = (
            vulns or {},
            yanked_crates,
            yanked_wheels,
            down,
        )
        self.queries = []

    def __call__(self, url, data=None, accept=None):
        if any(url.startswith(d) for d in self.down):
            raise OSError("connection refused")
        if url == A.OSV_BATCH:
            qs = json.loads(data)["queries"]
            self.queries += qs
            return json.dumps(
                {"results": [{"vulns": [{"id": v["id"]} for v in self.vulns.get((q["package"]["ecosystem"], q["package"]["name"]), [])]} for q in qs]}
            ).encode()  # fmt: skip
        if url.startswith(A.OSV_VULN):
            vid = url[len(A.OSV_VULN) :]
            return json.dumps(next(v for vs in self.vulns.values() for v in vs if v["id"] == vid)).encode()
        if url.startswith(deps.INDEX):
            name = url.rsplit("/", 1)[-1]
            c = next(c for c in LOCK["crates"] if c["name"] == name)
            return (json.dumps({"vers": c["version"], "yanked": name in self.yanked_crates}) + "\n").encode()
        if url.startswith(pydeps.INDEX):
            return json.dumps({"files": [{"filename": "idna-3.0-py3-none-any.whl", "yanked": "idna" in self.yanked_wheels}]}).encode()  # fmt: skip
        raise AssertionError(url)


def vuln(vid, eco, name, fixed=None, informational=None, **more):
    affected = {"package": {"ecosystem": eco, "name": name}, "ranges": [{"events": [{"introduced": "0"}, *([{"fixed": fixed}] if fixed else [])]}]}  # fmt: skip
    if informational:
        affected["database_specific"] = {"informational": informational}
    return {
        "id": vid,
        "summary": f"{vid} in {name}",
        "aliases": ["CVE-2027-0001"],
        "affected": [affected],
        **more,
    }


class Components(unittest.TestCase):
    def test_every_ecosystem_once_with_purls(self):
        comps = A.components(LOCK)
        self.assertEqual(
            [(c["ecosystem"], c["name"], c["direct"]) for c in comps],
            [("PyPI", "idna", True), ("crates.io", "old", False), ("crates.io", "serde", True),
             ("npm", "@scope/tool", True), ("npm", "leftpad", False)],
        )  # fmt: skip
        by = {c["name"]: c for c in comps}
        self.assertEqual(by["@scope/tool"]["purl"], "pkg:npm/%40scope/tool@2.0.0")
        self.assertEqual(by["serde"]["purl"], "pkg:cargo/serde@1.0.0")
        self.assertEqual(by["idna"]["purl"], "pkg:pypi/idna@3.0")
        self.assertEqual(by["leftpad"]["where"], ["npm:tools", "npm:web"])  # one component, both directories


class Audit(unittest.TestCase):
    def test_a_clean_lock_asks_about_every_component(self):
        src = Sources()
        rec = A.audit(LOCK, fetch=src, when="2027-01-01T00:00:00Z")
        self.assertEqual(rec["findings"], [])
        self.assertEqual(rec["components"], {"crates.io": 2, "PyPI": 1, "npm": 2})
        self.assertEqual(len(src.queries), 5)
        self.assertEqual([n["kind"] for n in rec["notices"]], ["deprecated"])  # once, not per directory
        self.assertFalse(A.failed(rec))
        self.assertTrue(A.failed(rec, strict=True))

    def test_a_transitive_advisory_is_a_finding_in_every_ecosystem(self):
        src = Sources({
            ("crates.io", "old"): [vuln("RUSTSEC-2027-0001", "crates.io", "old", fixed="0.2.0")],
            ("npm", "leftpad"): [vuln("GHSA-aaaa", "npm", "leftpad", database_specific={"severity": "HIGH"})],
            ("PyPI", "idna"): [vuln("PYSEC-1", "PyPI", "idna")],
        })  # fmt: skip
        rec = A.audit(LOCK, fetch=src)
        self.assertEqual([(f["ecosystem"], f["id"], f["direct"]) for f in rec["findings"]],
                         [("PyPI", "PYSEC-1", True), ("crates.io", "RUSTSEC-2027-0001", False), ("npm", "GHSA-aaaa", False)])  # fmt: skip
        self.assertTrue(A.failed(rec))
        text = "\n".join(A.render(rec))
        self.assertIn("FINDING: crates.io old 0.1.0 (transitive, crates): advisory RUSTSEC-2027-0001", text)
        self.assertIn("fixed in 0.2.0", text)
        self.assertIn("[high]", text)

    def test_there_is_no_way_to_accept_a_finding(self):
        """ADR 0035 decision 7: no ignore list, no expiry, no reachability verdict. The audit takes a lock and
        nothing else, and the record says so."""
        import inspect

        self.assertEqual(set(inspect.signature(A.audit).parameters), {"lock", "fetch", "when"})
        self.assertEqual(set(inspect.signature(A.failed).parameters), {"record", "strict"})
        self.assertIn("no ignore list", A.audit(LOCK, fetch=Sources())["policy"])

    def test_informational_unsound_and_withdrawn(self):
        src = Sources({
            ("crates.io", "old"): [
                vuln("RUSTSEC-2027-0002", "crates.io", "old", informational="unmaintained"),
                vuln("RUSTSEC-2027-0003", "crates.io", "old", informational="unsound"),
                vuln("RUSTSEC-2027-0004", "crates.io", "old", withdrawn="2027-01-01T00:00:00Z"),
            ],
        })  # fmt: skip
        rec = A.audit(LOCK, fetch=src)
        self.assertEqual([f["id"] for f in rec["findings"]], ["RUSTSEC-2027-0003"])
        self.assertIn("RUSTSEC-2027-0002", [n["id"] for n in rec["notices"]])
        self.assertNotIn("RUSTSEC-2027-0004", [r["id"] for r in rec["findings"] + rec["notices"]])

    def test_one_vulnerability_under_several_ids_is_one_finding(self):
        ghsa = vuln(
            "GHSA-wcg3", "crates.io", "old", fixed="0.2.23", database_specific={"severity": "MODERATE"}
        )
        ghsa["aliases"] = ["CVE-2020-26235", "RUSTSEC-2020-0071"]
        rustsec = vuln("RUSTSEC-2020-0071", "crates.io", "old", fixed="0.2.0")
        rustsec["aliases"] = ["CVE-2020-26235", "GHSA-wcg3"]
        other = vuln("RUSTSEC-2027-0009", "crates.io", "old")
        other["aliases"] = []
        rec = A.audit(LOCK, fetch=Sources({("crates.io", "old"): [rustsec, ghsa, other]}))
        self.assertEqual([f["id"] for f in rec["findings"]], ["GHSA-wcg3", "RUSTSEC-2027-0009"])
        merged = rec["findings"][0]
        self.assertEqual(merged["aliases"], ["CVE-2020-26235", "RUSTSEC-2020-0071"])
        self.assertEqual(merged["fixed"], ["0.2.0", "0.2.23"])
        self.assertEqual(merged["severity"], "moderate")

    def test_yanked_releases_are_findings(self):
        rec = A.audit(LOCK, fetch=Sources(yanked_crates=("old",), yanked_wheels=("idna",)))
        self.assertEqual(
            [(f["name"], f["kind"]) for f in rec["findings"]], [("idna", "yanked"), ("old", "yanked")]
        )

    def test_no_answer_is_not_no_findings(self):
        for down in (A.OSV_BATCH, deps.INDEX, pydeps.INDEX):
            with self.assertRaises(ConfigError, msg=down):
                A.audit(LOCK, fetch=Sources(down=(down,)))

        def short(url, data=None, accept=None):
            return b'{"results": []}'

        with self.assertRaises(ConfigError):
            A.audit(LOCK, fetch=short)


class Inventory(unittest.TestCase):
    def test_inventory_and_submission(self):
        inv = A.inventory(LOCK)
        self.assertEqual(len(inv["components"]), 5)
        self.assertFalse(inv["licenses"])
        man = A.submission_manifests(LOCK, "sub/dependencies.lock")
        self.assertEqual(sorted(man), ["sub/dependencies.lock (PyPI)", "sub/dependencies.lock (crates.io)", "sub/dependencies.lock (npm)"])  # fmt: skip
        npm = man["sub/dependencies.lock (npm)"]["resolved"]
        self.assertEqual(npm["pkg:npm/%40scope/tool@2.0.0"]["relationship"], "direct")
        self.assertEqual(npm["pkg:npm/leftpad@1.0.0"]["relationship"], "indirect")


if __name__ == "__main__":
    unittest.main()
