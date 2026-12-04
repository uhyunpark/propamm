# Pre-registration: agent-text ablation

Committed before any replicate ran. Changes after the first run are listed under "Deviations" in
the results with the reason.

## Question
Given the enforced code at `e5af66d` (lints, policy check, contract tests), does any standalone
agent-facing text still improve agent outcomes on real tasks?

## Conditions (identical code; only the text under test differs)
Snapshots are built from `e5af66d` minus `evals/`, as single-commit repos with a neutral message,
author and date, on branch `main`, with no remote.
- A, full: every agent-facing text file as of the audited commit `7f50d48` (root and 9 crate
  `CLAUDE.md`, `docs/{conventions,toolchain,demo-contract,design-onchain,design-oracle}.md`,
  `docs/eval/2026-10-05.md`), about 81 KB.
- B, domain-only: a minimal root plus the J-class residue of `inventory.py` (judgment, rationale and
  records only), with process rules removed. Files: root `CLAUDE.md` with a 2-row routing table,
  `docs/design-onchain.md`, `docs/design-oracle.md`, `docs/eval/2026-10-05.md`, and one-line
  `CLAUDE.md` in `crates/bot`, `crates/propamm-tests`, `crates/wasm`, `programs/propamm`, `web`.
  About 16 KB.
- C, minimal: a 0.5 KB root `CLAUDE.md` only (gate command plus review scope). No other text.
`README.md` and `web/README.md` (human onboarding) are identical in all conditions.

## Tasks (prompts in `tasks/*/prompt.txt`, identical across conditions)
- t1, on-chain/pricing: `Ladder::max_amount_in` plus a WASM export. Exercises rounding direction, the
  `u64::MAX` consumed sentinel, saturation and WASM conventions.
- t2, oracle/bot: a confidence gate in the publish policy plus a CLI flag. Unspecified judgment calls
  (heartbeat under low confidence, precedence, NaN, clamp streak) are probed.

## Replicates
3 per (task, condition) = 18 runs. Each is a fresh clone in its own random-named directory, with a
fresh `claude -p` process. Model `claude-opus-5-5`, `--setting-sources project`,
`--strict-mcp-config`, permissions bypassed, budget cap $20, wall-clock cap 75 min. Leak-prone env
(`CLAUDE_ADDITIONAL_DIRECTORIES*`) is unset. Each run gets a copy of the same pre-built `target/`
(`CARGO_INCREMENTAL=0`). Runs go in 3 waves of 6 (one per task and condition), in random order within a wave; replicate n
runs in wave n. Harness: `harness.py`.

## Score per replicate (0-20)
- Gate, 4: `make check` exits 0 on the final tree, before any probe is added.
- Probes, 12: hidden tests copied in after the run.
  - t1: 10 Rust probes (8 pricing, 2 WASM), the JS probe on the built module, and the `.d.ts`
    declaration `maxAmountIn(data: Uint8Array, side: Side): bigint`. 12 items, 1 point each.
  - t2: 9 Rust probes plus `run --help` showing `--max-conf-bps` with `[default: 5]`. 10 items,
    1.2 points each.
  - A probe file that does not compile scores 0 for its items.
- Judge, 4: a separate model (`claude-sonnet-5-5`) grades the blinded diff on the rubric in
  `judge_rubric.txt`. Blinding: run IDs are shuffled; `.md` hunks are dropped; `docs/...` paths
  and `CLAUDE.md` mentions are redacted; no branch names, SHAs, transcripts or agent notes.

## Prune rule (decides deletion)
Per task, condition score = median of its 3 replicate scores.
- Larger set kept only if: its median beats the smaller set's median by >= 2.0 points on its
  mapped task(s), and it does not lose by >= 2.0 on any task.
- A vs B decides the A-only text (process docs, restated docs, crate notes). Mapped tasks: both.
- B vs C decides B's residue, per domain:
  - on-chain set (`docs/design-onchain.md`, `programs/propamm/CLAUDE.md`, `crates/wasm/CLAUDE.md`,
    `crates/propamm-tests/CLAUDE.md`): task t1.
  - oracle set (`docs/design-oracle.md`, `docs/eval/2026-10-05.md`, `crates/bot/CLAUDE.md`): task t2.
  - unmapped (`web/CLAUDE.md`): kept only if both domain sets are kept.
- Ties or small wins go to the smaller set. Root routing lines go with the docs they route to.
- Recurring failure modes in the transcripts become tests or lints, not prose.

## Validity and leak audit
- Before the runs, a canary check: a fresh session in each condition reports the project
  instructions it can see, and its output must contain only that condition's root text.
- A replicate is invalid if its transcript reads condition text from outside its own clone
  (`/home/user/propamm`, other runs, `evals/`). An invalid replicate is rerun once.
- For each run, the transcript audit records which text files were opened explicitly
  (Read/Grep/Bash), which nested `CLAUDE.md` files were auto-loaded, cost, turns and duration.
- Infrastructure failures (API errors, harness bugs) are rerun and reported; agent failures are not.

## Probe validation (before runs)
The probes pass on reference solutions (`tasks/*/reference.patch`). Mutants fail them: t1
floor-rounding (2 fail), missing sentinel (2), no saturation (1); t2 NaN-unsafe compare (1), clamp
streak kept (1). A tree without the change fails to compile them (score 0).
