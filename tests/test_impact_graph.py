"""Graph-based impact (ADR 0032): the cases a selector over the build graph must get right (issue #16), and
every way the graph can fail to answer."""

import os
import sys
import tempfile
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from dev_platform import engine
from dev_platform import impact_graph as G
from dev_platform.adapters import Command
from dev_platform.config import parse
from dev_platform.errors import ConfigError
from dev_platform.impact import select
from dev_platform.model import Stage
from dev_platform.resolve import Resolution
from tests.helpers import cfg_text
from tests.test_adapters import MANIFEST

EXTRA = '[impact]\nglobal = ["platforms/**", "tools/check.sh"]\nignore = ["docs/**", "*.md", "**/*.md"]\n'
MODULE = 'module(name = "app")\nbazel_dep(name = "rules_rust", version = "0.74.0")\n'
CAP = {"crates/cap/BUILD.bazel", "crates/cap/src/lib.rs", "bazel/BUILD.bazel", "bazel/rust.bzl"}
CLOSURES = {
    "unit": CAP | {"tests/fixtures/gen.in", "tests/fixtures/BUILD.bazel"},
    "slow": {"crates/cap/BUILD.bazel", "crates/cap/slow.rs", "bazel/BUILD.bazel", "bazel/rust.bzl"},
    "prop": CAP | {"crates/model/BUILD.bazel", "crates/model/lib.rs"},
    "rev": {"spec/tla/BUILD.bazel", "spec/tla/Rev.tla"},
    "witness": {"evidence/BUILD.bazel", "evidence/MutationWitness.md"},
}
TARGETS = {
    "unit": "//crates/cap:unit",
    "slow": "//crates/cap:slow",
    "prop": "//crates/model:prop",
    "rev": "//spec/tla:rev_test",
    "witness": "//evidence:witness",
}


def config(checks=TARGETS, extra=EXTRA, impact="bazel"):
    text = cfg_text([], extra=extra)
    for cid, target in checks.items():
        text += (
            f'\n[[check]]\nid = "{cid}"\nadapter = "bazel"\nstages = ["pre-merge", "full"]\n'
            f'inputs = ["**"]\ntargets = ["{target}"]\nimpact = "{impact}"\n'
        )
    return parse(tomllib.loads(text))


