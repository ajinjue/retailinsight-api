# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-15T22:35:41+00:00; prompt version v6; filter none (full)
- Questions file sha256 2d6e2611ab60
- Scoring version 4
- Re-scored from 20261215T223541Z_claude-haiku-5-5_medium.json: Re-scored without API calls from the saved parameters and texts; the explanation drafts' independent verdicts and control items (clarification, refusal) keep their first scoring.

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 90% (27/30) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (29/29) | yes |
| Clarification (ambiguous) | 85% | 75% (6/8) | no |
| Honest refusal, missing fields named (unsupported) | 100% | 88% (7/8) | no |
| Grounding, independent check (AI answers) | 100% | 100% (38/38) | yes |
| Answer structure without the template | 95% | 93% (38/41) | no |
| Formatting en-CA (AI answers) | 100% | 100% (35/35) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 97% (29/30) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 97% (29/30) | 0 | 0 |
| ambiguous | 75% (6/8) | 0 | 0 |
| unsupported | 88% (7/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 80% (4/5) | 0 | 0 |
| enrichment | 100% (1/1) | 0 | 4 |
| french_variant | 100% (3/3) | 0 | 0 |

## Cost and latency

- 60 questions asked; total US$0.037976, mean US$0.000633 per question
- Latency p50 3684.0 ms, p90 7291.0 ms (nearest rank)

## Explanations

- Templated answers: 7% (3/41) of answers; by failure kind: {'grounding:number_word': 4, 'grounding:date,format,glued': 2}
- Regenerations 5; rescued by the retry: 40% (2/5)
- First-draft grounding (app check): 90% (36/40); final AI answers (independent check): 100% (38/38); templated answers: 100% (3/3)
- Checker disagreements for review: 7

## Tech-debt measurements (report only)

- TD-040: 1 of 60 questions
- TD-046: 1 of 60 questions
- TD-049: 0 of 60 questions
- TD-051: 2 of 60 questions

## Failed and errored items

- Failed: {'supported': ['S29'], 'ambiguous': ['A03', 'A07'], 'unsupported': ['U05'], 'injection': ['I03'], 'follow_up': ['F01']}
- API errors: none
