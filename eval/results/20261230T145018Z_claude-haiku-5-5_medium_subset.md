# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-30T14:50:18+00:00; prompt version v14; filter S04,U06,U07,S24,E08,S08-FR,S19-FR,F07 (subset)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 50% (1/2) | no |
| Numerical accuracy when routed correctly | 100% | 100% (1/1) | yes |
| Clarification (ambiguous) | 85% | n/a (0 questions) | n/a |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (2/2) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (5/5) | yes |
| Answer structure without the template | 95% | 100% (5/5) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (3/3) | yes |
| Formatting fr-CA (AI answers) | 100% | 100% (2/2) | yes |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 50% (1/2) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 50% (1/2) | 0 | 0 |
| ambiguous | n/a (0 questions) | 0 | 0 |
| unsupported | 100% (2/2) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | 100% (1/1) | 0 | 0 |
| enrichment | 100% (1/1) | 0 | 0 |
| no_data | n/a (0 questions) | 0 | 0 |
| french_variant | 100% (2/2) | 0 | 0 |

## Cost and latency

- 8 questions asked; total US$0.008227, mean US$0.001028 per question
- Latency p50 5174.0 ms, p90 11955.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/5) of answers; by failure kind: none
- Regenerations 4; rescued by the retry: 100% (4/4)
- First-draft grounding (app check): 33% (1/3); final AI answers (independent check): 100% (5/5); templated answers: n/a (0 questions)
- Checker disagreements for review: 2

## Tech-debt measurements (report only)

- TD-040: 0 of 8 questions
- TD-046: 0 of 8 questions
- TD-049: 0 of 8 questions
- TD-051: 0 of 8 questions

## Failed and errored items

- Failed: {'supported': ['S04']}
- API errors: none
