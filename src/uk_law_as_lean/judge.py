"""Independent Claude Sonnet review judge (uk-law-as-lean).

Runs the local ``claude-agent`` provider through ``opencode run`` with the
``statute-judge`` agent (``~/.config/opencode/agents/statute-judge.md``,
every tool denied). Isolation guarantees:

- fresh archived session per call (no leakage of prior verdicts);
- neutral scratch cwd outside the repo (no project instructions);
- the judge sees only the user message built here, plus OpenCode's own
  harness boilerplate (no repo content, no tools: probe-verified 2026-12-08).

Uses Alec's Claude Max plan via the claude-agent provider: $0 API cost,
not the DeepSeek Console key (which is forbidden for judging).

Modes:
  rules  - judge a fixed-seed sample of extracted rules (batches of 10)
           -> data/judge_rules.jsonl  (run after the stage-3 full run)
  flags  - second reading of stage-4 flags, one flag per call
           -> data/judge_flags.jsonl  (run after stage 5; schema finalised there)
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
OUT_DIR = REPO_ROOT / "out"
CACHE_DIR = REPO_ROOT / "cache" / "judge"

JUDGE_AGENT = "statute-judge"
JUDGE_MODEL = "claude-agent/claude-sonnet-5"
CALL_TIMEOUT = 300          # seconds per opencode run
MAX_CALL_ATTEMPTS = 3       # transport-level attempts (backoff between)
BATCH_SIZE = 10             # rules per extraction call
SAMPLE_SEED = 20261208      # fixed seed, shared with out/sample.csv
SAMPLE_N = 200

VERDICTS = {"correct", "wrong", "unsure"}
FIELDS = ("type", "span", "value_unit", "defined_terms")


# --------------------------------------------------------------------------
# plumbing
# --------------------------------------------------------------------------

def _opencode_bin() -> str:
    exe = shutil.which("opencode")
    if exe:
        return exe
    matches = sorted(glob.glob(
        str(Path.home() / ".local/share/mise/installs/opencode/*/node_modules/.bin/opencode")))
    if matches:
        return matches[-1]
    raise SystemExit("[judge] opencode binary not found on PATH")


def _cache_path(prompt: str) -> Path:
    h = hashlib.sha256(f"{JUDGE_AGENT}|{JUDGE_MODEL}|{prompt}".encode()).hexdigest()
    return CACHE_DIR / f"{h}.json"


def _cache_get(prompt: str) -> dict | None:
    f = _cache_path(prompt)
    if not f.exists():
        return None
    try:
        return json.loads(f.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _cache_put(prompt: str, text: str, tokens: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = _cache_path(prompt)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "hash": f.name,
        "ts": datetime.now(timezone.utc).isoformat(),
        "agent": JUDGE_AGENT,
        "model": JUDGE_MODEL,
        "text": text,
        "tokens": tokens,
    }))
    tmp.replace(f)


def _run_once(prompt: str) -> tuple[str | None, dict, str | None]:
    """One judge call. Returns (reply_text, tokens, error)."""
    binpath = _opencode_bin()
    scratch = Path(tempfile.mkdtemp(prefix="judge-scratch-"))
    cmd = [binpath, "run", "--agent", JUDGE_AGENT, "--model", JUDGE_MODEL,
           "--format", "json", "--archived", "--title", "statute-judge"]
    try:
        proc = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True,
            timeout=CALL_TIMEOUT, cwd=scratch,
            env={"PATH": str(Path(binpath).parent) + ":/usr/bin:/bin",
                 "HOME": str(Path.home()), "TMPDIR": tempfile.gettempdir()})
    except subprocess.TimeoutExpired:
        return None, {}, f"timeout after {CALL_TIMEOUT}s"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)

    texts: list[str] = []
    tokens: dict = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        part = ev.get("part") or {}
        if ev.get("type") == "text" and part.get("text"):
            texts.append(part["text"])
        elif ev.get("type") == "step_finish" and part.get("tokens"):
            tokens = part["tokens"]
    if proc.returncode != 0:
        err = (proc.stderr or "").strip()[-400:] or f"exit {proc.returncode}"
        return None, tokens, err
    if not texts:
        return None, tokens, "no text part in output"
    return "\n".join(texts).strip(), tokens, None


def _call_with_retries(prompt: str) -> tuple[str | None, dict, str | None]:
    """Transport-level retries with backoff; returns last failure info."""
    last_err: str | None = None
    tokens: dict = {}
    for attempt in range(1, MAX_CALL_ATTEMPTS + 1):
        text, tokens, err = _run_once(prompt)
        if err is None:
            return text, tokens, None
        last_err = err
        if attempt < MAX_CALL_ATTEMPTS:
            wait = 10 * attempt
            print(f"[judge] call failed (attempt {attempt}/{MAX_CALL_ATTEMPTS}): "
                  f"{err}; retrying in {wait}s", flush=True)
            time.sleep(wait)
    return None, tokens, last_err


def _parse_reply(text: str, expected_ids: list[str]) -> dict | None:
    """Parse a judge reply into {rule_id: {verdicts..., reason}} or None."""
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.lower().startswith("json"):
            body = body[4:]
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(body[start:end + 1])
    except json.JSONDecodeError:
        return None
    rules = obj.get("rules")
    if not isinstance(rules, list):
        return None
    out: dict[str, dict] = {}
    for entry in rules:
        if not isinstance(entry, dict):
            return None
        rid = entry.get("rule_id")
        if rid not in expected_ids or rid in out:
            return None
        verdicts = {}
        ok = True
        for field in FIELDS:
            v = entry.get(field)
            if v not in VERDICTS:
                ok = False
                break
            verdicts[field] = v
        if not ok:
            return None
        reason = entry.get("reason")
        if not isinstance(reason, str):
            return None
        out[rid] = {"verdicts": verdicts, "reason": reason}
    if set(out) != set(expected_ids):
        return None
    return out


# --------------------------------------------------------------------------
# sampling (shared with out/sample.csv)
# --------------------------------------------------------------------------

def load_rule_records() -> list[dict]:
    recs = []
    with open(DATA_DIR / "rules.jsonl") as f:
        for line in f:
            line = line.strip()
            if line:
                recs.append(json.loads(line))
    return recs


def sample_rules(n: int = SAMPLE_N, seed: int = SAMPLE_SEED) -> list[tuple[dict, int, dict]]:
    """Deterministic sample of (record, rule_index, rule) tuples."""
    flat: list[tuple[str, int, dict, dict]] = []
    for rec in load_rule_records():
        if rec.get("error"):
            continue
        for i, rule in enumerate(rec.get("rules") or []):
            flat.append((rec["key"], i, rule, rec))
    flat.sort(key=lambda t: (t[0], t[1]))
    rng = random.Random(seed)
    picked = rng.sample(flat, min(n, len(flat)))
    picked.sort(key=lambda t: (t[0], t[1]))
    return [(rec, i, rule) for _, i, rule, rec in picked]


def write_sample_csv(samples: list[tuple[dict, int, dict]]) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / "sample.csv"
    tmp = path.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rule_id", "document", "key", "kind", "number", "heading",
                    "text", "type", "subject", "char_start", "char_end", "span",
                    "value", "unit", "defined_terms", "snapped"])
        for rec, i, rule in samples:
            w.writerow([
                f"{rec['key']}#{i}", rec["document"], rec["key"], rec["kind"],
                rec.get("number"), rec.get("heading"), rec["text"],
                rule["type"], rule["subject"], rule["char_start"], rule["char_end"],
                rec["text"][rule["char_start"]:rule["char_end"]],
                rule.get("value"), rule.get("unit"),
                "; ".join(rule.get("defined_terms") or []),
                bool(rule.get("snapped")),
            ])
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------
# extraction judging
# --------------------------------------------------------------------------

RULE_SCHEMA_PROMPT = """\
You are reviewing machine-extracted logical rules from UK social security \
legislation. You are given provisions (exact text) and, under each, rules \
that an automated system extracted from that text.

