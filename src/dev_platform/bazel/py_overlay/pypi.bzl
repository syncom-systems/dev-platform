"""The project's Python distributions (ADR 0029 decision 4), built from dependencies.lock and never resolved:
`dev-platform deps lock` chose one wheel per distribution and platform environment; this extension fetches each
by its sha256 and declares it as a py_library with the dependencies the lock records for that environment.

    pypi = use_extension("@rules_python//dev_platform:pypi.bzl", "pypi")
    pypi.from_lock(lock = "//:dependencies.lock")
    use_repo(pypi, "pypi")

`@pypi//:<name>` is a declared distribution for the platform being built for. A project `pip.parse` is not used.
"""

_SCHEMA = "dev-platform.dependencies-lock/v1"

# platform environments of the lock -> the config_setting that selects them
_ENVS = {
    "darwin-arm64": "@rules_python//dev_platform:darwin_arm64",
    "linux-x86_64": "@rules_python//dev_platform:linux_x86_64",
}

def _repo(dist_id, env):
    name, version = dist_id.split(" ")
    return "dpw__{}-{}__{}".format(name, version.replace("+", "_"), env)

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

def _pypi_impl(module_ctx):
    locks = []
    for mod in module_ctx.modules:
        if mod.tags.from_lock and not mod.is_root:
            fail("dev-platform pypi: only the root module declares distributions (module {})".format(mod.name))
        locks += [t.lock for t in mod.tags.from_lock]
    if len(locks) > 1:
        fail("dev-platform pypi: one pypi.from_lock per project")
    hub = ['# dev-platform (ADR 0029): the project\'s declared distributions, from dependencies.lock',
           'package(default_visibility = ["//visibility:public"])', ""]
    if locks:
        lock = json.decode(module_ctx.read(locks[0]))
        if lock.get("schema") != _SCHEMA:
            fail("dev-platform pypi: {} is not a {} lock".format(locks[0], _SCHEMA))
        section = lock.get("python") or {"distributions": [], "roots": []}
        for d in section["distributions"]:
            for env, w in d["wheels"].items():
                if env not in _ENVS:
                    fail("dev-platform pypi: {} is not an environment this release builds for".format(env))
                deps = ["@{}//:pkg".format(_repo(x["id"], env)) for x in d.get("dependencies", {}).get(env, [])]
                _wheel_repo(
                    name = _repo(d["id"], env),
                    url = w["url"],
                    sha256 = w["sha256"],
                    filename = w["filename"],
                    deps = sorted(deps),
                )
        wheels = {d["id"]: d["wheels"] for d in section["distributions"]}
        for r in section["roots"]:
            branches = ["        {}: {},".format(repr(_ENVS[e]), repr("@{}//:pkg".format(_repo(r["id"], e)))) for e in sorted(wheels[r["id"]])]
            hub.append('alias(\n    name = "{}",\n    actual = select({{\n{}\n    }}),\n)\n'.format(r["name"], "\n".join(branches)))
    _hub(name = "pypi", build = "\n".join(hub))
    return module_ctx.extension_metadata(reproducible = True)

pypi = module_extension(
    implementation = _pypi_impl,
    tag_classes = {"from_lock": tag_class(attrs = {"lock": attr.label(mandatory = True)})},
)
