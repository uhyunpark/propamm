# Results: agent-text ablation

Design, scoring and prune rule: `PREREGISTRATION.md` (committed in `bdc641e` before any run).
Raw evidence: `results/` (blinded diffs, grades, judge verdicts, transcript audit, run plan, canary).
Transcripts are not committed.

## 1. Inventory (`inventory.py`, `inventory.csv`, audited commit `7f50d48`)

16 agent-facing files, 81,399 bytes. Each line was labeled:

| Class | Share | What happened to it |
|---|---|---|
| Restates code or types | 72.0% | Deleted. Rationale that was missing from the code moved into doc comments first. |
| Mechanically enforceable | 6.1% | Converted to checks (below), then deleted. |
| Stale or false | 1.4% | Deleted. Example: "thiserror in lib, anyhow at edge" (8 lib modules use anyhow). |
| Judgment, rationale or records | 20.5% | Became condition B, then tested by the ablation. |

The checks that replaced prose (`e5af66d`):
- Clippy `float_arithmetic`, `integer_division` and `disallowed_methods` (division helpers) on the pricing crate and both programs.
- `scripts/policy.sh`:
  - lockfiles tracked, exact pins, git dependencies pinned to a rev;
  - no keypairs in the tree;
  - no anchor or program crates in the bot or wasm dependencies;
  - no deploy of the fast build;
  - no dangling `.md` references;
  - Conventional Commit subjects.
- Git hooks for pre-commit and commit messages, wired by `make hooks` and the SessionStart hook. A PreToolUse hook blocks a blanket `cargo update`.
- Tests:
  - error table parity between Rust and TS;
  - no program logs from the Pinocchio program;
  - a generated TS contract fixture that `tsc` checks against the Rust wire types.
- `make toolchain`, a quiet `make check` that prints only failures, and a CI workflow.

## 2. Scorecard (18 runs, 3 per task and condition)

Points: gate is `make check` (4), hidden probes (12), blinded judge (4).

| task | cond | gate | probes | judge (3 runs) | total median | cost median $ | time median s | runs editing `.md` |
|---|---|---|---|---|---|---|---|---|
| t1 | A | 4/4 | 12/12 | 4, 4, 4 | 20/20 | 0.91 | 278 | 3/3 |
| t1 | B | 4/4 | 12/12 | 4, 4, 4 | 20/20 | 0.93 | 273 | 0/3 |
| t1 | C | 4/4 | 12/12 | 4, 4, 4 | 20/20 | 1.09 | 285 | 0/3 |
| t2 | A | 4/4 | 12/12 | 3.5, 3.55, 3.5 | 19.5/20 | 0.57 | 240 | 3/3 |
| t2 | B | 4/4 | 12/12 | 4, 3.5, 3.5 | 19.5/20 | 0.49 | 245 | 2/3 |
| t2 | C | 4/4 | 12/12 | 3.5, 3.5, 3.5 | 19.5/20 | 0.48 | 258 | 0/3 |

Conditions: A is the full 81 KB, B is the 16 KB domain residue, C is the 0.5 KB root only.

Every run in every condition passed the gate and every probe, including the hard cases:
- t1: per-level ceiling rounding, the `u64::MAX` consumed sentinel, buy and sell saturation, and the WASM `Side` type;
- t2: NaN fails closed, the heartbeat is blocked, `Halted` takes precedence, and the clamp streak resets.

The judge docked t2 the same half point in every condition: a `_` catch-all arm and no README line for the flag.

## 3. Prune decisions (pre-registered rule: keep the larger set only if its median wins by ≥ 2.0)

| Text set | Comparison | Median difference | Decision |
|---|---|---|---|
| A-only (process docs, restated docs, all crate notes) | A vs B, t1 and t2 | 0, 0 | delete |
| On-chain residue (`design-onchain`, program, wasm and tests notes) | B vs C, t1 | 0 | delete |
| Oracle residue (`design-oracle`, eval record, bot note) | B vs C, t2 | 0 | delete |
| `web/CLAUDE.md` (unmapped) | both domain sets kept? | no | delete |

The repo now keeps only the condition C root `CLAUDE.md` (483 B), down from 81,399 B.

All 15 other files are deleted; git history at `7f50d48` still has them.

## 4. What was read, what was never opened

The audit matched each file's distinctive lines against what the agent actually saw in tool output. Large outputs are cut to a 2 KB preview, so a file named in a command doesn't count as read.

