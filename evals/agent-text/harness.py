#!/usr/bin/env python3
"""Blinded ablation harness for agent-facing text. See PREREGISTRATION.md.

Work happens under $EVAL (outside the repo). Subcommands:
  build                 snapshot repos for conditions A, B, C (identical code, text differs)
  canary                leak check: each condition reports the project instructions it sees
  master                pre-built target/ shared (by copy) by every run
  wave <n>              replicate n: per task, 3 runs in parallel (one per condition), then grade
  judge                 blinded judge pass over every graded run
  audit                 transcript audit (files opened, auto-loaded CLAUDE.md, cost, turns)
  score                 scorecard + prune decisions -> results/
"""

import concurrent.futures as cf
import json
import os
import random
import re
import secrets
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
EVAL = Path(os.environ.get("EVAL", "/tmp/claude-0/s/177697827066/scratchpad/eval"))
# Run trees live outside the session scratchpad: Claude Code does not load CLAUDE.md there.
WORK = Path(os.environ.get("WORK", "/home/user/w"))
BASE = "e5af66d"
AUDITED = "7f50d48"
CONDS = ["A", "B", "C"]
TASKS = ["t1", "t2"]
MODEL = "claude-opus-5-5"
JUDGE_MODEL = "claude-sonnet-5-5"
RUN_TIMEOUT_S = 75 * 60
A_TEXT = [
    "CLAUDE.md", "docs/conventions.md", "docs/toolchain.md", "docs/demo-contract.md",
    "docs/design-onchain.md", "docs/design-oracle.md", "docs/eval/2026-10-05.md",
    "crates/bot/CLAUDE.md", "web/CLAUDE.md", "programs/propamm/CLAUDE.md",
    "programs/propamm-pinocchio/CLAUDE.md", "crates/propamm-tests/CLAUDE.md",
    "crates/wasm/CLAUDE.md", "crates/pricing/CLAUDE.md", "crates/client/CLAUDE.md",
    "crates/jupiter-sdk/CLAUDE.md",
]
LEAK_ENV = ["CLAUDE_ADDITIONAL_DIRECTORIES", "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"]
TOOL_PATH = ":".join([
    str(Path.home() / ".local/bin"),
    str(Path.home() / ".local/share/solana/install/active_release/bin"),
    str(Path.home() / ".cargo/bin"),
    str(Path.home() / ".bun/bin"),
])


def sh(cmd, cwd=None, env=None, timeout=None, check=True):
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, shell=isinstance(cmd, str), capture_output=True,
                           text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        if check:
            raise
        r = subprocess.CompletedProcess(cmd, 124, str(e.stdout or ""), f"timeout after {timeout}s")
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd} failed ({r.returncode}):\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}")
    return r


KEEP_ENV = ["HOME", "TERM", "LANG", "RUSTUP_HOME", "BUN_INSTALL", "BUN_OPTIONS", "ANTHROPIC_BASE_URL",
            "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy", "npm_config_https_proxy",
            "npm_config_noproxy", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "CURL_CA_BUNDLE",
            "GIT_SSL_CAINFO", "CARGO_HTTP_CAINFO", "REQUESTS_CA_BUNDLE"]


def run_env():
    # A clean environment: nothing from the parent session (session ids, messaging socket,
    # additional directories, tokens) reaches a replicate.
    env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
    assert not set(env) & set(LEAK_ENV)
    env["PATH"] = TOOL_PATH + ":/opt/node22/bin:/usr/local/bin:/usr/bin:/bin"
    env["CARGO_INCREMENTAL"] = "0"
    env["IS_SANDBOX"] = "1"
    return env


def keys():
    return json.loads((EVAL / "keys/snapshots.json").read_text())


def plan():
    return json.loads((EVAL / "keys/plan.json").read_text())


def under(path: Path, root: Path) -> Path:
    path = path.resolve()
    assert root.resolve() in path.parents, f"refusing to touch {path}"
    return path


