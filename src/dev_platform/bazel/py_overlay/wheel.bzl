"""Wheels with the platform's tags (ADR 0029 decision 6): pure Python, or with extension modules built by the
platform (PyO3: `@rules_rust//dev_platform:pyo3.bzl`).

    load("@rules_python//dev_platform:wheel.bzl", "dp_py_wheel")

    dp_py_wheel(
        name = "wheel",
        distribution = "fastmath",
        version = "1.0.0",
        deps = [":fm"],                  # py_library targets; their data (extension modules) is included
        abi3 = "3.9",                    # extension modules on the stable ABI from 3.9 (None: this CPython only)
        strip_path_prefixes = ["fm"],
    )

The platform tag is the build platform's (`macosx_11_0_arm64`, `linux_x86_64`): a manylinux tag is a claim about
the libraries an extension links, which this rule does not audit, so it is not made.
"""

load("//python:packaging.bzl", "py_package", "py_wheel")

_PLATFORM = {
    Label("//dev_platform:darwin_arm64"): "macosx_11_0_arm64",
    Label("//dev_platform:linux_x86_64"): "linux_x86_64",
}

_CPYTHON = "@@PYTHON_TAG@@"

def dp_py_wheel(name, distribution, version, deps, native = True, abi3 = None, **kwargs):
    """A wheel of `deps`, tagged for the platform's CPython (or its stable ABI), or pure Python (`native = False`)."""
    if abi3 and not native:
        fail("dp_py_wheel: abi3 applies to wheels with extension modules (native = True)")
    py_package(name = name + "_files", deps = deps)
    if not native:
        tags = {"python_tag": "py3", "abi": "none", "platform": "any"}
    elif abi3:
        major, minor = abi3.split(".")
        tags = {
            "python_tag": "cp{}{}".format(major, minor),
            "abi": "abi3",
            "platform": select(_PLATFORM),
            "python_requires": ">={}".format(abi3),
        }
    else:
        tags = {"python_tag": _CPYTHON, "abi": _CPYTHON, "platform": select(_PLATFORM)}
    py_wheel(
        name = name,
        distribution = distribution,
        version = version,
        deps = [":" + name + "_files"],
        **(tags | kwargs)
    )
