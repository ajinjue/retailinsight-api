---
name: add-analytical-tool
description: Checklist for adding or changing an analytical tool so the PRD, code, schemas, tests and evaluation stay consistent.
argument-hint: <tool_name> <one-line purpose>
---
Add or change the analytical tool: $ARGUMENTS
1. Confirm the tool is in the canonical list in docs/PRD.md section 10.2. If it is new, stop
   and ask me to update the
   PRD (sections 10.2 and 10.3) first.
2. If tool_template.py and test_template.py exist in this skill's folder, start from them.
3. Parameter model (Pydantic, strict types, dataset-aware validation) in
   app/analytics/params.py or the tool module.
4. Pure function in app/analytics/tools/<tool_name>.py returning the PRD 10.7 result contract,
   with warnings and a
   chart_spec from app/analytics/charts.py.
5. Register it in the tool registry (the allowlist) and check the generated strict JSON schema
   used by app/ai
   (additionalProperties false, required fields). A changed tool description means bumping
   PROMPT_VERSION.
6. Unit tests in tests/analytics/test_<tool_name>.py: normal case, empty result, invalid
   column, wrong type,
   boundary dates; plus Hypothesis property tests for the tool's invariants (see
   tests/CLAUDE.md).
7. Ask the answer-key-verifier subagent to add expected answers for at least two questions
   that use the tool.
8. Add matching items to eval/questions.yaml (supported, plus one ambiguous or unsupported
   variant).
9. Run uv run pytest -q, ruff and mypy.
10. After the first tool is finished, save cleaned copies of it and its test as
    tool_template.py and
    test_template.py in this skill's folder.
11. Summarise the change and run /regenerate-api-types if the API changed.
