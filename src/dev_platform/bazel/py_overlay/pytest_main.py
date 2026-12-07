"""pytest entry point of dp_py_test (ADR 0029); under `bazel coverage` it also writes LCOV."""

import os
import sys

import pytest


def _workspace_root(sources: list[str]) -> str | None:
    """The project's root: a test source runs from its real path; strip its runfiles path."""
    for src in sources:
        real = os.path.realpath(src)
        if real.endswith(os.sep + src):
            return real[: -len(src) - 1]
    return None


def main() -> int:
    argv = sys.argv[1:]
    rc_flag = "--dp-coveragerc="
    coveragerc = next((a[len(rc_flag) :] for a in argv if a.startswith(rc_flag)), None)
    argv = [a for a in argv if not a.startswith(rc_flag)]
    args = ["-p", "no:cacheprovider", "-c", "/dev/null", *argv]
    cov_dir = os.environ.get("COVERAGE_DIR")
    out = os.path.join(cov_dir, "python_coverage.dat") if cov_dir else None
    root = _workspace_root([a for a in argv if a.endswith(".py") and not a.startswith("-")])
    if out and root:
        args += [f"--cov={root}", f"--cov-report=lcov:{out}"]
        if coveragerc:
            args.append(f"--cov-config={os.path.realpath(coveragerc)}")
    rc = int(pytest.main(args))
    if out and root and os.path.exists(out):
        prefix = "SF:" + root + os.sep
        with open(out) as f:
            lines = f.read().splitlines()
        with open(out, "w") as f:
            for line in lines:
                f.write((("SF:" + line[len(prefix) :]) if line.startswith(prefix) else line) + "\n")
    return rc


sys.exit(main())
