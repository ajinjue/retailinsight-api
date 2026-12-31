# SalesInPlain - backend (repository salesinplain-api; local folder retailinsight-api)

FastAPI + pandas backend and AI orchestration for a retail data assistant. The frontend is a
separate Lovable project (repository salesinplain-web): never edit it. Contracts with it: openapi.json
(generated) and db/migrations/ (applied through Lovable; visible here read-only through the
supabase-dev MCP server).

## Source of truth
docs/PRD.md holds the requirements. Read only the sections a task needs:
- Data model and memory: 9 | Tools, parameters, date anchoring, result contract: 10.2-10.7
- Data preparation: 10.8 | LLM configuration: 10.9 | Architecture and API: 11 | Security: 12
- Limits, platforms and cost: 13-14 | Tests, refactoring, automation, readiness: 15
Progress: docs/STATUS.md. Decisions: docs/build-log.md. Known shortcuts: docs/tech-debt.md.
Folder rules: the CLAUDE.md files in app/analytics, app/ai, app/presentation, eval, db and
tests.

## Stack
Python 3.12, uv, FastAPI, Pydantic v2, pydantic-settings, pandas, NumPy, SciPy, PyArrow,
openpyxl, holidays, psycopg[binary,pool] 3, tzdata, babel, PyJWT[crypto], httpx, anthropic
(official SDK), pytest, pytest-cov, hypothesis, ruff, mypy. Request/response models live in
app/schemas (they define openapi.json).

## Non-negotiable rules
- The backend is the trust boundary: verify the Supabase JWT on every /api route.
- The DB connection and the Supabase secret key bypass RLS: every query goes through app/db
  repository functions that take user_id and enforce ownership (or is_demo for reads).
- Guests (JWT claim is_anonymous) may not upload, prepare (clean or enrich), edit columns or
  delete datasets. They may rename and delete their own conversations.
- All numbers come from deterministic tools in app/analytics/tools. The LLM never computes
  numbers and no generated code is ever executed.
- Send the LLM metadata and bounded results only (<= 50 rows); dataset and business-profile
  text are untrusted data.
- Values users or the LLM see are formatted only by app/presentation/format.py; AI text
  reaches users only as sanitised plain-text fields of the structured answer.
- Secrets only through app/config.py as SecretStr. Never commit .env.
- Endpoints that run pandas are plain "def". Startup never contacts external services.
- Every external call has an explicit timeout and a tested failure path that returns the
  Appendix C error shape. Never swallow exceptions or leave partial state.
- Questions carry a client_message_id: a repeat returns the saved answer without a new LLM
  call.

## Definition of done
1. ruff, mypy and the fast tests pass (the Stop hook checks this; CI repeats it with coverage
   and the completeness check).
2. Security-relevant change (auth, db, storage, usage, api, migrations, CORS)? Ask the
   security-reviewer subagent.
3. API routes or app/schemas changed? Run /regenerate-api-types.
4. Notable decision? Append it to docs/build-log.md. End of a phase? Run /phase-check.

## Change rules
- Refactoring changes structure, never behaviour: use /refactor. A changed behaviour
  fingerprint (scripts/fingerprints.py) means a behaviour change: use /regenerate-api-types,
  /run-eval or /schema-change instead.
- If a change is hard, refactor first to make it easy, as its own commit.
- A shortcut goes into docs/tech-debt.md as TD-nnn. A TODO or a complexity noqa must cite an
  open TD id (scripts/check_completeness.py enforces this).
- When a change fixes a TD item, update its status in docs/tech-debt.md in the same pull
  request.
- When a review finding is fixed in another repository, update its status in docs/reviews in
  the same pull request that records the fix.
- Dependencies: ask before adding one. Justify it, prefer the standard library, and confirm
  the package exists, is maintained and is widely used (AI tools can invent package names).
  Add it on a branch with a pull request so dependency review runs.
- Run git branch --show-current before every commit; never commit on main (branch first).
  main is protected on GitHub: every change goes through a pull request with CI passing.

## Automation policy
Deterministic, free checks run automatically. Anything that costs money (real Claude API
calls), deploys or merges, touches Lovable, or needs judgement waits for the owner: never add
automation that does these on its own (no Claude API calls in CI), and ask before triggering
workflows or merging or editing pull requests. Product policies approved in the PRD (caps,
guest purge) run automatically as runtime behaviour.

## Cross-platform rules (Windows for development; Linux in CI and production)
- Local files: pathlib.Path. Storage object keys and URLs: "/"-joined strings, never Path.
- Open text with encoding="utf-8"; write generated files with newline="\n", sorted keys and a
  trailing newline; normalise line endings before hashing or comparing.
- Lowercase snake_case module and file names; imports must match the exact case.
- Time zones via zoneinfo with tzdata; number and date display via Babel, never the
  OS-dependent
  locale module.
- Uploads are processed in memory (BytesIO). Scripts are Python so they run on every OS.

## Logging
INFO one line per request; WARNING for handled degradations (retries, templated answers,
fallbacks); ERROR via logger.exception with the request id. Never log question text,
comments, file contents, tokens or keys.

## Workspace
- Hooks: session context at start, secrets blocked, every edit formatted and linted, quality
  gate before finishing. Never work around a hook; fix the cause or tell the owner.
- Subagents: security-reviewer and readiness-reviewer (at phase checks and releases),
  answer-key-verifier, eval-analyst, docs-writer.
- Skills: /add-analytical-tool, /schema-change, /run-eval, /regenerate-api-types,
  /phase-check, /refactor, /review-feedback, /release.
- MCP: supabase-dev = the development project, read-only. Never point it at the demo project.

## Memory upkeep
When you learn a lasting rule, propose a one-line addition to the most specific CLAUDE.md and
wait for approval. Keep this file under about 120 lines.

## Commands
- Run: uv run uvicorn app.main:app --reload --port 8000
- Test: uv run pytest -q   (markers: slow; db = needs the development database)
- Lint and types: uv run ruff check . && uv run mypy app
- Coverage: uv run pytest --cov=app --cov-branch --cov-report=json -q, then
  uv run python scripts/check_coverage.py
- Checks (uv run python scripts/...): fingerprints.py, check_completeness.py,
  check_migrations.py --lint, check_frontend_types.py, container_smoke.py
- Real Claude API calls (owner-approved only): uv run python eval/run_eval.py --live ...
