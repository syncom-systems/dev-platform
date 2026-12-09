#!/usr/bin/env python3
"""Realize the pinned release-profile environment under ./.devenv (nothing outside the workspace).

This only *produces* bytes. Whether they are the right bytes is established independently by
`dev-platform` closure verification against toolchains/manifest.json: a wrong result fails there.
  python: the upstream python-build-standalone archive named in the manifest, hash-checked before
          extraction, extracted unmodified (no relocation rewriting, so the closure is location-independent)
  ruff:   the publisher's standalone binary archive named in the manifest, hash-checked before extraction
Needs: python3 >= 3.11. No package manager runs (ADR 0029: Cargo, pip, uv and uvx never execute).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from dev_platform.errors import ConfigError  # noqa: E402
from dev_platform.provision import (  # noqa: E402  (the same code consumers use: `toolchain provision`)
    activate,
    extract,
    fetch,
    install_binary,
    install_rust_dist,
    platform_key,
    provision,
    tool_dirs,
    version_dir,
)

PROFILE = "dev-platform-release"

__all__ = [
    "activate",
    "extract",
    "fetch",
    "install_binary",
    "install_rust_dist",
    "platform_key",
    "version_dir",
]


def main(argv: list[str] | None = None) -> int:
    profile = (argv if argv is not None else sys.argv[1:] or [PROFILE])[0]
    manifest = json.loads((ROOT / "toolchains" / "manifest.json").read_text())
    dev = ROOT / ".devenv"
    dev.mkdir(exist_ok=True)
    try:
        provision(manifest, profile, dev)
    except ConfigError as e:
        raise SystemExit(str(e)) from None
    print(f"environment ready: PATH={':'.join(tool_dirs(dev))}:$PATH")
    return 0


if __name__ == "__main__":
    sys.exit(main())
