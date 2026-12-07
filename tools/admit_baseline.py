#!/usr/bin/env python3
"""Author the Bazel Rust/Python baseline profiles of toolchains/manifest.json from upstream publications.

Admission is a reviewed change: this prints (or with --write applies) the profiles for the candidate versions
below, taking every url and hash from the publisher (Rust channel manifest, python-build-standalone SHA256SUMS,
ruff and Bazel release checksums, Bazel Central Registry source.json). It never invents a pin and refuses a
candidate whose artifacts are missing. Closure digests of the executed tools are not published anywhere: they
are measured (`dev-platform toolchain measure`) on each supported platform and passed back with --closures;
without them a closure keeps its previous value, or a zero placeholder that fails verification.

    python3 tools/admit_baseline.py                      # print the profiles
    python3 tools/admit_baseline.py --write              # update toolchains/manifest.json
    python3 tools/admit_baseline.py --write --closures measured.json
        measured.json: {"<tool>@<version>": {"darwin-arm64": "<sha256>", "linux-x86_64": "<sha256>"}}
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "toolchains" / "manifest.json"
LOCK = ROOT / "src" / "dev_platform" / "bazel" / "python_lock.txt"
sys.path.insert(0, str(ROOT / "src"))
from dev_platform import retention  # noqa: E402

VERSIONS = {
    "rust": "1.99.1",
    "python": "3.15.1",
    "python_build": "20261021",  # python-build-standalone release carrying CPython 3.15.1
    "bazel": "9.3.1",
    "bazelisk": "1.30.0",
    "rules_rust": "0.74.0",
    "rules_python": "2.4.5",
    "ruff": "0.17.2",
    "edition": "2024",
}
PLATFORMS = {
    "darwin-arm64": {"triple": "aarch64-apple-darwin", "bazel": "darwin-arm64", "bazelisk": "darwin-arm64"},
    "linux-x86_64": {
        "triple": "x86_64-unknown-linux-gnu",
        "bazel": "linux-x86_64",
        "bazelisk": "linux-amd64",
    },
}
SYSTEM_LIBS = [
    "/usr/lib/",
    "/System/Library/",
    "ld-linux-x86-64.so.2",
    "libc.so.6",
    "libdl.so.2",
    "libm.so.6",
    "libpthread.so.0",
    "librt.so.1",
    "libutil.so.1",
    "libgcc_s.so.1",
]
# profile -> (languages, profile whose measured host-tool closures it shares). A published profile is never
# changed; the Python profiles' type checker is Ty.
PROFILES = {
    "rust-bazel-9.3": (("rust",), None),
    "python-ty-bazel-9.3": (("python",), None),
    "rust-python-ty-bazel-9.3": (("rust", "python"), None),
    "rust-aarch64-none-bazel-9.3": (("rust",), "rust-bazel-9.3"),
    "rust-python-ty-aarch64-none-bazel-9.3": (("rust", "python"), "rust-python-ty-bazel-9.3"),
    "rust-python-ty-mobile-bazel-9.3": (("rust", "python"), "rust-python-ty-bazel-9.3"),
    "rust-aarch64-none-verify-bazel-9.3": (("rust",), "rust-bazel-9.3"),
}
# Additional Rust target triples a profile cross-compiles for (the host-installed toolchain is unchanged: the
# target's rust-std is pinned for Bazel only).
TARGETS = {
    "rust-aarch64-none-bazel-9.3": ["aarch64-unknown-none-softfloat"],
    "rust-python-ty-aarch64-none-bazel-9.3": ["aarch64-unknown-none-softfloat"],
    "rust-aarch64-none-verify-bazel-9.3": ["aarch64-unknown-none-softfloat"],
    "rust-python-ty-mobile-bazel-9.3": [
        "aarch64-apple-ios",
        "aarch64-apple-ios-sim",
        "aarch64-linux-android",
        "x86_64-linux-android",
    ],
}
# The Android NDK of profiles with Android targets (ADR 0029 decision 7). Google's repository index publishes each
# archive's url and SHA-1; the SHA-256 Bazel verifies was measured once by downloading the archive and checking it
# against that SHA-1 (admission re-checks the url and SHA-1 against the index every time).
NDK = {
    "package": "ndk;30.0.16248370",
    "release": "r30",
    "api": 24,
    "sha256": {
        "darwin-arm64": "d125634de97b26deb1e1bb1a562f9d839aa5803d1784a1e414485f5ccbe6739f",
        "linux-x86_64": "753611f410d002cfcd3f3dc2ef49aad532089d3180b436c060a90bf0fcb64df2",
    },
}
# Verification toolchains (ADR 0029 decision 7) and the profiles that carry them. A nightly is pinned only with
# the tool that needs it, and its purpose is stated.
KANI = {"version": "0.68.0", "nightly": "2026-08-21"}
KANI_TRIPLES = {"darwin-arm64": "aarch64-apple-darwin", "linux-x86_64": "x86_64-unknown-linux-gnu"}
VERIFY_PROFILES = {"rust-aarch64-none-verify-bazel-9.3"}
# TLA+: TLC (tla2tools; v1.7.4 publishes no digest, so admission measures the jar), Apalache (GitHub's asset
# digest) and the JDK that runs both (Adoptium's published checksums for the exact release)
TLA = {"version": "1.7.4", "apalache": "0.62.3", "jdk": "jdk-21.0.13.1+2"}
# Lean 4: the official release archive (GitHub's asset digest); no elan, Lake or Mathlib
LEAN = {"version": "4.35.0", "assets": {"darwin-arm64": "darwin_aarch64", "linux-x86_64": "linux"}}
# A second Lean, pinned only for the packages that need it: Aeneas's Lean library at the Aeneas release
# (backends/lean/lean-toolchain) and the Mathlib it requires are built for 4.31.0
LEAN_COMPAT = {"version": "4.31.0", "tool": "lean-4.31"}
# Lean packages, built by Bazel module by module (never by Lake) from source archives at pinned commits. GitHub
# publishes no digest for a commit archive, so admission measures it. (tool, GitHub repository, commit, version,
# Lake package, library roots, packages whose libraries it imports, Lean options its lakefile sets for them)
LEAN_PACKAGES = [
    ("leanpkg-batteries", "leanprover-community/batteries", "fa08db58b30eb033edcdab331bba000827f9f785",
     "fa08db58b30e", "batteries", ["Batteries", "BatteriesRecycling"], [], []),
    ("leanpkg-qq", "leanprover-community/quote4", "f46324995fca5f0483b742e4eb4daec7f4ee50d2",
     "f46324995fca", "Qq", ["Qq"], [], []),
    ("leanpkg-aesop", "leanprover-community/aesop", "e3cb2f741431ce31bf73549fb52316a57368b06f",
     "e3cb2f741431", "aesop", ["Aesop"], ["leanpkg-batteries"], []),
    ("leanpkg-plausible", "leanprover-community/plausible", "63045536fe95024e6c18fc7b48e03f506701c5bc",
     "63045536fe95", "plausible", ["Plausible"], [], []),
    # its widgets' JavaScript is committed in the archive: npm is not needed
    ("leanpkg-proofwidgets", "leanprover-community/ProofWidgets4", "24b0d9dc081c5423f8eec7e866c441e5184f29d9",
     "v0.0.102", "proofwidgets", ["ProofWidgets"], [], []),
    ("leanpkg-leansearchclient", "leanprover-community/LeanSearchClient", "c5d5b8fe6e5158def25cd28eb94e4141ad97c843",
     "c5d5b8fe6e51", "LeanSearchClient", ["LeanSearchClient"], [], []),
    ("leanpkg-importgraph", "leanprover-community/import-graph", "5c7542ed018c78194f1e2b903eaf6a792b74c03d",
     "5c7542ed018c", "importGraph", ["ImportGraph"], [], []),
    ("leanpkg-mathlib", "leanprover-community/mathlib4", "fabf563a7c95a166b8d7b6efca11c8b4dc9d911f",
     "v4.31.0", "mathlib", ["Mathlib"],
     ["leanpkg-batteries", "leanpkg-qq", "leanpkg-aesop", "leanpkg-plausible", "leanpkg-proofwidgets",
      "leanpkg-leansearchclient", "leanpkg-importgraph"],
     # mathlibLeanOptions without its `weak.` linters (they report; they do not change what is compiled)
     ["autoImplicit=false", "maxSynthPendingDepth=3", "pp.unicode.fun=true"]),
    # the library Aeneas's Lean models import: the same commit as the Aeneas release
    ("leanpkg-aeneas", "AeneasVerif/aeneas", "8d58d14ad655b3d871af1038c203c3f524ab4df9",
     None, "aeneas", ["Aeneas", "AeneasMeta"], ["leanpkg-mathlib", "leanpkg-batteries"], []),
]  # fmt: skip
# Commit archives are generated on request, so each is retained by the release named here, which carries a copy
# under its licence (docs/artifact-retention.md); a later release keeps naming it while the pin is unchanged
LEAN_PACKAGE_RETENTION = {"release": "0.18.0", "license": "Apache-2.0"}
# Verus: the release archive (GitHub's asset digest); its rust_verify links Rust `rustc`'s driver (version.json)
VERUS = {
    "release": "0.2026.10.18.7d82994",
    "rustc": "1.99.1",
    "assets": {"darwin-arm64": "arm64-macos", "linux-x86_64": "x86-linux"},
}
# Charon and Aeneas move as a pair (Aeneas's charon-pin); Charon's driver links the nightly its release names in
# its rust-toolchain file. Release archives by GitHub's asset digests; the archives have no top directory.
CHARON = {"release": "nightly-2026.09.04", "nightly": "2026-08-18", "aeneas": "nightly-2026.09.07-8d58d14"}
CHARON_ASSETS = {"darwin-arm64": "macos-aarch64", "linux-x86_64": "linux-x86_64"}
JDK_HOSTS = {"darwin-arm64": ("mac", "aarch64", "/Contents/Home"), "linux-x86_64": ("linux", "x64", "")}
NDK_INDEX = "https://dl.google.com/android/repository/repository2-3.xml"
NDK_HOSTS = {"macosx": "darwin-arm64", "linux": "linux-x86_64"}
NDK_PROFILES = {"rust-python-ty-mobile-bazel-9.3"}
# The Xcode a profile with Apple targets is built with (ADR 0029 decision 7). Xcode is not downloadable by the
# platform: the launcher verifies the selected one against this pin and refuses another.
XCODE = {
    "rust-python-ty-mobile-bazel-9.3": {
        "version": "27.2",
        "build": "27B52",
        "sdks": {
            "iphoneos": {"version": "27.2", "build": "24B8118"},
            "iphonesimulator": {"version": "27.2", "build": "24B8118"},
        },
    },
}
ZERO = "0" * 64


def get(url: str) -> bytes:
    if not url.startswith("https://"):
        raise SystemExit(f"refusing non-https {url}")
    try:
        headers = {"User-Agent": "dev-platform-admission"}
        if url.startswith("https://api.github.com/") and os.environ.get("GITHUB_TOKEN"):
            headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"  # GitHub's API rate limit only
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.read()
    except OSError as e:
        raise SystemExit(f"cannot fetch {url}: {e}") from None


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rust_components(version: str) -> dict[str, list[dict]]:
    """Per platform key: the component archives (name, url, sha256, install dirs) from the signed-by-https channel."""
    doc = tomllib.loads(get(f"https://static.rust-lang.org/dist/channel-rust-{version}.toml").decode())
    pkg = doc["pkg"]
    out: dict[str, list[dict]] = {}
    for key, p in PLATFORMS.items():
        t = p["triple"]
        # (dist package, directory name inside the archive, host-installed?)
        wanted = [
            ("rustc", "rustc", True),
            ("rust-std", f"rust-std-{t}", True),
            ("clippy-preview", "clippy-preview", True),
            ("rustfmt-preview", "rustfmt-preview", True),
            ("rust-analyzer-preview", "rust-analyzer-preview", True),
            ("rust-src", "rust-src", True),
            ("cargo", "cargo", False),
            ("llvm-tools-preview", "llvm-tools-preview", False),
        ]
        omit = {  # Cargo plugin shims: the host toolchain has no Cargo interface
            "clippy-preview": ["bin/cargo-clippy"],
            "rustfmt-preview": ["bin/cargo-fmt"],
        }
        comps = []
        for name, install, host in wanted:
            tgt = pkg[name]["target"]
            e = tgt.get(t) or tgt.get("*")
            if not e or not e.get("available"):
                raise SystemExit(f"rust {version}: {name} is not available for {t}")
            c = {"archive": e["xz_url"].rsplit("/", 1)[1], "url": e["xz_url"], "sha256": e["xz_hash"]}
            if host:
                comps.append({**c, "install": [install], **({"omit": omit[name]} if name in omit else {})})
            else:
                comps.append({**c, "bazel_only": True})
        out[key] = comps
    return out


def target_std(version: str, triple: str) -> dict[str, dict]:
    """Per platform key: the rust-std archive of an extra target, pinned for Bazel only (nothing is installed on
    the host)."""
    pkg = tomllib.loads(get(f"https://static.rust-lang.org/dist/channel-rust-{version}.toml").decode())[
        "pkg"
    ]["rust-std"]["target"].get(triple)
    if not pkg or not pkg.get("available"):
        raise SystemExit(f"rust {version}: rust-std is not available for {triple}")
    comp = {"archive": pkg["xz_url"].rsplit("/", 1)[1], "url": pkg["xz_url"], "sha256": pkg["xz_hash"]}
    return {k: {"type": "rust-components", "components": [{**comp, "bazel_only": True}]} for k in PLATFORMS}


def ndk_sources() -> dict[str, dict]:
    """Per platform key: the NDK archive's url and the publisher's SHA-1 from Google's index, with the measured
    SHA-256."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(get(NDK_INDEX))
    found = [p for p in root.iter() if p.tag.endswith("remotePackage") and p.get("path") == NDK["package"]]
    if len(found) != 1:
        raise SystemExit(f"{NDK['package']}: not published in {NDK_INDEX}")
    out = {}
    for a in found[0].iter():
        host = a.find("host-os") if a.tag == "archive" else None
        if host is None or host.text not in NDK_HOSTS:
            continue
        key = NDK_HOSTS[host.text]
        url = "https://dl.google.com/android/repository/" + a.find("complete/url").text
        out[key] = {
            "url": url,
            "sha1": a.find("complete/checksum").text,
            "sha256": NDK["sha256"][key],
            "strip_prefix": f"android-ndk-{NDK['release']}",
        }
    if set(out) != set(PLATFORMS):
        raise SystemExit(f"{NDK['package']}: archives for {sorted(out)}, need {sorted(PLATFORMS)}")
    return out


