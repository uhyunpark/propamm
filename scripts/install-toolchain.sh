#!/usr/bin/env bash
# Installs the pinned toolchain `make check` and `make wasm` need. Idempotent; versions come from
# Anchor.toml [toolchain], Cargo.lock and rust-toolchain.toml, so there is one source of truth.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

toml() { sed -n "s/^$1 *= *\"\(.*\)\"/\1/p" Anchor.toml; }
agave=$(toml solana_version)
anchor=$(toml anchor_version)
bindgen=$(grep -A1 '^name = "wasm-bindgen"$' Cargo.lock | sed -n 's/^version = "\(.*\)"/\1/p')
host=$(sed -n 's/^channel *= *"\(.*\)"/\1/p' rust-toolchain.toml)
# Anchor 1.2 builds with platform-tools v1.57; the Makefile pins the same for the fast-update build.
tools=v1.57

solana_bin="$HOME/.local/share/solana/install/active_release/bin"
export PATH="$solana_bin:$HOME/.cargo/bin:$PATH"

if ! solana --version 2>/dev/null | grep -q " $agave "; then
  sh -c "$(curl -sSfL "https://release.anza.xyz/v$agave/install")"
fi
if ! anchor --version 2>/dev/null | grep -q " $anchor$"; then
  cargo install anchor-cli --version "$anchor" --locked
fi
if [ ! -x "$HOME/.cache/solana/$tools/platform-tools/rust/bin/rustc" ]; then
  cargo build-sbf --install-only --tools-version "$tools"
fi
rustup target add wasm32-unknown-unknown --toolchain "$host"
if ! wasm-bindgen --version 2>/dev/null | grep -q " $bindgen$"; then
  cargo install wasm-bindgen-cli --version "$bindgen" --locked
fi
command -v bun >/dev/null || echo "bun is missing (web gate, wasm-test): https://bun.sh" >&2

echo "toolchain ready. Add to PATH: $solana_bin"
