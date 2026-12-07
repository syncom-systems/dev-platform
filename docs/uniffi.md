# UniFFI bindings

[ADR 0029](adr/0029-sole-development-environment-authority.md), decision 6. The platform's rules_rust builds a
UniFFI component and generates its Kotlin, Swift and Python bindings. Cargo never runs.

## Declaring

```toml
[crates]
uniffi = { version = "0.33", default-features = false, features = ["macro-scaffolding"] }
uniffi_bindgen = { version = "0.33", default-features = false }
```

Both default feature sets include `cargo-metadata`, which runs `cargo metadata`. `deps lock` refuses any lock that
contains the `cargo_metadata` crate (and other crates that exist to run Cargo), naming it, so a missing
`default-features = false` fails at resolution and never reaches a build. `macro-scaffolding` is the part of the
defaults a component needs: without it `#[uniffi::export]` generates nothing.

## Building

```starlark
load("@rules_rust//dev_platform:uniffi.bzl", "dp_uniffi_bindings", "dp_uniffi_library")

dp_uniffi_library(
    name = "arith",
    srcs = ["lib.rs"],
    deps = ["@crates//:uniffi"],
)

[dp_uniffi_bindings(
    name = "arith_" + lang,
    bindgen = ["@crates//:uniffi_bindgen"],
    language = lang,                        # kotlin, swift or python
    library = ":arith",
    namespace = "arith",
) for lang in ("kotlin", "swift", "python")]
```

`dp_uniffi_library` is a `rust_shared_library`. uniffi's proc-macros read the crate's name from
`$CARGO_MANIFEST_DIR/Cargo.toml`. The platform writes that file into the output tree, as data that Cargo never
sees, so the project keeps no `Cargo.toml`.

`dp_uniffi_bindings` builds the platform's generator, `uniffi_bindgen.rs`, against the project's locked
`uniffi_bindgen`. The generator runs in library mode: it reads the interface from the compiled library's metadata.

| Language | Outputs in `<name>/` |
|---|---|
| `python` | `<namespace>.py` |
| `swift` | `<namespace>.swift`, `<namespace>FFI.h`, `<namespace>FFI.modulemap` |
| `kotlin` | `uniffi/<namespace>/<namespace>.kt` |

## Evidence for the first release

- `arith` exports a function and a record.
- 70 locked crates, `cargo_metadata` absent.
- All three bindings generated.
- A `dp_py_test` loads the Python bindings with the library on CPython 3.15.1 and calls across the FFI.
- The launcher's tripwire recorded `cargo_invocations: []`.
- Declaring uniffi with its `cli` feature is refused at `deps lock`, naming `cargo_metadata`.
