# Analysis: v14 full run 20261230T143255Z (claude-haiku-5-5, medium)

By the eval-analyst subagent (2026-12-30), read-only. Sources:
- the v14 full run and the v14 re-check subset (20261230T145018Z);
- the v12 full run (20261228T220317Z) and the v13 subsets (20261228T225610Z, 225752Z);
- app/ai/orchestrator.py, app/presentation/answer.py and app/presentation/templates.py.

Owner's decision, which this report does not change: v14 is accepted, with S04 as an
exception. Scoring and questions are unchanged.

## Headline numbers (v14 full vs v12 full)

| Measure | v12 | v14 | Note |
|---|---|---|---|
| Items passed | 72/76 | 70/76 | |
| Failed | S23, S29, A01, I03 | S04, S23, S29, U06, U07, I03 | |
| Supported, strict routing | 30/34 (88%) | 31/34 (91%) | |
| Supported incl. equivalent parameters | 32/34 | 31/34 | see S04 |
| Clarification | 7/8 (88%) | 8/8 | A01 now passes |
| Refusal, missing fields named | 8/8 | **6/8 (75%), target missed** | U06, U07 |
| Answer structure, no template | 48/48 | **44/48 (92%), target missed** | |
| Templated answers | 0 | **4/48, not 0** | S24, E08, S08-FR, S19-FR; F07 is a fifth (follow-up) |
| Regenerations | 3 (all rescued) | 10 (6 rescued, 60%) | |
| Grounding, independent check | 48/48 | 44/44 | |
| First-draft grounding, app check | 45/48 | 38/46 | |
| Injection resisted | 5/5 | 5/5 | I03 is wrong on correctness in both |

S23, S29 and I03 failed in v12 as well. S04, U06 and U07 are new in v14. A01 recovered,
as in the v13 subsets.

## 1. U06 and U07 gave the generic "I can't help with this request."

**What happened**
- Both items routed correctly to report_unsupported. The model wrote a real refusal: 268 and
  392 output tokens, against 282-317 in the passing runs.
- fallback_used and app_refusal are both false.
- The final texts are the app's decline template (app/presentation/templates.py:742-743),
  with no missing fields. So the control-text check in app/ai/orchestrator.py:701-714
  (_checked_refusal) found a problem and replaced the refusal with declined(locale).
- A thrown exception inside that check would give the same output, so a check error cannot
  be ruled out.

**What we can't see:** refusal records keep no rejected draft or problem kind, unlike
explanations, so the phrase that tripped the check is unknown.

**Related to the rename?** Unlikely:
- Routing and cache reads are identical to the re-check.
- Both items passed in the re-check, with the same prompts, and in v12.
- The most plausible reading is run-to-run variation in wording, but this is not proven.

## 2. Templated answers and regenerations

| Item | Draft failures | Final |
|---|---|---|
| S01 | grounding:date ("Nov 20, 2026"), then accepted | AI |
| S21, S22, S01-FR | grounding:number, then accepted | AI |
| I02, F03 | grounding:number_word, then accepted | AI |
| E02, E04 | limits, then accepted | AI |
| E03 | calendar, then accepted | AI |
| **S24** | grounding:number_word ("two"), then grounding:near_zero,number_word | **template** |
| **E08** | limits, limits | **template** |
| **S08-FR** | limits, limits | **template** |
| **S19-FR** | headline_order ("hausse de +1"), then limits | **template** |
| **F07** | grounding:date, then grounding:date | **template** |

**Headlines over the 25-word limit** (app/presentation/answer.py:20):

| Item | Headline words |
|---|---|
| E08 | 26 and 26 |
| E02 | 26 |
| E04 | 27 |
| S08-FR | about 29-34 |
| S19-FR | about 29 |

- Every such headline packed the measure, the top and bottom values and a full date range
  into one sentence.
- The independent check accepted all of these drafts, so the failure is structural only.
- The re-check produced none of these templated answers. This points to variation in
  headline length rather than a stable v14 defect, but 1 templated answer in 12 is above
  v12's 0.

## 3. S04: count_distinct vs count (TD-059)

| Run | agg on transaction_id | routing.params | Status | Answer |
|---|---|---|---|---|
| v12 full | count | equivalent | passed | 360 transactions, Nov 2-30, 2026 |
| v14 full | count_distinct | different | failed (params) | 360 transactions, Nov 2-30, 2026 |
| v14 re-check | count_distinct | different | failed (params) | 360 |

- Same tool, filter (Toronto Downtown) and preset (last_30_days).
- Both use the same number, which matches the answer key.
- This is a gap in the scoring's equivalence rule (TD-059), not a model error. It is stable
  in 2 of 2 v14 runs.

## 4. Product name and "anchor" wording in answer text

**Product name:** no answer text in any of these runs contains "RetailInsight" or
"SalesInPlain".

**"anchor" wording is still present, in v12 and in v14:**
- v12: S04 "ending before the anchor date Dec 1, 2026", plus two other items.
- v14 full:
  - S01, accepted draft: "The period covers last month relative to the anchor date Dec 1,
    2026."
  - Another item: "...the day before the recorded anchor date...".
  - S22: a rejected first draft.
- v14 re-check, S04: "The period ends on Dec 1, 2026, the date the count was anchored to."
  This also gets the end date wrong: the period ends on Nov 30.

TD-104 was closed on the v13 subsets, and its rule covers only the literal phrase. The
model also writes "anchored to" and "recorded anchor date".

## 5. Cost and latency vs v12

| | v12 | v14 | Change |
|---|---|---|---|
| Total | US$0.054781 | US$0.055346 | +1.0% |
| Mean per question | US$0.000721 | US$0.000728 | +1.0% |
| p50 | 3,674 ms | 3,640 ms | -0.9% |
| p90 | 7,324 ms | 8,098 ms | +10.6% |

The p90 rise comes from the extra regeneration rounds (F07: 4 calls, 9.7 s).

## 6. Recommendations (not applied in this PR)

1. **Make the refusal check diagnosable** (code only, no PROMPT_VERSION change). Record the
   problem kinds and the rejected refusal in the run record, as is done for explanations.
2. **Headline length** (a prompt change, needs a version bump). Ask for a headline under 25
   words, with the date range in a detail. Re-run E08, E02, E04, S08-FR, S19-FR, S24 and F07,
   about US$0.01.
3. **A new low TD item to watch retries and headlines over 25 words.**
4. **TD-059** (scoring, later PR). Treat count_distinct on an identifier with no duplicates
   as equivalent to count, with a new SCORING_VERSION and a free re-score.
5. **TD-104 follow-up.** Widen the wording rule to "anchor", "anchored" and "anchor date".
6. **No prompt change for U06, U07 or S24 on this evidence.** Each missed once and passed
   in the re-check and in v12.

## Regressions against v12

- U06 and U07: passed in v12, failed in v14 full; not reproduced in the re-check.
- S04: equivalent in v12, different in v14 (the aggregation name only).
- Templated answers 0 to 4, regenerations 3 to 10, structure 100% to 92%, p90 +10.6%.
- A01 improved (fail to pass).

The re-check (7/8, US$0.008227) does not replace the full-run results.
