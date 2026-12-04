#!/usr/bin/env bash
# Repository rules that clippy and rustfmt cannot see. Run by `make check` and the pre-commit hook.
# Usage: scripts/policy.sh [--commits <git range>]   (the range form also lints commit subjects)
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

fail=0
err() { echo "policy: $*" >&2; fail=1; }

manifests=$(git ls-files 'Cargo.toml' '*/Cargo.toml')

# Lockfile is committed; `--locked` in the Makefile then rejects any silent drift.
git ls-files --error-unmatch Cargo.lock >/dev/null 2>&1 || err "Cargo.lock must be tracked"
git ls-files --error-unmatch web/bun.lock >/dev/null 2>&1 || err "web/bun.lock must be tracked"

# No wildcard versions anywhere.
if grep -nE '(^|[ "{,])version *= *"\*"|= *"\*"' $manifests; then err "wildcard dependency versions"; fi

# Exact pins for crates whose minor versions break us:
#  anchor 1.2 (2.x is a different framework), wasm-bindgen (must equal the CLI, see `make wasm`).
for dep in anchor-lang anchor-spl wasm-bindgen; do
  grep -hE "^$dep *=" $manifests | while read -r line; do
    [[ $line =~ \"=[0-9] ]] || { echo "policy: $dep must be pinned with '=': $line" >&2; exit 1; }
  done || fail=1
done

# Git dependencies must pin a rev.
if grep -nE 'git *= *"' $manifests | grep -v 'rev *= *"[0-9a-f]\{7,\}"'; then err "git dependency without rev"; fi

# No keypairs or other secrets in the tree. A Solana keypair file is a JSON array of 64 bytes.
for f in $(git ls-files); do
  case $f in *keypair*|*.pem|*.key|.env|*/.env) err "secret-looking file tracked: $f" ;; esac
done
for f in $(git ls-files '*.json'); do
  if grep -qE '^\s*\[\s*([0-9]{1,3}\s*,\s*){63}[0-9]{1,3}\s*\]\s*$' "$f"; then err "keypair-shaped JSON tracked: $f"; fi
done

# Wire format has one home: the bot, WASM and Jupiter crates encode through propamm-client and
# must not link the Anchor program or anchor-lang (outside dev-dependencies).
for c in crates/bot crates/wasm; do
  deps=$(sed -n '/^\[dependencies\]/,/^\[/p' "$c/Cargo.toml")
  if grep -qE '^(anchor-lang|propamm) *=' <<<"$deps"; then err "$c must not depend on anchor-lang or the program"; fi
done

# The fast-update build is test-only: no deploy script may reference it.
if git grep -nE 'deploy/fast' -- 'scripts/*' ':!scripts/policy.sh'; then err "scripts must not deploy the fast-update build"; fi

# Premises of the advisory ignores in deny.toml.
grep -qE '^channel = "[0-9]+\.[0-9]+\.[0-9]+"$' rust-toolchain.toml ||
  err "rust-toolchain.toml must pin a stable release (deny.toml ignores RUSTSEC-2026-0620 on that basis)"
if [ -n "$(cargo tree -q --locked --offline -e normal -i crypto-bigint --workspace 2>/dev/null)" ]; then
  err "crypto-bigint reached the normal dependency graph (deny.toml ignores RUSTSEC-2026-0387 as dev-only)"
fi

# Every repo-relative .md path a tracked file mentions must exist (no dangling pointers).
for ref in $(git grep -hoE '(^|[^A-Za-z0-9_./:-])(docs|crates|programs|web|scripts|evals)/[A-Za-z0-9_./-]+\.md' -- ':!scripts/policy.sh' ':!evals/' |
  sed -E 's/^[^a-z]//' | sort -u); do
  [ -e "$ref" ] || err "dangling reference to $ref"
done

# Conventional Commits in English (ASCII) for the given range.
if [[ ${1:-} == --commits ]]; then
  re='^(feat|fix|test|refactor|docs|chore|perf|build|ci|revert)(\([a-z0-9-]+\))?!?: [ -~]+$'
  while IFS= read -r subject; do
    [[ $subject =~ $re ]] || err "commit subject is not a Conventional Commit in ASCII: $subject"
  done < <(git log --format=%s "${2:?range}")
fi

exit $fail
