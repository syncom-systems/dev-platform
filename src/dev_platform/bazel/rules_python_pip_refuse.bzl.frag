
# dev-platform @@RELEASE@@ (ADR 0029, ADR 0031): pip never runs. The platform's own distributions come from
# `dependencies.lock` through the lock-only `pypi` extension; a module that declares `pip.parse` (or any other
# pip tag) would have pip install wheels, so its resolution fails. rules_python's own tags (its publishing
# tools, never built here) are not the project's.
_DP_PIP_TAGS = ("parse", "override", "default", "whl_mods")

def _dp_refuse_package_manager_tags(module_ctx):
    for mod in module_ctx.modules:
        if mod.name == "rules_python":
            continue
        where = "the root module" if mod.is_root else "module " + mod.name
        for name in _DP_PIP_TAGS:
            if getattr(mod.tags, name, None):
                fail(("dev-platform @@RELEASE@@: pip.{} in {}: pip never runs (ADR 0029); declare the " +
                      "distributions in dependencies.toml, run `dev-platform deps lock`, and use " +
                      "pypi.from_lock").format(name, where))