class Project(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        for f in {"MODULE.bazel", "docs/ci.md", "README.md", *(f for c in CLOSURES.values() for f in c)}:
            self.write(f, MODULE if f == "MODULE.bazel" else "x\n")
        self.queries = []
        self.broken = False

    def write(self, rel, text="x\n"):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def run_query(self, cmd: Command) -> str:
        if self.broken:
            raise G.GraphError("bazel crashed")
        expr = cmd.argv[-1]
        self.queries.append(expr)
        if ':*"' in expr and expr.startswith("kind("):
            package = expr.split('"//')[1].split(":*")[0]
            paths = {f for c in CLOSURES.values() for f in c if f.rsplit("/", 1)[0].startswith(package)}
        else:
            paths = set().union(*(CLOSURES[c] for c, t in TARGETS.items() if f'"{t}"' in expr))
        labels = []
        for f in paths:
            pkg = next(str(p) for p in Path(f).parents if (self.root / p / "BUILD.bazel").is_file())
            labels.append(f"@@//{pkg}:{f[len(pkg) + 1 :]}")
        return "\n".join([*labels, "@@rules_rust+//rust:defs.bzl"]) + "\n"

    def graph(self):
        return G.Graph(self.root, self.run_query)

    def owed(self, *changed, cfg=None, graph=True):
        out = select(cfg or config(), Stage.PRE_MERGE, changed, self.graph() if graph else None)
        self.reasons = {s.check.id: s.reasons for s in out}
        return {s.check.id for s in out if s.selected}

    ALL = set(TARGETS)


class Selection(Project):
    def test_documentation_only_selects_nothing(self):
        self.assertEqual(self.owed("docs/ci.md", "README.md"), set())

    def test_a_source_change_selects_what_depends_on_it(self):
        self.assertEqual(self.owed("crates/cap/src/lib.rs"), {"unit", "prop"})
        self.assertIn("in the build graph", self.reasons["unit"][0])

    def test_a_generated_source_input_selects_its_consumer(self):
        self.assertEqual(self.owed("tests/fixtures/gen.in"), {"unit"})

    def test_a_build_file_and_a_loaded_bzl_select_every_target_built_from_them(self):
        self.assertEqual(self.owed("crates/cap/BUILD.bazel"), {"unit", "slow", "prop"})
        self.assertEqual(self.owed("bazel/rust.bzl"), {"unit", "slow", "prop"})

    def test_a_documentation_file_that_is_a_graph_node_is_still_verified(self):
        self.assertEqual(self.owed("evidence/MutationWitness.md"), {"witness"})

    def test_a_new_unmapped_file_expands_to_its_package(self):
        self.write("crates/cap/src/brand_new.rs")
        self.assertEqual(self.owed("crates/cap/src/brand_new.rs"), {"unit", "slow", "prop"})

    def test_a_deleted_file_expands_to_its_package_even_documentation(self):
        self.assertEqual(self.owed("crates/cap/src/old.rs"), {"unit", "slow", "prop"})
        self.assertEqual(self.owed("crates/cap/README.md"), {"unit", "slow", "prop"})
        self.assertEqual(self.owed("docs/old.md"), set())

    def test_a_path_no_package_owns_fails_closed(self):
        self.write("mystery.toml")
        self.assertEqual(self.owed("mystery.toml"), self.ALL)

    def test_a_build_file_that_splits_or_joins_a_package_reaches_the_package_around_it(self):
        self.write("crates/cap/src/BUILD.bazel")
        self.assertLessEqual({"unit", "slow", "prop"}, self.owed("crates/cap/src/BUILD.bazel"))
        self.assertEqual(self.owed("gone/BUILD.bazel"), self.ALL)

    def test_a_directory_source_covers_what_is_below_it(self):
        CLOSURES["rev"].add("spec/tla/models")
        self.addCleanup(CLOSURES["rev"].discard, "spec/tla/models")
        self.write("spec/tla/models/a.cfg")
        self.assertIn("rev", self.owed("spec/tla/models/a.cfg"))

    def test_a_link_reaches_what_it_points_to(self):
        self.write("shared/real.rs")
        self.write("shared/BUILD.bazel")
        (self.root / "crates/cap/slow.rs").unlink()
        os.symlink("../../shared/real.rs", self.root / "crates/cap/slow.rs")
        self.assertEqual(self.owed("shared/real.rs"), {"slow"})

    def test_a_submodule_changes_as_a_whole(self):
        self.write("vendor/x/file")
        self.assertEqual(self.owed("vendor/x"), self.ALL)


class OutsideTheGraph(Project):
    def test_files_read_outside_the_graph_count_for_every_check(self):
        for p in sorted(G.GLOBAL_FILES | {"x/deps.MODULE.bazel", "platforms/BUILD.bazel", "tools/check.sh"}):
            with self.subTest(p):
                self.assertEqual(self.owed(p, "docs/x.md"), self.ALL)

    def test_targets_named_only_by_module_or_rc_files_are_queried_for_every_check(self):
        self.write("MODULE.bazel", MODULE + 'register_toolchains("//tc:all", "@app//own:t", "@other//x:y")\n')
        self.write(
            ".bazelrc", "build --platforms=//plat:arm --//flags:f=v # //comment:x\nimport %workspace%/ci.rc\n"
        )
        self.write("ci.rc", "test --run_under //t:wrap --workspace_status_command tools/status.sh\n")
        self.write("tools/status.sh")
        self.assertEqual(self.owed("tools/status.sh"), self.ALL)
        self.assertEqual(self.owed("ci.rc"), self.ALL)
        self.owed("crates/cap/src/lib.rs")
        for seed in ("//tc:all", "//own:t", "//plat:arm", "//flags:f", "//t:wrap"):
            self.assertIn(f'"{seed}"', self.queries[-1])
        for other in ("//x:y", "//comment:x"):
            self.assertNotIn(other, self.queries[-1])

    def test_files_and_directories_named_by_the_module_file(self):
        self.write("patches/a.patch")
        self.write("third/BUILD.bazel")
        self.write("third/src.c")
        self.write(
            "deps.MODULE.bazel", 'archive_override(module_name = "z", patches = ["//patches:a.patch"])\n'
        )
        self.write(
            "MODULE.bazel",
            MODULE
            + 'include("//:deps.MODULE.bazel")\nlocal_path_override(module_name = "t", path = "third")\n',
        )
        for p in ("patches/a.patch", "third/src.c", "deps.MODULE.bazel"):
            with self.subTest(p):
                self.assertEqual(self.owed(p), self.ALL)

    def test_project_code_run_by_the_module_file_makes_the_graph_unusable(self):
        for line in (
            'use_extension("//tools:ext.bzl", "ext")\n',
            'use_repo_rule("//tools:repo.bzl", "r")\n',
            "module(\n",
            'local_path_override(module_name = "t", path = ".")\n',
        ):
            with self.subTest(line):
                self.write("MODULE.bazel", MODULE + line)
                self.assertEqual(self.owed("crates/model/lib.rs"), self.ALL)
                self.assertIn("build graph unavailable", self.reasons["rev"][0])


class NoAnswer(Project):
    def test_a_failed_query_is_never_nothing_required(self):
        self.broken = True
        self.assertEqual(self.owed("crates/cap/src/lib.rs"), self.ALL)
        self.assertEqual(self.owed("docs/ci.md"), self.ALL)

    def test_without_a_graph_the_declared_inputs_decide(self):
        self.assertEqual(self.owed("crates/cap/src/lib.rs", graph=False), self.ALL)
        self.assertIn("not queried", self.reasons["rev"][0])

    def test_unknown_change_set_and_configuration_change_ask_nothing(self):
        cfg = config()
        for changed in (None, ("dev-platform.toml",)):
            out = select(cfg, Stage.PRE_MERGE, changed, self.graph())
            self.assertTrue(all(s.selected for s in out))
        select(cfg, Stage.FULL, ("crates/cap/src/lib.rs",), self.graph())
        self.assertEqual(self.queries, [])

    def test_each_check_is_queried_once_and_never_the_whole_repository(self):
        self.owed("crates/cap/src/lib.rs", "spec/tla/Rev.tla", "bazel/rust.bzl", "crates/model/lib.rs")
        self.assertEqual(len(self.queries), len(set(self.queries)))
        self.assertFalse(any("//..." in q for q in self.queries))

    def test_subtracted_patterns_and_options_never_narrow(self):
        c = config({"unit": TARGETS["unit"]})
        check = c.checks[0].__class__(
            **{**c.checks[0].__dict__, "targets": (TARGETS["unit"], "-//crates/cap:x", "--//flags:f=v")}
        )
        self.graph().decide(check, "crates/cap/src/lib.rs")
        self.assertIn('"//flags:f"', self.queries[-1])
        self.assertNotIn("cap:x", self.queries[-1])

    def test_glob_checks_beside_it_keep_their_rules(self):
        extra = (
            EXTRA
            + '\n[[check]]\nid = "lint"\nadapter = "exec"\nargv = ["x"]\nstages = ["pre-merge"]\ninputs = ["spec/**"]\n'
        )
        cfg = config(extra=extra)
        self.assertEqual(self.owed("spec/tla/Rev.tla", cfg=cfg), {"rev", "lint"})
        self.assertEqual(self.owed("crates/model/lib.rs", cfg=cfg), {"prop"})


class Running(unittest.TestCase):
    def run_script(self, script, timeout=20.0):
        with tempfile.TemporaryDirectory() as td:
            return G.make_runner(Path(td), timeout=timeout)(Command((sys.executable, "-c", script)))

    def test_output_failure_and_timeout(self):
        self.assertEqual(self.run_script("print('@@//a:b')"), "@@//a:b\n")
        with self.assertRaisesRegex(G.GraphError, "exit 3.*ERROR: no such target"):
            self.run_script("import sys; print('ERROR: no such target', file=sys.stderr); sys.exit(3)")
        with self.assertRaisesRegex(G.GraphError, "longer than"):
            self.run_script("import time; time.sleep(60)", timeout=0.5)


class Engine(Project):
    def build(self, profile="rust-bazel-9.3", execute=True):
        ran = []

        def executor(cmd, cwd):
            ran.append(cmd.argv[-1])
            return 0

        cfg = config()
        cfg = replace(cfg, platform=replace(cfg.platform, profile=profile))
        with mock.patch.object(G, "make_runner", lambda root, env: self.run_query):
            doc = engine.build(
                cfg,
                self.root,
                Resolution("pinned", "0.1.0", None, "d", {"toolchains": MANIFEST}),
                Stage.PRE_MERGE,
                ("spec/tla/Rev.tla",),
                execute=execute,
                executor=executor,
            )
        return doc, ran

    def test_check_runs_only_what_the_graph_reaches(self):
        doc, ran = self.build()
        self.assertEqual(ran, [TARGETS["rev"]])
        self.assertEqual(doc["admission"], "admitted")

    def test_a_dry_run_and_a_project_delivered_profile_ask_nothing(self):
        doc, ran = self.build(execute=False)
        self.assertTrue(all(c["selected"] for c in doc["checks"]))
        _, ran = self.build(profile="rust-bazel-9")
        self.assertEqual(ran, list(TARGETS.values()))
        self.assertEqual(self.queries, [])


class Configuration(unittest.TestCase):
    def test_only_a_change_triggered_bazel_check(self):
        base = '\n[[check]]\nid = "a"\nstages = ["pre-merge", "full"]\ninputs = ["**"]\nimpact = {}\n'
        for value, more in (
            ('"rdeps"', 'adapter = "bazel"\ntargets = ["//:x"]\n'),
            ('"bazel"', 'adapter = "exec"\nargv = ["x"]\n'),
            ('"bazel"', 'adapter = "bazel"\ntargets = ["//:x"]\nobligation = "always"\n'),
        ):
            with self.subTest(more), self.assertRaisesRegex(ConfigError, "impact"):
                parse(tomllib.loads(cfg_text([]) + base.format(value) + more))


if __name__ == "__main__":
    unittest.main()
