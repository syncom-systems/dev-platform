"""The platform's crate repositories (ADR 0029 decision 4): built from the project's dependencies.lock, never
resolved. `dev-platform deps lock` resolves (without Cargo); the launcher verifies the lock against
dependencies.toml before Bazel runs; this extension only fetches each locked archive by its sha256 and declares
its targets from the lock's per-platform view.

    crates = use_extension("@rules_rust//dev_platform:crates.bzl", "crates")
    crates.from_lock(lock = "//:dependencies.lock")
    use_repo(crates, "crates")

`@crates//:<name>` is a declared crate (`kind = "build"` and proc-macro crates are their host builds). Each crate
has a `lib` (built for the target) and a `lib_host` (for build scripts and proc-macros) target, each with the
features and dependencies the lock records for that context.
"""

_SCHEMA = "dev-platform.dependencies-lock/v1"

# approved triples -> the constraints of the platforms Bazel builds for (bazelconf.PLATFORMS, TARGETS)
_TRIPLES = {
    "aarch64-apple-darwin": ["@platforms//os:macos", "@platforms//cpu:aarch64"],
    "x86_64-unknown-linux-gnu": ["@platforms//os:linux", "@platforms//cpu:x86_64"],
    "aarch64-unknown-none-softfloat": ["@platforms//os:none", "@platforms//cpu:aarch64"],
}

def _repo_name(crate_id):
    name, version = crate_id.split(" ")
    return "dpc__{}-{}".format(name, version.replace("+", "_"))

def _label(crate_id, host):
    return "@{}//:{}".format(_repo_name(crate_id), "lib_host" if host else "lib")

def _cond(triple):
    return "@crates//platforms:" + triple

def _select(by_triple):
    if not by_triple:
        return "[]"
    lines = ["select({"]
    for t in sorted(by_triple):
        lines.append("        {}: {},".format(repr(_cond(t)), repr(sorted(by_triple[t]))))
    lines.append("    })")
    return "\n".join(lines)

def _select_dict(by_triple):
    if not by_triple:
        return "{}"
    lines = ["select({"]
    for t in sorted(by_triple):
        lines.append("        {}: {},".format(repr(_cond(t)), repr(by_triple[t])))
    lines.append("    })")
    return "\n".join(lines)

def _views(lock):
    """crate id -> context -> triple -> {features, deps}: the target context from each build for that target,
    the host context unified over every build on that host."""
    out = {}
    for key in sorted(lock["platforms"]):
        p = lock["platforms"][key]
        for ctx, triple in (("target", p["target_triple"]), ("host", p["host_triple"])):
            if triple not in _TRIPLES:
                fail("dev-platform crates: {} is not a triple this release builds for".format(triple))
            for cid, v in p[ctx].items():
                per = out.setdefault(cid, {}).setdefault(ctx, {})
                cur = per.setdefault(triple, {"features": {}, "deps": {}})
                for f in v["features"]:
                    cur["features"][f] = True
                for d in v["deps"]:
                    cur["deps"][(d[0], d[1], d[2])] = True
    return out

def _crate_build(c, views, proc_macros):
    lines = [
        "# dev-platform (ADR 0029): generated from dependencies.lock; Cargo never runs",
        'load("@rules_rust//rust:defs.bzl", "rust_library", "rust_proc_macro")',
        'load("@rules_rust//cargo:defs.bzl", "cargo_build_script")',
        "",
        'package(default_visibility = ["//visibility:public"])',
        "",
    ]
    lib_rule = "rust_proc_macro" if c["proc_macro"] else "rust_library"
    for ctx in ("target", "host"):
        per = views.get(ctx)
        if not per:
            continue
        host = ctx == "host"
        suffix = "_host" if host else ""
        feats, deps, macros, aliases, bdeps, bmacros = {}, {}, {}, {}, {}, {}
        for triple, v in per.items():
            feats[triple] = list(v["features"].keys())
            deps[triple], macros[triple], aliases[triple], bdeps[triple], bmacros[triple] = [], [], {}, [], []
            for (name, cid, kind) in v["deps"].keys():
                is_macro = proc_macros.get(cid, False)
                label = _label(cid, host or is_macro or kind == "build")
                if kind == "build":
                    (bmacros if is_macro else bdeps)[triple].append(label)
                    continue
                (macros if is_macro else deps)[triple].append(label)
                if name.replace("-", "_") != proc_macros.get("lib:" + cid):
                    aliases[triple][label] = name.replace("-", "_")
        if c["build_script"]:
            lines += [
                "cargo_build_script(",
                '    name = "build_script{}",'.format(suffix),
                '    crate_root = "{}",'.format(c["build_script"]),
                '    srcs = glob(["**/*.rs"]),',
                '    crate_name = "build_script_build",',
                '    edition = "{}",'.format(c["edition"]),
                '    version = "{}",'.format(c["version"]),
                '    pkg_name = "{}",'.format(c["name"]),
                "    crate_features = {},".format(_select(feats)),
                "    deps = {},".format(_select(bdeps)),
                "    proc_macro_deps = {},".format(_select(bmacros)),
                '    data = glob(["**"], exclude = ["BUILD.bazel", "REPO.bazel"]),',
                '    compile_data = glob(["**"], exclude = ["BUILD.bazel", "REPO.bazel"]),',
                '    rustc_flags = ["--cap-lints=allow"],',
            ]
            if c.get("links"):
                lines.append('    links = "{}",'.format(c["links"]))
            lines.append(")")
            lines.append("")
        lines += [
            "{}(".format(lib_rule),
            '    name = "lib{}",'.format(suffix),
            '    crate_name = "{}",'.format(c["lib_name"]),
            '    crate_root = "{}",'.format(c["lib_path"]),
            '    srcs = glob(["**/*.rs"]),',
            '    compile_data = glob(["**"], exclude = ["**/*.rs", "BUILD.bazel", "REPO.bazel"]),',
            '    edition = "{}",'.format(c["edition"]),
            '    version = "{}",'.format(c["version"]),
            "    crate_features = {},".format(_select(feats)),
            "    deps = {}{},".format(_select(deps), ' + [":build_script{}"]'.format(suffix) if c["build_script"] else ""),
            "    proc_macro_deps = {},".format(_select(macros)),
            "    aliases = {},".format(_select_dict(aliases)),
            '    rustc_env = {"CARGO_PKG_NAME": "%s"},' % c["name"],
            '    rustc_flags = ["--cap-lints=allow"],',
            ")",
            "",
        ]
    return "\n".join(lines)

