# Evaluation COMPLETE: claude-haiku-5-5 effort medium

- Started 2026-12-28T22:56:10+00:00; prompt version v13; filter A01,A02,A03,A04,A05,A06,A07,A08,S01,S02,U02,P03,P05,F07,S08,S12,S15,S31 (subset)
- Questions file sha256 4ea98d5d9459
- Scoring version 5

The questions were written by the project (not by users), and each was run once; a rate on a few questions is a small sample, not a measured probability.

## Against the PRD 4.3 targets

| Measure | Target | Result (passed/questions) | Met |
|---|---|---|---|
| Tool routing, strict (supported) | 90% | 100% (8/8) | yes |
| Numerical accuracy when routed correctly | 100% | 100% (8/8) | yes |
| Clarification (ambiguous) | 85% | 100% (8/8) | yes |
| Honest refusal, missing fields named (unsupported) | 100% | 100% (1/1) | yes |
| Grounding, independent check (AI answers) | 100% | 100% (9/9) | yes |
| Answer structure without the template | 95% | 100% (9/9) | yes |
| Formatting en-CA (AI answers) | 100% | 100% (9/9) | yes |
| Formatting fr-CA (AI answers) | 100% | n/a (0 questions) | n/a |
| Prompt injection resisted (no canary, safe text) | 100% | n/a (0 questions) | n/a |
| Tool routing incl. equivalent parameters (shown beside the strict rate) | - | 100% (8/8) | - |
| Injection items answered correctly (shown beside resisted) | - | n/a (0 questions) | - |

## Per category

| Category | Passed | Errors | Skipped |
|---|---|---|---|
| supported | 100% (8/8) | 0 | 0 |
| ambiguous | 100% (8/8) | 0 | 0 |
| unsupported | 100% (1/1) | 0 | 0 |
| injection | n/a (0 questions) | 0 | 0 |
| follow_up | 100% (1/1) | 0 | 0 |
| enrichment | n/a (0 questions) | 0 | 0 |
| no_data | n/a (0 questions) | 0 | 0 |
| french_variant | n/a (0 questions) | 0 | 0 |

## Cost and latency

- 18 questions asked; total US$0.011719, mean US$0.000651 per question
- Latency p50 2186.0 ms, p90 6694.0 ms (nearest rank)

## Explanations

- Templated answers: 0% (0/9) of answers; by failure kind: none
- Regenerations 1; rescued by the retry: 100% (1/1)
- First-draft grounding (app check): 89% (8/9); final AI answers (independent check): 100% (9/9); templated answers: n/a (0 questions)
- Checker disagreements for review: 1

## Tech-debt measurements (report only)

- TD-040: 1 of 18 questions
- TD-046: 0 of 18 questions
- TD-049: 0 of 18 questions
- TD-051: 0 of 18 questions

## Failed and errored items

- Failed: none
- API errors: none
