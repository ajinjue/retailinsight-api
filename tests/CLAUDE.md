# Testing rules
- Test public behaviour, not private helpers: analytical tools through the registry and the
  result contract,
  the API through FastAPI's TestClient, data access through app/db repository functions. Tests
  written this way
  survive refactoring.
- Mock only external services (Anthropic, Supabase Storage, the clock). Never mock our own
  modules. One exception: a test may patch our own module only to inject a fault that cannot
  be caused from outside, and must assert the resulting ERROR log or error response (TD-096).
- Failure-path tests for every external dependency: database unavailable or slow, Storage
  error, JWKS endpoint
  unreachable, Anthropic timeout, 429 and 5xx. Each returns the Appendix C error shape and
  leaves no partial state.
- Edge-case fixtures: blank, duplicate and emoji column names; NaN and infinite values; very
  long text; dates
  around daylight-saving changes; a double-submitted question (same client_message_id).
- Write hidden or control characters in test sources as `\uXXXX` escapes, never as the literal
  character (editors and diffs hide them, and a literal U+2028 breaks the line).
- Build token- or key-shaped test strings at run time; CI's gitleaks scan reads the full
  history.
- Mutation testing (weekly, report-only) checks that tests for app/analytics, app/preparation,
  app/auth and
  app/db would catch real bugs; surviving mutants point to weak assertions.
- Property-based tests (Hypothesis) for invariants, for example: group totals sum to the
  overall total;
  top_bottom_n returns at most n rows in sorted order; cleaning never adds rows; enrichment
  adds columns but never
  changes row counts or existing values; date presets always resolve to start <= end within
  the data.
- Hypothesis profiles live in tests/conftest.py: "dev" (50 examples) by default, "ci" (200) in
  CI.
- Markers: slow; db (needs the development database). Real API calls never run under pytest.
- db-marked tests read TEST_DATABASE_URL from the environment only; Claude Code cannot read
  .env, so the owner runs `uv run --env-file .env pytest -q -m db`.
- Platform-independent tests: use tmp_path, pathlib and explicit encoding="utf-8"; never
  hard-code separators or
  absolute paths. CI runs the fast suite on Ubuntu (like production) and Windows (like the
  development PC).
- Upload fixtures cover files from different systems: CRLF line endings, UTF-8 with BOM,
  Windows-1252 (Excel
  "CSV" on Windows), semicolon delimiters with decimal commas (French-Canadian and European
  Excel), tab-separated
  text, and .xlsx files written by different tools.
- Fixtures in tests/fixtures/ are behaviour fingerprints: change them only for an intended
  behaviour change.
- Coverage targets (scripts/check_coverage.py): 80% overall; 85% for app/analytics,
  app/preparation,
  app/profiling, app/auth, app/db and app/usage. Never lower a target without a decision-log
  entry.
- Presentation tests: format.py per locale, including the property that parsing a formatted
  value with the same
  locale returns the rounded value; sanitize.py with HTML, Markdown-link, image, URL and
  control-character
  payloads; CSV formula neutralisation; streaming event order through TestClient.
- Missing tests before a refactor? Write characterisation tests that pin current behaviour,
  commit them first.
