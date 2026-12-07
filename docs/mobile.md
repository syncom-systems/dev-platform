# Mobile targets

[ADR 0029](adr/0029-sole-development-environment-authority.md), decisions 6 and 7. The profile
`rust-python-ty-mobile-bazel-9.3` cross-compiles Rust for mobile platforms with the platform's verified
toolchain. Android follows in a later change.

## iOS

| Config | Triple | Bazel platform | Output tree |
|---|---|---|---|
| `--config=dp-ios` | `aarch64-apple-ios` | `ios_arm64` (`@apple_support//constraints:device`) | `…-fastbuild-ios_arm64` |
| `--config=dp-ios-sim` | `aarch64-apple-ios-sim` | `ios_sim_arm64` (`…:simulator`) | `…-fastbuild-ios_sim_arm64` |

Both triples' `rust-std` archives are pinned in the profile and fetched by Bazel; nothing is installed. Crates in
`dependencies.lock` are resolved for both triples, and C code in crates (ring's, through its build script) is
compiled with the pinned Xcode's clang for the right SDK.

### The pinned Xcode

The profile pins Xcode and its SDKs (`bazel.xcode` in the manifest):

| | Version | Build |
|---|---|---|
| Xcode | 27.2 | 27B52 |
| iPhoneOS SDK | 27.2 | 24B8118 |
| iPhoneSimulator SDK | 27.2 | 24B8118 |

Before Bazel runs, the launcher compares the selected Xcode with the pin: `DEVELOPER_DIR`, else `xcode-select -p`,
through `xcodebuild -version` and `xcrun --show-sdk-version` / `--show-sdk-build-version`. Any difference refuses
the run and names it; the run record has the measured values under `xcode`. The iOS configurations also pass
`--xcode_version`, so Bazel's own Xcode selection matches the verified one.

Xcode is not downloadable by the platform. Installing or switching it is machine provisioning, done by the owner of
the machine; dev-platform only verifies it. Off macOS the iOS configurations are not defined, so selecting one
fails.

### XCFramework

```starlark
load("@rules_rust//dev_platform:apple.bzl", "dp_apple_xcframework")

dp_apple_xcframework(
    name = "Arith",
    library = ":arith_static",          # a rust_static_library
    headers = [":arith_swift"],         # UniFFI's FFI header and module map (see uniffi.md)
)
```

One `bazel build` builds both slices through a transition: `ios-arm64` and `ios-arm64-simulator`, with the pinned
Xcode. The rule writes `Info.plist` and the slices itself, without `xcodebuild`. A `.modulemap` header becomes
`Headers/module.modulemap`.

### Evidence for the first release

- `ring` (C and assembly) and a UniFFI component build as static libraries for both configs. Their objects are
  Mach-O platform 2 (iOS) and 7 (iOS simulator).
- `Arith.xcframework` has both slices and an `Info.plist` that `plutil -lint` accepts.
- The UniFFI Swift bindings compile against each slice with the pinned Xcode's `swiftc`. They link into executables
  for `arm64-apple-ios17.0` and `arm64-apple-ios17.0-simulator` that contain the Rust symbols.
- The tripwire recorded no Cargo invocations.
- Refused before Bazel:
  - a pin with a different Xcode build and SDK version, naming both;
  - `DEVELOPER_DIR` set to the Command Line Tools (no `xcodebuild`).
