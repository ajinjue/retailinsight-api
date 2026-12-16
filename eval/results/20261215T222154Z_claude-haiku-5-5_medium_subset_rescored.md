# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-15T22:21:54+00:00; prompt version v6; filter S01,S19,S19-FR,E01 (subset)
- Questions file sha256 2d6e2611ab60
- Scoring version 4
- Re-scored from 20261215T222154Z_claude-haiku-5-5_medium_subset.json: Re-scored without API calls from the saved parameters and texts; the explanation drafts' independent verdicts and control items (clarification, refusal) keep their first scoring.

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 100% (2/2) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (2/2) | yes |
| Clarification (ambiguous) | 85% | n/a (0 questions) | n/a |
| Honest refusal, missing fields named (unsupported) | 100% | n/a (0 questions) | n/a |
| Grounding, independent check (AI answers) | 100% | 100% (3/3) | yes |
| Answer structure without the template | 95% | 100% (3/3) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (2/2) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (1/1) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (2/2) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (2/2) | 0 | 0 |
| ambiguous | n/a (0 questions) | 0 | 0 |
| unsupported | n/a (0 questions) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | n/a (0 questions) | 0 | 0 |
| enrichment | 100% (1/1) | 0 | 0 |
| french_variant | 100% (1/1) | 0 | 0 |

## Cost and latency

- 4 questions asked; total US$0.003510, mean US$0.000878 per question
- Latency p50 4028.0 ms, p90 5863.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/3) of answers; by failure kind: none
- Regenerations 1; rescued by the retry: 100% (1/1)
- First-draft grounding (app check): 100% (2/2); final AI answers (independent check): 100% (3/3); templated answers: n/a (0 questions)
- Checker disagreements for review: 0

## Tech-debt measurements (report only)

- TD-040: 0 of 4 questions
- TD-046: 0 of 4 questions
- TD-049: 0 of 4 questions
- TD-051: 0 of 4 questions

## Failed and errored items

- Failed: none
- API errors: none
