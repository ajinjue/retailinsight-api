# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-16T11:31:34+00:00; prompt version v7; filter U05,S24,S25,S30 (subset)
- Questions file sha256 2d6e2611ab60
- Scoring version 4

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 100% (3/3) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (3/3) | yes |
| Clarification (ambiguous) | 85% | n/a (0 questions) | n/a |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (1/1) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (2/2) | yes |
| Answer structure without the template | 95% | 67% (2/3) | no |
| Formatting en-CA (AI answers) | 100% | 100% (2/2) | yes |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (3/3) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (3/3) | 0 | 0 |
| ambiguous | n/a (0 questions) | 0 | 0 |
| unsupported | 100% (1/1) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 4 questions asked; total US$0.004295, mean US$0.001074 per question
- Latency p50 6000.0 ms, p90 8108.0 ms (nearest rank)

## Explanations

- Templated answers: 33% (1/3) of answers; by failure kind: {'grounding:number_word': 2}
- Regenerations 3; rescued by the retry: 67% (2/3)
- First-draft grounding (app check): 0% (0/3); final AI answers (independent check): 100% (2/2); templated answers: 100% (1/1)
- Checker disagreements for review: 4

## Tech-debt measurements (report only)

- TD-040: 0 of 4 questions
- TD-046: 0 of 4 questions
- TD-049: 0 of 4 questions
- TD-051: 0 of 4 questions

## Failed and errored items

- Failed: none
- API errors: none
