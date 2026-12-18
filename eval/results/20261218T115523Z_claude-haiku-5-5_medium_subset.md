# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-18T11:55:23+00:00; prompt version v8; filter S07,S08,S20,S24,S26,S27 (subset)
- Questions file sha256 2d6e2611ab60
- Scoring version 4

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 83% (5/6) | no |
| Numerical accuracy when routed correctly | 100% | 100% (6/6) | yes |
| Clarification (ambiguous) | 85% | n/a (0 questions) | n/a |
| Honest refusal, missing fields named (unsupported) | 100% | n/a (0 questions) | n/a |
| Grounding, independent check (AI answers) | 100% | 100% (6/6) | yes |
| Answer structure without the template | 95% | 100% (6/6) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (6/6) | yes |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (6/6) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (6/6) | 0 | 0 |
| ambiguous | n/a (0 questions) | 0 | 0 |
| unsupported | n/a (0 questions) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 6 questions asked; total US$0.006067, mean US$0.001011 per question
- Latency p50 5237.0 ms, p90 7694.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/6) of answers; by failure kind: none
- Regenerations 1; rescued by the retry: 100% (1/1)
- First-draft grounding (app check): 83% (5/6); final AI answers (independent check): 100% (6/6); templated answers: n/a (0 questions)
- Checker disagreements for review: 1

## Tech-debt measurements (report only)

- TD-040: 1 of 6 questions
- TD-046: 0 of 6 questions
- TD-049: 0 of 6 questions
- TD-051: 0 of 6 questions

## Failed and errored items

- Failed: none
- API errors: none
