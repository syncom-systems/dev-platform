def _impl(rctx):
    r = rctx.execute(["cargo", "--version"])
    rctx.file("BUILD.bazel", "filegroup(name = 'x', srcs = [])\n")
    rctx.file("out.txt", str(r.return_code))

cargo_repo = repository_rule(implementation = _impl)