Judge each rule on four fields:
- "type": is the rule classified with the correct type? Allowed types: \
"eligibility" (who qualifies or is excluded), "amount" (a payment, rate, \
limit or reduction), "deadline" (a time limit or duration), "condition" \
(a prerequisite or requirement), "definition" (a term the provision \
defines), "procedure" (how something must be done, by whom), "other".
- "span": do the character offsets (0-based Python character counts, \
end exclusive) bracket exactly the words of the provision text that \
support the rule? Judge the quoted span text against the provision text.
- "value_unit": are "value" and "unit" exactly what the text states, if \
the rule states one? null is correct when the rule states no value.
- "defined_terms": is the list of defined terms correct (usually empty)?

Reply with ONLY a JSON object of the form:
{"rules": [{"rule_id": "<the id>", "type": "correct"|"wrong"|"unsure", \
"span": "correct"|"wrong"|"unsure", "value_unit": "correct"|"wrong"|"unsure", \
"defined_terms": "correct"|"wrong"|"unsure", "reason": "<one sentence>"}]}

One entry per rule, each with its exact rule_id. "reason" explains any \
wrong or unsure verdict; use an empty string when all four are correct. \
No prose, no markdown, nothing outside the JSON object.\
"""


def _batch_prompt(group: list[tuple[dict, int, dict]]) -> str:
    """group: rules sharing provisions, already ordered; text emitted once."""
    parts = [RULE_SCHEMA_PROMPT, "", "Rules to review:"]
    current_key = None
    for rec, i, rule in group:
        if rec["key"] != current_key:
            current_key = rec["key"]
            parts.append(
                f"\n=== provision {rec['key']} (kind {rec['kind']}, "
                f"heading {json.dumps(rec.get('heading') or '')}) ===\n"
                "Text (offsets counted in this exact string):\n<<<\n"
                f"{rec['text']}\n>>>")
        span = rec["text"][rule["char_start"]:rule["char_end"]]
        parts.append(
            f"\n--- rule_id: {rec['key']}#{i}\n"
            f"type: {rule['type']}\n"
            f"subject: {json.dumps(rule['subject'])}\n"
            f"span: chars {rule['char_start']}-{rule['char_end']} "
            f"(snapped: {'yes' if rule.get('snapped') else 'no'}) -> "
            f"{json.dumps(span)}\n"
            f"value: {json.dumps(rule.get('value'))}\n"
            f"unit: {json.dumps(rule.get('unit'))}\n"
            f"defined_terms: {json.dumps(rule.get('defined_terms') or [])}")
    return "\n".join(parts)


def _judge_batch(group: list[tuple[dict, int, dict]]) -> tuple[list[dict], dict]:
    """Judge one batch. Returns (output records, stats)."""
    ids = [f"{rec['key']}#{i}" for rec, i, _ in group]
    prompt = _batch_prompt(group)
    stats = {"calls": 0, "cache_hits": 0, "tokens": {"input": 0, "output": 0}}

    cached = _cache_get(prompt)
    if cached is not None:
        text, tokens = cached["text"], cached.get("tokens") or {}
        stats["cache_hits"] = 1
    else:
        text, tokens, err = _call_with_retries(prompt)
        stats["calls"] = 1
        if err is not None:
            recs = [_error_record(rec, i, f"call failed: {err}")
                    for rec, i, _ in group]
            return recs, stats
        _cache_put(prompt, text, tokens)

    stats["tokens"]["input"] += tokens.get("input", 0)
    stats["tokens"]["output"] += tokens.get("output", 0)

    parsed = _parse_reply(text, ids)
    if parsed is None:
        # spec: retry malformed once, then record judge_error
        text2, tokens2, err2 = _call_with_retries(prompt)
        stats["calls"] += 1
        if err2 is None:
            _cache_put(prompt, text2, tokens2)
            stats["tokens"]["input"] += tokens2.get("input", 0)
            stats["tokens"]["output"] += tokens2.get("output", 0)
            parsed = _parse_reply(text2, ids)
    if parsed is None:
        recs = [_error_record(rec, i, "malformed judge reply (retried once)")
                for rec, i, _ in group]
        return recs, stats

    recs = []
    for rec, i, _ in group:
        rid = f"{rec['key']}#{i}"
        recs.append({
            "rule_id": rid,
            "key": rec["key"],
            "document": rec["document"],
            "index": i,
            "verdicts": parsed[rid]["verdicts"],
            "reason": parsed[rid]["reason"],
            "judge_error": None,
            "cached": cached is not None,
        })
    return recs, stats


def _error_record(rec: dict, i: int, err: str) -> dict:
    return {
        "rule_id": f"{rec['key']}#{i}",
        "key": rec["key"],
        "document": rec["document"],
        "index": i,
        "verdicts": {f: None for f in FIELDS},
        "reason": "",
        "judge_error": err,
        "cached": False,
    }


def run_rules(n: int = SAMPLE_N, workers: int = 2, write_csv: bool = False) -> int:
    samples = sample_rules(n)
    if len(samples) < n:
        print(f"[judge] WARNING: only {len(samples)} rules available "
              f"(requested {n}); is the stage-3 full run finished?", flush=True)
    if write_csv:
        path = write_sample_csv(samples)
        print(f"[judge] sample csv written to {path} ({len(samples)} rules)",
              flush=True)

    batches = [samples[i:i + BATCH_SIZE] for i in range(0, len(samples), BATCH_SIZE)]
    print(f"[judge] {len(samples)} rules in {len(batches)} batches "
          f"(model {JUDGE_MODEL}, agent {JUDGE_AGENT}, <= {workers} concurrent)",
          flush=True)

    results: list[dict] = []
    totals = {"calls": 0, "cache_hits": 0, "in": 0, "out": 0}
    with ThreadPoolExecutor(max_workers=min(workers, 2)) as ex:
        futures = [ex.submit(_judge_batch, b) for b in batches]
        for done, fut in enumerate(futures, 1):
            recs, stats = fut.result()
            results.extend(recs)
            totals["calls"] += stats["calls"]
            totals["cache_hits"] += stats["cache_hits"]
            totals["in"] += stats["tokens"]["input"]
            totals["out"] += stats["tokens"]["output"]
            errs = sum(1 for r in recs if r["judge_error"])
            print(f"[judge] batch {done}/{len(batches)} done "
                  f"({len(recs)} rules, {errs} errors, "
                  f"{totals['calls']} calls, {totals['cache_hits']} cached)",
                  flush=True)

    results.sort(key=lambda r: r["rule_id"])
    out_path = DATA_DIR / "judge_rules.jsonl"
    tmp = out_path.with_suffix(".jsonl.tmp")
    with open(tmp, "w") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(out_path)

    n_err = sum(1 for r in results if r["judge_error"])
    print(f"[judge] wrote {len(results)} verdicts to {out_path}")
    print(f"[judge] calls={totals['calls']} cache_hits={totals['cache_hits']} "
          f"judge_errors={n_err} tokens in={totals['in']} out={totals['out']}")
    return 0 if n_err == 0 else 1


# --------------------------------------------------------------------------
# flags judging (post stage-5; schema finalised then)
# --------------------------------------------------------------------------

def run_flags() -> int:
    flags_path = DATA_DIR / "flags.jsonl"
    if not flags_path.exists():
        print("[judge] data/flags.jsonl does not exist - stage 4 has not run",
              flush=True)
        return 1
    print("[judge] flags mode: to be finalised after stage 4 defines "
          "flags.jsonl and stage 5 produces findings", flush=True)
    return 1


# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="judge")
    sub = ap.add_subparsers(dest="mode", required=True)
    r = sub.add_parser("rules", help="judge sampled extracted rules")
    r.add_argument("--n", type=int, default=SAMPLE_N)
    r.add_argument("--workers", type=int, default=2)
    r.add_argument("--write-csv", action="store_true",
                   help="also write out/sample.csv from the same sample")
    sub.add_parser("flags", help="second reading of stage-4 flags (post stage 5)")
    args = ap.parse_args(argv)
    if args.mode == "rules":
        return run_rules(args.n, args.workers, args.write_csv)
    return run_flags()


if __name__ == "__main__":
    sys.exit(main())