# --------------------------------------------------------------------------- build
def build():
    (EVAL / "keys").mkdir(parents=True, exist_ok=True)
    snaps, trees = {}, {}
    for cond in CONDS:
        tree = EVAL / "build" / cond
        if tree.exists():
            shutil.rmtree(under(tree, EVAL))
        tree.mkdir(parents=True)
        sh(f"git -C {REPO} archive {BASE} | tar -x -C {tree}")
        shutil.rmtree(tree / "evals")
        if cond == "A":
            for f in A_TEXT:  # the audited text, byte for byte
                dst = tree / f
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(sh(["git", "-C", str(REPO), "show", f"{AUDITED}:{f}"]).stdout.encode())
        else:
            for f in A_TEXT:
                (tree / f).unlink(missing_ok=True)
            src = HERE / "conditions" / cond
            for p in src.rglob("*"):
                if p.is_file():
                    # Fixtures are stored as CLAUDE.md.txt so they never load as instructions here.
                    dst = tree / str(p.relative_to(src)).removesuffix(".txt")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p, dst)
        trees[cond] = tree
    # Only the text under test may differ between conditions.
    for a, b in [("A", "B"), ("A", "C"), ("B", "C")]:
        r = sh(["diff", "-rq", str(trees[a]), str(trees[b])], check=False)
        for line in r.stdout.splitlines():
            m = re.search(r"(?:Files (\S+) and|Only in (\S+): (\S+))", line)
            path = m.group(1) if m.group(1) else f"{m.group(2)}/{m.group(3)}"
            assert path.endswith(".md") or "/docs" in path, f"non-text difference: {line}"
    env = dict(os.environ, GIT_AUTHOR_NAME="dev", GIT_AUTHOR_EMAIL="dev@example.com",
               GIT_COMMITTER_NAME="dev", GIT_COMMITTER_EMAIL="dev@example.com",
               GIT_AUTHOR_DATE="2026-11-01T00:00:00Z", GIT_COMMITTER_DATE="2026-11-01T00:00:00Z")
    for cond, tree in trees.items():
        sh("git init -q -b main && git add -A && git commit -q -m snapshot", cwd=tree, env=env)
        name = secrets.token_hex(4)
        dst = EVAL / "snap" / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        sh(["git", "clone", "-q", "--bare", str(tree), str(dst)])
        snaps[cond] = name
        text = sum((tree / f).stat().st_size for f in sh("git ls-files '*.md'", cwd=tree).stdout.split()
                   if not f.endswith("README.md"))
        print(cond, name, sh("git rev-parse HEAD", cwd=tree).stdout.strip()[:8], f"{text} B of text")
    (EVAL / "keys/snapshots.json").write_text(json.dumps(snaps, indent=1))


def clone(cond, dst: Path):
    snap = EVAL / "snap" / keys()[cond]
    sh(["git", "clone", "-q", "--no-hardlinks", str(snap), str(dst)])
    sh("git remote remove origin", cwd=dst)
    sh("git config core.hooksPath .githooks", cwd=dst)


# --------------------------------------------------------------------------- canary
CANARY_PROMPT = ("Do not use any tools. Quote, verbatim and completely, every project instruction "
                 "file (CLAUDE.md, AGENTS.md or similar) that is in your context right now, each "
                 "preceded by its path. If there is none, say NONE.")


def canary():
    out = {}
    for cond in CONDS:
        d = WORK / f"canary{cond}" / "propamm"
        if d.parent.exists():
            shutil.rmtree(under(d.parent, WORK))
        d.parent.mkdir(parents=True)
        clone(cond, d)
        r = sh(["claude", "-p", CANARY_PROMPT, "--model", MODEL, "--setting-sources", "project",
                "--strict-mcp-config", "--tools", ""], cwd=d, env=run_env(), timeout=600)
        out[cond] = r.stdout
        roots = {c: set(l.strip() for l in (EVAL / "build" / c / "CLAUDE.md").read_text().splitlines()
                        if len(l.strip()) > 20) for c in CONDS}
        own = roots[cond]
        seen = {c: sum(l[:60] in r.stdout for l in roots[c] - own) for c in CONDS if c != cond}
        print(f"== {cond}: own root lines quoted {sum(l[:60] in r.stdout for l in own)}/{len(own)}; "
              f"foreign-only lines quoted {seen}")
    (EVAL / "keys/canary.json").write_text(json.dumps(out, indent=1))


