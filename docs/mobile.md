# Mobile targets

[ADR 0029](adr/0029-sole-development-environment-authority.md), decisions 6 and 7. The profile
`rust-python-ty-mobile-bazel-9.3` cross-compiles Rust for iOS and Android with the platform's verified toolchain.
Mobile targets are built only through `dev-platform bazel` (Design C, ADR 0028). Its verified overlays carry the
Xcode check and the NDK. The generated project files of ADR 0025 refuse a profile with mobile targets.

Every mobile config has its own output tree (`--platform_suffix`): Bazel 9 doesn't put the platform in output
paths, so builds for two targets would otherwise replace each other's outputs.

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

Xcode is a managed host prerequisite ([decision](decisions-adr-0029.md)). The platform owns which Xcode and
SDKs are used and verifies them; the machine's provisioning installs Xcode.

**How the launcher selects Xcode.** Before Bazel runs:
1. **Candidates.** With `DEVELOPER_DIR` set, that Xcode is the only candidate. Otherwise every installed Xcode
   is a candidate: the one `xcode-select -p` names, then those Spotlight finds (as Bazel's own locator does),
   then any `/Applications/Xcode*.app`.
2. **Measurement.** Each candidate is measured with `xcodebuild -version` and `xcrun --show-sdk-version` /
   `--show-sdk-build-version`.
3. **Selection.** The first candidate equal to the pin is selected for this run only, as the `DEVELOPER_DIR` of
   Bazel's environment. The run record has its path and measured values under `xcode`.
4. **Refusal.** If no candidate matches, the run is refused, naming every difference.

The iOS configurations, and `dp_apple_xcframework`'s transition, pass the pinned build as `--xcode_version` (Bazel's
Xcode locator aliases every installed Xcode by its build), so Bazel resolves exactly the verified Xcode, even
beside another Xcode with the same version.

**What the launcher never does.**
- It never changes `xcode-select`, or any other machine setting.
- It never downloads or installs Xcode.
- No profile without Apple targets runs an Xcode command.

Off macOS the iOS configurations are not defined, so selecting one fails.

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

## Android

| Config | Triple | Bazel platform | Android ABI |
|---|---|---|---|
| `--config=dp-android-arm64` | `aarch64-linux-android` | `android_arm64` | `arm64-v8a` |
| `--config=dp-android-x86_64` | `x86_64-linux-android` | `android_x86_64` | `x86_64` (emulator) |

Both are built on macOS and Linux.

### The pinned NDK

The profile pins Android NDK r30 (`ndk;30.0.16248370`) as the Bazel-managed tool `android-ndk`, together with the
minimum API level (`bazel.android_api`, 24).

**Pins.** Each host's archive is pinned by:

- its URL;
- the SHA-1 Google's repository index publishes;
- a SHA-256, measured once against that SHA-1, which Bazel verifies.

**Download.** Bazel downloads the archive for the host only when an Android platform is built for. The toolchain
declarations live in a separate small repository, so other builds never fetch the NDK. `ANDROID_NDK_HOME`, the
Android SDK and any NDK on the machine are not used, and nothing is installed.

**Toolchains.** The NDK's clang and lld become one cc toolchain per ABI. Its flags:

- `--target=<triple><api>`;
- `-fuse-ld=lld`;
- PIC;
- `-Wl,--no-undefined`;
- 16 KB page alignment (`-z max-page-size=16384`), which Google Play requires for new apps.

Rust links Android shared libraries with them, and build scripts (cc-rs) compile C code with them.

### jniLibs

```starlark
load("@rules_rust//dev_platform:android.bzl", "dp_android_jnilibs")

dp_android_jnilibs(
    name = "jniLibs",
    library = ":arith_android",          # a rust_shared_library, e.g. a dp_uniffi_library
    soname = "libarith.so",              # what UniFFI's Kotlin bindings load: lib<namespace>.so
)
```

One `bazel build` builds the library for every ABI through a transition and lays it out as an Android project's
`src/main/jniLibs`: `arm64-v8a/libarith.so` and `x86_64/libarith.so`.

```starlark
load("@rules_rust//dev_platform:android.bzl", "dp_android_aar")

dp_android_aar(
    name = "arith_aar",
    jni_libs = ":jniLibs",
    manifest_package = "dev.example.arith",   # min_sdk defaults to 24, the release's NDK API level
)
```

`bazel build :arith_aar` assembles `arith_aar.aar` (ADR 0029 §8) with Bazel's own zipper: `AndroidManifest.xml`,
an empty `classes.jar` and `R.txt`, and `jni/<abi>/lib….so`. It carries native libraries only; an AAR with Kotlin or
Java classes needs a pinned Kotlin/Java toolchain, which remains a separate owner decision (ADR 0029 decision 10).

### Evidence for the first release

- **Inspected with the NDK's `llvm-readelf`.** The UniFFI component and a ring-based library build as Android
  shared libraries for `arm64-v8a` and `x86_64`, verified. The `.so` files:
  - are ELF64 AArch64 and x86-64;
  - have 16 KB-aligned `LOAD` segments;
  - list only bionic's `libc.so` and `libdl.so` as `NEEDED`;
  - carry the Android note (API 24, NDK `r30`, build `16248370`);
  - export the UniFFI function.
- **jniLibs.** `dp_android_jnilibs` lays out both ABIs under the name the generated Kotlin bindings load.
- **ring's C and assembly.** All 23 objects (AArch64 assembly included) were compiled by the NDK's clang 21.0.0.
- **The NDK stays lazy.** A host build in a fresh output root fetched the toolchain declarations, not the NDK.
- **No Cargo.** The tripwire recorded no Cargo invocations.
