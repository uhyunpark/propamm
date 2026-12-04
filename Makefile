# Run `make check` before reporting any change; only failures matter.
.PHONY: check fmt fmt-check lint policy hooks toolchain build-sbf test web-check mutants deny wasm wasm-test demo-e2e

check: fmt-check lint policy build-sbf test web-check

fmt:
	@cargo fmt --all

fmt-check:
	@cargo fmt --all -- --check

lint:
	@cargo clippy --locked --workspace --all-targets --quiet -- -D warnings
	@cargo clippy --locked -p propamm --features fast-update --quiet -- -D warnings

# Pins, lockfile, secrets, wire-format ownership (scripts/policy.sh).
policy:
	@scripts/policy.sh

# Git hooks: pre-commit (fmt, lint, policy) and commit-msg (Conventional Commits).
hooks:
	@git config core.hooksPath .githooks

# Installs the pinned Solana, Anchor and WASM toolchain (idempotent).
toolchain:
	@scripts/install-toolchain.sh

# Needs the Solana toolchain on PATH (`make toolchain`). Builds the Anchor program and the
# Pinocchio port (anchor build), then the test-only fast-update build of the Anchor program into
# target/deploy/fast. Tests load target/deploy/{propamm,propamm_pinocchio}.so and fast/propamm.so.
# The fast build reuses the Anchor program keypair so it never generates a different program id.
# --no-idl: Anchor's IDL build cannot see through the nested `MarketState` type from propamm-pricing.
build-sbf:
	@out=$$(anchor build --no-idl 2>&1) || { echo "$$out"; exit 1; }
	@mkdir -p target/deploy/fast
	@cp target/deploy/propamm-keypair.json target/deploy/fast/propamm-keypair.json
	@out=$$(cargo build-sbf --tools-version v1.57 --manifest-path programs/propamm/Cargo.toml --features fast-update --sbf-out-dir target/deploy/fast 2>&1) || { echo "$$out"; exit 1; }

# Prints nothing unless a test fails.
test:
	@out=$$(cargo test --locked --workspace --quiet 2>&1) || { echo "$$out" | grep -vE '^(running 0 tests|test result: ok. 0 passed.*)?$$'; exit 1; }

# Web gate: biome + tsc, unit tests. Works without `make wasm` (falls back to the mock engine).
web-check:
	@cd web && out=$$(bun install --frozen-lockfile 2>&1 && bun run check 2>&1 && bun test 2>&1) || { echo "$$out"; exit 1; }

# Mutation testing for the pricing crate (slow; run when pricing logic changes).
mutants:
	@PROPTEST_CASES=64 cargo mutants -p propamm-pricing --timeout 20 --no-shuffle

# Supply-chain audit (advisories, licenses, bans, sources). Needs cargo-deny; not part of `check`.
deny:
	@cargo deny check

# WASM bindings for the demo web app. Needs the wasm32-unknown-unknown target and a
# `wasm-bindgen` CLI equal to the crate version in Cargo.lock (checked here; `make toolchain`).
wasm:
	@want=$$(grep -A1 '^name = "wasm-bindgen"$$' Cargo.lock | sed -n 's/^version = "\(.*\)"/\1/p'); \
	 have=$$(wasm-bindgen --version 2>/dev/null | cut -d' ' -f2); \
	 [ "$$want" = "$$have" ] || { echo "wasm-bindgen CLI '$$have' != crate '$$want': run make toolchain"; exit 1; }
	@cargo build --locked -p propamm-wasm --release --target wasm32-unknown-unknown --quiet
	@wasm-bindgen --target web --out-dir web/src/wasm target/wasm32-unknown-unknown/release/propamm_wasm.wasm

# Loads the generated module in bun and compares it with the Rust fixtures.
wasm-test: wasm
	@bun crates/wasm/tests/smoke.ts

# Browser E2E of the demo with headless system Chrome; writes target/e2e/*.png. Needs the stack up
# (README.md): scripts/localnet.sh, the bot with --serve 127.0.0.1:8788 --faucet, `bun run dev`.
demo-e2e:
	@cd web && bun e2e/demo.ts
