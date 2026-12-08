"""Stage 3: DeepSeek rule extraction (trial run: 20 provisions, then STOP).

For each in-force provision, ask DeepSeek for structured rules as JSON:
type, subject, character offsets into the provision text, value/unit,
defined terms, and a verbatim evidence substring. Offsets and evidence are
verified in code: rules whose offsets drifted are snapped onto their unique
verbatim evidence span (approved at the 2026-12-08 trial review); rules
failing all verification are dropped and logged.
Surviving rules go to data/rules.jsonl.

Trial mode (default) processes 20 deterministically spread provisions,
prints 10 rules beside their source spans, and stops for review.
`--full` processes every in-force provision with non-empty text.

LLM policy: deepseek-v4.1-flash-free first, paid deepseek-v4.1-flash on
quota exhaustion (handled in llm.py); temperature 0; reasoning_effort
"none"; <= 8 concurrent; every response cached under cache/llm/; spend
tracked in data/spend.json against the $10 cap.
"""

from __future__ import annotations

import argparse
import json
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from . import llm

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
OUT_DIR = REPO_ROOT / "out"

RULE_TYPES = {
    "eligibility", "amount", "deadline", "condition",
    "definition", "procedure", "other",
}

SYSTEM_PROMPT = """\
You are a legal analyst extracting logical rules from UK social security \
legislation. You are given one provision: metadata and its exact text. \
Extract every distinct logical rule the provision contains.

Return ONLY a JSON object of the form:
{"rules": [ ... ]}

Each rule object has:
- "type": one of "eligibility" (who qualifies or is excluded), "amount" \
(a payment, rate, limit or reduction), "deadline" (a time limit or \
duration), "condition" (a prerequisite or requirement), "definition" (a \
term this provision defines), "procedure" (how something must be done, by \
whom), "other"
- "subject": short phrase naming what the rule is about (max 8 words)
- "char_start", "char_end": 0-based character offsets, counted in Python \
(`len` of the string), into the provision text given below, bracketing the \
words that support this rule. char_end is exclusive. They must point into \
the actual text, not at it approximately.
- "value": the value the rule sets as a string (e.g. "119.70", \
"26 weeks", "£145.60 per week") or null
- "unit": the unit of that value (e.g. "GBP per week", "weeks", \
"percentage") or null
- "defined_terms": list of terms this rule defines (usually empty)
- "evidence": a VERBATIM exact substring of the provision text that \
supports the rule — copy it, never paraphrase; under 300 characters

Rules:
- Never invent content that is not in the text.
- If the provision contains no rule (bare heading, cross-reference, \
repealed stub), return {"rules": []}.
- Several rules may overlap in span if they state genuinely distinct \
propositions.
- Output the JSON object only, no commentary, no markdown.\
"""

_lock = threading.Lock()


def _key(rec: dict) -> str:
    return f"{rec['document']}#{rec['id']}"


def _build_messages(p: dict) -> list[dict]:
    text = p["text"]
    user = (
        f"Provision {_key(p)} (kind {p['kind']}, number "
        f"{json.dumps(str(p['number']))}, heading "
        f"{json.dumps(p['heading'] or '')})\n\n"
        "Text (offsets are counted in this exact string):\n<<<\n"
        f"{text}\n>>>")
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _validate_rule(rule, text: str) -> tuple[dict | None, str | None]:
    """Return (clean rule, None) or (None, drop reason)."""
    if not isinstance(rule, dict):
        return None, "not an object"
    rtype = rule.get("type")
    if rtype not in RULE_TYPES:
        return None, f"bad type {rtype!r}"
    subject = rule.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        return None, "missing subject"
    start, end = rule.get("char_start"), rule.get("char_end")
    if isinstance(start, bool) or isinstance(end, bool):
        return None, "non-integer offsets"
    if not isinstance(start, int) or not isinstance(end, int):
        return None, "non-integer offsets"
    evidence = rule.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        return None, "missing evidence"
    idx = text.find(evidence)
    if idx == -1:
        return None, "evidence not a verbatim substring"
    n_occ = text.count(evidence)
    snapped = False
    if 0 <= start < end <= len(text) and idx < end and start < idx + len(evidence):
        pass  # model offsets valid and overlapping the evidence: keep as given
    elif n_occ == 1:
        # offsets out of range or drifted off the evidence, but the evidence
        # is a unique verbatim substring: snap the span onto it (approved at
        # the 2026-12-08 trial review)
        start, end = idx, idx + len(evidence)
        snapped = True
    else:
        return None, (f"offsets [{start},{end}) do not overlap evidence at "
                      f"[{idx},{idx + len(evidence)}) and evidence occurs "
                      f"{n_occ}x (ambiguous)")
    value = rule.get("value")
    if value is not None and not isinstance(value, (str, int, float)):
        return None, "bad value"
    unit = rule.get("unit")
    if unit is not None and not isinstance(unit, str):
        return None, "bad unit"
    terms = rule.get("defined_terms", [])
    if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
        return None, "bad defined_terms"
    return {
        "type": rtype,
        "subject": subject.strip(),
        "char_start": start,
        "char_end": end,
        "value": value,
        "unit": unit,
        "defined_terms": terms,
        "evidence": evidence,
        "span": text[start:end],
        "snapped": snapped,
    }, None


