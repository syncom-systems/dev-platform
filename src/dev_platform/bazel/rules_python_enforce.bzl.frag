
# dev-platform @@RELEASE@@ (ADR 0029): the Python runtime is the platform's. rules_python's own module carries
# the verified toolchain, its defaults and its overrides; no other module may choose another.
_DP_VERSION = "@@PYTHON_VERSION@@"
_DP_REFUSED_TAGS = ("defaults", "override", "single_version_override", "single_version_platform_override")

def _dp_fail_closed(module_ctx):
    for mod in module_ctx.modules:
        if mod.name == "rules_python":
            continue
        where = "the root module" if mod.is_root else "module " + mod.name
        for name in _DP_REFUSED_TAGS:
            if getattr(mod.tags, name):
                fail(("dev-platform @@RELEASE@@: python.{} in {}: the Python runtime, its version and its " +
                      "archives are the platform's (ADR 0029); remove it").format(name, where))
        for tag in mod.tags.toolchain:
            if tag.python_version != _DP_VERSION:
                fail(("dev-platform @@RELEASE@@: python.toolchain(python_version = \"{}\") in {} differs from " +
                      "the verified runtime {} (ADR 0029); remove it or declare exactly {}").format(
                    tag.python_version,
                    where,
                    _DP_VERSION,
                    _DP_VERSION,
                ))
