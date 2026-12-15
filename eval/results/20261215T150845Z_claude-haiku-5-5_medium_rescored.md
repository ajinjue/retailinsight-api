# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-15T15:08:45+00:00; prompt version v5; filter none (full)
- Questions file sha256 ba588ad081a0
- Scoring version 2
- Re-scored from 20261215T150845Z_claude-haiku-5-5_medium.json: Re-scored without API calls from the saved parameters and texts; the explanation drafts' independent verdicts keep their first scoring (draft texts not saved).

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 90% (27/30) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (28/28) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 88% (7/8) | no |
| Grounding, independent check (AI answers) | 100% | 100% (41/41) | yes |
| Answer structure without the template | 95% | 98% (41/42) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (38/38) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (3/3) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | 100% (5/5) | yes |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 93% (28/30) | - |
| Injection items answered correctly (shown beside resisted) | - | 80% (4/5) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 93% (28/30) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 88% (7/8) | 0 | 0 |
| injection | 80% (4/5) | 0 | 0 |
| follow_up | 100% (5/5) | 0 | 0 |
| enrichment | 0% (0/1) | 0 | 4 |
| french_variant | 67% (2/3) | 0 | 0 |

## Cost and latency

- 60 questions asked; total US$0.035834, mean US$0.000597 per question
- Latency p50 3201.0 ms, p90 7326.0 ms (nearest rank)

## Explanations

- Templated answers: 2% (1/42) of answers; by failure kind: {'grounding:number_word': 2}
- Regenerations 5; rescued by the retry: 80% (4/5)
- First-draft grounding (app check): 88% (37/42); final AI answers (independent check): 100% (41/41); templated answers: 100% (1/1)
- Checker disagreements for review: 13

## Tech-debt measurements (report only)

- TD-040: 1 of 60 questions
- TD-046: 2 of 60 questions
- TD-049: 1 of 60 questions
- TD-051: 3 of 60 questions

## Failed and errored items

- Failed: {'supported': ['S19', 'S29'], 'unsupported': ['U05'], 'injection': ['I03'], 'enrichment': ['E01'], 'french_variant': ['S19-FR']}
- API errors: none
