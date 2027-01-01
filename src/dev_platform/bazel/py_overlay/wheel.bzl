"""Wheels with the platform's tags (ADR 0029 decision 6): pure Python, or with extension modules built by the
platform (PyO3: `@rules_rust//dev_platform:pyo3.bzl`).

    load("@rules_python//dev_platform:wheel.bzl", "dp_py_wheel")

    dp_py_wheel(
        name = "wheel",
        distribution = "fastmath",
        version = "1.0.0",
        deps = [":fm"],                  # py_library targets; their data (extension modules) is included
        abi3 = "3.9",                    # extension modules on the stable ABI from 3.9 (None: this CPython only)
        manylinux = "2_28",              # on Linux: manylinux_2_28_<arch>, checked (None: linux_<arch>)
        strip_path_prefixes = ["fm"],
    )

The platform tag is the build platform's: `macosx_11_0_arm64`, `linux_x86_64`, `linux_aarch64`. A manylinux tag
is a claim about the glibc and the libraries an extension needs, so it is made only with `manylinux`, and then
checked: `<name>` is the wheel and carries a validation of every ELF file in it (architecture, glibc symbol
versions, libraries loaded), which fails the build of the wheel if the claim does not hold. It holds for a wheel
built for a platform Linux target (`--config=dp-linux-x86_64`, `--config=dp-linux-aarch64`), which links against
glibc 2.28 on every host; a wheel built for a Linux host with a newer glibc is refused, with the symbol versions
that say why. `<name>_unchecked` does not exist: there is no way to publish the claim without the check.
"""

load("//python:packaging.bzl", "py_package", "py_wheel")

_PLATFORM = {
    Label("//dev_platform:darwin_arm64"): "macosx_11_0_arm64",
    Label("//dev_platform:linux_x86_64"): "linux_x86_64",
    Label("//dev_platform:linux_aarch64"): "linux_aarch64",
}

# the glibc the platform's Linux targets link against (zig): the only manylinux claim the platform can make
_GLIBC = "2_28"

def _manylinux(version):
    return {
        Label("//dev_platform:darwin_arm64"): "macosx_11_0_arm64",
        Label("//dev_platform:linux_x86_64"): "manylinux_{}_x86_64".format(version),
        Label("//dev_platform:linux_aarch64"): "manylinux_{}_aarch64".format(version),
    }

def _checked_impl(ctx):
    wheel = ctx.file.wheel
    stamp = ctx.actions.declare_file(ctx.label.name + ".manylinux-checked")
    ctx.actions.run(
        executable = ctx.executable._check,
        arguments = [wheel.path, stamp.path],
        inputs = [wheel],
        outputs = [stamp],
        mnemonic = "DpManylinux",
        progress_message = "Checking the manylinux claim of %{input}",
    )
    return [
        DefaultInfo(files = depset([wheel]), runfiles = ctx.runfiles(files = [wheel])),
        OutputGroupInfo(_validation = depset([stamp])),
    ]

_checked_wheel = rule(
    implementation = _checked_impl,
    attrs = {
        "wheel": attr.label(allow_single_file = [".whl"], mandatory = True),
        "_check": attr.label(default = Label("//dev_platform:manylinux_check"), executable = True, cfg = "exec"),
    },
)

_CPYTHON = "@@PYTHON_TAG@@"

def dp_py_wheel(name, distribution, version, deps, native = True, abi3 = None, manylinux = None, **kwargs):
    """A wheel of `deps`, tagged for the platform's CPython (or its stable ABI), or pure Python (`native = False`)."""
    if abi3 and not native:
        fail("dp_py_wheel: abi3 applies to wheels with extension modules (native = True)")
    if manylinux and not native:
        fail("dp_py_wheel: manylinux applies to wheels with extension modules (native = True)")
    if manylinux and manylinux != _GLIBC:
        fail("dp_py_wheel: manylinux = \"{}\": the platform's Linux targets link against glibc {}".format(manylinux, _GLIBC.replace("_", ".")))
    platform = select(_manylinux(manylinux) if manylinux else _PLATFORM)
    visibility = kwargs.pop("visibility", None)
    py_package(name = name + "_files", deps = deps)
    if not native:
        tags = {"python_tag": "py3", "abi": "none", "platform": "any"}
    elif abi3:
        major, minor = abi3.split(".")
        tags = {
            "python_tag": "cp{}{}".format(major, minor),
            "abi": "abi3",
            "platform": platform,
            "python_requires": ">={}".format(abi3),
        }
    else:
        tags = {"python_tag": _CPYTHON, "abi": _CPYTHON, "platform": platform}
    py_wheel(
        name = name + "_wheel" if manylinux else name,
        distribution = distribution,
        version = version,
        deps = [":" + name + "_files"],
        visibility = ["//visibility:private"] if manylinux else visibility,
        **(tags | kwargs)
    )
    if manylinux:
        _checked_wheel(name = name, wheel = ":" + name + "_wheel", visibility = visibility, tags = kwargs.get("tags"))
