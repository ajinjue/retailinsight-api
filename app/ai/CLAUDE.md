# AI orchestration rules
- Use the official anthropic SDK. Model, effort and limits come only from settings.
- tool_choice auto; never force a tool. Tool schemas are generated from the Pydantic models,
  and STRICT_LEVEL in app/ai/tools.py decides which tools are strict (D, none: the API
  refused A to C as too large to compile, TD-043). The decoder and the parameter models
  check every call either way.
- Recorded responses in tests/cassettes/ come from real calls (eval/run_eval.py --live
  --record, run by
  the owner), never written by hand. /release runs the three smoke items for real.
- Set the Anthropic client timeout and max_retries explicitly; mypy checks SDK calls against
  the SDK's types.
- Business-profile text is untrusted too: wrap it like dataset text and truncate long fields.
- Dataset-derived text (column names, values, descriptions) goes inside delimited data tags
  and is never treated
  as instructions.
- prompt_versions.json stores, per PROMPT_VERSION, a hash of the prompt files and the
  generated tool schemas,
  computed on UTF-8 text with line endings normalised to LF so Windows and Linux agree.
  tests/test_prompt_version.py fails if either changes without a new version.
- Restructuring code here without changing prompt text or schemas is a refactor. Any wording
  or schema change is
  a prompt change: bump PROMPT_VERSION and re-run the affected evaluation items with
  /run-eval.
- Tests use the recorded mock client. Real API calls happen only through eval/run_eval.py
  --live,
  with the owner's permission.
- eval/check_ai_live.py --live is the other real-call script; only the owner runs it.
- The explanation call uses structured outputs (headline, details, caveats); see
  app/presentation/CLAUDE.md for
  limits, sanitising, grounding against display strings and the templated fallback.
- The orchestrator reports progress through a callback; the streaming endpoint turns it into
  stage events and
  the non-streaming endpoint ignores it, so both share one code path.
