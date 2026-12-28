# Compile facts and source overlays

Two rules for tests that judge how a Rust project is built. Every launcher-delivered Rust profile ships them. A project
does not define such rules itself ([ADR 0029](adr/0029-sole-development-environment-authority.md)).

## `dp_rust_compile_facts`: how Bazel compiles a crate

```starlark
load("@rules_rust//dev_platform:compile_facts.bzl", "dp_rust_compile_facts")

dp_rust_compile_facts(
    name = "image_facts",
    roots = [":image"],
    crates = ["core_state"],
    sources = ["core/state/src/"],
)
```

The file `image_facts.facts` holds the command line, environment and inputs of every compile of the crate `core_state`
below `:image`, in every configuration the image needs it in: for the target, for another platform, and as part of a
tool the build runs. It also lists every action that reads a file below `core/state/src/`. The facts come from the
actions Bazel would run, so a flag from a setting or a `select` is there, and writing them compiles nothing.

The rule judges nothing. A test takes the file as `data` and decides what is allowed, for example that every compile
forbids unsafe code, or that no compile reads a file from elsewhere. The lines are described at the top of
`compile_facts.bzl`.

| Attribute | Meaning |
|---|---|
| `roots` | the targets to start from; everything below them is read |
| `crates` | crate names whose compiles are written out |
| `sources` | path prefixes; every action that reads a source file below one is written out |
| `platform`, `platform_roots` | roots read as built for that platform |

What the rule does not see: toolchains, and an edge that is only a file. A target whose output another target takes as a
file is a root of its own. A test finds such a gap by comparing the `generated-input-owner` lines with the `visited`
lines: an owner that was not visited in that configuration is missing from the roots.

## `dp_source_overlay`: the same sources with a file replaced

```starlark
load("@rules_rust//dev_platform:source_overlay.bzl", "dp_source_overlay")

dp_source_overlay(
    name = "seeded_src",
    srcs = ["//core/state:srcs"],
    strip_prefix = "core/state",
    replacements = {"src/order.rs": ":seeded_order"},
)
```

A library built from `:seeded_src` is the original with one file changed, and the original stays as it is. That is what
a test needs that has to fail on a seeded defect. The replacement is one file from any rule, such as a `genrule`. The
build fails if it replaces a file that is not among `srcs`.
