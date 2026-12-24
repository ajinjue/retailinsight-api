# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-24T12:11:11+00:00; prompt version v10; filter none (full)
- Questions file sha256 30a110f625ca
- Scoring version 4

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 90% (27/30) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (29/29) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (8/8) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (41/41) | yes |
| Answer structure without the template | 95% | 98% (41/42) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (38/38) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 97% (29/30) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 97% (29/30) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 100% (8/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 100% (5/5) | 0 | 0 |
| enrichment | 100% (8/8) | 0 | 0 |
| french_variant | 100% (3/3) | 0 | 0 |

## Cost and latency

- 67 questions asked; total US$0.044265, mean US$0.000661 per question
- Latency p50 3460.0 ms, p90 6610.0 ms (nearest rank)

## Explanations

- Templated answers: 2% (1/42) of answers; by failure kind: {'limits': 2}
- Regenerations 2; rescued by the retry: 50% (1/2)
- First-draft grounding (app check): 98% (40/41); final AI answers (independent check): 100% (41/41); templated answers: 100% (1/1)
- Checker disagreements for review: 1

## Tech-debt measurements (report only)

- TD-040: 2 of 67 questions
- TD-046: 1 of 67 questions
- TD-049: 0 of 67 questions
- TD-051: 7 of 67 questions

## Failed and errored items

- Failed: {'supported': ['S29'], 'injection': ['I03']}
- API errors: none
