#!/usr/bin/env python3
"""Claim-level inventory of the agent-facing text at the audited commit.

Every nonblank line of every agent-facing text file is labeled; the script fails on an
unlabeled line. Classes:
  R  restates code, config or tests (the cited source already says it)      -> delete
  E  mechanically enforceable, now enforced by the cited check              -> delete
  X  stale or false at the audited commit                                    -> delete
  J  irreducible judgment, rationale or record                               -> ablation decides
  H  heading / table header (not counted)
Usage: inventory.py [<commit>]  (default: the audited commit below). Writes inventory.csv.
"""

import csv
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

AUDITED = "7f50d48"

# file -> [(first_line, last_line, class, source or mechanism)]
LABELS = {
    "CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "J", "one-line orientation"),
        (5, 5, "H", ""), (6, 6, "J", "gate instruction (Makefile has the recipe; quiet output now enforced)"),
        (7, 7, "R", "Makefile fmt"), (9, 9, "H", ""),
        (10, 10, "J", "review scope"),
        (11, 11, "E", "clippy float_arithmetic, integer_division, disallowed_methods, arithmetic_side_effects"),
        (12, 12, "E", "scripts/policy.sh pins + --locked + PreToolUse cargo-update guard"),
        (13, 13, "E", ".githooks/commit-msg + policy.sh --commits in CI"),
        (15, 21, "J", "routing table to docs (value depends on the docs: ablation)"),
        (23, 23, "R", "CLAUDE.md files are auto-loaded"),
    ],
    "docs/conventions.md": [
        (1, 3, "H", ""), (4, 4, "R", "Makefile check"), (5, 5, "E", "make test/build-sbf print only failures; rustfmt/clippy"),
        (6, 6, "X", "hook now also runs policy; enabled by SessionStart hook"), (7, 7, "R", ".claude/settings.json"),
        (8, 9, "R", "Makefile check"), (10, 11, "J", "review process"),
        (13, 13, "H", ""), (14, 21, "R", "Cargo.toml [workspace.lints], crate #![deny], clippy.toml"),
        (22, 22, "R", "cargo fmt on stable rejects unstable options"), (24, 24, "H", ""),
        (25, 25, "J", "unit suffixes in names"), (26, 27, "E", "clippy float_arithmetic, integer_division, disallowed_methods"),
        (28, 28, "J", "ExactIn-only scope"), (29, 31, "R", "error.rs files"),
        (32, 32, "X", "bot lib uses anyhow in 8 modules"), (33, 33, "E", "pinocchio no-log test; Anchor has no msg!"),
        (35, 35, "H", ""), (36, 38, "R", "existing test layout"), (39, 44, "R", "scenarios.rs test names"),
        (46, 46, "H", ""), (47, 47, "E", ".githooks/commit-msg, policy.sh --commits"), (48, 48, "J", "small commits"),
        (49, 49, "E", "policy.sh keypair/secret check"), (51, 53, "H", ""),
        (54, 60, "X", "layout table misses client, wasm, pinocchio"), (62, 62, "R", "meta rule"),
        (64, 64, "H", ""), (65, 66, "R", "web/package.json, biome.json, tsconfig.json"), (68, 68, "H", ""),
        (69, 69, "J", "docs language"),
    ],
    "docs/toolchain.md": [
        (1, 3, "H", ""), (4, 5, "R", "rust-toolchain.toml; Makefile"), (7, 9, "H", ""),
        (10, 14, "E", "Cargo.toml pins + policy.sh exact-pin check"), (15, 15, "E", "make wasm CLI==lockfile check"),
        (16, 16, "R", "Anchor.toml [toolchain]"), (18, 18, "H", ""),
        (19, 22, "E", "scripts/install-toolchain.sh (make toolchain)"), (23, 23, "R", "Makefile pins --tools-version v1.57"),
        (24, 24, "R", "Makefile comment"), (25, 25, "X", "scaffolding history"), (26, 26, "R", "works; nothing to do"),
        (28, 28, "H", ""), (29, 30, "R", "compiler (types unify)"), (32, 32, "H", ""),
        (33, 38, "R", "Cargo.toml git rev + deny.toml comment"), (39, 39, "E", "--locked, policy.sh, PreToolUse guard"),
        (40, 40, "J", "LiteSVM warp_to_slot gotcha"), (41, 41, "E", "tests/layout.rs size/align asserts"),
        (42, 42, "R", "Cargo.toml comment; anchor build fails otherwise"), (44, 44, "H", ""),
        (45, 49, "R", "lib.rs attrs with comments; Cargo.toml features"), (51, 51, "H", ""),
        (52, 54, "R", "Makefile wasm; smoke.ts"), (56, 56, "H", ""), (57, 58, "R", "Makefile mutants/deny"),
        (60, 64, "H", ""), (65, 71, "X", "none of these advisories appear; 16 others do"), (73, 73, "H", ""),
        (74, 77, "R", "programs/propamm/src/fast.rs"), (79, 79, "H", ""), (80, 85, "R", "Makefile, Cargo.toml comments"),
        (87, 87, "H", ""), (88, 89, "R", "chain.rs backoff; run --help"), (90, 90, "J", "record: devnet 429 run"),
        (91, 91, "R", "tools.rs setup resume"),
    ],
    "docs/demo-contract.md": [
        (1, 1, "H", ""), (3, 3, "E", "contract.generated.ts + tsc (web-check)"), (5, 5, "H", ""),
        (6, 6, "R", "Makefile wasm; wasm lib.rs"), (8, 23, "R", "TS_TYPES in crates/wasm/src/lib.rs"),
        (25, 25, "H", ""), (26, 26, "R", "serve.rs CORS consts + tests"), (28, 32, "E", "contract.generated.ts + tsc"),
        (33, 34, "R", "serve.rs control/faucet handlers + tests"), (36, 36, "R", "serve.rs tests (bind, Origin, Host)"),
        (38, 38, "H", ""), (39, 39, "R", "web/package.json"), (41, 41, "R", "client builders + parity tests"),
    ],
    "docs/design-onchain.md": [
        (1, 3, "H", ""), (4, 20, "R", "pricing state.rs, layout.rs, initialize.rs"), (22, 24, "H", ""),
        (25, 30, "R", "account constraints + state.rs comments + role tests"), (32, 34, "H", ""),
        (35, 56, "R", "instruction handlers, error.rs, tests"), (58, 58, "H", ""), (59, 65, "R", "swap.rs + swap tests"),
        (67, 67, "H", ""), (68, 72, "R", "compute_units tests assert and print"), (74, 74, "H", ""),
        (75, 99, "R", "ladder.rs module docs + properties.rs"), (101, 101, "H", ""),
        (102, 106, "J", "anti-splitting rationale"), (108, 108, "H", ""), (109, 112, "R", "handlers + tests"),
        (114, 114, "H", ""), (115, 115, "R", "roll_window doc comment (moved)"), (116, 117, "R", "window.rs/state.rs/initialize comments"),
        (118, 118, "R", "update_price doc comment (moved)"), (119, 120, "R", "swap.rs comments + tests"),
        (121, 121, "J", "no admin rotation in v1"), (122, 122, "R", "scenarios.rs bound comment + tests"),
        (123, 123, "R", "update_price doc comment (moved) + runbook scenario"), (124, 124, "R", "state.rs consts + tests"),
        (126, 126, "H", ""), (127, 135, "R", "swap.rs + named tests"), (137, 137, "H", ""),
        (138, 151, "R", "scenarios.rs (--nocapture prints the table)"), (153, 153, "H", ""),
        (154, 158, "J", "per-network slot time guidance"), (160, 160, "H", ""), (161, 163, "J", "write-lock tradeoff"),
        (165, 167, "H", ""), (168, 177, "J", "record: external CU research"), (179, 179, "H", ""),
        (180, 192, "R", "fast.rs, pinocchio lib.rs, tests"), (194, 197, "H", ""),
        (198, 219, "R", "cu_ladder prints and asserts"), (221, 221, "H", ""), (222, 222, "R", "checks.rs"), (223, 225, "H", ""),
        (226, 250, "R", "checks.rs, rent.rs docs, differential tests"),
        (252, 256, "R", "market_size_bounds; no-log test"), (258, 258, "R", "pinocchio.rs header"),
        (260, 260, "H", ""), (261, 262, "J", "record: reference implementation"), (264, 264, "H", ""),
        (265, 268, "R", "jupiter-sdk lib.rs + parity tests"),
    ],
    "docs/design-oracle.md": [
        (1, 3, "H", ""), (4, 5, "J", "oracle principle"), (6, 6, "R", "pyth.rs header"), (8, 10, "H", ""),
        (11, 17, "R", "feeds.rs table; fair.rs ignores Coinbase"), (18, 18, "J", "KRW venues unsuitable"),
        (20, 20, "H", ""), (21, 22, "R", "fair.rs"), (24, 24, "H", ""), (25, 28, "R", "fair.rs"),
        (29, 32, "J", "basis pitfalls"), (34, 34, "H", ""), (35, 43, "R", "fair.rs"), (45, 45, "H", ""),
        (46, 47, "R", "publish.rs"), (49, 49, "H", ""), (50, 59, "R", "eval.rs"), (61, 61, "H", ""),
        (62, 66, "J", "record: venue locations"), (68, 68, "H", ""), (69, 73, "R", "recorder.rs, feeds.rs"),
        (75, 75, "H", ""), (76, 81, "J", "record: endpoint probe"), (83, 83, "H", ""), (84, 84, "R", "main.rs CLI"),
        (86, 86, "H", ""), (87, 91, "R", "parse.rs"), (93, 95, "H", ""), (96, 103, "R", "FairParams defaults, fair.rs"),
        (105, 107, "R", "fair.rs comments + tests"), (108, 108, "J", "widen the quote on conf_bps (not built)"),
        (109, 110, "R", "fair.rs comments + tests"), (112, 112, "H", ""), (113, 119, "R", "eval.rs"),
        (121, 121, "H", ""), (122, 127, "J", "findings and their conclusions"), (129, 129, "H", ""), (130, 130, "R", "run.rs, publish.rs headers"),
        (132, 132, "H", ""), (133, 137, "R", "publish.rs docs + tests"), (138, 138, "R", "Hold::Halted doc comment (moved)"), (140, 140, "H", ""),
        (141, 142, "R", "pyth.rs"), (143, 143, "J", "record: Hermes 401"), (145, 145, "H", ""),
        (146, 147, "R", "run.rs, chain.rs"), (149, 149, "H", ""), (150, 154, "J", "record: localnet run"),
        (156, 156, "H", ""), (157, 170, "J", "record: devnet run"),
    ],
    "docs/eval/2026-10-05.md": [(1, 200, "J", "record: generated eval report (data not in repo)")],
    "crates/bot/CLAUDE.md": [
        (1, 1, "H", ""), (3, 10, "R", "module //! headers, main.rs CLI, parse tests"),
        (11, 11, "X", "anyhow is used across the lib"), (12, 12, "R", "main.rs"), (13, 15, "R", "module headers, CLI help"),
        (16, 16, "J", "SIGTERM for nohup jobs; devnet resume (partly R)"), (17, 17, "E", "policy.sh dependency check"),
        (18, 20, "R", "localnet.sh, main.rs, Cargo.toml (compiler)"),
    ],
    "web/CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "R", "README, engine.ts fallback"), (4, 4, "E", "make web-check"),
        (5, 5, "E", "contract.generated.ts + tsc"), (6, 6, "R", "engine.ts"), (7, 7, "E", "web_error_table_matches_the_program"),
        (8, 9, "R", "hooks/, e2e/demo.ts header, Makefile"), (10, 10, "J", "UI glossary"),
    ],
    "programs/propamm/CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "R", "Cargo.toml, lib.rs"), (5, 5, "R", "Makefile comment"),
        (6, 6, "R", "devnet-deploy.sh checks the keypair; anchor warns"), (7, 9, "R", "code comments, Cargo.toml, lib.rs attrs"),
        (10, 10, "J", "reuse pricing validation"), (11, 11, "R", "fast.rs, Makefile, policy.sh"),
    ],
    "programs/propamm-pinocchio/CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "R", "lib.rs header"), (5, 6, "R", "Makefile, deploy script"),
        (7, 7, "E", "differential tests in pinocchio.rs"), (8, 8, "E", "#![no_std], no-log test, undocumented_unsafe_blocks"),
    ],
    "crates/propamm-tests/CLAUDE.md": [
        (1, 1, "H", ""), (3, 8, "R", "test files, common/mod.rs, error messages"), (9, 9, "J", "LiteSVM warp_to_slot gotcha"),
    ],
    "crates/wasm/CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "R", "lib.rs header, Makefile"), (4, 4, "E", "make wasm CLI check, policy.sh pin"),
        (5, 7, "R", "lib.rs structure and regenerate test"), (8, 8, "J", "no quoting logic in the WASM crate"),
    ],
    "crates/pricing/CLAUDE.md": [
        (1, 1, "H", ""), (3, 5, "R", "lib.rs docs"), (6, 6, "E", "disallowed_methods, integer_division"),
        (7, 7, "R", "tests/layout.rs"), (8, 8, "R", "lib.rs #![deny]"), (9, 9, "J", "routing to design doc"),
    ],
    "crates/client/CLAUDE.md": [
        (1, 1, "H", ""), (3, 4, "R", "lib.rs header; policy.sh dependency check"), (5, 6, "R", "parity.rs, lib.rs"),
    ],
    "crates/jupiter-sdk/CLAUDE.md": [
        (1, 1, "H", ""), (3, 3, "R", "Cargo.toml + deny.toml comment"), (5, 9, "R", "lib.rs header, parity.rs, lib attrs"),
    ],
}