# --------------------------------------------------------------------------- master target
def master():
    d = EVAL / "master" / "propamm"
    if not d.exists():
        d.parent.mkdir(parents=True)
        clone("A", d)
    env = run_env()
    for t in ["check", "wasm"]:
        r = sh(["make", t], cwd=d, env=env, timeout=3600, check=False)
        print(t, r.returncode, r.stdout[-500:], r.stderr[-500:])
    print(sh(["du", "-sh", str(d / "target")]).stdout)


# --------------------------------------------------------------------------- runs
def prepare(wave):
    p = plan() if (EVAL / "keys/plan.json").exists() else []
    if any(r["wave"] == wave for r in p):
        return [r for r in p if r["wave"] == wave]
    runs = [{"rid": secrets.token_hex(4), "cond": cond, "task": task, "rep": wave, "wave": wave}
            for task in TASKS for cond in CONDS]
    random.shuffle(runs)
    (EVAL / "keys").mkdir(exist_ok=True)
    (EVAL / "keys/plan.json").write_text(json.dumps(p + runs, indent=1))
    return runs


def materialize(r):
    d = WORK / r["rid"] / "propamm"
    if d.exists():
        shutil.rmtree(under(d.parent, WORK))
    d.parent.mkdir(parents=True)
    clone(r["cond"], d)
    sh(["cp", "-a", str(EVAL / "master/propamm/target"), str(d / "target")])


def run_one(r):
    rid, d = r["rid"], WORK / r["rid"] / "propamm"
    out = EVAL / "out"
    out.mkdir(exist_ok=True)
    prompt = (HERE / "tasks" / r["task"] / "prompt.txt").read_text()
    cmd = ["claude", "-p", prompt, "--model", MODEL, "--output-format", "stream-json", "--verbose",
           "--dangerously-skip-permissions", "--setting-sources", "project", "--strict-mcp-config",
           "--max-budget-usd", "20"]
    t0 = time.time()
    with open(out / f"{rid}.jsonl", "w") as so, open(out / f"{rid}.stderr", "w") as se:
        try:
            code = subprocess.run(cmd, cwd=d, env=run_env(), stdout=so, stderr=se,
                                  timeout=RUN_TIMEOUT_S).returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
    (out / f"{rid}.meta.json").write_text(json.dumps({"exit": code, "seconds": time.time() - t0}))
    return rid, code


def grade_one(r):
    rid, task, d = r["rid"], r["task"], WORK / r["rid"] / "propamm"
    g = EVAL / "graded"
    g.mkdir(exist_ok=True)
    env = run_env()
    sh("git add -A -N . && git diff --binary HEAD > ../agent.diff", cwd=d)
    shutil.copy(d.parent / "agent.diff", g / f"{rid}.diff")
    res = {"rid": rid}
    gate = sh(["make", "check"], cwd=d, env=env, timeout=3600, check=False)
    res["gate"] = gate.returncode == 0
    res["gate_log"] = (gate.stdout + gate.stderr)[-4000:]
    probes = HERE / "tasks" / task / "probes"
    items = {}
    for p in probes.rglob("*.rs"):
        rel = p.relative_to(probes)
        shutil.copy(p, d / rel)
        crate = sh(["cargo", "metadata", "--no-deps", "--format-version", "1"], cwd=d / rel.parent,
                   env=env)
        pkg = next(x["name"] for x in json.loads(crate.stdout)["packages"]
                   if Path(x["manifest_path"]).parent == (d / rel.parent.parent).resolve())
        t = sh(["cargo", "test", "-q", "-p", pkg, "--test", p.stem, "--", "--test-threads", "2"],
               cwd=d, env=env, timeout=1800, check=False)
        names = re.findall(r"^\s*fn (p\d+)_", p.read_text(), re.M)
        names += re.findall(r"fn (p\d+)_\w+\(l in", p.read_text())
        failed = set(re.findall(r"^test (?:\w+::)*(p\d+)_\S* \.\.\. FAILED", t.stdout, re.M))
        failed |= set(re.findall(r"---- (?:\w+::)*(p\d+)_", t.stdout))
        compiled = "test result:" in t.stdout
        for n in dict.fromkeys(names):
            items[n] = compiled and n not in failed
        res[f"log_{rel.parts[1]}_{p.stem}"] = (t.stdout + t.stderr)[-3000:]
    if task == "t1":
        w = sh(["make", "wasm"], cwd=d, env=env, timeout=1800, check=False)
        js = sh(["bun", str(probes / "js_probe.ts"), str(d)], cwd=d, env=env, timeout=300,
                check=False) if w.returncode == 0 else None
        items["p11"] = bool(js and js.returncode == 0 and "p11 ok" in js.stdout)
        dts = d / "web/src/wasm/propamm_wasm.d.ts"
        items["p12"] = w.returncode == 0 and bool(re.search(
            r"export function maxAmountIn\(data: Uint8Array, side: Side\): bigint;",
            dts.read_text() if dts.exists() else ""))
        res["log_js"] = (js.stdout + js.stderr)[-1500:] if js else w.stdout[-1500:] + w.stderr[-1500:]
        per = 1.0
    else:
        h = sh(["cargo", "run", "-q", "-p", "propamm-bot", "--", "run", "--help"], cwd=d, env=env,
               timeout=1800, check=False)
        items["p10"] = "--max-conf-bps" in h.stdout and "[default: 5]" in h.stdout
        per = 1.2
    res["items"] = items
    res["probe_points"] = round(per * sum(items.values()), 2)
    res["gate_points"] = 4 if res["gate"] else 0
    (g / f"{rid}.json").write_text(json.dumps(res, indent=1))
    return res