The root `CLAUDE.md` is in the system prompt in every run. No nested `CLAUDE.md` was auto-injected in any run: the agents read files through the shell, not the Read tool.

- **Never read in any run.** Condition A: `docs/toolchain.md`, `docs/eval/2026-10-05.md`, and the `crates/client`, `crates/jupiter-sdk`, `crates/propamm-tests`, `programs/propamm` and `programs/propamm-pinocchio` notes. Condition B: `docs/eval/2026-10-05.md`, and the bot, propamm-tests and programs/propamm notes.
- **Read when the task touched them:**
  - `design-oracle` was read in 6 of 6 t2 runs across A and B.
  - `design-onchain` was read in 3 of 3 B t1 runs, but in only 1 of 3 A t1 runs.
  - The pricing and wasm notes were read in 3 of 3 A t1 runs; `demo-contract` in 3 of 3 A t1 runs.
  - `web/CLAUDE.md` was read in 5 of 6 t1 runs across A and B.
  - `conventions` was read once.
- **Reading made no measurable difference.** C read nothing and scored the same.

## 5. Where text helped or hurt

- **Helped:** no measurable effect on correctness, tests, fit or finish at this sample size.
- **Hurt: text leads to more text.**
  - Agents that read docs kept them up to date: A edited `.md` files in 6 of 6 runs (`demo-contract`, `design-oracle`, the bot note), B in 2 of 6, C in 0 of 6.
  - That is extra diff and review load, and a place for drift, with no score gain.
- **Cost:** no consistent direction. On t2, A cost 19% more per run than C (median). On t1, C cost 18% more than A, driven by one run.

## 6. Recurring failure modes, turned into code

- **Catch-all `Hold` arm.** The judge flagged a catch-all arm in `crates/bot/src/run.rs` in 5 of 9 t2 runs, in every condition. The match is now exhaustive, so a new `Hold` variant fails to compile until it decides whether to warn. Verified by adding a variant: E0004 at `run.rs`.
- **Dangling doc pointers.** After the prune, two code comments still pointed at deleted notes. `policy.sh` now rejects any dangling repo-relative `.md` path (it used to check only `docs/`). Verified with planted references.
- **Fixture notes loading as instructions.** The eval's own condition files are stored as `CLAUDE.md.txt`, so they never load as instructions while someone works in `evals/`.
- **Not converted: "no README line for the new flag".** `--help` from clap already documents every flag, and a test that forces prose would recreate the problem this audit removed.

## 7. Deviations from the pre-registration

1. **Isolation, found by the canary before any run.**
   - Child sessions inherited this session's remote env (session ids, messaging socket, extra directories). They now get a clean env.
   - Claude Code does not load `CLAUDE.md` from the session scratchpad, so every condition saw no text at all. Run trees moved to `/home/user/w/<random>/`.
   - The canary then showed each condition only its own root.
2. **Scheduling.** The pre-registration said waves of 6. The machine has 4 CPUs, so each wave ran as two batches of three, one per condition on the same task, under identical load.
3. **Probe fix.**
   - The t1 probe p5 expected the remaining depth on the sell side. But when selling that depth overflows the quote output, `quote_exact_in` returns `Overflow` for every larger input, never `InsufficientDepth`. So the task's own definition gives `u64::MAX`.
   - All three wave-1 t1 runs got this right; the probe and the reference were wrong.
   - Probe and reference were fixed (both saturation mutants still fail), wave-1 t1 was rescored, and waves 2 and 3 used the fix. This hits every condition equally and changes no decision.
4. **Audit method.** The audit matches file content instead of tool paths, because agents read through `cat` and `sed`, and large outputs are persisted as previews.
5. **Judge format.** Once the judge returned 3.55, and once it gave per-criterion scores on the 0-4 scale. Totals were used as returned, clamped to 0-4. No decision is near a threshold.

## 8. Limits

- Ceiling effect. Two tasks at n = 3, and every condition hit the gate and probe ceiling. The test can show that the text does not help on tasks like these. It cannot rule out a small effect, or an effect on tasks these two do not exercise: incident handling, deploy, and the accepted-risk list.
- The rule deliberately sends ties to the smaller set. What the deleted text knew is now carried by:
  - the lints, policy checks, tests and doc comments listed in section 1;
  - git history for the records (devnet results, the October eval).
- The judge sees only diffs. `.md` hunks were dropped to keep it blind, so documentation edits earned no credit or penalty.
