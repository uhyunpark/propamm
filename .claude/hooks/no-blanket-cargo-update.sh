#!/bin/sh
# PreToolUse(Bash): block `cargo update` without `-p`/`--package` (a blanket update drifts the Solana
# stack and breaks litesvm). `--locked` in the Makefile cannot catch it: the new lockfile is consistent.
# Only a `cargo update` in command position counts (line start or after ; & | ( ), not one in prose.
jq -r '.tool_input.command // empty' | tr ';&|(' '\n\n\n\n' | sed 's/^[[:space:]]*//' |
  grep -E '^cargo( \+[^ ]+)? +update( |$)' | grep -vqE ' (-p|--package)( |=)' || exit 0
echo "Blanket 'cargo update' is not allowed here; update one crate: cargo update -p <crate> [--precise <ver>]" >&2
exit 2