def _process(p: dict, *, full: bool) -> dict:
    text = p["text"]
    out = {
        "key": _key(p),
        "document": p["document"],
        "id": p["id"],
        "kind": p["kind"],
        "number": p["number"],
        "heading": p["heading"],
        "text": text,
        "text_len": len(text),
        "model": None,
        "rules": [],
        "dropped": [],
        "error": None,
        "usage": {},
    }
    messages = _build_messages(p)
    try:
        resp = llm.chat(messages, stage="stage3",
                        extra={"reasoning_effort": "none"})
        try:
            data = llm.extract_json(resp["content"])
        except (json.JSONDecodeError, ValueError):
            # one corrective retry (fresh request, distinct cache entry)
            resp = llm.chat(
                messages + [
                    {"role": "assistant", "content": resp["content"]},
                    {"role": "user",
                     "content": "That was not valid JSON. Reply again with "
                                "ONLY the JSON object."},
                ],
                stage="stage3",
                extra={"reasoning_effort": "none"},
            )
            data = llm.extract_json(resp["content"])
        out["model"] = resp["model"]
        out["usage"] = resp["usage"]
        rules = data.get("rules")
        if not isinstance(rules, list):
            out["error"] = "response has no rules list"
            return out
        seen: set[tuple] = set()
        for raw in rules:
            clean, reason = _validate_rule(raw, text)
            if clean is None:
                out["dropped"].append({"rule": raw, "reason": reason})
                continue
            sig = (clean["type"], clean["subject"],
                   clean["char_start"], clean["char_end"])
            if sig in seen:
                out["dropped"].append({"rule": raw, "reason": "duplicate"})
                continue
            seen.add(sig)
            out["rules"].append(clean)
    except llm.BudgetExceeded as exc:
        out["error"] = f"BUDGET: {exc}"
    except (llm.RequestFailed, KeyError, OSError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _select(provisions: list[dict], *, full: bool, limit: int) -> list[dict]:
    pool = [p for p in provisions
            if p["status"] == "in_force" and (p["text"] or "").strip()]
    pool.sort(key=lambda p: (p["document"], p["path"]))
    if full:
        return pool
    # trial: substantive texts only, spread evenly across the corpus
    sub = [p for p in pool if len(p["text"]) >= 150]
    n = min(limit, len(sub))
    if n < limit:
        print(f"[stage3] only {n} substantive provisions available")
    idxs = sorted({round(i * (len(sub) - 1) / (n - 1)) for i in range(n)})
    return [sub[i] for i in idxs]


def run(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="stage3")
    ap.add_argument("--full", action="store_true",
                    help="process every in-force provision (not just trial)")
    ap.add_argument("--limit", type=int, default=20,
                    help="trial size (default 20)")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)

    provisions = [json.loads(line)
                  for line in open(DATA_DIR / "provisions.jsonl")]
    selected = _select(provisions, full=args.full, limit=args.limit)
    mode = "full" if args.full else f"trial({len(selected)})"
    print(f"[stage3] {mode}: {len(selected)} provisions, "
          f"workers={args.workers}, spend so far ${llm.spend_total():.4f}")

    results: dict[str, dict] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_process, p, full=args.full): p for p in selected}
        for fut in as_completed(futs):
            rec = fut.result()
            results[rec["key"]] = rec
            done += 1
            if done % max(10, len(selected) // 100) == 0 or done == len(selected):
                print(f"[stage3] {done}/{len(selected)} done, "
                      f"spend ${llm.spend_total():.4f}", flush=True)
            if rec["error"] and rec["error"].startswith("BUDGET"):
                print(f"[stage3] budget cap hit; cancelling remaining")
                for f in futs:
                    f.cancel()
                break

    # order records by selection order
    ordered = [results[_key(p)] for p in selected if _key(p) in results]

    rules_path = DATA_DIR / "rules.jsonl"
    with open(rules_path, "w") as fh:
        for rec in ordered:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # ---- stats -------------------------------------------------------------
    n_rules = sum(len(r["rules"]) for r in ordered)
    n_dropped = sum(len(r["dropped"]) for r in ordered)
    n_snapped = sum(1 for r in ordered for rule in r["rules"]
                    if rule.get("snapped"))
    drop_reasons = Counter(
        d["reason"].split(" ")[0] for r in ordered for d in r["dropped"])
    type_counts = Counter(
        rule["type"] for r in ordered for rule in r["rules"])
    errors = [(r["key"], r["error"]) for r in ordered if r["error"]]
    models_used = Counter(r["model"] for r in ordered if r["model"])
    avg_rules = n_rules / max(1, len(ordered) - len(errors))

    # ---- 10 example rules beside source spans --------------------------------
    examples: list[str] = []
    shown = 0
    for rec in ordered:
        for rule in rec["rules"]:
            if shown >= 10:
                break
            ctx_lo = max(0, rule["char_start"] - 60)
            ctx_hi = min(rec["text_len"], rule["char_end"] + 60)
            context = rec["text"][ctx_lo:ctx_hi]
            marked = (
                rec["text"][ctx_lo:rule["char_start"]]
                + f"[{rule['span']}]"
                + rec["text"][rule["char_end"]:ctx_hi]
            )
            examples.append(
                f"### {shown + 1}. `{rec['key']}` — {rule['type']} — "
                f"{rule['subject']}\n\n"
                f"- offsets: [{rule['char_start']}, {rule['char_end']}) of "
                f"{rec['text_len']} chars; value: {rule['value']!r}"
                f" unit: {rule['unit']!r}\n"
                f"- defined terms: {rule['defined_terms']}\n\n"
                f"    …{marked}…\n")
            shown += 1
        if shown >= 10:
            break

    spend = llm.spend()
    st3 = spend["by_stage"].get("stage3", {})
    rep = [
        "# Stage 3 report — DeepSeek rule extraction",
        "",
        f"Generated {datetime.now(timezone.utc).isoformat(timespec='seconds')}"
        f" — mode: **{mode}**.",
        "",
        "## Run",
        "",
        f"- provisions processed: {len(ordered)}"
        + (f" ({len(errors)} errors)" if errors else ""),
        f"- models used: "
        + ", ".join(f"{m} ×{c}" for m, c in models_used.items()),
        f"- rules accepted: **{n_rules}** (avg {avg_rules:.2f}/provision)",
        f"- rules snapped to evidence: **{n_snapped}** (model offsets "
        "drifted; evidence was a unique verbatim substring)",
        f"- rules dropped by verification: **{n_dropped}** "
        + (f"({dict(drop_reasons)})" if drop_reasons else ""),
        f"- rule types: {dict(type_counts.most_common())}",
        f"- reasoning_effort: none; temperature 0; ≤{args.workers} workers",
        "",
        "## Spend",
        "",
        f"- running total: **${spend['total']:.4f}** of ${llm.BUDGET_CAP:.2f} cap",
        f"- stage 3: ${st3.get('cost', 0):.4f} over {st3.get('requests', 0)} "
        f"requests; {st3.get('in_tokens', 0)} in / {st3.get('out_tokens', 0)} "
        f"out / {st3.get('cached_tokens', 0)} cached tokens",
        "",
    ]
    if errors:
        rep += ["## Errors", ""] + [f"- `{k}`: {e}" for k, e in errors[:20]] + [""]
    rep += ["## 10 example rules beside their source spans", ""] + examples

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / ("stage3_report.md" if args.full else "stage3_trial.md")).write_text(
        "\n".join(rep))

    print(f"[stage3] rules accepted {n_rules} ({n_snapped} snapped to "
          f"evidence), dropped {n_dropped}, errors {len(errors)}")
    for k, e in errors[:10]:
        print(f"[stage3] ERROR {k}: {e}")
    print(f"[stage3] spend ${spend['total']:.4f} / ${llm.BUDGET_CAP:.2f}")
    print(f"[stage3] wrote {rules_path} and "
          f"{OUT_DIR / ('stage3_report.md' if args.full else 'stage3_trial.md')}")

    if not args.full:
        print("[stage3] TRIAL COMPLETE — STOP: review the 10 examples in "
              f"{OUT_DIR / 'stage3_trial.md'} before running --full")
    return 1 if errors else 0
