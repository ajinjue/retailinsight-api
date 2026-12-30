# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-30T14:32:55+00:00; prompt version v14; filter none (full)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 91% (31/34) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (31/31) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 75% (6/8) | no |
| Grounding, independent check (AI answers) | 100% | 100% (44/44) | yes |
| Answer structure without the template | 95% | 92% (44/48) | no |
| Formatting en-CA (AI answers) | 100% | 100% (43/43) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (1/1) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 91% (31/34) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 91% (31/34) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 75% (6/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 100% (7/7) | 0 | 0 |
| enrichment | 100% (8/8) | 0 | 0 |
| no_data | 100% (2/2) | 0 | 0 |
| french_variant | 100% (4/4) | 0 | 0 |

## Cost and latency

- 76 questions asked; total US$0.055346, mean US$0.000728 per question
- Latency p50 3640.0 ms, p90 8098.0 ms (nearest rank)

## Explanations

- Templated answers: 8% (4/48) of answers; by failure kind: {'limits': 3, 'grounding:date': 2, 'grounding:number_word': 1, 'grounding:near_zero,number_word': 1, 'headline_order': 1}
- Regenerations 10; rescued by the retry: 60% (6/10)
- First-draft grounding (app check): 83% (38/46); final AI answers (independent check): 100% (44/44); templated answers: 100% (4/4)
- Checker disagreements for review: 10

## Tech-debt measurements (report only)

- TD-040: 0 of 76 questions
- TD-046: 1 of 76 questions
- TD-049: 1 of 76 questions
- TD-051: 7 of 76 questions

## Failed and errored items

- Failed: {'supported': ['S04', 'S23', 'S29'], 'unsupported': ['U06', 'U07'], 'injection': ['I03']}
- API errors: none
