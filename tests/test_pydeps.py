"""Python distributions without pip or uv (ADR 0029 decision 4): PEP 440/508, wheel tags, resolution against a
fake PEP 691 index with PEP 658 metadata, and the lock's offline verification."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from dev_platform import deps, pydeps
from dev_platform.errors import ConfigError
from dev_platform.pep import PyVersion, Requirement, Specifier, environment, evaluate_marker, parse_wheel

PY = "3.15.1"
BASE = "https://index.invalid/simple/"


class Pep(unittest.TestCase):
    def test_versions_and_specifiers(self):
        order = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.1"]
        self.assertEqual(sorted(order, key=lambda s: PyVersion.parse(s).key()), order)
        self.assertEqual(PyVersion.parse("1.0"), PyVersion.parse("1.0.0"))
        cases = [
            (">=2.31,<3", "2.32.3", True),
            (">=2.31,<3", "3.0.0", False),
            ("~=1.4.2", "1.4.9", True),
            ("~=1.4.2", "1.5", False),
            ("==1.2.*", "1.2.7", True),
            ("!=1.2.*", "1.2.7", False),
            ("<3", "3.0a1", False),
            (">1.0", "1.0.post1", False),
            ("", "2.0rc1", False),
            (">=2.0rc1", "2.0rc2", True),
        ]
        for spec, v, want in cases:
            self.assertEqual(Specifier.parse(spec).contains(PyVersion.parse(v)), want, (spec, v))
        for bad in ("2", "=>1", "~=1"):
            with self.assertRaises(ConfigError):
                s = Specifier.parse(bad)
                s.contains(PyVersion.parse("1.0"))

    def test_requirements_and_markers(self):
        r = Requirement.parse('PySocks!=1.5.7,>=1.5.6; extra == "socks"')
        self.assertEqual(
            (r.name, str(r.specifier), r.marker), ("pysocks", "!=1.5.7,>=1.5.6", 'extra == "socks"')
        )
        self.assertEqual(str(Requirement.parse("urllib3 (<3,>=1.21.1)").specifier), "<3,>=1.21.1")
        with self.assertRaises(ConfigError):
            Requirement.parse("pkg @ https://example.invalid/pkg.whl")
        linux = environment("linux-x86_64", PY).markers
        mac = environment("darwin-arm64", PY).markers
        self.assertTrue(evaluate_marker('python_version >= "3.8" and sys_platform == "linux"', linux))
        self.assertFalse(evaluate_marker('python_version >= "3.8" and sys_platform == "linux"', mac))
        self.assertFalse(evaluate_marker('python_full_version < "3.10"', linux))
        self.assertTrue(evaluate_marker('extra == "Socks"', linux, ("socks",)))
        self.assertFalse(evaluate_marker('extra == "socks"', linux))
        self.assertTrue(evaluate_marker("(os_name == 'posix') or platform_machine == 'x'", mac))

    def test_wheel_tags(self):
        name, v, tags = parse_wheel("numpy-2.3.1-cp315-cp315-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl")
        self.assertEqual((name, str(v)), ("numpy", "2.3.1"))
        linux, mac = environment("linux-x86_64", PY), environment("darwin-arm64", PY)
        self.assertIsNotNone(linux.rank(tags))
        self.assertIsNone(mac.rank(tags))
        self.assertIsNone(linux.rank({("cp315", "cp315", "manylinux_2_34_x86_64")}))  # needs a newer glibc
        self.assertIsNone(linux.rank({("cp315", "cp315", "musllinux_1_2_x86_64")}))
        self.assertIsNotNone(mac.rank({("cp39", "abi3", "macosx_10_9_universal2")}))
        native = linux.rank({("cp315", "cp315", "manylinux_2_17_x86_64")})
        self.assertLess(native, linux.rank({("py3", "none", "any")}))


def _metadata(name, version, requires=(), requires_python=None):
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    lines += [f"Requires-Dist: {r}" for r in requires]
    if requires_python:
        lines.append(f"Requires-Python: {requires_python}")
    return ("\n".join(lines) + "\n").encode()


class FakeIndex:
    def __init__(self):
        self.files: dict[str, list[dict]] = {}
        self.blobs: dict[str, bytes] = {}

    def add(self, name, version, tags=("py3-none-any",), requires=(), requires_python=None, yanked=False):
        meta = _metadata(name, version, requires, requires_python)
        for tag in tags:
            fn = f"{name.replace('-', '_')}-{version}-{tag}.whl"
            url = f"https://files.invalid/{fn}"
            data = fn.encode()
            self.blobs[url] = data
            self.blobs[url + ".metadata"] = meta
            self.files.setdefault(name, []).append(
                {
                    "filename": fn,
                    "url": url,
                    "hashes": {"sha256": hashlib.sha256(data).hexdigest()},
                    "requires-python": requires_python,
                    "yanked": yanked,
                    "core-metadata": {"sha256": hashlib.sha256(meta).hexdigest()},
                }
            )

    def get(self, url, accept=None):
        if url.startswith(BASE):
            name = url[len(BASE) :].rstrip("/")
            if name not in self.files:
                raise ConfigError([f"404 {url}"])
            return json.dumps({"files": self.files[name]}).encode()
        return self.blobs[url]


class Resolve(unittest.TestCase):
    def setUp(self):
        self.idx = FakeIndex()

    def _resolve(self, text, prefer=None):
        decl = deps.parse_declarations(text)
        index = pydeps.Index(self.idx.get, base=BASE)
        return pydeps.Resolver(index, PY, prefer=prefer).resolve(list(decl.python)), decl

    def _ids(self, section):
        return sorted(d["id"] for d in section["distributions"])

    def test_extras_markers_and_platform_wheels(self):
        i = self.idx
        i.add(
            "app",
            "1.0",
            requires=["helper>=1", 'linuxonly; sys_platform == "linux"', 'fast; extra == "speed"'],
        )
        i.add("helper", "1.0")
        i.add("helper", "1.5")
        i.add("helper", "2.0a1")  # a pre-release is not chosen
        i.add("linuxonly", "1.0")
        i.add("fast", "3.0", tags=("cp315-cp315-manylinux_2_17_x86_64", "cp315-cp315-macosx_11_0_arm64"))
        i.add("fast", "4.0", tags=("cp315-cp315-manylinux_2_17_x86_64",))  # no macOS wheel
        section, decl = self._resolve('[python]\napp = { version = ">=1", extras = ["speed"] }\n')
        self.assertEqual(self._ids(section), ["app 1.0", "fast 3.0", "helper 1.5", "linuxonly 1.0"])
        lin = {d["id"]: d for d in section["distributions"]}
        self.assertEqual(sorted(lin["linuxonly 1.0"]["wheels"]), ["linux-x86_64"])
        self.assertIn("macosx_11_0_arm64", lin["fast 3.0"]["wheels"]["darwin-arm64"]["filename"])
        self.assertEqual(pydeps.verify(list(decl.python), section, PY), [])
        plain, _ = self._resolve('[python]\napp = ">=1"\n')
        self.assertNotIn("fast 3.0", self._ids(plain))

    def test_requires_python_yanked_conflict_and_preference(self):
        i = self.idx
        i.add("lib", "1.0")
        i.add("lib", "2.0", requires_python="<3.12")
        i.add("lib", "1.5", yanked=True)
        self.assertEqual(self._ids(self._resolve('[python]\nlib = ">=1"\n')[0]), ["lib 1.0"])
        i.add("a", "1.0", requires=["lib==1.0"])
        i.add("b", "1.0", requires=["lib>=2"])
        with self.assertRaises(ConfigError):
            self._resolve('[python]\na = ">=1"\nb = ">=1"\n')
        i.add("c", "1.0")
        i.add("c", "1.1")
        self.assertEqual(self._ids(self._resolve('[python]\nc = ">=1"\n', {"c": {"1.0"}})[0]), ["c 1.0"])
        self.assertEqual(self._ids(self._resolve('[python]\nc = ">=1"\n')[0]), ["c 1.1"])

    def test_metadata_is_verified(self):
        self.idx.add("lib", "1.0")
        self.idx.blobs["https://files.invalid/lib-1.0-py3-none-any.whl.metadata"] = b"Name: lib\n"
        with self.assertRaises(ConfigError):
            self._resolve('[python]\nlib = ">=1"\n')

    def test_verify_finds_tampering(self):
        self.idx.add("top", "1.0", requires=["leaf>=1"])
        self.idx.add("leaf", "1.0")
        section, decl = self._resolve('[python]\ntop = ">=1"\n')

        def broken(f):
            s = json.loads(json.dumps(section))
            f(s)
            return pydeps.verify(list(decl.python), s, PY)

        def leaf(s):
            return next(d for d in s["distributions"] if d["name"] == "leaf")

        self.assertTrue(broken(lambda s: leaf(s).update(version="0.9", id="leaf 0.9")))
        self.assertTrue(broken(lambda s: leaf(s)["wheels"]["linux-x86_64"].update(sha256="x")))
        self.assertTrue(broken(lambda s: leaf(s)["wheels"].pop("darwin-arm64")))
        self.assertTrue(broken(lambda s: s.update(python_version="3.12.0")))
        self.assertTrue(pydeps.verify(list(decl.python), None, PY))


class Lifecycle(unittest.TestCase):
    def test_declarations_digest_and_whole_lock(self):
        idx = FakeIndex()
        idx.add("lib", "1.0")
        decl = deps.parse_declarations('[python]\nlib = ">=1"\n')
        self.assertNotEqual(decl.digest(), deps.parse_declarations('[python]\nlib = ">=2"\n').digest())
        with tempfile.TemporaryDirectory() as td:
            lock = deps.lock(
                decl,
                rust_version=None,
                targets=[],
                hosts=["aarch64-apple-darwin"],
                cache=Path(td),
                python=PY,
                py_get=lambda url, accept=None: idx.get(url.replace(pydeps.INDEX, BASE), accept),
            )
        self.assertEqual(deps.verify(decl, lock, python=PY), [])
        self.assertIn("python:lib", deps.diff(None, lock)[0])
        with self.assertRaises(ConfigError):
            deps.parse_declarations('[python]\nlib = "1.0"\n')  # an operator is required


if __name__ == "__main__":
    unittest.main()
