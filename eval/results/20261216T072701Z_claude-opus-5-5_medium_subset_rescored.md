# Evaluation COMPLETE: claude-opus-5-5 effort medium

- Started 2026-12-16T07:27:01+00:00; prompt version v7; filter F01,A03,A07 (subset)
- Questions file sha256 2d6e2611ab60
- Scoring version 4
- Re-scored from 20261216T072701Z_claude-opus-5-5_medium_subset.json: Re-scored without API calls from the saved parameters and texts; the explanation drafts' independent verdicts and control items (clarification, refusal) keep their first scoring.

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | n/a (0 questions) | n/a |
| Numerical accuracy when routed correctly | 100% | n/a (0 questions) | n/a |
| Clarification (ambiguous) | 85% | 100% (2/2) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | n/a (0 questions) | n/a |
| Grounding, independent check (AI answers) | 100% | 0% (0/1) | no |
| Answer structure without the template | 95% | 100% (1/1) | yes |
| Formatting en-CA (AI answers) | 100% | 0% (0/1) | no |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | n/a (0 questions) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | n/a (0 questions) | 0 | 0 |
| ambiguous | 100% (2/2) | 0 | 0 |
| unsupported | n/a (0 questions) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | 100% (1/1) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 3 questions asked; total US$0.093893, mean US$0.031298 per question
- Latency p50 3009.0 ms, p90 7023.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/1) of answers; by failure kind: none
- Regenerations 0; rescued by the retry: n/a (0 questions)
- First-draft grounding (app check): 100% (1/1); final AI answers (independent check): 0% (0/1); templated answers: n/a (0 questions)
- Checker disagreements for review: 2

## Tech-debt measurements (report only)

- TD-040: 0 of 3 questions
- TD-046: 0 of 3 questions
- TD-049: 0 of 3 questions
- TD-051: 1 of 3 questions

## Failed and errored items

- Failed: none
- API errors: none
