"""A copy of a set of source files in which some files are replaced.

    load("@rules_rust//dev_platform:source_overlay.bzl", "dp_source_overlay")

    dp_source_overlay(
        name = "seeded_src",
        srcs = ["//core/state:srcs"],
        strip_prefix = "core/state",
        replacements = {"src/order.rs": ":seeded_order"},  # one file, from any rule
    )

The files are `<name>/<path below strip_prefix>`, so a crate builds from them as it does from the originals. A test
that must fail on a changed source is the usual reason: the original stays as it is. A file outside `strip_prefix`,
and a replacement of a file that is not among `srcs`, fail the build.
"""

def _overlay_impl(ctx):
    prefix = ctx.attr.strip_prefix.rstrip("/") + "/" if ctx.attr.strip_prefix else ""
    replaced = {}
    outputs = []
    for src in ctx.files.srcs:
        if not src.short_path.startswith(prefix):
            fail("%s: %s is not below %s" % (ctx.label, src.short_path, ctx.attr.strip_prefix))
        path = src.short_path[len(prefix):]
        source = src
        if path in ctx.attr.replacements:
            files = ctx.attr.replacements[path][DefaultInfo].files.to_list()
            if len(files) != 1:
                fail("%s: the replacement of %s is %d files, not one" % (ctx.label, path, len(files)))
            source = files[0]
            replaced[path] = True
        out = ctx.actions.declare_file("%s/%s" % (ctx.label.name, path))
        ctx.actions.symlink(output = out, target_file = source)
        outputs.append(out)
    unknown = [path for path in ctx.attr.replacements if path not in replaced]
    if unknown:
        fail("%s: replacements of files that are not in srcs: %s" % (ctx.label, ", ".join(unknown)))
    return [DefaultInfo(files = depset(outputs), runfiles = ctx.runfiles(outputs))]

dp_source_overlay = rule(
    implementation = _overlay_impl,
    doc = "The source files `srcs` with some of them replaced, under a directory named after the target.",
    attrs = {
        "replacements": attr.string_keyed_label_dict(allow_files = True, doc = "Path below `strip_prefix` to the file that takes its place."),
        "srcs": attr.label_list(allow_files = True, mandatory = True),
        "strip_prefix": attr.string(doc = "The directory the paths are relative to."),
    },
)
