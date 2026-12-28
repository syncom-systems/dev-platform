"""How Bazel compiles named crates, as a file a test can judge.

    load("@rules_rust//dev_platform:compile_facts.bzl", "dp_rust_compile_facts")

    dp_rust_compile_facts(
        name = "image_facts",
        roots = [":image"],             # every target below these is read
        crates = ["core_state"],        # the crates whose compiles are written out
        sources = ["core/state/src/"],  # and every action that reads a file below these
    )

The facts come from the actions Bazel would run, after every flag, setting, platform and dependency is resolved.
Nothing is compiled to write them. A test reads the file and decides what is allowed: the rule judges nothing.

Each line is a list of JSON strings separated by spaces, and the file is sorted. `config` is the directory of the
configuration the target was built in, and `for` is `target`, or `exec` for a tool the build runs:

    "visited" label config                                    every target read, in every configuration
    "generated-input-owner" label config owner config         a generated file an action of `label` reads
    "reader" label config for mnemonic index output...        an action that reads a file below `sources`
    "crate" label config for crate                            every crate below the roots
    "action" key label config for crate mnemonic              a compile of a crate in `crates`, or of `sources`
    "argv" key position argument                              its command line, in order
    "env" key name value                                      its environment
    "input" key path source|generated owner                   its inputs

The rule follows every attribute of every target, not toolchains, and not an edge that is only a file. So a target
whose output is taken as a file is a root of its own. A test sees such a gap: the owner of a generated input was
then not visited in that configuration. `platform_roots` are read as built for `platform`.
"""

load("@rules_rust//rust:rust_common.bzl", "CrateInfo")

_COMPILES = ("Rustc", "RustcMetadata")

_GraphInfo = provider(
    doc = "The configured targets below a target.",
    fields = {"targets": "depset of struct(label, config, purpose, crate, actions)"},
)

def _below(ctx):
    found = []
    for name in dir(ctx.rule.attr):
        value = getattr(ctx.rule.attr, name, None)
        if type(value) == "dict":
            values = list(value.keys()) + list(value.values())
        elif type(value) == "list":
            values = value
        else:
            values = [value]
        found.extend([v[_GraphInfo].targets for v in values if type(v) == "Target" and _GraphInfo in v])
    return found

def _graph_impl(target, ctx):
    this = struct(
        label = str(target.label),
        config = ctx.bin_dir.path,
        purpose = "exec" if ctx.configuration.is_tool_configuration() else "target",
        crate = target[CrateInfo].name if CrateInfo in target else None,
        actions = tuple(target.actions),
    )
    return [_GraphInfo(targets = depset([this], transitive = _below(ctx)))]

_graph = aspect(
    implementation = _graph_impl,
    attr_aspects = ["*"],
)

def _line(*fields):
    return " ".join([json.encode(f) for f in fields])

def _compile_lines(t, index, action, inputs):
    key = "%s|%s|%s" % (t.label, t.config, index)
    lines = [_line("action", key, t.label, t.config, t.purpose, t.crate, action.mnemonic)]
    for position, argument in enumerate(action.argv):
        lines.append(_line("argv", key, str(10000 + position)[1:], argument))
    for name, value in action.env.items():
        lines.append(_line("env", key, name, value))
    for f in inputs:
        lines.append(_line("input", key, f.path, "source" if f.is_source else "generated", str(f.owner) if f.owner else ""))
    return lines

def _target_lines(t, crates, sources):
    lines = [_line("visited", t.label, t.config)]
    if t.crate:
        lines.append(_line("crate", t.label, t.config, t.purpose, t.crate))
    compiles = []
    watched = t.crate in crates
    owners = {}
    for index, action in enumerate(t.actions):
        inputs = action.inputs.to_list()
        compile = t.crate and action.mnemonic in _COMPILES
        if compile:
            compiles.append((index, action, inputs))
        for f in inputs:
            if not f.is_source and f.owner:
                owners[(str(f.owner), f.root.path)] = True
        if sources and any([f.is_source and f.path.startswith(sources) for f in inputs]):
            watched = watched or compile
            outputs = sorted([f.path for f in action.outputs.to_list()])
            lines.append(_line("reader", t.label, t.config, t.purpose, action.mnemonic, str(index), *outputs))
    lines.extend([_line("generated-input-owner", t.label, t.config, owner, root) for owner, root in owners])
    if watched:
        for index, action, inputs in compiles:
            lines.extend(_compile_lines(t, index, action, inputs))
    return lines

def _for_platform_impl(settings, attr):
    key = "//command_line_option:platforms"
    return {key: [str(attr.platform)] if attr.platform else settings[key]}

_for_platform = transition(
    implementation = _for_platform_impl,
    inputs = ["//command_line_option:platforms"],
    outputs = ["//command_line_option:platforms"],
)

def _facts_impl(ctx):
    if bool(ctx.attr.platform_roots) != bool(ctx.attr.platform):
        fail("%s: platform and platform_roots go together" % ctx.label)
    if not ctx.attr.roots and not ctx.attr.platform_roots:
        fail("%s: no roots" % ctx.label)
    if not ctx.attr.crates and not ctx.attr.sources:
        fail("%s: name crates, sources or both" % ctx.label)
    targets = depset(transitive = [r[_GraphInfo].targets for r in ctx.attr.roots + ctx.attr.platform_roots])
    lines = {}
    for t in targets.to_list():
        for line in _target_lines(t, ctx.attr.crates, tuple(ctx.attr.sources)):
            lines[line] = True
    out = ctx.actions.declare_file(ctx.label.name + ".facts")
    ctx.actions.write(out, "\n".join(sorted(lines)) + "\n")
    return [DefaultInfo(files = depset([out]), runfiles = ctx.runfiles([out]))]

dp_rust_compile_facts = rule(
    implementation = _facts_impl,
    doc = "Writes how Bazel compiles the named crates below the roots.",
    attrs = {
        "crates": attr.string_list(doc = "Crate names whose compiles are written out."),
        "platform": attr.label(doc = "The platform `platform_roots` are built for."),
        "platform_roots": attr.label_list(aspects = [_graph], cfg = _for_platform, doc = "Roots read as built for `platform`."),
        "roots": attr.label_list(aspects = [_graph], doc = "Roots read in the configuration of this target."),
        "sources": attr.string_list(doc = "Path prefixes: every action that reads a source file below one is written out."),
    },
)
