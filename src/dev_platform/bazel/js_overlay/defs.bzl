"""Node.js and TypeScript rules of the platform (ADR 0035), over rules_js. Everything runs on the pinned
Node.js and on the npm packages `dependencies.lock` records; npm and npx never execute.

    load("@aspect_rules_js//dev_platform:defs.bzl", "dp_npm_run", "dp_npm_test", "dp_ts_project", "dp_vitest_test")
    load("@npm//:defs.bzl", "npm_link_all_packages")

    npm_link_all_packages()

    dp_ts_project(
        name = "dist",
        srcs = glob(["src/**/*.ts"]),
        deps = [":node_modules/@types/node"],
    )

    dp_vitest_test(
        name = "test",
        srcs = glob(["test/**/*.ts"]) + [":dist"],
        config = "vitest.config.mts",
        node_versions = ["22", "24"],
    )

The compiler and the test runner are the project's own locked packages (`typescript`, `vitest` in
package.json), so the project decides their versions and the lock pins them.
"""

load("//js:defs.bzl", "js_run_binary", "js_test")
load(":toolchains.bzl", "NODES", "SELECTED")

_RUN = Label("//dev_platform:run_bin")
_ENTRY = Label("//dev_platform:run_bin_cjs")

def _bin(package, bin):
    return bin or package.split("/")[-1]

def _modules(package):
    return ":node_modules/" + package

def dp_npm_run(name, package, bin = None, args = [], srcs = [], outs = [], out_dirs = [], **kwargs):
    """Runs an executable of a locked npm package as a build action, in this package's directory.

    Args:
        name: the target.
        package: the npm package that declares the executable (`bin` of its package.json).
        bin: the executable; by default the package's name.
        args: its arguments.
        srcs: the files it reads; `:node_modules/<package>` is added.
        outs: the files it writes, relative to this package.
        out_dirs: the directories it writes.
        **kwargs: passed to rules_js's `js_run_binary`.
    """
    js_run_binary(
        name = name,
        tool = _RUN,
        args = [package, _bin(package, bin)] + args,
        srcs = srcs + ([] if _modules(package) in srcs else [_modules(package)]),
        outs = outs,
        out_dirs = out_dirs,
        chdir = native.package_name(),
        mnemonic = kwargs.pop("mnemonic", "NpmRun"),
        **kwargs
    )

def _node_test(name, node_versions, tags, env = {}, **kwargs):
    """One test on the project's Node.js, or one per named line and a suite of them. Each test's environment
    names its line in DEV_PLATFORM_NODE_LINE."""
    if not node_versions:
        js_test(name = name, tags = tags, env = {"DEV_PLATFORM_NODE_LINE": SELECTED} | env, **kwargs)
        return
    tests = []
    for line in node_versions:
        if line not in NODES:
            fail("node_versions: this release pins Node.js {} only, not {}".format(", ".join(NODES.keys()), line))
        tests.append("{}_node{}".format(name, line))
        js_test(
            name = tests[-1],
            node_toolchain = Label("//dev_platform:node" + line),
            tags = tags,
            env = {"DEV_PLATFORM_NODE_LINE": line} | env,
            **kwargs
        )
    native.test_suite(name = name, tests = tests, tags = tags)

def dp_npm_test(name, package, bin = None, args = [], data = [], node_versions = None, tags = [], **kwargs):
    """A test that runs an executable of a locked npm package in this package's directory.

    Args:
        name: the target; with `node_versions`, a suite of `<name>_node<line>` tests.
        package: the npm package that declares the executable.
        bin: the executable; by default the package's name.
        args: its arguments.
        data: the files it reads; `:node_modules/<package>` is added.
        node_versions: the Node.js lines to run on (of those the release pins), each its own test; by
            default the line the project selected.
        tags: the tests' tags.
        **kwargs: passed to rules_js's `js_test`.
    """
    _node_test(
        name,
        node_versions,
        tags,
        entry_point = _ENTRY,
        fixed_args = [package, _bin(package, bin)] + args,
        data = data + ([] if _modules(package) in data else [_modules(package)]),
        chdir = native.package_name(),
        **kwargs
    )

def dp_node_test(name, entry_point, data = [], node_versions = None, tags = [], **kwargs):
    """A test that is one Node.js program: it passes when the program exits with 0.

    Args:
        name: the target; with `node_versions`, a suite of `<name>_node<line>` tests.
        entry_point: the program.
        data: the files and `:node_modules/<package>` targets it reads.
        node_versions: as for `dp_npm_test`.
        tags: the tests' tags.
        **kwargs: passed to rules_js's `js_test`.
    """
    _node_test(name, node_versions, tags, entry_point = entry_point, data = data, **kwargs)

def dp_ts_project(name, srcs, tsconfig = "tsconfig.json", deps = [], out_dir = "dist", args = [], **kwargs):
    """Compiles TypeScript with the project's locked `typescript`: `tsc -p <tsconfig> --outDir <out_dir>`.

    Args:
        name: the target; its output is the directory `out_dir`.
        srcs: the sources.
        tsconfig: the configuration; its paths are relative to this package.
        deps: what the sources import: `:node_modules/<package>` targets and other targets' outputs.
        out_dir: the output directory, relative to this package.
        args: more compiler arguments.
        **kwargs: passed to rules_js's `js_run_binary`.
    """
    dp_npm_run(
        name = name,
        package = "typescript",
        bin = "tsc",
        args = ["-p", tsconfig, "--outDir", out_dir] + args,
        srcs = srcs + [tsconfig] + deps,
        out_dirs = [out_dir],
        mnemonic = "TypeScript",
        **kwargs
    )

def dp_vitest_test(name, srcs, config = None, deps = [], args = [], node_versions = None, tags = [], **kwargs):
    """Runs the project's locked `vitest` once (`vitest run`) in this package's directory.

    Args:
        name: the target; with `node_versions`, a suite of `<name>_node<line>` tests.
        srcs: the tests and what they read.
        config: the Vitest configuration file, if any.
        deps: what the tests import: `:node_modules/<package>` targets and other targets' outputs.
        args: more Vitest arguments.
        node_versions: as for `dp_npm_test`.
        tags: the tests' tags.
        **kwargs: passed to rules_js's `js_test`.
    """
    dp_npm_test(
        name = name,
        package = "vitest",
        args = ["run"] + (["--config", config] if config else []) + args,
        data = srcs + ([config] if config else []) + deps,
        node_versions = node_versions,
        tags = tags,
        **kwargs
    )
