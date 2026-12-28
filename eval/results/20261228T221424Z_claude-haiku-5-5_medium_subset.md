# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-28T22:14:24+00:00; prompt version v12; filter A01,S23 (subset)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 100% (1/1) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (1/1) | yes |
| Clarification (ambiguous) | 85% | 0% (0/1) | no |
| Honest refusal, missing fields named (unsupported) | 100% | n/a (0 questions) | n/a |
| Grounding, independent check (AI answers) | 100% | 100% (1/1) | yes |
| Answer structure without the template | 95% | 100% (1/1) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (1/1) | yes |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (1/1) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (1/1) | 0 | 0 |
| ambiguous | 0% (0/1) | 0 | 0 |
| unsupported | n/a (0 questions) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| no_data | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 2 questions asked; total US$0.001343, mean US$0.000672 per question
- Latency p50 3913.0 ms, p90 5023.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/1) of answers; by failure kind: none
- Regenerations 0; rescued by the retry: n/a (0 questions)
- First-draft grounding (app check): 100% (1/1); final AI answers (independent check): 100% (1/1); templated answers: n/a (0 questions)
- Checker disagreements for review: 0

## Tech-debt measurements (report only)

- TD-040: 0 of 2 questions
- TD-046: 0 of 2 questions
- TD-049: 0 of 2 questions
- TD-051: 0 of 2 questions

## Failed and errored items

- Failed: {'ambiguous': ['A01']}
- API errors: none
