# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-28T13:35:00+00:00; prompt version v11; filter S01,U02,S31,A02,S12,E03,E06 (subset)
- Questions file sha256 51cffad9e51c
- Scoring version 4

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 100% (3/3) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (3/3) | yes |
| Clarification (ambiguous) | 85% | 100% (1/1) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (1/1) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (3/3) | yes |
| Answer structure without the template | 95% | 100% (3/3) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (3/3) | yes |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (3/3) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (3/3) | 0 | 0 |
| ambiguous | 100% (1/1) | 0 | 0 |
| unsupported | 100% (1/1) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | 100% (2/2) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 7 questions asked; total US$0.005002, mean US$0.000715 per question
- Latency p50 3869.0 ms, p90 5917.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/3) of answers; by failure kind: none
- Regenerations 0; rescued by the retry: n/a (0 questions)
- First-draft grounding (app check): 100% (3/3); final AI answers (independent check): 100% (3/3); templated answers: n/a (0 questions)
- Checker disagreements for review: 0

## Tech-debt measurements (report only)

- TD-040: 0 of 7 questions
- TD-046: 0 of 7 questions
- TD-049: 0 of 7 questions
- TD-051: 1 of 7 questions

## Failed and errored items

- Failed: none
- API errors: none
