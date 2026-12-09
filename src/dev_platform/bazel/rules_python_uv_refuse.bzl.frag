
# dev-platform @@RELEASE@@ (ADR 0029, ADR 0031): uv and uvx never run, so no module but rules_python's own may
# configure or choose their binaries (the `lock` rules that would run uv).
def _dp_refuse_uv(mod):
    if mod.name == "rules_python":
        return
    for name in ("default", "configure"):
        if getattr(mod.tags, name, None):
            fail(("dev-platform @@RELEASE@@: uv.{} in {}: uv never runs (ADR 0029); use " +
                  "`dev-platform deps lock`").format(name, "the root module" if mod.is_root else "module " + mod.name))