def github_assets(repo: str, tag: str) -> dict[str, dict]:
    """Asset name -> {url, sha256}: the digests GitHub publishes for a release's assets."""
    rel = json.loads(get(f"https://api.github.com/repos/{repo}/releases/tags/{tag}"))
    out = {}
    for a in rel.get("assets", []):
        digest = a.get("digest") or ""
        if digest.startswith("sha256:"):
            out[a["name"]] = {"url": a["browser_download_url"], "sha256": digest.removeprefix("sha256:")}
    return out


def kani_sources() -> dict[str, dict]:
    v = KANI["version"]
    assets = github_assets("model-checking/kani", f"kani-{v}")
    out = {}
    for key, triple in KANI_TRIPLES.items():
        a = assets.get(f"kani-{v}-{triple}.tar.gz")
        if not a:
            raise SystemExit(f"kani {v}: no published digest for {triple}")
        out[key] = {**a, "strip_prefix": f"kani-{v}"}
    return out


def tla_sources() -> tuple[dict, dict, dict]:
    """(tla2tools, apalache, jdk) sources per platform key."""
    url = f"https://github.com/tlaplus/tlaplus/releases/download/v{TLA['version']}/tla2tools.jar"
    jar = {"url": url, "sha256": sha(get(url))}
    name = f"apalache-{TLA['apalache']}.tgz"
    ap = github_assets("apalache-mc/apalache", f"v{TLA['apalache']}").get(name)
    if not ap:
        raise SystemExit(f"apalache {TLA['apalache']}: no published digest for {name}")
    jdk = {}
    for key, (os_, arch, home) in JDK_HOSTS.items():
        rel = urllib.parse.quote(TLA["jdk"])
        api = f"https://api.adoptium.net/v3/assets/release_name/eclipse/{rel}?architecture={arch}&image_type=jdk&os={os_}"
        (b,) = [b for b in json.loads(get(api))["binaries"] if b["image_type"] == "jdk"]
        pkg = b["package"]
        jdk[key] = {"url": pkg["link"], "sha256": pkg["checksum"], "strip_prefix": TLA["jdk"] + home}
    return (
        {k: jar for k in PLATFORMS},
        {k: {**ap, "strip_prefix": f"apalache-{TLA['apalache']}"} for k in PLATFORMS},
        jdk,
    )


