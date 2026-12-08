"""The release's pinned Android NDK (ADR 0029 decision 7) as C/C++ toolchains for the platform's Android targets.

rules_rust's overlay uses this extension when the profile has Android targets: the NDK is downloaded by its
pinned sha256 for the host, only when an Android platform is built for, and its clang and lld become the cc
toolchain Rust links with and build scripts (cc-rs) compile with. Nothing is installed; ANDROID_NDK_HOME and
any NDK on the machine are not used.
"""

load("@rules_cc//cc:action_names.bzl", "ACTION_NAMES")
load("@rules_cc//cc:cc_toolchain_config_lib.bzl", "feature", "flag_group", "flag_set", "tool_path")
load("@rules_cc//cc/common:cc_common.bzl", "cc_common")
load("@rules_cc//cc/toolchains:cc_toolchain_config_info.bzl", "CcToolchainConfigInfo")

# Android ABI -> (clang target prefix, Bazel cpu constraint)
_ABIS = {
    "aarch64-linux-android": ("aarch64-linux-android", "aarch64"),
    "x86_64-linux-android": ("x86_64-linux-android", "x86_64"),
}

# host platform key -> (the NDK's prebuilt directory, exec constraints)
_HOSTS = {
    "darwin-arm64": ("darwin-x86_64", ["@platforms//os:macos", "@platforms//cpu:aarch64"]),
    "linux-x86_64": ("linux-x86_64", ["@platforms//os:linux", "@platforms//cpu:x86_64"]),
}

_COMPILE = [
    ACTION_NAMES.assemble,
    ACTION_NAMES.preprocess_assemble,
    ACTION_NAMES.c_compile,
    ACTION_NAMES.cpp_compile,
    ACTION_NAMES.cpp_header_parsing,
    ACTION_NAMES.cpp_module_compile,
]
_LINK = [
    ACTION_NAMES.cpp_link_executable,
    ACTION_NAMES.cpp_link_dynamic_library,
    ACTION_NAMES.cpp_link_nodeps_dynamic_library,
]

def _config_impl(ctx):
    target = "--target={}{}".format(ctx.attr.clang_target, ctx.attr.api)
    tools = {
        "gcc": "clang",
        "cpp": "clang++",
        "ld": "ld.lld",
        "ar": "llvm-ar",
        "nm": "llvm-nm",
        "objcopy": "llvm-objcopy",
        "objdump": "llvm-objdump",
        "strip": "llvm-strip",
        "gcov": "llvm-cov",
        "dwp": "llvm-dwp",
    }
    features = [
        feature(name = "supports_pic", enabled = True),
        feature(name = "supports_dynamic_linker", enabled = True),
        feature(
            name = "dp_android_compile",
            enabled = True,
            flag_sets = [flag_set(actions = _COMPILE, flag_groups = [flag_group(flags = [
                target,
                "-fPIC",
                "-no-canonical-prefixes",
                "-ffunction-sections",
                "-fdata-sections",
                "-fstack-protector-strong",
                "-D__ANDROID_API__={}".format(ctx.attr.api),
            ])])],
        ),
        feature(
            name = "dp_android_link",
            enabled = True,
            flag_sets = [flag_set(actions = _LINK, flag_groups = [flag_group(flags = [
                target,
                "-fuse-ld=lld",
                "-no-canonical-prefixes",
                "-Wl,--build-id=sha1",
                "-Wl,--no-undefined",
                "-Wl,-z,max-page-size=16384",  # 16 KB pages, required by Google Play for new apps
            ])])],
        ),
    ]
    return cc_common.create_cc_toolchain_config_info(
        ctx = ctx,
        toolchain_identifier = "dp-android-" + ctx.attr.clang_target,
        target_system_name = ctx.attr.clang_target,
        target_cpu = ctx.attr.cpu,
        target_libc = "bionic",
        compiler = "clang",
        abi_version = "android{}".format(ctx.attr.api),
        abi_libc_version = "android{}".format(ctx.attr.api),
        tool_paths = [tool_path(name = k, path = "{}/{}".format(ctx.attr.bin, v)) for k, v in tools.items()],
        cxx_builtin_include_directories = ctx.attr.include_dirs,
        features = features,
    )

dp_android_cc_config = rule(
    implementation = _config_impl,
    attrs = {
        "clang_target": attr.string(mandatory = True),
        "api": attr.int(mandatory = True),
        "cpu": attr.string(mandatory = True),
        "bin": attr.string(mandatory = True),
        "include_dirs": attr.string_list(),
    },
    provides = [CcToolchainConfigInfo],
)

def _host_key(rctx):
    os, arch = rctx.os.name.lower(), rctx.os.arch
    if os.startswith("mac") and arch in ("aarch64", "arm64"):
        return "darwin-arm64"
    if os.startswith("linux") and arch in ("amd64", "x86_64"):
        return "linux-x86_64"
    fail("dev-platform: the Android NDK is pinned for {}, not {} {}".format(sorted(_HOSTS), os, arch))

