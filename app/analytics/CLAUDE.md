# Analytics engine rules
- Tools are pure functions: (DataFrame, validated params) -> result contract (PRD 10.7). No
  I/O, no database,
  no LLM calls, no global state.
- The tool registry is the allowlist. Add or change tools only with /add-analytical-tool.
- Results never contain NaN or infinity: convert them to None in the result contract. An
  unknown business time
  zone falls back to America/Toronto with a warning. Date presets use calendar dates, so
  daylight-saving changes
  cannot shift a period.
- Parameters are Pydantic models with dataset-aware validation (params.py). Presets resolve
  against the anchor date (PRD 10.5): today in chat (D48), the data's last date for /analyze
  and the app's buttons.
- The chart type comes from charts.py rules, never from the LLM.
- Every tool has unit tests, property-based tests for its invariants (Hypothesis) and
  answer-key coverage.
  Never edit eval/answer_key.json by hand.
- Coverage target for this folder: 85% (lines and branches).
