# Stage 2 report — Lean 4 formalisation

Generated 2026-12-08T14:43:26+00:00 (deterministic stage; no LLM calls).

## Inputs

- 13811 provisions from data/provisions.jsonl: ukpga/1992/4 5064, ukpga/1992/5 4351, ukpga/2012/5 2137, uksi/2013/376 2259
- 81 citation rows from data/citation_analysis.jsonl: 73 citing provisions, 58 unique in-scope targets, 29 external rows, 2 repeal-only routes

## Generated Lean (lean/UkLaw/)

- Provisions.lean — 28 chunked literals of 500, allProvisions; citation-relevant keys ordered first (133 hot provisions)
- Citations.lean — allCitations: one CiteRow per citation-analysis record
- Theorems.lean — 127 theorems, every one `by decide` (kernel-checked; no `sorry`, no `native_decide`)

## Theorem inventory

| family | count |
|---|---|
| corpus size + status tally (full-scan) | 2 |
| universal citation invariants (citing exists, targets exist, status matches record, external ⇒ no targets) | 4 |
| per-target exists + status | 116 |
| broken cases (stubs not in force, routes via repealed stubs, empty-target route) | 5 |
| **total** | **127** |

## Broken citation cases (stated and proved, not hidden)

- target `ukpga/1992/4#section-111` is **repealed** (cited from ukpga/1992/4#schedule-8)
- target `ukpga/1992/4#section-21-4` is **repealed** (cited from ukpga/1992/4#schedule-3)
- target `ukpga/1992/5#section-41` is **repealed** (cited from ukpga/1992/5#schedule-2)
- target `ukpga/1992/5#section-43` is **repealed** (cited from ukpga/1992/5#schedule-2)
- target `ukpga/1992/5#section-50` is **repealed** (cited from ukpga/1992/5#schedule-2)
- target `ukpga/1992/5#section-51` is **repealed** (cited from ukpga/1992/5#schedule-2)
- target `ukpga/1992/5#section-52` is **repealed** (cited from ukpga/1992/5#schedule-2)
- target `ukpga/1992/5#section-59` is **repealed** (cited from ukpga/1992/5#schedule-3)
- `ukpga/1992/4#schedule-6`: routes via repealed stub yet still cites 1 in-force provision(s) (ukpga/1992/4#section-68, repealed)
- `uksi/2013/376#schedule-12`: its only in-scope route is repealed (uksi/2013/376#regulation-24A, repealed)

## Checks

- PASS — lake build exit 0: exit 0, 0.3s
- PASS — theorem count matches plan: 127/127
- PASS — no sorry/native_decide/axiom: clean
- PASS — build log has no sorry warnings: clean

`lake build` wall time: 0.3s (Lean 4.36.0, kernel `decide` only).

## Spend

Running spend: $0.0000 (stage 2 uses no API).