def _ndk_impl(rctx):
    host = _host_key(rctx)
    src = json.decode(rctx.attr.sources)[host]
    rctx.download_and_extract(url = src["url"], sha256 = src["sha256"], stripPrefix = rctx.attr.strip_prefix)
    prebuilt = "toolchains/llvm/prebuilt/" + _HOSTS[host][0]
    root = str(rctx.path(prebuilt))
    clang_dirs = [str(p) for p in rctx.path(prebuilt + "/lib/clang").readdir()]
    if len(clang_dirs) != 1:
        fail("dev-platform: the NDK must have one clang resource directory, has {}".format(clang_dirs))
    includes = [clang_dirs[0] + "/include", root + "/sysroot/usr/include"]
    lines = [
        "# dev-platform (ADR 0029): Android NDK {} for {}".format(rctx.attr.version, host),
        'load("@rules_cc//cc:defs.bzl", "cc_toolchain")',
        'load("{}", "dp_android_cc_config")'.format(rctx.attr.config_bzl),
        "",
        'package(default_visibility = ["//visibility:public"])',
        "",
        "filegroup(",
        '    name = "all_files",',
        '    srcs = glob(["{p}/bin/**", "{p}/lib/**", "{p}/sysroot/**"], exclude = ["**/* *"]),'.format(p = prebuilt),
        ")",
        "",
    ]
    for abi, (clang_target, cpu) in sorted(_ABIS.items()):
        name = abi.replace("-", "_")
        lines += [
            "dp_android_cc_config(",
            '    name = "{}_config",'.format(name),
            '    clang_target = "{}",'.format(clang_target),
            "    api = {},".format(rctx.attr.api),
            '    cpu = "{}",'.format(cpu),
            '    bin = "{}/bin",'.format(prebuilt),
            "    include_dirs = {},".format(repr(includes)),
            ")",
            "",
            "cc_toolchain(",
            '    name = "{}",'.format(name),
            '    toolchain_config = ":{}_config",'.format(name),
            '    all_files = ":all_files",',
            '    ar_files = ":all_files",',
            '    as_files = ":all_files",',
            '    compiler_files = ":all_files",',
            '    dwp_files = ":all_files",',
            '    linker_files = ":all_files",',
            '    objcopy_files = ":all_files",',
            '    strip_files = ":all_files",',
            "    supports_param_files = True,",
            ")",
            "",
        ]
    rctx.file("BUILD.bazel", "\n".join(lines))
    rctx.file("REPO.bazel", "")

_ndk = repository_rule(
    implementation = _ndk_impl,
    attrs = {
        "version": attr.string(mandatory = True),
        "api": attr.int(mandatory = True),
        "strip_prefix": attr.string(mandatory = True),
        "sources": attr.string(mandatory = True),  # JSON: host key -> {url, sha256}
        "config_bzl": attr.string(mandatory = True),
    },
)

# this file, wherever the platform placed it (rules_rust's overlay, or the project's generated package)
_SELF = str(Label(":android.bzl"))

def _toolchains_impl(rctx):
    # declarations only: reading them does not fetch the NDK
    lines = ['package(default_visibility = ["//visibility:public"])', ""]
    for host, (_prebuilt, exec_constraints) in sorted(_HOSTS.items()):
        for abi, (_clang, cpu) in sorted(_ABIS.items()):
            name = abi.replace("-", "_")
            lines += [
                "toolchain(",
                '    name = "{}__{}",'.format(name, host.replace("-", "_")),
                "    exec_compatible_with = {},".format(repr(exec_constraints)),
                '    target_compatible_with = ["@platforms//os:android", "@platforms//cpu:{}"],'.format(cpu),
                '    toolchain = "@{}//:{}",'.format(rctx.attr.ndk, name),
                '    toolchain_type = "@bazel_tools//tools/cpp:toolchain_type",',
                ")",
                "",
            ]
    rctx.file("BUILD.bazel", "\n".join(lines))
    rctx.file("REPO.bazel", "")

_toolchains = repository_rule(implementation = _toolchains_impl, attrs = {"ndk": attr.string(mandatory = True)})

def _ndk_ext_impl(module_ctx):
    tags = [t for mod in module_ctx.modules for t in mod.tags.toolchain]
    if len(tags) != 1:
        fail("dev-platform: exactly one ndk.toolchain (the release's), got {}".format(len(tags)))
    for mod in module_ctx.modules:
        if mod.tags.toolchain and not (mod.name == "rules_rust" or mod.is_root):
            fail("dev-platform: the Android NDK is the release's; module {} may not declare one".format(mod.name))
    t = tags[0]
    _ndk(
        name = "dp_android_ndk",
        version = t.version,
        api = t.api,
        strip_prefix = t.strip_prefix,
        sources = t.sources,
        config_bzl = _SELF,
    )
    _toolchains(name = "dp_android_toolchains", ndk = "dp_android_ndk")
    return module_ctx.extension_metadata(reproducible = True)

ndk = module_extension(
    implementation = _ndk_ext_impl,
    tag_classes = {"toolchain": tag_class(attrs = {
        "version": attr.string(mandatory = True),
        "api": attr.int(mandatory = True),
        "strip_prefix": attr.string(mandatory = True),
        "sources": attr.string(mandatory = True),
    })},
)

