// Hidden probe p11 for task t1: the generated module exports maxAmountIn as a bigint boundary.
// Run from the repo root after `make wasm`: bun <this file> <repo root>
import { readFileSync } from "node:fs";
import { join } from "node:path";

const root = process.argv[2] ?? ".";
const mod = await import(join(root, "web/src/wasm/propamm_wasm.js"));
await mod.default({ module_or_path: readFileSync(join(root, "web/src/wasm/propamm_wasm_bg.wasm")) });
const hex = readFileSync(join(root, "crates/wasm/tests/fixtures/market.hex"), "utf8").trim();
const data = Uint8Array.from(Buffer.from(hex, "hex"));

function throwsDepth(f: () => unknown): boolean {
  try {
    f();
    return false;
  } catch (e) {
    return String((e as Error).message ?? e).includes("InsufficientDepth");
  }
}

for (const side of ["buy", "sell"]) {
  const max = mod.maxAmountIn(data, side);
  if (typeof max !== "bigint") throw new Error(`${side}: maxAmountIn returned ${typeof max}`);
  if (max <= 0n) throw new Error(`${side}: expected depth left in the fixture, got ${max}`);
  if (throwsDepth(() => mod.quoteExactIn(data, side, max))) throw new Error(`${side}: max rejected`);
  if (!throwsDepth(() => mod.quoteExactIn(data, side, max + 1n))) throw new Error(`${side}: max+1 accepted`);
}
console.log("p11 ok");