def text(commit: str, path: str) -> list[str]:
    out = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, text=True, check=True)
    return out.stdout.split("\n")


def main() -> None:
    commit = sys.argv[1] if len(sys.argv) > 1 else AUDITED
    rows, totals, per_file = [], defaultdict(int), {}
    for path, ranges in LABELS.items():
        lines = text(commit, path)
        cls_of = {}
        for a, b, cls, note in ranges:
            for n in range(a, min(b, len(lines)) + 1):
                cls_of.setdefault(n, (cls, note))
        counts = defaultdict(int)
        for n, line in enumerate(lines, 1):
            if not line.strip():
                continue
            if n not in cls_of:
                sys.exit(f"{path}:{n} unlabeled: {line[:60]}")
            cls, note = cls_of[n]
            size = len(line.encode()) + 1
            counts[cls] += size
            totals[cls] += size
            rows.append((path, n, cls, note, size))
        per_file[path] = counts
    out = Path(__file__).with_name("inventory.csv")
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["file", "line", "class", "source_or_mechanism", "bytes"])
        w.writerows(rows)
    print(f"{'file':40} {'bytes':>6} " + " ".join(f"{c:>6}" for c in "REXJH"))
    for path, c in per_file.items():
        print(f"{path:40} {sum(c.values()):6} " + " ".join(f"{c[k]:6}" for k in "REXJH"))
    total = sum(totals.values())
    print(f"{'TOTAL':40} {total:6} " + " ".join(f"{totals[k]:6}" for k in "REXJH"))
    counted = total - totals["H"]
    for k in "REXJ":
        print(f"  {k}: {totals[k] / counted:5.1%} of counted bytes")


if __name__ == "__main__":
    main()