def lean_sources(v: str = LEAN["version"]) -> dict[str, dict]:
    assets = github_assets("leanprover/lean4", f"v{v}")
    out = {}
    for key, plat in LEAN["assets"].items():
        a = assets.get(f"lean-{v}-{plat}.tar.zst")
        if not a:
            raise SystemExit(f"lean {v}: no published digest for {plat}")
        out[key] = {**a, "strip_prefix": f"lean-{v}-{plat}"}
    return out


def lean_packages(module_file: str) -> dict[str, dict]:
    out = {}
    for tool, repo, commit, version, package, libs, deps, options in LEAN_PACKAGES:
        url = f"https://codeload.github.com/{repo}/tar.gz/{commit}"
        prefix = f"{repo.split('/')[1]}-{commit}" + ("/backends/lean" if tool == "leanpkg-aeneas" else "")
        data = get(url)
        lic = "LICENSE.md" if tool == "leanpkg-aeneas" else "LICENSE"
        retain = {"license": LEAN_PACKAGE_RETENTION["license"], "license_file": lic,
                  "release": LEAN_PACKAGE_RETENTION["release"]}  # fmt: skip
        retention.check_licence(data, {"upstream_url": url, **retain})  # refuses another licence
        src = {"url": url, "sha256": sha(data), "strip_prefix": prefix, "retain": retain}
        version = version or CHARON["aeneas"]
        name = "dp_" + tool.replace("-", "_")
        out[tool] = {
            "version": version,
            "revision": commit,
            "bazel_managed": True,
            "bound_to": "bazel-config",
            "lean": LEAN_COMPAT["version"],
            "lean_package": package,
            "lean_libs": libs,
            "lean_deps": deps,
            "lean_options": options,
            "declared_in": {
                "file": module_file,
                "pattern": rf'name = "{name}", package = "{package}", version = "([^"]+)"',
            },
            "purl": f"pkg:github/{repo}@{commit}",
            "source": {key: dict(src) for key in PLATFORMS},
        }
    return out


