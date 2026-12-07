"""Apple packaging (ADR 0029 decision 6): an XCFramework of a Rust static library for iOS devices and the iOS
simulator, both slices built in one invocation with the release's pinned Xcode, assembled without xcodebuild.

    load("@rules_rust//dev_platform:apple.bzl", "dp_apple_xcframework")

    dp_apple_xcframework(
        name = "Arith",
        library = ":arith_static",          # a rust_static_library
        headers = [":arith_swift"],         # e.g. UniFFI's FFI header and module map
    )

Only on macOS with the pinned Xcode: the launcher verifies it before Bazel runs.
"""

_XCODE_VERSION = "@@XCODE_VERSION@@"

_SLICES = {
    "ios-arm64": ("@rules_rust//dev_platform:ios_arm64", "", "ios"),
    "ios-arm64-simulator": ("@rules_rust//dev_platform:ios_sim_arm64", "simulator", "ios"),
}

def _split_impl(_settings, _attr):
    return {
        key: {
            "//command_line_option:platforms": [str(Label(platform))],
            "//command_line_option:xcode_version": _XCODE_VERSION,
        }
        for key, (platform, _variant, _os) in _SLICES.items()
    }

_split = transition(
    implementation = _split_impl,
    inputs = [],
    outputs = ["//command_line_option:platforms", "//command_line_option:xcode_version"],
)

def _plist(name, lib):
    entries = []
    for key in sorted(_SLICES):
        _platform, variant, os = _SLICES[key]
        entry = [
            "\t\t<dict>",
            "\t\t\t<key>BinaryPath</key>\n\t\t\t<string>{}</string>".format(lib),
            "\t\t\t<key>HeadersPath</key>\n\t\t\t<string>Headers</string>",
            "\t\t\t<key>LibraryIdentifier</key>\n\t\t\t<string>{}</string>".format(key),
            "\t\t\t<key>LibraryPath</key>\n\t\t\t<string>{}</string>".format(lib),
            "\t\t\t<key>SupportedArchitectures</key>\n\t\t\t<array>\n\t\t\t\t<string>arm64</string>\n\t\t\t</array>",
            "\t\t\t<key>SupportedPlatform</key>\n\t\t\t<string>{}</string>".format(os),
        ]
        if variant:
            entry.append("\t\t\t<key>SupportedPlatformVariant</key>\n\t\t\t<string>{}</string>".format(variant))
        entries.append("\n".join(entry + ["\t\t</dict>"]))
    return "\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">',
        '<plist version="1.0">',
        "<dict>",
        "\t<key>AvailableLibraries</key>",
        "\t<array>",
        "\n".join(entries),
        "\t</array>",
        "\t<key>CFBundlePackageType</key>",
        "\t<string>XFWK</string>",
        "\t<key>XCFrameworkFormatVersion</key>",
        "\t<string>1.0</string>",
        "</dict>",
        "</plist>",
        "",
    ])

def _xcframework_impl(ctx):
    out = ctx.actions.declare_directory(ctx.label.name + ".xcframework")
    lib = "lib{}.a".format(ctx.label.name)
    plist = ctx.actions.declare_file(ctx.label.name + ".xcframework.plist")
    ctx.actions.write(plist, _plist(ctx.label.name, lib))
    headers = [f for f in ctx.files.headers if f.extension in ("h", "modulemap")]
    inputs, script = [plist] + headers, ['set -eu', 'out="$1"', 'mkdir -p "$out"', 'cp "{}" "$out/Info.plist"'.format(plist.path)]
    for key in sorted(_SLICES):
        libs = [f for f in ctx.split_attr.library[key][DefaultInfo].files.to_list() if f.extension == "a"]
        if len(libs) != 1:
            fail("dp_apple_xcframework: {} must build exactly one static library".format(ctx.attr.library.label))
        inputs.append(libs[0])
        script += [
            'mkdir -p "$out/{k}/Headers"'.format(k = key),
            'cp "{src}" "$out/{k}/{lib}"'.format(src = libs[0].path, k = key, lib = lib),
        ]
        for h in headers:
            name = "module.modulemap" if h.extension == "modulemap" else h.basename
            script.append('cp "{}" "$out/{}/Headers/{}"'.format(h.path, key, name))
    ctx.actions.run_shell(
        command = "\n".join(script),
        arguments = [out.path],
        inputs = inputs,
        outputs = [out],
        mnemonic = "DpXcframework",
        progress_message = "XCFramework %{label}",
    )
    return [DefaultInfo(files = depset([out]))]

dp_apple_xcframework = rule(
    implementation = _xcframework_impl,
    attrs = {
        "library": attr.label(mandatory = True, cfg = _split),
        "headers": attr.label_list(allow_files = True),
    },
)
