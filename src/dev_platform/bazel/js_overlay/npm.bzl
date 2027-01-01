"""The project's npm packages (ADR 0035), built from dependencies.lock and never resolved:
`dev-platform deps lock` resolved each directory's graph from the npm registry and recorded every package's
archive and the sha512 the registry publishes for it. This extension hands that graph to rules_js, which
fetches each archive by its integrity and lays `node_modules` out in Bazel's output tree.

    npm = use_extension("@aspect_rules_js//dev_platform:npm.bzl", "npm")
    npm.from_lock(lock = "//:dependencies.lock")          # the one directory [npm] lists
    use_repo(npm, "npm")

With several directories, one tag each: `npm.from_lock(name = "npm_docs", lock = ..., directory = "docs")`.
In the directory's BUILD file:

    load("@npm//:defs.bzl", "npm_link_all_packages")
    npm_link_all_packages()       # :node_modules and :node_modules/<package>

npm, pnpm and yarn never run: there is no `npm install`, no `package-lock.json` and no `pnpm-lock.yaml`. A
package's install scripts run only when `[npm] built` of dependencies.toml names the package. rules_js's
own `npm` and `pnpm` extensions are not for projects (the authority check refuses them).
"""

load("//npm/private:npm_import.bzl", "npm_import")
load("//npm/private:npm_translate_lock_generate.bzl", "generate_repository_files")
load("//npm/private:npm_translate_lock_helpers.bzl", "helpers")
load("//npm/private:pnpm.bzl", "pnpm")
load("//npm/private:transitive_closure.bzl", "calculate_transitive_closures")
load("//npm/private:utils.bzl", "utils")
load("//platforms/pnpm:index.bzl", "PNPM_ARCHS", "PNPM_ARCH_ALIASES", "PNPM_PLATFORMS")

_SCHEMA = "dev-platform.dependencies-lock/v1"
_REGISTRY = "https://registry.npmjs.org/"
_ROOT_KEYS = {
    "prod": "dependencies",
    "dev": "devDependencies",
    "optional": "optionalDependencies",
    "peer": "devDependencies",
}

def _known(values, known, aliases):
    """(values rules_js knows, whether the package can be installed anywhere it knows): a platform the
    package names and Bazel has no constraint for is left out of the list."""
    if not values:
        return [], True
    out = []
    for v in values:
        key = v[1:] if v.startswith("!") else v
        if key in known or key in aliases:
            out.append(v)
    return out, bool(out) or values[0].startswith("!")

def _pnpm_lock(section):
    """The directory's graph in the shape of pnpm's lock (version 9), which rules_js reads."""
    packages, snapshots, skipped = {}, {}, {}
    for p in section["packages"]:
        entry = {"resolution": {"integrity": p["integrity"], "tarball": p["tarball"]}}
        if not p["tarball"].startswith(_REGISTRY) or not p["integrity"].startswith("sha512-"):
            fail("dev-platform npm: {} is not a registry archive locked by sha512".format(p["id"]))
        if p.get("bin"):
            entry["hasBin"] = True
        oss, os_ok = _known(p.get("os"), PNPM_PLATFORMS, {})
        cpus, cpu_ok = _known(p.get("cpu"), PNPM_ARCHS, PNPM_ARCH_ALIASES)
        if not (os_ok and cpu_ok):
            skipped[p["id"]] = True  # only for platforms Bazel does not build for
            continue
        if oss:
            entry["os"] = oss
        if cpus:
            entry["cpu"] = cpus
        packages[p["id"]] = entry
    for p in section["packages"]:
        if p["id"] in skipped:
            continue
        deps, optional = {}, {}
        for e in p["dependencies"]:
            if e["id"] in skipped:
                if e["kind"] != "optional":
                    fail("dev-platform npm: {} depends on {}, which no supported platform can install".format(p["id"], e["id"]))
                continue
            if e["kind"] == "optional":
                optional[e["name"]] = e["id"]
            else:
                deps[e["name"]] = e["id"]
        snapshots[p["id"]] = {"dependencies": deps, "optionalDependencies": optional}
    importer = {"dependencies": {}, "devDependencies": {}, "optionalDependencies": {}}
    for r in section["roots"]:
        if r["id"] not in skipped:
            importer[_ROOT_KEYS[r["kind"]]][r["name"]] = {"specifier": r["req"], "version": r["id"]}
    return {"lockfileVersion": "9.0", "importers": {".": importer}, "packages": packages, "snapshots": snapshots}

def _hub_impl(rctx):
    for path, contents in rctx.attr.contents.items():
        rctx.file(path, contents)
    return rctx.repo_metadata(reproducible = True)

_hub = repository_rule(
    implementation = _hub_impl,
    attrs = {"contents": attr.string_dict(mandatory = True)},
)

