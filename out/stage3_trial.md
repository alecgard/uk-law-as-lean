# Stage 3 report — DeepSeek rule extraction

Generated 2026-12-08T15:02:14+00:00 — mode: **trial(20)**.

## Run

- provisions processed: 20
- models used: deepseek-v4.1-flash ×20
- rules accepted: **72** (avg 3.60/provision)
- rules snapped to evidence: **22** (model offsets drifted; evidence was a unique verbatim substring)
- rules dropped by verification: **0** 
- rule types: {'definition': 29, 'condition': 25, 'procedure': 9, 'other': 4, 'eligibility': 3, 'amount': 2}
- reasoning_effort: none; temperature 0; ≤8 workers

## Spend

- running total: **$0.0031** of $10.00 cap
- stage 3: $0.0031 over 20 requests; 10274 in / 5032 out / 4608 cached tokens

## 10 example rules beside their source spans

### 1. `ukpga/1992/4#schedule-3-paragraph-5A-4` — procedure — Regulations may modify sub-paragraphs (2) and (3)

- offsets: [0, 60) of 184 chars; value: None unit: None
- defined terms: []

    …[Regulations may modify sub-paragraphs (2) and (3) above for ]the purposes of their application in a case where— under the…

### 2. `ukpga/1992/4#schedule-3-paragraph-5A-4` — other — Application to National Insurance Act 1946 or 1965

- offsets: [61, 120) of 184 chars; value: None unit: None
- defined terms: []

    …egulations may modify sub-paragraphs (2) and (3) above for t[he purposes of their application in a case where— under the] National Insurance Act 1946 or the National Insurance Act 1…

### 3. `ukpga/1992/4#section-1-3-b` — procedure — Alteration of sums by Treasury orders

- offsets: [0, 150) of 154 chars; value: None unit: None
- defined terms: []

    …[to the extent provided for by Part IX of the Administration Act be subject to alteration by orders made by the Treasury from year to year under that P]art,…

### 4. `ukpga/1992/4#section-153-10` — procedure — Regulations on employer liability for SSP

- offsets: [0, 50) of 327 chars; value: None unit: None
- defined terms: []

    …[Regulations shall make provision as to an employer]’s liability under this Part of this Act to pay statutory si…

### 5. `ukpga/1992/4#section-153-10` — condition — Contract ended to avoid SSP liability

- offsets: [51, 280) of 327 chars; value: None unit: None
- defined terms: []

    …Regulations shall make provision as to an employer’[s liability under this Part of this Act to pay statutory sick pay to an employee in any case where the employer’s contract of service with that employee has been brought to an end by the employer solely, or mainly, for the purpos]e of avoiding liability for statutory sick pay.…

### 6. `ukpga/1992/4#section-171ZP-3` — procedure — Deduction of statutory adoption pay from benefit

- offsets: [0, 118) of 321 chars; value: None unit: None
- defined terms: []

    …[Regulations may provide that an amount equal to a person’s statutory adoption pay for a period shall be deducted from ]any such benefit in respect of the same period and a person …

### 7. `ukpga/1992/4#section-171ZP-3` — eligibility — Entitlement requires balance after deduction

- offsets: [119, 180) of 321 chars; value: None unit: None
- defined terms: []

    …statutory adoption pay for a period shall be deducted from a[ny such benefit in respect of the same period and a person sh]all be entitled to such benefit only if there is a balance a…

### 8. `ukpga/1992/4#section-171ZP-3` — amount — Weekly rate equal to balance

- offsets: [264, 320) of 321 chars; value: None unit: None
- defined terms: []

    …benefit only if there is a balance after the deduction and, [if there is such a balance, at a weekly rate equal to it].…

### 9. `ukpga/1992/4#section-176-2-c` — condition — Regulations replacing previous provisions

- offsets: [0, 249) of 249 chars; value: None unit: None
- defined terms: []

    …[regulations which, in so far as they are made under powers conferred by any provision mentioned in paragraph (a) of that subsection (other than section 145 ...), only replace provisions of previous regulations with new provisions to the same effect.]…

### 10. `ukpga/1992/4#section-176-2-c` — condition — Powers under paragraph (a) provisions

- offsets: [44, 152) of 249 chars; value: None unit: None
- defined terms: []

    …regulations which, in so far as they are mad[e under powers conferred by any provision mentioned in paragraph (a) of that subsection (other than section ]145 ...), only replace provisions of previous regulations wi…