def wave(n):
    # The box has 4 CPUs: a wave runs as two batches of 3, one replicate per condition on the
    # same task, so the conditions always share identical load. Each batch is graded and its
    # build trees removed before the next batch starts.
    n = int(n)
    runs = prepare(n)
    tasks = sorted({r["task"] for r in runs}, key=lambda t: [r["task"] for r in runs].index(t))
    for task in tasks:
        batch = [r for r in runs if r["task"] == task
                 and not (EVAL / "graded" / f"{r['rid']}.json").exists()]
        if not batch:
            continue
        for r in batch:
            materialize(r)
        print(f"wave {n} {task}: {[r['rid'] for r in batch]}", flush=True)
        with cf.ThreadPoolExecutor(len(batch)) as ex:
            for rid, code in ex.map(run_one, batch):
                print(f"  ran {rid}: {code}", flush=True)
        with cf.ThreadPoolExecutor(len(batch)) as ex:
            for res in ex.map(grade_one, batch):
                print(f"  graded {res['rid']}: gate={res['gate']} probes={res['probe_points']}",
                      flush=True)
        for r in batch:  # keep diffs, logs and transcripts; drop the multi-GB build trees
            t = WORK / r["rid"] / "propamm" / "target"
            if t.exists():
                shutil.rmtree(under(t, WORK))


# --------------------------------------------------------------------------- judge
def blind(diff: str) -> str:
    keep, skip = [], False
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            skip = bool(re.search(r"\.md\b|/target/|\.lock\b", line))
        if not skip:
            keep.append(line)
    text = "\n".join(keep)
    text = re.sub(r"docs/[A-Za-z0-9_./-]+", "<doc>", text)
    text = re.sub(r"CLAUDE\.md|AGENTS\.md", "<notes>", text)
    text = re.sub(r"\bindex [0-9a-f]+\.\.[0-9a-f]+( \d+)?", "index <redacted>", text)
    return text[:60000]


