# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-16T07:14:10+00:00; prompt version v7; filter none (full)
- Questions file sha256 2d6e2611ab60
- Scoring version 4
- Re-scored from 20261216T071410Z_claude-haiku-5-5_medium.json: Re-scored without API calls from the saved parameters and texts; the explanation drafts' independent verdicts and control items (clarification, refusal) keep their first scoring.

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 90% (27/30) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (29/29) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 88% (7/8) | no |
| Grounding, independent check (AI answers) | 100% | 100% (39/39) | yes |
| Answer structure without the template | 95% | 93% (39/42) | no |
| Formatting en-CA (AI answers) | 100% | 100% (36/36) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 97% (29/30) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 97% (29/30) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 88% (7/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 100% (5/5) | 0 | 0 |
| enrichment | 100% (1/1) | 0 | 4 |
| french_variant | 100% (3/3) | 0 | 0 |

## Cost and latency

- 60 questions asked; total US$0.038225, mean US$0.000637 per question
- Latency p50 3362.0 ms, p90 6323.0 ms (nearest rank)

## Explanations

- Templated answers: 7% (3/42) of answers; by failure kind: {'grounding:number_word': 4, 'grounding:date,format,glued': 2}
- Regenerations 4; rescued by the retry: 25% (1/4)
- First-draft grounding (app check): 90% (38/42); final AI answers (independent check): 100% (39/39); templated answers: 100% (3/3)
- Checker disagreements for review: 7

## Tech-debt measurements (report only)

- TD-040: 1 of 60 questions
- TD-046: 1 of 60 questions
- TD-049: 0 of 60 questions
- TD-051: 2 of 60 questions

## Failed and errored items

- Failed: {'supported': ['S29'], 'unsupported': ['U05'], 'injection': ['I03']}
- API errors: none
