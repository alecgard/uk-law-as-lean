# Stage 1 report: structure

## Provisions

| document | title | provisions | in_force | prospective | repealed | dot stubs |
|---|---|---|---|---|---|---|
| ukpga/1992/4 | Social Security Contributions and Benefits Act 1992 | 5064 | 4635 | 0 | 429 | 175 |
| ukpga/1992/5 | Social Security Administration Act 1992 | 4351 | 3668 | 0 | 683 | 124 |
| ukpga/2012/5 | Welfare Reform Act 2012 | 2137 | 2079 | 0 | 58 | 15 |
| uksi/2013/376 | The Universal Credit Regulations 2013 | 2259 | 2212 | 0 | 47 | 47 |
| **total** | | **13811** | | | | |

## Citations

- total cross-references in operative text: 81
- structured citations resolved to a provision: 0
- plain-text References resolved (per target URI; one reference may name several provisions): 58
- citations unresolved, target inside an in-scope document but absent (broken references): 0
- citations to a provision repealed via a spent dot-stub (target's own id removed, ancestor repealed): 2
- citations unresolved, target outside scope (external instruments such as EU legislation): 29
- plain-text References unparseable (logged with raw text): 0

Note: commentary notes (ukm notes in the CLML) carry thousands of Citation/CitationSubRef elements but are editorial, not operative text, so they are excluded. Body cross-references are mostly plain text or `Reference` elements; `InternalLink`/`Term` elements are likewise excluded from citation resolution.

Note: spent provisions are retained in the revised CLML as structural leaves whose text is dots or empty, with no Status/Repeal metadata; these are classified repealed with `status_basis: dot_stub` and attributed to the amending instrument named in their commentary note where one exists.

## Citations whose target is missing

None.

## Citations whose target is repealed

5 citations in operative text point at a provision that is no longer in force (3 resolved directly to a repealed provision, 2 to a spent dot-stub ancestor).

| citing provision | raw text | target | amending instrument(s) |
|---|---|---|---|
| ukpga/1992/4#schedule-6 | Sections 68(6) and 103(5). | ukpga/1992/4#section-68 | Welfare Reform and Pensions Act 1999 (commentary note) |
| ukpga/1992/4#schedule-8 | Section 111. | ukpga/1992/4#section-111 | Welfare Reform Act 2012 (commentary note) |
| ukpga/1992/5#schedule-2 | Sections 41, 43 and 50 to 52 | ukpga/1992/5#section-41 | none found |
| ukpga/1992/5#schedule-3 | Section 59 | ukpga/1992/5#section-59 | Social Security (Incapacity for Work) Act 1994 (repealed, 2023-11-02T13:54:36Z); Welfare Reform Act 2012 (repealed, 2026-05-11T11:54:32Z) |
| uksi/2013/376#schedule-12 | Regulation 24A(4) | uksi/2013/376#regulation-24A | Universal Credit (Removal of Two Child Limit) Act 2026 (commentary note) |

## Checks

- provision ids unique per document: PASS
- every citation resolved or logged unresolved with raw text: PASS

## Spend

Running spend: $0.0000 (stages 1-2 use no API).
