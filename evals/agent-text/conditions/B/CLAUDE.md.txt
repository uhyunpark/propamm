# propamm

Solana PropAMM: an Anchor program (`programs/propamm`) and its Pinocchio port, a `no_std` integer pricing crate shared by everything, a market-maker bot, and a WASM + web demo.

- `make check` is the gate for every change. It prints only failures; `make toolchain` installs what it needs.
- Style, lints, pins, hooks and repo rules are enforced by tooling. Reviews cover logic and security: rounding direction (maker-favoring), account checks, signer and authority paths.

## Read when relevant
| When you are... | Read |
|---|---|
| touching the program or the pricing crate | `docs/design-onchain.md` |
| touching the bot or fair-value logic | `docs/design-oracle.md` |