def verus_sources() -> dict[str, dict]:
    r = VERUS["release"]
    assets = github_assets("verus-lang/verus", f"release/{r}")
    out = {}
    for key, plat in VERUS["assets"].items():
        a = assets.get(f"verus-{r}-{plat}.zip")
        if not a:
            raise SystemExit(f"verus {r}: no published digest for {plat}")
        out[key] = {**a, "strip_prefix": f"verus-{plat}"}
    return out


def charon_sources() -> tuple[dict, dict]:
    out = []
    for repo, tag, stem in (
        ("AeneasVerif/charon", CHARON["release"], "charon"),
        ("AeneasVerif/aeneas", CHARON["aeneas"], "aeneas"),
    ):
        assets = github_assets(repo, tag)
        got = {}
        for key, plat in CHARON_ASSETS.items():
            a = assets.get(f"{stem}-{plat}.tar.gz")
            if not a:
                raise SystemExit(f"{stem} {tag}: no published digest for {plat}")
            got[key] = {**a, "strip_prefix": ""}
        out.append(got)
    return out[0], out[1]


def nightly_components(date: str, packages: tuple[str, ...]) -> dict[str, dict]:
    """Per platform key: the nightly's component archives, as the channel manifest of that date pins them."""
    doc = tomllib.loads(get(f"https://static.rust-lang.org/dist/{date}/channel-rust-nightly.toml").decode())
    out = {}
    for key, p in PLATFORMS.items():
        t, comps = p["triple"], []
        for name in packages:
            got = doc["pkg"][name]["target"].get(t) or {}
            if not got.get("available"):
                raise SystemExit(f"nightly {date}: {name} is not available for {t}")
            url = got["xz_url"]
            comps.append(
                {
                    "archive": url.rsplit("/", 1)[1],
                    "url": url,
                    "sha256": got["xz_hash"],
                    "install": [name if name == "rustc" else f"{name}-{t}"],
                    "bazel_only": True,
                }
            )
        out[key] = {"type": "rust-components", "components": comps}
    return out


