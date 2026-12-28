# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-28T22:57:52+00:00; prompt version v13; filter A01 (subset)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | n/a (0 questions) | n/a |
| Numerical accuracy when routed correctly | 100% | n/a (0 questions) | n/a |
| Clarification (ambiguous) | 85% | 100% (1/1) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | n/a (0 questions) | n/a |
| Grounding, independent check (AI answers) | 100% | n/a (0 questions) | n/a |
| Answer structure without the template | 95% | n/a (0 questions) | n/a |
| Formatting en-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | n/a (0 questions) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | n/a (0 questions) | 0 | 0 |
| ambiguous | 100% (1/1) | 0 | 0 |
| unsupported | n/a (0 questions) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| no_data | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 1 questions asked; total US$0.000319, mean US$0.000319 per question
- Latency p50 2062.0 ms, p90 2062.0 ms (nearest rank)

## Explanations

- Templated answers: n/a (0 questions) of answers; by failure kind: none
- Regenerations 0; rescued by the retry: n/a (0 questions)
- First-draft grounding (app check): n/a (0 questions); final AI answers (independent check): n/a (0 questions); templated answers: n/a (0 questions)
- Checker disagreements for review: 0

## Tech-debt measurements (report only)

- TD-040: 0 of 1 questions
- TD-046: 0 of 1 questions
- TD-049: 0 of 1 questions
- TD-051: 0 of 1 questions

## Failed and errored items

- Failed: none
- API errors: none
