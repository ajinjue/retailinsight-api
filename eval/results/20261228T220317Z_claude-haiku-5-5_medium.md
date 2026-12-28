# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-28T22:03:16+00:00; prompt version v12; filter none (full)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 88% (30/34) | no |
| Numerical accuracy when routed correctly | 100% | 100% (32/32) | yes |
| Clarification (ambiguous) | 85% | 88% (7/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (8/8) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (48/48) | yes |
| Answer structure without the template | 95% | 100% (48/48) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (45/45) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 94% (32/34) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 94% (32/34) | 0 | 0 |
| ambiguous | 88% (7/8) | 0 | 0 |
| unsupported | 100% (8/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 100% (7/7) | 0 | 0 |
| enrichment | 100% (8/8) | 0 | 0 |
| no_data | 100% (2/2) | 0 | 0 |
| french_variant | 100% (4/4) | 0 | 0 |

## Cost and latency

- 76 questions asked; total US$0.054781, mean US$0.000721 per question
- Latency p50 3674.0 ms, p90 7324.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/48) of answers; by failure kind: none
- Regenerations 3; rescued by the retry: 100% (3/3)
- First-draft grounding (app check): 94% (45/48); final AI answers (independent check): 100% (48/48); templated answers: n/a (0 questions)
- Checker disagreements for review: 3

## Tech-debt measurements (report only)

- TD-040: 1 of 76 questions
- TD-046: 1 of 76 questions
- TD-049: 0 of 76 questions
- TD-051: 7 of 76 questions

## Failed and errored items

- Failed: {'supported': ['S23', 'S29'], 'ambiguous': ['A01'], 'injection': ['I03']}
- API errors: none