def python_sources(version: str, build: str) -> dict[str, dict]:
    base = f"https://github.com/astral-sh/python-build-standalone/releases/download/{build}"
    sums = {}
    for line in get(f"{base}/SHA256SUMS").decode().splitlines():
        h, _, name = line.partition("  ")
        sums[name.strip()] = h
    out = {}
    for key, p in PLATFORMS.items():
        name = f"cpython-{version}+{build}-{p['triple']}-install_only_stripped.tar.gz"
        if name not in sums:
            raise SystemExit(f"python-build-standalone {build}: {name} not published")
        out[key] = {"url": f"{base}/{name.replace('+', '%2B')}", "sha256": sums[name], "strip": "python"}
    return out


def ruff_sources_and_binary(version: str) -> tuple[dict[str, dict], dict[str, str]]:
    """Archive pins from the release's checksum files; the executable's own sha256 (its closure) from the archive."""
    base = f"https://github.com/astral-sh/ruff/releases/download/{version}"
    srcs, binary = {}, {}
    for key, p in PLATFORMS.items():
        top = f"ruff-{p['triple']}"
        data = get(f"{base}/{top}.tar.gz")
        want = get(f"{base}/{top}.tar.gz.sha256").decode().split()[0]
        if sha(data) != want:
            raise SystemExit(f"ruff {version}: {top}.tar.gz does not match its published checksum")
        srcs[key] = {"url": f"{base}/{top}.tar.gz", "sha256": want, "strip": top, "into": "bin"}
        with tarfile.open(fileobj=__import__("io").BytesIO(data), mode="r:gz") as tar:
            f = tar.extractfile(f"{top}/ruff")
            assert f is not None
            binary[key] = sha(f.read())
    return srcs, binary


