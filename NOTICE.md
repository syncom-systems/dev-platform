# Notice

Dev Platform is licensed under the MIT License (`LICENSE`), except as stated here.

`src/dev_platform/nocargo.py` is derived from MCP-RE's `scripts/no_cargo_execution_gate.py` and
`scripts/_no_cargo/` (Copyright 2026 Mats Sundvall and contributors), licensed under the Apache License,
Version 2.0 (`LICENSES/Apache-2.0.txt`). Changes: the readers and rule tables were combined into one module;
rules were added for Bazel files (Starlark command strings, `repository_ctx.execute`, `$(CARGO)`,
crate_universe, Cargo and rustup variables in rc files), build scripts that read the Cargo path, libraries
that run Cargo, UniFFI's library mode, Gradle, Xcode build phases, and command prefixes; the document scope
and self-test cases were extended. The file is distributed under the Apache License, Version 2.0.

`src/dev_platform/bazel/napi.bzl` is derived from MCP-RE's `bazel/napi/defs.bzl` (Copyright 2026 Mats Sundvall
and contributors), licensed under the Apache License, Version 2.0 (`LICENSES/Apache-2.0.txt`). Changes: the
rules were renamed and made private behind one macro, the platform names are selected by the platform's own
configuration settings, the project's lint configuration was removed, and further `rust_shared_library`
arguments are passed through. The file is distributed under the Apache License, Version 2.0.