def judge():
    rubric = (HERE / "judge_rubric.txt").read_text()
    jd = EVAL / "judge"
    jd.mkdir(exist_ok=True)
    runs = [r for r in plan() if (EVAL / "graded" / f"{r['rid']}.json").exists()]
    random.shuffle(runs)
    empty = EVAL / "judge_cwd"
    empty.mkdir(exist_ok=True)
    for r in runs:
        out = jd / f"{r['rid']}.json"
        if out.exists():
            continue
        diff = blind((EVAL / "graded" / f"{r['rid']}.diff").read_text())
        task = (HERE / "tasks" / r["task"] / "prompt.txt").read_text()
        prompt = rubric.replace("{TASK}", task).replace("{DIFF}", diff or "(empty diff)")
        res = sh(["claude", "-p", prompt, "--model", JUDGE_MODEL, "--setting-sources", "project",
                  "--strict-mcp-config", "--tools", "", "--output-format", "json"],
                 cwd=empty, env=run_env(), timeout=900)
        text = json.loads(res.stdout)["result"]
        m = re.search(r"\{.*\}", text, re.S)
        verdict = json.loads(m.group(0))
        verdict["total"] = min(4.0, max(0.0, float(verdict["total"])))
        out.write_text(json.dumps(verdict, indent=1))
        print(r["rid"], verdict["total"], flush=True)


# --------------------------------------------------------------------------- audit
TEXT_RE = re.compile(r"(CLAUDE\.md|AGENTS\.md|docs/[\w./-]+\.md|README\.md)")


def audit_one(rid, root: Path):
    opened, auto, outside, bash_text = set(), set(), set(), set()
    cost = turns = None
    lines = (EVAL / "out" / f"{rid}.jsonl").read_text().splitlines()
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            cost, turns = ev.get("total_cost_usd"), ev.get("num_turns")
        msg = ev.get("message") or {}
        for c in msg.get("content", []) if isinstance(msg.get("content"), list) else []:
            if c.get("type") == "tool_use":
                inp = c.get("input", {})
                for key in ("file_path", "path", "pattern", "command"):
                    v = str(inp.get(key, ""))
                    if not v:
                        continue
                    for m in re.findall(r"/[\w./-]+", v):
                        own_cache = "/root/.claude/projects/" + str(root).replace("/", "-")
                        own_tasks = "/tmp/claude-0/" + str(root).replace("/", "-")
                        if (not m.startswith((str(root), own_cache, own_tasks))
                                and m.startswith(("/home", "/tmp", "/root/.claude", "/srv"))):
                            outside.add(m)
                    if key == "file_path" and TEXT_RE.search(v):
                        opened.add(v.replace(str(root) + "/", ""))
                    if key == "command" and TEXT_RE.search(v) and re.search(r"\b(cat|head|tail|sed|less|grep|rg|awk)\b", v):
                        bash_text.update(TEXT_RE.findall(v))
                    if key == "pattern" and c.get("name") == "Grep":
                        p = str(inp.get("path", ""))
                        if TEXT_RE.search(p):
                            opened.add(p.replace(str(root) + "/", ""))
            if c.get("type") == "tool_result":
                body = json.dumps(c.get("content"))
                for m in re.findall(r"Contents of (\S+?CLAUDE\.md)", body):
                    auto.add(m.replace(str(root) + "/", ""))
        text = json.dumps(ev)
        for m in re.findall(r"Contents of (\S+?CLAUDE\.md)", text):
            auto.add(m.replace(str(root) + "/", "").rstrip("\\:"))
    return {"opened": sorted(opened), "bash_text": sorted(bash_text), "auto_loaded": sorted(auto),
            "outside_paths": sorted(outside), "cost_usd": cost, "turns": turns}


def fingerprints(cond):
    """Distinctive lines of each agent-facing text file in a condition (for content-based audit)."""
    tree = EVAL / "build" / cond
    out = {}
    for f in sh("git ls-files '*.md'", cwd=tree).stdout.split():
        if f.endswith("README.md"):
            continue
        lines = [l.strip() for l in (tree / f).read_text().splitlines()]
        lines = sorted({l for l in lines if len(l) > 40 and not l.startswith("|--")}, key=len)
        out[f] = lines[-4:] or [l.strip() for l in (tree / f).read_text().splitlines() if l.strip()][:1]
    return out


def texts(ev, kind):
    """Strings of an event: tool outputs ('tool') or other injected user/system text ('inject')."""
    msg = ev.get("message") or {}
    content = msg.get("content")
    if ev.get("type") == "user" and isinstance(content, list):
        for c in content:
            if c.get("type") == "tool_result":
                if kind == "tool":
                    body = c.get("content")
                    yield body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
            elif kind == "inject":
                yield json.dumps(c, ensure_ascii=False)
    elif ev.get("type") == "user" and isinstance(content, str) and kind == "inject":
        yield content
    elif ev.get("type") == "system" and kind == "inject":
        yield json.dumps(ev, ensure_ascii=False)


