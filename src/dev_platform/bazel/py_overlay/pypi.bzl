"""The project's Python distributions (ADR 0029 decision 4), built from dependencies.lock and never resolved:
`dev-platform deps lock` chose one wheel per distribution and platform environment; this extension fetches each
by its sha256 and declares it as a py_library with the dependencies the lock records for that environment.

    pypi = use_extension("@rules_python//dev_platform:pypi.bzl", "pypi")
    pypi.from_lock(lock = "//:dependencies.lock")
    use_repo(pypi, "pypi")

`@pypi//:<name>` is a declared distribution for the platform being built for. A project `pip.parse` is not
used: pip never runs (ADR 0029).

The platform's own tools (pytest, coverage, the type checker) come through the same extension and the same
lifecycle: the release carries its own `dependencies.toml` and `dependencies.lock`, and the module of this
overlay (and no other) declares them:

    pypi.tools(lock = "//dev_platform:dependencies.lock")
    use_repo(pypi, "dp_pytools")

`@dp_pytools//:<name>` is the tool's distribution, the same way.
"""

_SCHEMA = "dev-platform.dependencies-lock/v1"

# platform environments of the lock -> the config_setting that selects them
_ENVS = {
    "darwin-arm64": "@rules_python//dev_platform:darwin_arm64",
    "linux-x86_64": "@rules_python//dev_platform:linux_x86_64",
}

def _repo(dist_id, env, prefix = "dpw__"):
    name, version = dist_id.split(" ")
    return "{}{}-{}__{}".format(prefix, name, version.replace("+", "_"), env)

def _wheel_repo_impl(rctx):
    rctx.download_and_extract(url = rctx.attr.url, sha256 = rctx.attr.sha256, type = "zip")
    rctx.file("REPO.bazel", "")
    rctx.file("BUILD.bazel", "\n".join([
        "# dev-platform (ADR 0029): {} from dependencies.lock".format(rctx.attr.filename),
        'load("@rules_python//python:defs.bzl", "py_library")',
        "",
        "py_library(",
        '    name = "pkg",',
        '    srcs = glob(["**/*.py"], exclude = ["**/* *"], allow_empty = True),',
        '    data = glob(["**"], exclude = ["**/*.py", "**/* *", "**/*.pyc", "BUILD.bazel", "REPO.bazel"]),',
        '    imports = ["."],',
        "    deps = {},".format(repr(rctx.attr.deps)),
        '    visibility = ["//visibility:public"],',
        ")",
        "",
    ]))

_wheel_repo = repository_rule(
    implementation = _wheel_repo_impl,
    attrs = {
        "url": attr.string(mandatory = True),
        "sha256": attr.string(mandatory = True),
        "filename": attr.string(mandatory = True),
        "deps": attr.string_list(),
    },
)

def _hub_impl(rctx):
    rctx.file("BUILD.bazel", rctx.attr.build)

_hub = repository_rule(implementation = _hub_impl, attrs = {"build": attr.string(mandatory = True)})

def _declare(module_ctx, lock_label, prefix, comment):
    """The wheel repositories of one lock and the BUILD file of the hub that aliases its roots."""
    hub = ['# dev-platform (ADR 0029): {}, from dependencies.lock'.format(comment),
           'package(default_visibility = ["//visibility:public"])', ""]
    if lock_label == None:
        return "\n".join(hub)
    lock = json.decode(module_ctx.read(lock_label))
    if lock.get("schema") != _SCHEMA:
        fail("dev-platform pypi: {} is not a {} lock".format(lock_label, _SCHEMA))
    section = lock.get("python") or {"distributions": [], "roots": []}
    for d in section["distributions"]:
        for env, w in d["wheels"].items():
            if env not in _ENVS:
                fail("dev-platform pypi: {} is not an environment this release builds for".format(env))
            deps = ["@{}//:pkg".format(_repo(x["id"], env, prefix)) for x in d.get("dependencies", {}).get(env, [])]
            _wheel_repo(
                name = _repo(d["id"], env, prefix),
                url = w["url"],
                sha256 = w["sha256"],
                filename = w["filename"],
                deps = sorted(deps),
            )
    wheels = {d["id"]: d["wheels"] for d in section["distributions"]}
    for r in section["roots"]:
        branches = ["        {}: {},".format(repr(_ENVS[e]), repr("@{}//:pkg".format(_repo(r["id"], e, prefix)))) for e in sorted(wheels[r["id"]])]
        for name in [r["name"]] + ([r["name"].replace("-", "_")] if "-" in r["name"] else []):
            hub.append('alias(\n    name = "{}",\n    actual = select({{\n{}\n    }}),\n)\n'.format(name, "\n".join(branches)))
    return "\n".join(hub)

def _pypi_impl(module_ctx):
    locks, tools = [], []
    for mod in module_ctx.modules:
        if mod.name == "rules_python":
            if mod.tags.from_lock:
                fail("dev-platform pypi: pypi.from_lock is for projects, not for rules_python")
            tools += [t.lock for t in mod.tags.tools]
            continue
        if mod.tags.tools:
            fail("dev-platform pypi: pypi.tools is the platform's: module {} may not declare it".format(mod.name))
        if mod.tags.from_lock and not mod.is_root:
            fail("dev-platform pypi: only the root module declares distributions (module {})".format(mod.name))
        locks += [t.lock for t in mod.tags.from_lock]
    if len(locks) > 1:
        fail("dev-platform pypi: one pypi.from_lock per project")
    if len(tools) > 1:
        fail("dev-platform pypi: one pypi.tools")
    _hub(name = "pypi", build = _declare(module_ctx, locks[0] if locks else None, "dpw__", "the project's declared distributions"))
    _hub(name = "dp_pytools", build = _declare(module_ctx, tools[0] if tools else None, "dpt__", "the platform's test, coverage and type tools"))
    return module_ctx.extension_metadata(reproducible = True)

pypi = module_extension(
    implementation = _pypi_impl,
    tag_classes = {
        "from_lock": tag_class(attrs = {"lock": attr.label(mandatory = True)}),
        "tools": tag_class(attrs = {"lock": attr.label(mandatory = True)}),
    },
)
