"""The Cargo-free dependency lifecycle (ADR 0029 decision 4): semver, cfg, resolution, per-platform views, the
lock and its offline verification, against a fake crates.io index and fake archives."""

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from dev_platform import deps, rustcfg
from dev_platform.crate_semver import Requirement, Version
from dev_platform.errors import ConfigError

HOSTS = ["aarch64-apple-darwin", "x86_64-unknown-linux-gnu"]
TARGETS = ["aarch64-unknown-none-softfloat"]  # what a build can be for beyond its own host


def _crate(name, version, *, proc_macro=False, build=False, links=None):
    toml = f'[package]\nname = "{name}"\nversion = "{version}"\nedition = "2021"\n'
    if links:
        toml += f'links = "{links}"\n'
    if proc_macro:
        toml += "[lib]\nproc-macro = true\n"
    files = {"Cargo.toml": toml, "src/lib.rs": ""}
    if build:
        files["build.rs"] = "fn main() {}\n"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel, text in sorted(files.items()):
            data = text.encode()
            info = tarfile.TarInfo(f"{name}-{version}/{rel}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def dep(name, req, **kw):
    return {
        "name": name,
        "req": req,
        "features": kw.get("features", []),
        "optional": kw.get("optional", False),
        "default_features": kw.get("default_features", True),
        "target": kw.get("target"),
        "kind": kw.get("kind", "normal"),
        **({"package": kw["package"]} if "package" in kw else {}),
    }


class FakeRegistry:
    def __init__(self):
        self.entries: dict[str, list[dict]] = {}
        self.archives: dict[str, bytes] = {}
        self.requests: list[str] = []

    def add(self, name, version, deps_=(), features=None, *, yanked=False, rust_version=None, **crate_kw):
        data = _crate(name, version, **crate_kw)
        self.archives[deps.DOWNLOAD.format(name=name, version=version)] = data
        self.entries.setdefault(name, []).append(
            {
                "name": name,
                "vers": version,
                "deps": list(deps_),
                "features": features or {},
                "cksum": hashlib.sha256(data).hexdigest(),
                "yanked": yanked,
                **({"rust_version": rust_version} if rust_version else {}),
            }
        )

    def get(self, url: str) -> bytes:
        self.requests.append(url)
        if url in self.archives:
            return self.archives[url]
        name = url.rsplit("/", 1)[1]
        if name not in self.entries:
            raise ConfigError([f"404 {url}"])
        return "\n".join(json.dumps(e) for e in self.entries[name]).encode()


def _decl(text):
    return deps.parse_declarations(text)


class Semver(unittest.TestCase):
    def test_requirements_as_cargo_reads_them(self):
        cases = [
            ("1.2", ["1.2.0", "1.9.9"], ["1.1.9", "2.0.0"]),
            ("^0.2.3", ["0.2.3", "0.2.9"], ["0.3.0", "0.2.2"]),
            ("0.0.3", ["0.0.3"], ["0.0.4"]),
            ("~1.2", ["1.2.0", "1.2.7"], ["1.3.0"]),
            ("~1", ["1.0.0", "1.9.0"], ["2.0.0"]),
            ("=1.2.3", ["1.2.3"], ["1.2.4"]),
            (">=1.2, <1.5", ["1.2.0", "1.4.9"], ["1.5.0", "1.1.0"]),
            ("1.*", ["1.0.0", "1.8.0"], ["2.0.0"]),
            ("*", ["0.0.1", "9.0.0"], ["1.0.0-alpha"]),
            ("^1.0.0-beta.2", ["1.0.0-beta.3", "1.0.0", "1.4.0"], ["1.0.0-beta.1", "1.1.0-alpha"]),
            ("=0.0.0-2026-08-09-0044", ["0.0.0-2026-08-09-0044"], ["0.0.0"]),
        ]
        for req, yes, no in cases:
            r = Requirement.parse(req)
            for v in yes:
                self.assertTrue(r.matches(Version.parse(v)), (req, v))
            for v in no:
                self.assertFalse(r.matches(Version.parse(v)), (req, v))

    def test_order_and_compatibility_class(self):
        vs = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-beta", "1.0.0", "1.0.1", "1.10.0"]
        self.assertEqual(sorted(vs, key=lambda s: Version.parse(s).key()), vs)
        self.assertEqual(Version.parse("1.4.0").compat(), "1")
        self.assertEqual(Version.parse("0.4.2").compat(), "0.4")
        self.assertEqual(Version.parse("0.0.7").compat(), "0.0.7")
        for bad in ("1.2.x.y", ">=", "~*"):
            with self.assertRaises(ConfigError):
                Requirement.parse(bad)


class Cfg(unittest.TestCase):
    def test_expressions_and_triples(self):
        m = rustcfg.matches
        self.assertTrue(m("cfg(unix)", "aarch64-apple-darwin"))
        self.assertFalse(m("cfg(unix)", "aarch64-unknown-none-softfloat"))
        self.assertFalse(m("cfg(windows)", "x86_64-unknown-linux-gnu"))
        self.assertTrue(m('cfg(all(target_os = "linux", target_env = "gnu"))', "x86_64-unknown-linux-gnu"))
        self.assertTrue(m('cfg(any(target_os = "macos", target_os = "ios"))', "aarch64-apple-darwin"))
        self.assertTrue(m('cfg(not(target_arch = "wasm32"))', "x86_64-unknown-linux-gnu"))
        self.assertFalse(m('cfg(curve25519_dalek_backend = "fiat")', "x86_64-unknown-linux-gnu"))
        self.assertTrue(m('cfg(target_has_atomic = "64")', "aarch64-unknown-none-softfloat"))
        self.assertTrue(m("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-gnu"))
        self.assertFalse(m("x86_64-pc-windows-msvc", "x86_64-unknown-linux-gnu"))
        self.assertTrue(m(None, "aarch64-apple-ios"))
        with self.assertRaises(ConfigError):
            m("cfg(unix)", "wasm32-unknown-unknown")
        with self.assertRaises(ConfigError):
            m("cfg(all(unix)", "aarch64-apple-darwin")


class Declarations(unittest.TestCase):
    def test_forms_and_refusals(self):
        d = _decl(
            '[crates]\nserde = "1"\nr = { package = "rand", version = "0.8", default-features = false }\n'
        )
        self.assertEqual(
            [(c.name, c.package, c.default_features) for c in d.crates],
            [("r", "rand", False), ("serde", "serde", True)],
        )
        for bad in (
            '[crates]\nx = { git = "https://example.invalid/x" }\n',
            '[crates]\nx = { path = "../x", version = "1" }\n',
            '[crates]\nx = { version = "1", kind = "dev" }\n',
            '[crates]\nx = { version = "1", target = "cfg(all(unix)" }\n',
            '[python]\nrequests = "2"\n',
            '[platforms]\ntargets = ["wasm32-unknown-unknown"]\n',
            "[other]\n",
        ):
            with self.assertRaises(ConfigError, msg=bad):
                _decl(bad)

    def test_digest_ignores_formatting_and_order(self):
        a = _decl('[crates]\na = "1"\nb = { version = "2", features = ["y", "x"] }\n')
        b = _decl(
            '# comment\n[crates]\nb = { features = ["x", "y"], version = "2" }\na = { version = "1" }\n'
        )
        self.assertEqual(a.digest(), b.digest())


class Resolve(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cache = Path(self.td.name)
        self.reg = FakeRegistry()

    def tearDown(self):
        self.td.cleanup()

    def _lock(self, text, **kw):
        return deps.lock(
            _decl(text),
            rust_version=kw.pop("rust_version", "1.95.0"),
            targets=TARGETS,
            hosts=HOSTS,
            cache=self.cache,
            get=self.reg.get,
            **kw,
        )

    def _ids(self, lock):
        return sorted(c["id"] for c in lock["crates"])

    def test_one_version_per_compatibility_class_and_majors_side_by_side(self):
        r = self.reg
        for v in ("1.2.0", "1.4.0", "1.5.0", "2.0.0", "2.1.0"):
            r.add("base", v)
        r.add("a", "1.0.0", [dep("base", "^1.2")])
        r.add("b", "1.0.0", [dep("base", ">=1.2, <1.5")])
        r.add("c", "1.0.0", [dep("base", "2.0")])
        lock = self._lock('[crates]\na = "1"\nb = "1"\nc = "1"\n')
        self.assertEqual(self._ids(lock), ["a 1.0.0", "b 1.0.0", "base 1.4.0", "base 2.1.0", "c 1.0.0"])
        self.assertEqual(deps.verify(_decl('[crates]\na = "1"\nb = "1"\nc = "1"\n'), lock), [])

    def test_conflict_yanked_and_rust_version(self):
        r = self.reg
        r.add("base", "1.2.0")
        r.add("base", "1.3.0")
        r.add("base", "1.4.0", yanked=True)
        r.add("base", "1.5.0", rust_version="1.99")
        r.add("a", "1.0.0", [dep("base", "=1.2.0")])
        r.add("b", "1.0.0", [dep("base", "^1.3")])
        lock = self._lock('[crates]\nbase = "1"\n')
        self.assertEqual(self._ids(lock), ["base 1.3.0"])  # 1.4 yanked, 1.5 needs a newer Rust
        self.assertEqual(
            self._ids(self._lock('[crates]\nbase = "1"\n', rust_version="1.99.0")), ["base 1.5.0"]
        )
        with self.assertRaises(ConfigError) as e:
            self._lock('[crates]\na = "1"\nb = "1"\n')
        self.assertIn("satisfies every requirement", "\n".join(e.exception.problems))
        with self.assertRaises(ConfigError):
            self._lock('[crates]\nbase = "=1.5.0"\n')

    def test_features_optional_weak_and_renamed_dependencies(self):
        r = self.reg
        r.add("opt", "1.0.0", features={"std": [], "extra": []})
        r.add("weakdep", "1.0.0", features={"std": []})
        r.add("real", "0.8.0")
        r.add(
            "lib",
            "1.0.0",
            [
                dep("opt", "1", optional=True),
                dep("weakdep", "1", optional=True),
                dep("renamed", "0.8", package="real"),
            ],
            {"default": ["std"], "std": ["opt?/std", "weakdep?/std"], "more": ["dep:opt", "opt/extra"]},
        )
        plain = self._lock('[crates]\nlib = "1"\n')
        self.assertEqual(self._ids(plain), ["lib 1.0.0", "real 0.8.0"])  # weak features activate nothing
        more = self._lock('[crates]\nlib = { version = "1", features = ["more"] }\n')
        self.assertEqual(self._ids(more), ["lib 1.0.0", "opt 1.0.0", "real 0.8.0"])
        view = more["platforms"]["aarch64-apple-darwin"]["target"]
        self.assertEqual(view["opt 1.0.0"]["features"], ["extra", "std"])  # opt?/std applies once opt is on
        self.assertIn(["renamed", "real 0.8.0", "normal"], view["lib 1.0.0"]["deps"])
        nodef = self._lock('[crates]\nlib = { version = "1", default-features = false }\n')
        self.assertEqual(nodef["platforms"]["aarch64-apple-darwin"]["target"]["lib 1.0.0"]["features"], [])
        with self.assertRaises(ConfigError):
            self._lock('[crates]\nlib = { version = "1", features = ["nope"] }\n')

    def test_platforms_host_context_and_metadata(self):
        r = self.reg
        r.add("unixonly", "1.0.0")
        r.add("winonly", "1.0.0")
        r.add("cc", "1.0.0")
        r.add("derive", "1.0.0", proc_macro=True)
        r.add(
            "sys",
            "1.0.0",
            [
                dep("unixonly", "1", target="cfg(unix)"),
                dep("winonly", "1", target="cfg(windows)"),
                dep("cc", "1", kind="build"),
                dep("derive", "1"),
            ],
            build=True,
            links="sys",
        )
        lock = self._lock('[crates]\nsys = "1"\n')
        self.assertNotIn("winonly 1.0.0", self._ids(lock))
        crates = {c["id"]: c for c in lock["crates"]}
        self.assertEqual(crates["sys 1.0.0"]["build_script"], "build.rs")
        self.assertEqual(crates["sys 1.0.0"]["links"], "sys")
        self.assertTrue(crates["derive 1.0.0"]["proc_macro"])
        mac = lock["platforms"]["aarch64-apple-darwin"]
        self.assertIn("unixonly 1.0.0", mac["target"])
        self.assertEqual(sorted(mac["host"]), ["cc 1.0.0", "derive 1.0.0"])
        none = lock["platforms"]["aarch64-unknown-none-softfloat on x86_64-unknown-linux-gnu"]
        self.assertEqual(
            (none["target_triple"], none["host_triple"]),
            ("aarch64-unknown-none-softfloat", "x86_64-unknown-linux-gnu"),
        )
        self.assertNotIn("unixonly 1.0.0", none["target"])
        self.assertIn("cc 1.0.0", none["host"])
        self.assertEqual(
            sorted(lock["platforms"]),
            [
                "aarch64-apple-darwin",
                "aarch64-unknown-none-softfloat on aarch64-apple-darwin",
                "aarch64-unknown-none-softfloat on x86_64-unknown-linux-gnu",
                "x86_64-unknown-linux-gnu",
            ],
        )

    def test_lock_keeps_versions_update_moves_them_and_archives_are_verified(self):
        r = self.reg
        r.add("a", "1.0.0")
        first = self._lock('[crates]\na = "1"\n')
        r.add("a", "1.1.0")
        self.assertEqual(self._ids(self._lock('[crates]\na = "1"\n', previous=first)), ["a 1.0.0"])
        self.assertEqual(
            self._ids(self._lock('[crates]\na = "1"\n', previous=first, unlock=set())), ["a 1.1.0"]
        )
        self.assertEqual(
            self._ids(self._lock('[crates]\na = "1"\n', previous=first, unlock={"a"})), ["a 1.1.0"]
        )
        r.archives[deps.DOWNLOAD.format(name="a", version="1.1.0")] = b"tampered"
        for f in self.cache.glob("a-1.1.0-*"):
            f.unlink()
        with self.assertRaises(ConfigError) as e:
            self._lock('[crates]\na = "1"\n', previous=first, unlock={"a"})
        self.assertIn("sha256", str(e.exception.problems))

    def test_crates_that_run_cargo_are_refused(self):
        r = self.reg
        r.add("cargo_metadata", "0.23.1")
        r.add(
            "bindgen_lib",
            "1.0.0",
            [dep("cargo_metadata", "0.23", optional=True)],
            features={"default": ["meta"], "meta": ["dep:cargo_metadata"]},
        )
        with self.assertRaises(ConfigError) as e:
            self._lock('[crates]\nbindgen_lib = "1"\n')
        self.assertIn("runs `cargo metadata`", str(e.exception.problems))
        self.assertEqual(
            self._ids(self._lock('[crates]\nbindgen_lib = { version = "1", default-features = false }\n')),
            ["bindgen_lib 1.0.0"],
        )

    def test_links_clash_fails(self):
        self.reg.add("s1", "1.0.0", links="z")
        self.reg.add("s2", "1.0.0", links="z")
        with self.assertRaises(ConfigError):
            self._lock('[crates]\ns1 = "1"\ns2 = "1"\n')


class Contexts(unittest.TestCase):
    def test_native_on_each_host_and_cross_from_every_host(self):
        self.assertEqual(
            deps.contexts(TARGETS, HOSTS),
            [
                ("aarch64-apple-darwin", "aarch64-apple-darwin"),
                ("aarch64-unknown-none-softfloat", "aarch64-apple-darwin"),
                ("aarch64-unknown-none-softfloat", "x86_64-unknown-linux-gnu"),
                ("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-gnu"),
            ],
        )

    def test_a_host_that_is_also_a_target_is_built_for_from_the_other_host(self):
        """Linux x86_64 from macOS: a proc-macro reached only under cfg(target_arch = "x86_64") is a host
        crate on macOS in that build, and in no other build on macOS."""
        got = deps.contexts(["x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu"], HOSTS)
        self.assertIn(("x86_64-unknown-linux-gnu", "aarch64-apple-darwin"), got)
        self.assertIn(("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-gnu"), got)
        self.assertNotIn(("aarch64-apple-darwin", "x86_64-unknown-linux-gnu"), got)
        self.assertEqual(len(got), 5)


class Verify(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        reg = FakeRegistry()
        reg.add("leaf", "1.0.0")
        reg.add("top", "1.0.0", [dep("leaf", "1")])
        self.decl = _decl('[crates]\ntop = "1"\n')
        self.lock = deps.lock(
            self.decl,
            rust_version="1.95.0",
            targets=TARGETS,
            hosts=HOSTS,
            cache=Path(self.td.name),
            get=reg.get,
        )

    def tearDown(self):
        self.td.cleanup()

    def test_a_good_lock(self):
        self.assertEqual(deps.verify(self.decl, self.lock, rust_version="1.95.0"), [])
        self.assertEqual(json.loads(deps.render(self.lock)), self.lock)

    def test_tampering_is_found(self):
        def broken(f):
            lk = json.loads(json.dumps(self.lock))
            f(lk)
            return deps.verify(self.decl, lk, rust_version="1.95.0")

        def bump(lk):
            leaf = next(c for c in lk["crates"] if c["name"] == "leaf")
            leaf["version"], leaf["id"] = "2.0.0", "leaf 2.0.0"
            next(c for c in lk["crates"] if c["name"] == "top")["dependencies"][0]["id"] = "leaf 2.0.0"

        self.assertTrue(broken(bump))
        self.assertTrue(broken(lambda lk: lk["crates"][0].update(sha256="x")))
        self.assertTrue(broken(lambda lk: lk["crates"][0].update(source="https://example.invalid/a.crate")))
        self.assertTrue(
            broken(
                lambda lk: lk["crates"].append({**lk["crates"][0], "id": "leaf 1.0.1", "version": "1.0.1"})
            )
        )
        self.assertTrue(broken(lambda lk: lk.update(declarations_sha256="0" * 64)))
        self.assertTrue(broken(lambda lk: lk.update(rust_version="1.80.0")))
        self.assertTrue(broken(lambda lk: lk["roots"].clear()))
        other = _decl('[crates]\ntop = "2"\n')
        self.assertTrue(deps.verify(other, self.lock))


if __name__ == "__main__":
    unittest.main()
