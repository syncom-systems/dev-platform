#!/bin/sh
# dev-platform (ADR 0029, ADR 0035): Cargo, rustup, pip, pipx, uv, uvx, npm, npx, pnpm, yarn and corepack never
# execute. This file stands where one of them
# would be found: in the platform's rules_rust toolchain (rust_toolchain.cargo, CARGO for build scripts,
# $(CARGO)) and first on the PATH the launcher gives Bazel. It records the attempt, named after the tool it
# stands for, for the run record and fails.
log='__DP_TRIPWIRE_LOG__'
tool=${0##*/}
echo "dev-platform: $tool execution refused (ADR 0029): $0 $*" >&2
if [ -n "$log" ] && mkdir -p "$log" 2>/dev/null; then
  f="$log/$tool-$$-$(date +%s)"
  {
    printf 'tool\t%s\n' "$0"
    printf 'cwd\t%s\n' "$PWD"
    for a in "$@"; do printf 'arg\t%s\n' "$a"; done
  } > "$f.tmp" 2>/dev/null && mv "$f.tmp" "$f" 2>/dev/null
fi
exit 97
