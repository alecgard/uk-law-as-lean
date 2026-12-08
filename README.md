# uk-law-as-lean

A proof of concept: find logical errors in UK social security legislation.

The pipeline extracts the structure of the legislation as data, formalises it
in Lean 4, uses an LLM to extract structured rules from the prose, and then
looks for contradictions and impossible pairs between the formalised rules —
with an independent LLM judge reviewing the results.

## In-scope documents

| PID | Instrument |
| --- | --- |
| `ukpga/1992/4` | Social Security Contributions and Benefits Act 1992 |
| `ukpga/1992/5` | Social Security Administration Act 1992 |
| `ukpga/2012/5` | Welfare Reform Act 2012 |
| `uksi/2013/376` | Universal Credit Regulations 2013 |

## Pipeline

1. **Stage 1 — structure extraction** (no LLM). Downloads each document XML
   and the paginated effects feeds from legislation.gov.uk (cached under
   `cache/`), parses every provision into `data/provisions.jsonl` with
   outgoing citations and resolved targets, writes the effects feed to
   `data/effects.jsonl`, resolves cross-reference mentions
   (`data/citation_analysis.jsonl`), runs stage checks and writes
   `out/stage1_report.md`.
2. **Stage 2 — Lean 4 formalisation** (no LLM). Generates
   `lean/UkLaw/{Provisions,Citations,Theorems}.lean` from the extracted data,
   builds with `lake build`, and checks that every theorem is kernel-proved
   (no `sorry`, no `native_decide`). Report: `out/stage2_report.md`.
3. **Stage 3 — rule extraction** (DeepSeek). Asks an LLM for structured rules
   per in-force provision (type, subject, character offsets, value/unit,
   defined terms, verbatim evidence). Offsets and evidence spans are verified
   in code; unverifiable rules are dropped and logged. Surviving rules go to
   `data/rules.jsonl`.
4. **Stage 4 — impossible-pair detection** (planned). Formalised rules are
   checked for logical contradictions and impossible pairs in Lean.
5. **Stage 5 — second reading** (planned). A stronger model re-reads flagged
   passages to confirm or dismiss the findings.

An **independent review judge** (Claude Sonnet, via the isolated
`statute-judge` agent with every tool denied) reviews sampled rules and
flags; verdicts land in `data/judge_rules.jsonl` / `data/judge_flags.jsonl`.

## LLM policy

- DeepSeek through OpenCode inference (`src/uk_law_as_lean/llm.py`):
  temperature 0, ≤ 8 concurrent requests, every response cached on disk
  under `cache/llm/`, retry with exponential backoff, hard US$10 spend cap
  tracked in `data/spend.json`.
- Judging uses a separate Claude agent (Alec's Claude Max plan, no API
  cost): fresh archived session per call, neutral cwd outside the repo,
  JSON-only replies.
- API keys come from 1Password (env `OPENCODE_API_KEY`); they are never
  printed, passed via argv, or committed.

## Repository layout

```
src/uk_law_as_lean/   pipeline modules
  cli.py              command-line entry point
  download.py         legislation.gov.uk downloader + cache
  feeds.py            paginated effects feeds
  parse.py            XML → provisions (keys, extents, amendments)
  citations.py        citation extraction and mention resolution
  stage1.py … stage3.py  pipeline stages
  judge.py            independent judge runner
  llm.py              DeepSeek client (cache, spend cap, fallbacks)
data/                 generated artifacts, committed (JSONL + spend.json)
lean/                 Lean 4 project: UkLaw.{Basic,Provisions,Citations,Theorems}
tests/                unittest suite (run with unittest discover; no pytest)
tools/                acceptance-sampling and triage helpers
scripts/
  build_viewer.py     builds out/index.html, the self-contained review viewer
docs/index.html       deployed viewer snapshot (GitHub Pages)
out/                  reports, samples, diagnosis logs
cache/                download and LLM response caches (gitignored)
agents/               statute-judge.md, the judge agent definition
```

## Running it

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```sh
uv run uk-law-as-lean fetch-sample   # download one doc XML + effects feed
uv run uk-law-as-lean stage1         # structure extraction (no LLM)
uv run uk-law-as-lean stage2         # Lean 4 formalisation + kernel checks
uv run uk-law-as-lean stage3         # rule extraction trial (20 provisions)
uv run uk-law-as-lean stage3 --full  # rule extraction over everything
uv run uk-law-as-lean judge rules    # judge a fixed-seed rule sample
uv run python scripts/build_viewer.py  # build out/index.html review viewer
uv run python -m unittest discover tests  # unit tests
```

The review viewer (`out/index.html`, deployed at
<https://alecgard.github.io/uk-law-as-lean/>) is a single self-contained
page with embedded JSON — no build step, no external requests.

## Status

Work in progress. Stages 1–3 are implemented; stages 4–5 are planned.
The deployed viewer reflects the last regeneration of `out/index.html`.
The deployed viewer is a pre-review snapshot (15:33, 8 Dec); its citation
counts and rules are superseded.
