# Open decisions under ADR 0029: Xcode, the Android NDK, `brew trust`

These are three separate decisions for the owner. None is made here, and the implementation does not presume
them. Each has the evidence gathered so far, the options, and a recommendation. A recommendation is not a
decision.

## 1. Xcode

**Current state (#208).**
- The mobile profile pins Xcode 27.2 (27B52) and each SDK's version and build.
- Before Bazel runs, the launcher compares the selected Xcode (`DEVELOPER_DIR`, else `xcode-select -p`) with the
  pin. Any difference refuses the run and is named.
- The platform never installs, switches or downloads Xcode.

**Evidence.**
- **Builds verified with the pinned Xcode on macOS arm64:**
  - device and simulator static libraries (ring's C and assembly, a UniFFI component), with Mach-O platforms
    2 and 7 as expected;
  - an XCFramework whose plist passes `plutil -lint`;
  - Swift bindings linked against each slice.
- **Negatives refused before Bazel:**
  - a pin with a different build and SDK, with both differences named;
  - `DEVELOPER_DIR` set to the Command Line Tools.
- **What the evidence cannot show:**
  - Xcode can be downloaded only after an Apple Developer sign-in, and Apple's licence restricts redistribution.
    The platform cannot fetch it the way it fetches Rust or the NDK without holding Apple credentials.
  - GitHub's macOS runners carry a set of Xcodes chosen by GitHub. Whether 27.2 (27B52) is among them has not been
    checked, so no CI job claims iOS builds yet.
  - Running a simulator binary was not done. Booting a simulator writes device state under `~/Library`, which is
    machine state.

**Options.**
- **A. Verify-only (the current state).**
  - The release pins Xcode and refuses any other. Machine owners install that exact build, by hand or with their
    own tooling, and select it with `DEVELOPER_DIR` or `xcode-select`.
  - The platform holds no Apple credentials.
- **B. The platform installs Xcode.** An installer signs in to Apple and downloads the `.xip`. This puts Apple
  credentials and a system-wide install of about 10 GB inside the platform. It is machine provisioning, and it
  conflicts with "do not modify shared machine provisioning".
- **C. An internal mirror of the `.xip`, verified by digest.** Whether this is permitted needs a licence reading.
  Installation would still be system-wide.

**Recommendation: A.** Keep the pin as the authority and the installation as the machine owner's documented act.
- Add the CI evidence that is missing: one macOS job that selects the pinned Xcode, if the runner image has it,
  and otherwise records that it is absent.
- Revisit B or C only if the owner wants the platform to own machines.
- Simulator runs are a further decision, because they write device state.

## 2. Android NDK

**Current state (#209).**
- The NDK (r30, `ndk;30.0.16248370`) is a Bazel-managed tool. Bazel downloads it into its repository cache only
  when an Android platform is built.
- It is pinned by Google's published SHA-1, re-checked at each admission, and a SHA-256 measured once against
  that SHA-1, which Bazel verifies.
- Nothing is installed on the machine: `ANDROID_NDK_HOME`, the SDK and any installed NDK are not used.

**Evidence.**
- **Builds verified:** `.so` files for arm64-v8a and x86_64. `llvm-readelf` shows:
  - 16 KB-aligned segments;
  - `NEEDED` only `libc.so` and `libdl.so`;
  - an Android note with API 24 and r30.
- **Clang:** ring's objects were compiled by the NDK's clang.
- **Laziness:** a host build in a fresh output root did not fetch the NDK.
- **Archives:** both host archives match Google's SHA-1. The Linux host path has not run a build yet; the
  verify-toolchains CI pattern can be extended to the mobile profile.
- **Not done:**
  - running on a device or emulator, which needs the Android SDK, an emulator image and a running emulator;
  - building an AAR, which needs a pinned Kotlin/Java toolchain.

**Options.**
- **A. The NDK stays Bazel-managed.** It is not machine provisioning, because it lives in Bazel's caches like
  the Rust toolchains. Approve the current design.
- **B. Machine-installed NDKs.** The platform verifies an installed NDK against the pin, as it does for Xcode.
  This is weaker, since the platform can fetch and verify the NDK itself, and it adds a machine step.
- **Separately, later:** the Android SDK, emulator and AAR toolchain. These are real machine or toolchain
  decisions (an emulator needs system images and virtualisation), and none is implemented.

**Recommendation: A.** Approve the Bazel-managed NDK as it stands. Add a Linux run of the mobile profile's
Android targets to CI as the evidence still missing. Keep the emulator, SDK and AAR toolchain as their own
decision.

## 3. `brew trust`

**What changed.**
- Homebrew 7 refuses to load a formula from a non-official tap unless it is trusted ("Refusing to load formula …
  from untrusted tap …").
- Trust is recorded in `~/.homebrew/trust.json`, or under `$XDG_CONFIG_HOME`.
- Our tap, `syncom-systems/homebrew-dev-platform`, is non-official.

**Evidence** (Homebrew 7.0.19 source: `Library/Homebrew/trust.rb`, `cmd/install.rb`, `cmd/upgrade.rb`,
`cmd/reinstall.rb`).
- **Install records trust.** `brew install`, `upgrade` and `reinstall` with a fully qualified name
  (`<user>/<tap>/<formula>`) record trust for that one formula: `Trust.trust_fully_qualified_items!`, logged as
  "Trusted formula …". The homebrew CI job logs show the same.
- **Our docs already qualify the name.** The documented installation is
  `brew install syncom-systems/dev-platform/dev-platform` (`docs/installation.md`), so installing trusts exactly
  that formula, and later `brew upgrade` finds it trusted.
- **Where it can fail.** A formula is loaded without a qualified install in two documented places:
  - `brew audit`, `fetch` and `extract` on a tap's formula, as the CI job does with its local taps. #202 trusts
    those taps.
  - The documented CLI rollback. It extracts the old formula into a local tap, then installs it by qualified
    name. The extract reads the already-trusted formula, and the install records the new one. This is expected
    to work without `brew trust`, but it has not been run against the published tap.
- **Unqualified names fail.** A user who runs `brew tap syncom-systems/dev-platform` and then the unqualified
  `brew install dev-platform` is refused until they trust it.

**Options.**
- **A. No new user step.**
  - Keep the qualified install commands, which record formula-scoped trust.
  - In the docs, say that the qualified name is what makes the install trusted, and that tap-wide trust is not
    needed.
  - Add a CI step that runs the documented rollback, against a local tap, without any `brew trust`.
- **B. Document `brew trust syncom-systems/dev-platform`.** This trusts every formula and command of the tap,
  which is broader than needed.
- **C. The CLI runs `brew trust` for the user.** This changes the user's trust store without asking: machine
  state, and not recommended.

**Recommendation: A.** It needs no change to the user's machine beyond what Homebrew records when the user
installs, and the trust stays scoped to the one formula. The CI step is the evidence still missing for the
rollback path. If Homebrew later stops recording trust on qualified installs, this becomes B.