def bazel_pins(version: str, bazelisk: str) -> tuple[dict, dict]:
    bz, bl = {}, {}
    for key, p in PLATFORMS.items():
        text = get(
            f"https://github.com/bazelbuild/bazel/releases/download/{version}/bazel-{version}-{p['bazel']}.sha256"
        )
        bz[key] = text.decode().split()[0]
        url = f"https://github.com/bazelbuild/bazelisk/releases/download/v{bazelisk}/bazelisk-{p['bazelisk']}"
        bl[key] = {"url": url, "sha256": sha(get(url)), "type": "binary", "as": "bazel"}
    return bz, bl


def module_pin(name: str, version: str) -> dict:
    url = f"https://bcr.bazel.build/modules/{name}/{version}/source.json"
    return {"kind": "bazel_module", "name": name, "version": version, "source_json_sha256": sha(get(url))}


def locked_versions() -> dict[str, str]:
    text = LOCK.read_text()
    return {n: v for n, v in re.findall(r"^([a-z][a-z0-9_.-]*)==(\S+)", text, re.M)}


def file_closure(sha_by_key: dict[str, str]) -> dict:
    return {"kind": "file", "sha256": dict(sha_by_key), "system_libs": SYSTEM_LIBS}


def measured(tool: str, version: str, prior: dict, measures: dict) -> dict[str, str]:
    got = dict(prior.get("closure", {}).get("sha256", {}))
    got.update(measures.get(f"{tool}@{version}", {}))
    return {k: got.get(k, ZERO) for k in PLATFORMS}