def _declare(module_ctx, tag):
    lock = json.decode(module_ctx.read(tag.lock))
    if lock.get("schema") != _SCHEMA:
        fail("dev-platform npm: {} is not a {} lock".format(tag.lock, _SCHEMA))
    directories = (lock.get("npm") or {}).get("directories") or {}
    directory = tag.directory
    if not directory:
        if len(directories) != 1:
            fail("dev-platform npm: npm.from_lock needs `directory`: the lock has {} npm directories ({})".format(
                len(directories),
                ", ".join(sorted(directories)) or "run `dev-platform deps lock --write`",
            ))
        directory = directories.keys()[0]
    if directory not in directories:
        fail("dev-platform npm: {} is not an npm directory of the lock (it has: {})".format(directory, ", ".join(sorted(directories))))
    section = directories[directory]
    built = section.get("built") or []

    importers, packages, _, err = pnpm.parse_pnpm_lock_json(json.encode(_pnpm_lock(section)), False, False)
    if err:
        fail("dev-platform npm: {}: {}".format(directory, err))
    calculate_transitive_closures(packages)
    root_package = "" if directory == "." else directory
    state = struct(
        importers = lambda: importers,
        packages = lambda: packages,
        only_built_dependencies = lambda: built,
        root_package = lambda: root_package,
        default_registry = lambda: utils.default_registry(),
        npm_registries = lambda: {},
        npm_auth = lambda: {},
        pnpm_patch_for = lambda name: None,
        pnpm_patches = lambda: [],
    )

    # what rules_js's own tag would carry: nothing is patched, hoisted or replaced, and install scripts run
    # (sandboxed) only for the packages the lock lists as built
    attr = struct(
        name = tag.name,
        pnpm_lock = tag.lock,
        bins = {},
        custom_postinstalls = {},
        generate_bzl_library_targets = False,
        lifecycle_hooks = {},
        lifecycle_hooks_envs = {},
        lifecycle_hooks_exclude = [],
        lifecycle_hooks_execution_requirements = {},
        lifecycle_hooks_no_sandbox = False,
        lifecycle_hooks_use_default_shell_env = {},
        npm_package_target_name = "pkg",
        package_visibility = {},
        patch_args = {},
        patch_tool = None,
        patches = {},
        public_hoist_packages = {},
        run_lifecycle_hooks = bool(built),
        verify_node_modules_ignored = None,
        verify_patches = None,
    )
    imports = helpers.get_npm_imports(
        state = state,
        replace_packages = {},
        attr = attr,
        registries = {},
        npm_auth = {},
        exclude_package_contents_config = {},
        rctx = module_ctx,
    )
    link_workspace = "@" + tag.lock.repo_name
    for i in imports:
        npm_import(
            name = i.repo_name,
            key = i.package_key,
            bins = i.bins,
            commit = i.commit,
            custom_postinstall = i.custom_postinstall,
            deps = i.deps,
            deps_oss = i.deps_oss,
            deps_cpus = i.deps_cpus,
            integrity = i.integrity,
            generate_package_json_bzl = i.is_direct_dep,
            extract_full_archive = None,
            extra_build_content = "",
            generate_bzl_library_targets = False,
            lifecycle_hooks = i.lifecycle_hooks if i.lifecycle_hooks else [],
            lifecycle_hooks_env = i.lifecycle_hooks_env,
            lifecycle_hooks_execution_requirements = i.lifecycle_hooks_execution_requirements,
            lifecycle_hooks_use_default_shell_env = i.lifecycle_hooks_use_default_shell_env,
            link_workspace = link_workspace,
            npm_auth = i.npm_auth,
            npm_auth_basic = i.npm_auth_basic,
            npm_auth_password = i.npm_auth_password,
            npm_auth_username = i.npm_auth_username,
            package = i.package,
            package_visibility = i.package_visibility,
            patch_tool = i.patch_tool,
            patch_args = i.patch_args,
            patches = i.patches,
            exclude_package_contents = i.exclude_package_contents,
            exclude_package_contents_presets = i.exclude_package_contents_presets,
            replace_package = i.replace_package,
            root_package = root_package,
            transitive_closure = i.transitive_closure,
            url = i.url,
            version = i.version,
        )
    _hub(name = tag.name, contents = generate_repository_files(attr, state, imports))

def _npm_impl(module_ctx):
    names = {}
    for mod in module_ctx.modules:
        if mod.tags.from_lock and not mod.is_root:
            fail("dev-platform npm: only the root module declares npm packages (module {})".format(mod.name))
        for tag in mod.tags.from_lock:
            if tag.name in names:
                fail("dev-platform npm: two npm.from_lock tags are named {}".format(tag.name))
            names[tag.name] = True
            _declare(module_ctx, tag)
    return module_ctx.extension_metadata(reproducible = True)

npm = module_extension(
    implementation = _npm_impl,
    tag_classes = {
        "from_lock": tag_class(attrs = {
            "name": attr.string(default = "npm", doc = "The repository `npm_link_all_packages` is loaded from."),
            "lock": attr.label(mandatory = True, doc = "The project's dependencies.lock."),
            "directory": attr.string(doc = "The [npm] directory; not needed when the lock has one."),
        }),
    },
)