# ---------------------------------------------------------------------------------------------- packaging

# Android ABI directory -> the platform it is built for
_JNI_ABIS = {
    "arm64-v8a": "@rules_rust//dev_platform:android_arm64",
    "x86_64": "@rules_rust//dev_platform:android_x86_64",
}

def _jni_split_impl(_settings, _attr):
    return {abi: {"//command_line_option:platforms": [str(Label(p))]} for abi, p in _JNI_ABIS.items()}

_jni_split = transition(
    implementation = _jni_split_impl,
    inputs = [],
    outputs = ["//command_line_option:platforms"],
)

def _jnilibs_impl(ctx):
    out = ctx.actions.declare_directory(ctx.label.name)
    inputs, script = [], ['set -eu', 'out="$1"']
    for abi in sorted(_JNI_ABIS):
        libs = [f for f in ctx.split_attr.library[abi][DefaultInfo].files.to_list() if f.extension == "so"]
        if len(libs) != 1:
            fail("dp_android_jnilibs: {} must build exactly one shared library".format(ctx.attr.library.label))
        inputs.append(libs[0])
        name = ctx.attr.soname or libs[0].basename
        script += [
            'mkdir -p "$out/{}"'.format(abi),
            'cp "{}" "$out/{}/{}"'.format(libs[0].path, abi, name),
        ]
    ctx.actions.run_shell(
        command = "\n".join(script),
        arguments = [out.path],
        inputs = inputs,
        outputs = [out],
        mnemonic = "DpJniLibs",
        progress_message = "jniLibs %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

dp_android_jnilibs = rule(
    implementation = _jnilibs_impl,
    doc = """`<name>/<abi>/lib….so` for every Android ABI the release builds (arm64-v8a, x86_64): the layout of
an Android project's `src/main/jniLibs`. `soname` renames the file (UniFFI's Kotlin bindings load
`lib<namespace>.so`).""",
    attrs = {
        "library": attr.label(mandatory = True, cfg = _jni_split),
        "soname": attr.string(),
    },
)

def _aar_impl(ctx):
    manifest = ctx.actions.declare_file(ctx.label.name + "_aar/AndroidManifest.xml")
    ctx.actions.write(manifest, "\n".join([
        '<?xml version="1.0" encoding="utf-8"?>',
        '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="{}">'.format(ctx.attr.manifest_package),
        '    <uses-sdk android:minSdkVersion="{}"/>'.format(ctx.attr.min_sdk),
        "</manifest>",
        "",
    ]))
    empty = ctx.actions.declare_file(ctx.label.name + "_aar/empty")
    ctx.actions.write(empty, "")
    jar_manifest = ctx.actions.declare_file(ctx.label.name + "_aar/MANIFEST.MF")
    ctx.actions.write(jar_manifest, "Manifest-Version: 1.0\n")

    # An AAR requires a classes.jar: this one holds no classes (a JNI-only library has none; Kotlin or Java
    # code in an AAR needs a pinned Kotlin/Java toolchain, which the platform does not provide).
    classes = ctx.actions.declare_file(ctx.label.name + "_aar/classes.jar")
    ctx.actions.run(
        executable = ctx.executable._zipper,
        arguments = ["c", classes.path, "META-INF/MANIFEST.MF=" + jar_manifest.path],
        inputs = [jar_manifest],
        outputs = [classes],
        mnemonic = "DpAarClasses",
    )

    aar = ctx.actions.declare_file(ctx.label.name + ".aar")
    args = ctx.actions.args()
    args.add("c")
    args.add(aar)
    args.add("AndroidManifest.xml=" + manifest.path)
    args.add("classes.jar=" + classes.path)
    args.add("R.txt=" + empty.path)
    args.add_all(
        ctx.attr.jni_libs[DefaultInfo].files,
        map_each = _jni_entry,
        expand_directories = True,
    )
    ctx.actions.run(
        executable = ctx.executable._zipper,
        arguments = [args],
        inputs = depset([manifest, classes, empty], transitive = [ctx.attr.jni_libs[DefaultInfo].files]),
        outputs = [aar],
        mnemonic = "DpAar",
        progress_message = "aar %{label}",
    )
    return [DefaultInfo(files = depset([aar]))]

def _jni_entry(f):
    return "jni/{}={}".format(f.tree_relative_path, f.path)

dp_android_aar = rule(
    implementation = _aar_impl,
    doc = """`<name>.aar` holding the `dp_android_jnilibs` layout under `jni/` (arm64-v8a, x86_64), an
`AndroidManifest.xml` for `manifest_package`, an empty `classes.jar` and an empty `R.txt`. Assembled with Bazel's own
zipper: no Kotlin or Java toolchain is involved, so it carries native libraries only.""",
    attrs = {
        "jni_libs": attr.label(mandatory = True, doc = "a dp_android_jnilibs target"),
        "manifest_package": attr.string(mandatory = True),
        "min_sdk": attr.int(default = 24),
        "_zipper": attr.label(default = "@bazel_tools//tools/zip:zipper", executable = True, cfg = "exec"),
    },
)