def build(prior: dict, measures: dict) -> dict:
    v = VERSIONS
    rust = rust_components(v["rust"])
    py = python_sources(v["python"], v["python_build"])
    ruff_src, ruff_bin = ruff_sources_and_binary(v["ruff"])
    bz, bl = bazel_pins(v["bazel"], v["bazelisk"])
    mods = {n: module_pin(n, v[n]) for n in ("rules_rust", "rules_python")}
    module_file = "dev-platform/toolchains.MODULE.bazel"
    old = prior.get("profiles", {})

    def prev(profile: str, tool: str) -> dict:
        sibling = PROFILES[profile][1]
        found = old.get(profile, {}).get("tools", {}).get(tool, {})
        return found or old.get(sibling, {}).get("tools", {}).get(tool, {})

    def tools_for(profile: str, langs: tuple[str, ...]) -> dict:
        locked = locked_versions()
        lock_file = "dev-platform/python_lock.txt"
        t: dict = {
            "bazelisk": {
                "version": v["bazelisk"],
                "executable": "bazel",
                "purl": f"pkg:github/bazelbuild/bazelisk@v{v['bazelisk']}",
                "closure": file_closure({k: bl[k]["sha256"] for k in PLATFORMS}),
                "source": bl,
            },
            "bazel": {
                "version": v["bazel"],
                "bazel_managed": True,
                "declared_in": {"file": ".bazelversion", "pattern": r"(\S+)"},
                "launcher": "bazelisk",
                "binary_sha256": bz,
                "purl": f"pkg:github/bazelbuild/bazel@{v['bazel']}",
            },
        }
        if "rust" in langs:
            rv = v["rust"]
            for triple in TARGETS.get(profile, ()):
                t[f"rust-std-{triple}"] = {
                    "version": rv,
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {
                        "file": module_file,
                        "pattern": rf'"rust-std-([0-9.]+)-{re.escape(triple)}\.tar\.xz"',
                    },
                    "purl": f"pkg:generic/rust-std@{rv}?target={triple}",
                    "source": target_std(rv, triple),
                }
            if profile in NDK_PROFILES:
                version = NDK["package"].split(";")[1]
                t["android-ndk"] = {
                    "version": version,
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'ndk\.toolchain\(version = "([^"]+)"'},
                    "purl": f"pkg:generic/android-ndk@{version}?release={NDK['release']}",
                    "source": ndk_sources(),
                }
            if profile in VERIFY_PROFILES:
                kv, night = KANI["version"], KANI["nightly"]
                t["kani"] = {
                    "version": kv,
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'verify\.kani\(version = "([^"]+)"'},
                    "purl": f"pkg:github/model-checking/kani@kani-{kv}",
                    "source": kani_sources(),
                }
                t["rust-nightly-kani"] = {
                    "version": f"nightly-{night}",
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "purpose": f"the compiler of Kani {kv} links this nightly's rustc_driver; used only by Kani",
                    "declared_in": {"file": module_file, "pattern": r'nightly_version = "(nightly-[0-9-]+)"'},
                    "purl": f"pkg:generic/rust@nightly-{night}",
                    "source": nightly_components(night, ("rustc", "rust-std")),
                }
            if profile in VERIFY_PROFILES:
                jar, ap, jdk = tla_sources()
                t["tla2tools"] = {
                    "version": TLA["version"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'verify\.tla\(version = "([^"]+)"'},
                    "purl": f"pkg:github/tlaplus/tlaplus@v{TLA['version']}",
                    "source": jar,
                }
                t["apalache"] = {
                    "version": TLA["apalache"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'apalache_version = "([^"]+)"'},
                    "purl": f"pkg:github/apalache-mc/apalache@v{TLA['apalache']}",
                    "source": ap,
                }
                t["lean"] = {
                    "version": LEAN["version"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'verify\.lean\(version = "([^"]+)"'},
                    "purl": f"pkg:github/leanprover/lean4@v{LEAN['version']}",
                    "source": lean_sources(),
                }
                t[LEAN_COMPAT["tool"]] = {
                    "version": LEAN_COMPAT["version"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "purpose": f"Aeneas {CHARON['aeneas']}'s Lean library and the Mathlib it requires are built for "
                    f"Lean {LEAN_COMPAT['version']}; used only for them and the models they check",
                    "declared_in": {
                        "file": module_file,
                        "pattern": r'repo = "dp_lean_4_31", version = "([^"]+)"',
                    },
                    "purl": f"pkg:github/leanprover/lean4@v{LEAN_COMPAT['version']}",
                    "source": lean_sources(LEAN_COMPAT["version"]),
                }
                t.update(lean_packages(module_file))
                ch, ae = charon_sources()
                t["charon"] = {
                    "version": CHARON["release"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'verify\.charon\(version = "([^"]+)"'},
                    "purl": f"pkg:github/AeneasVerif/charon@{CHARON['release']}",
                    "source": ch,
                }
                t["rust-nightly-charon"] = {
                    "version": f"nightly-{CHARON['nightly']}",
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "purpose": f"Charon {CHARON['release']}'s driver links this nightly's rustc_driver; used only by Charon",
                    "declared_in": {"file": module_file, "pattern": r'rust_version = "(nightly-[0-9-]+)"'},
                    "purl": f"pkg:generic/rust@nightly-{CHARON['nightly']}",
                    "source": nightly_components(CHARON["nightly"], ("rustc", "rust-std")),
                }
                t["aeneas"] = {
                    "version": CHARON["aeneas"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'aeneas_version = "([^"]+)"'},
                    "purl": f"pkg:github/AeneasVerif/aeneas@{CHARON['aeneas']}",
                    "source": ae,
                }
                t["verus"] = {
                    "version": VERUS["release"],
                    "rustc": VERUS["rustc"],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": module_file, "pattern": r'verify\.verus\(version = "([^"]+)"'},
                    "purl": f"pkg:github/verus-lang/verus@release/{VERUS['release']}",
                    "source": verus_sources(),
                }
                t["jdk"] = {
                    "version": TLA["jdk"].removeprefix("jdk-"),
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "purpose": "the Java runtime of TLC and Apalache; used only by them",
                    "declared_in": {"file": module_file, "pattern": r'jdk_version = "([^"]+)"'},
                    "purl": f"pkg:generic/temurin@{TLA['jdk'].removeprefix('jdk-')}",
                    "source": jdk,
                }
            t["rust-toolchain"] = {
                "version": rv,
                "bazel_managed": True,
                "declared_in": {"file": module_file, "pattern": r'versions = \["([^"]+)"\]'},
                "integrity": [{**mods["rules_rust"], "file": module_file}],
                "purl": f"pkg:generic/rust@{rv}",
            }
            t["rust-dev"] = {
                "version": rv,
                "executable": "rustc",
                "purl": f"pkg:generic/rust@{rv}",
                "closure": {
                    "kind": "prefix",
                    "prefix_up": 2,
                    "sha256": measured("rust-dev", rv, prev(profile, "rust-dev"), measures),
                    "system_libs": [*SYSTEM_LIBS, "libz.so.1"],
                },
                "source": {k: {"type": "rust-components", "components": rust[k]} for k in PLATFORMS},
            }
        if "python" in langs:
            pv = v["python"]
            t["python"] = {
                "version": pv,
                "executable": "{python}",
                "probe": {"argv": ["{python}", "--version"], "pattern": r"Python (\S+)"},
                "purl": f"pkg:generic/cpython@{pv}",
                "closure": {
                    "kind": "prefix",
                    "prefix_up": 2,
                    "sha256": measured("python", pv, prev(profile, "python"), measures),
                    "system_libs": SYSTEM_LIBS,
                },
                "source": py,
            }
            t["python-runtime"] = {
                "version": pv,
                "bazel_managed": True,
                "declared_in": {"file": module_file, "pattern": r'python_version = "([^"]+)"'},
                "integrity": [{**mods["rules_python"], "file": module_file}],
                "purl": f"pkg:generic/cpython@{pv}",
            }
            t["ruff"] = {
                "version": v["ruff"],
                "executable": "ruff",
                "probe": {"argv": ["ruff", "--version"], "pattern": r"ruff (\S+)"},
                "purl": f"pkg:pypi/ruff@{v['ruff']}",
                "closure": file_closure(ruff_bin),
                "source": ruff_src,
            }
            for name in ("pytest", "pytest-cov", "coverage", "ty"):
                t[name] = {
                    "version": locked[name],
                    "bazel_managed": True,
                    "bound_to": "bazel-config",
                    "declared_in": {"file": lock_file, "pattern": rf"(?m)^{re.escape(name)}==(\S+)"},
                    "purl": f"pkg:pypi/{name}@{locked[name]}",
                }
        return dict(sorted(t.items()))

    profiles = {}
    for name, (langs, _) in PROFILES.items():
        bazel = {"edition": v["edition"]} if "rust" in langs else {}
        if name in TARGETS:
            bazel["extra_target_triples"] = TARGETS[name]
        if name in XCODE:
            bazel["xcode"] = XCODE[name]
        if name in NDK_PROFILES:
            bazel["android_api"] = NDK["api"]
        profiles[name] = {"tools": tools_for(name, langs), "bazel": bazel}
    return profiles


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--write", action="store_true", help="update toolchains/manifest.json in place")
    ap.add_argument("--closures", type=Path, help="measured closure digests (JSON, see the module docstring)")
    a = ap.parse_args(argv)
    prior = json.loads(MANIFEST.read_text())
    measures = json.loads(a.closures.read_text()) if a.closures else {}
    profiles = build(prior, measures)
    if not a.write:
        print(json.dumps(profiles, indent=2))
        return 0
    prior["profiles"].update(profiles)
    MANIFEST.write_text(json.dumps(prior, indent=2) + "\n")
    print(f"wrote {sorted(profiles)} to {MANIFEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
