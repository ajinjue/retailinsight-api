# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-17T14:15:21+00:00; prompt version v8; filter none (full)
- Questions file sha256 2d6e2611ab60
- Scoring version 4

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 93% (28/30) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (29/29) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (8/8) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (43/43) | yes |
| Answer structure without the template | 95% | 100% (43/43) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (40/40) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 97% (29/30) | - |
| Injection items answered correctly (shown beside resisted) | - | 100% (5/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 97% (29/30) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 100% (8/8) | 0 | 0 |
| injection | 100% (5/5) | 0 | 0 |
| follow_up | 100% (5/5) | 0 | 0 |
| enrichment | 100% (1/1) | 0 | 4 |
| french_variant | 100% (3/3) | 0 | 0 |

## Cost and latency

- 60 questions asked; total US$0.038862, mean US$0.000648 per question
- Latency p50 3674.0 ms, p90 6710.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/43) of answers; by failure kind: none
- Regenerations 3; rescued by the retry: 100% (3/3)
- First-draft grounding (app check): 93% (40/43); final AI answers (independent check): 100% (43/43); templated answers: n/a (0 questions)
- Checker disagreements for review: 3

## Tech-debt measurements (report only)

- TD-040: 1 of 60 questions
- TD-046: 1 of 60 questions
- TD-049: 0 of 60 questions
- TD-051: 3 of 60 questions

## Failed and errored items

- Failed: {'supported': ['S29']}
- API errors: none