def _crate_repo_impl(rctx):
    rctx.download_and_extract(
        url = rctx.attr.url,
        sha256 = rctx.attr.sha256,
        type = "tar.gz",
        stripPrefix = rctx.attr.strip_prefix,
    )
    rctx.file("BUILD.bazel", rctx.attr.build)
    rctx.file("REPO.bazel", "")

_crate_repo = repository_rule(
    implementation = _crate_repo_impl,
    attrs = {
        "url": attr.string(mandatory = True),
        "sha256": attr.string(mandatory = True),
        "strip_prefix": attr.string(mandatory = True),
        "build": attr.string(mandatory = True),
    },
)

def _hub_impl(rctx):
    rctx.file("BUILD.bazel", rctx.attr.build)
    rctx.file("platforms/BUILD.bazel", rctx.attr.platforms)

_hub = repository_rule(
    implementation = _hub_impl,
    attrs = {"build": attr.string(mandatory = True), "platforms": attr.string(mandatory = True)},
)

def _crates_impl(module_ctx):
    locks = []
    for mod in module_ctx.modules:
        if mod.tags.from_lock and not mod.is_root:
            fail("dev-platform crates: only the root module declares crates (module {})".format(mod.name))
        locks += [t.lock for t in mod.tags.from_lock]
    if len(locks) > 1:
        fail("dev-platform crates: one crates.from_lock per project")
    platforms = ['package(default_visibility = ["//visibility:public"])', ""]
    for t in sorted(_TRIPLES):
        platforms.append("config_setting(\n    name = {},\n    constraint_values = {},\n)\n".format(repr(t), repr(_TRIPLES[t])))
    hub = ["# dev-platform (ADR 0029): the project's declared crates, from dependencies.lock", 'package(default_visibility = ["//visibility:public"])', ""]
    if locks:
        lock = json.decode(module_ctx.read(locks[0]))
        if lock.get("schema") != _SCHEMA:
            fail("dev-platform crates: {} is not a {} lock".format(locks[0], _SCHEMA))
        views = _views(lock)
        proc_macros = {}
        for c in lock["crates"]:
            proc_macros[c["id"]] = c["proc_macro"]
            proc_macros["lib:" + c["id"]] = c["lib_name"]
        for c in lock["crates"]:
            if c["id"] not in views:
                continue  # in the graph, built for none of the approved platforms
            _crate_repo(
                name = _repo_name(c["id"]),
                url = c["source"],
                sha256 = c["sha256"],
                strip_prefix = "{}-{}".format(c["name"], c["version"]),
                build = _crate_build(c, views[c["id"]], proc_macros),
            )
        for r in lock["roots"]:
            host = r["kind"] == "build" or proc_macros[r["id"]]
            hub.append('alias(\n    name = "{}",\n    actual = "{}",\n)\n'.format(r["name"], _label(r["id"], host)))
    _hub(name = "crates", build = "\n".join(hub), platforms = "\n".join(platforms))
    return module_ctx.extension_metadata(reproducible = True)

crates = module_extension(
    implementation = _crates_impl,
    tag_classes = {"from_lock": tag_class(attrs = {"lock": attr.label(mandatory = True)})},
)
