#!/bin/sh
# dev-platform (ADR 0029): Cargo never executes. This file stands where a `cargo` would be found: in the
# platform's rules_rust toolchain (rust_toolchain.cargo, CARGO for build scripts, $(CARGO)) and first on the
# PATH the launcher gives Bazel. It records the attempt for the run record and fails.
log='__DP_TRIPWIRE_LOG__'
echo "dev-platform: Cargo execution refused (ADR 0029): $0 $*" >&2
if [ -n "$log" ] && mkdir -p "$log" 2>/dev/null; then
  f="$log/cargo-$$-$(date +%s)"
  {
    printf 'tool\t%s\n' "$0"
    printf 'cwd\t%s\n' "$PWD"
    for a in "$@"; do printf 'arg\t%s\n' "$a"; done
  } > "$f.tmp" 2>/dev/null && mv "$f.tmp" "$f" 2>/dev/null
fi
exit 97
