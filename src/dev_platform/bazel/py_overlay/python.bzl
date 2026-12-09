"""Python rules of the platform's verified rules_python (ADR 0029): pytest-based tests with Bazel coverage.

Load from `@rules_python//dev_platform:python.bzl`. Every label here is a Label(), so it names this package
whichever project calls the macro.
"""

load("//python:defs.bzl", "py_test")

_PYTEST_MAIN = Label("//dev_platform:pytest_main.py")
_COVERAGERC = Label("//dev_platform:coveragerc")
_PYTEST = Label("@dp_pytools//:pytest")
_PYTEST_COV = Label("@dp_pytools//:pytest_cov")

def _dp_executable_impl(ctx):
    out = ctx.actions.declare_file(ctx.label.name)
    ctx.actions.symlink(output = out, target_file = ctx.file.src, is_executable = True)
    return [DefaultInfo(executable = out, files = depset([out]), runfiles = ctx.runfiles(files = [ctx.file.src]))]

dp_executable = rule(
    implementation = _dp_executable_impl,
    attrs = {"src": attr.label(allow_single_file = True, mandatory = True)},
    executable = True,
)

def dp_py_test(name, srcs, deps = [], args = [], data = [], **kwargs):
    """A py_test that runs `srcs` with the platform's pinned pytest (and LCOV coverage under `bazel coverage`)."""
    py_test(
        name = name,
        srcs = srcs + [_PYTEST_MAIN],
        main = _PYTEST_MAIN,
        args = ["--dp-coveragerc=$(rootpath %s)" % _COVERAGERC] + ["$(rootpath %s)" % s for s in srcs] + args,
        data = data + [_COVERAGERC],
        deps = deps + [_PYTEST, _PYTEST_COV],
        **kwargs
    )