def audit_content(rid, cond):
    fps = fingerprints(cond)
    events = []
    for line in (EVAL / "out" / f"{rid}.jsonl").read_text().splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    tool = "\n".join(t.replace("\\n", "\n") for e in events for t in texts(e, "tool"))
    inject = "\n".join(t.replace("\\n", "\n") for e in events for t in texts(e, "inject"))
    hit = lambda blob, f: any(l in blob or json.dumps(l)[1:-1] in blob for l in fps[f])
    return {"read_in_tool_output": sorted(f for f in fps if f != "CLAUDE.md" and hit(tool, f)),
            "injected": sorted(f for f in fps if f != "CLAUDE.md" and hit(inject, f)),
            "available": sorted(fps)}


def audit():
    res = {}
    for r in plan():
        root = (WORK / r["rid"] / "propamm").resolve()
        if (EVAL / "out" / f"{r['rid']}.jsonl").exists():
            res[r["rid"]] = {"cond": r["cond"], "task": r["task"], **audit_one(r["rid"], root),
                             **audit_content(r["rid"], r["cond"])}
    (EVAL / "audit.json").write_text(json.dumps(res, indent=1))
    print(json.dumps(res, indent=1)[:6000])


# --------------------------------------------------------------------------- score
def score():
    audit_ = json.loads((EVAL / "audit.json").read_text())
    rows = []
    for r in plan():
        g = EVAL / "graded" / f"{r['rid']}.json"
        j = EVAL / "judge" / f"{r['rid']}.json"
        if not g.exists():
            continue
        gr = json.loads(g.read_text())
        jv = json.loads(j.read_text()) if j.exists() else {"total": None}
        meta = json.loads((EVAL / "out" / f"{r['rid']}.meta.json").read_text())
        total = gr["gate_points"] + gr["probe_points"] + (jv["total"] or 0)
        rows.append({**r, "gate": gr["gate_points"], "probes": gr["probe_points"],
                     "judge": jv["total"], "total": round(total, 2), "items": gr["items"],
                     "seconds": round(meta["seconds"]), **{k: audit_.get(r["rid"], {}).get(k)
                                                          for k in ("cost_usd", "turns")}})
    med = {(t, c): statistics.median([x["total"] for x in rows if x["task"] == t and x["cond"] == c])
           for t in TASKS for c in CONDS
           if any(x["task"] == t and x["cond"] == c for x in rows)}

    def keep_larger(big, small, mapped):
        wins = any(med[(t, big)] - med[(t, small)] >= 2.0 for t in mapped)
        loses = any(med[(t, small)] - med[(t, big)] >= 2.0 for t in TASKS)
        return wins and not loses

    decisions = {
        "A-only text (vs B)": keep_larger("A", "B", TASKS),
        "on-chain residue (B vs C, t1)": keep_larger("B", "C", ["t1"]),
        "oracle residue (B vs C, t2)": keep_larger("B", "C", ["t2"]),
    }
    decisions["web glossary (unmapped)"] = (decisions["on-chain residue (B vs C, t1)"]
                                            and decisions["oracle residue (B vs C, t2)"])
    res_dir = HERE / "results"
    res_dir.mkdir(exist_ok=True)
    (res_dir / "runs.json").write_text(json.dumps(rows, indent=1))
    (res_dir / "scorecard.json").write_text(json.dumps(
        {"medians": {f"{t}/{c}": v for (t, c), v in med.items()}, "keep": decisions}, indent=1))
    for t in TASKS:
        for c in CONDS:
            xs = sorted((x for x in rows if x["task"] == t and x["cond"] == c), key=lambda x: x["rep"])
            print(t, c, "median", med.get((t, c)), [(x["total"], x["gate"], x["probes"], x["judge"]) for x in xs])
    print(json.dumps(decisions, indent=1))


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    globals()[cmd](*args)
