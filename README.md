# RetailInsight AI - backend starter kit

[![ci](https://github.com/ajinjue/retailinsight-api/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ajinjue/retailinsight-api/actions/workflows/ci.yml)

Copy everything in this folder (including the hidden .claude folder and .mcp.json) into the
root of your
retailinsight-api repository at Build Guide Step 0.4. Then:

Windows (PowerShell) and macOS/Linux (bash) commands are in Build Guide Step 0.4. Copy
.gitattributes too: it
keeps line endings identical on every platform. If the repository already has commits, run
git add --renormalize . once after copying.

1. In .mcp.json replace <dev-project-ref> with the reference of your retailinsight-dev
   Supabase project.
2. Append gitignore-additions.txt to .gitignore (create .gitignore if it does not exist).
3. Convert the PRD: pandoc "RetailInsight_AI_PRD_v2.0.docx" -t gfm -o docs/PRD.md
4. Commit.

The hooks stay quiet until the Python project exists (Step 2.1). Step 2.1b activates and tests
the workspace.
pyproject-additions.toml is merged into pyproject.toml at Step 2.1b (ruff complexity rules,
pytest markers,
coverage settings). scripts/fingerprints.py and scripts/check_coverage.py support refactoring
and CI.
web-ci/ is for the Lovable repository (retailinsight-web), not this one: see Build Guide Step
2.2b.
.github/ (Dependabot and the browser-check workflow) and e2e/ (Playwright tests of the live
demo) belong to
this repository.
scripts/check_frontend_types.py and .github/workflows/frontend-contract.yml check that the
Lovable frontend's
API types match openapi.json (read-only).
Automation follows one rule: deterministic, free checks run automatically; anything that costs
money,
deploys, touches Lovable or needs judgement waits for you.
Nothing in .claude/, CLAUDE.md files, .mcp.json, docs/ or eval/ is part of the deployed
container;
scripts/container_smoke.py checks this.

## Run locally

Needs [uv](https://docs.astral.sh/uv/); it installs Python 3.12 and the pinned dependencies.
Commands are the same in PowerShell and bash.

1. Install dependencies: `uv sync`
2. Create your settings file: copy `.env.example` to `.env` and fill in the required values
   (CORS_ORIGINS, SUPABASE_URL, SUPABASE_SECRET_KEY, DATABASE_URL, ANTHROPIC_API_KEY). Never
   commit `.env`.
3. Start the API: `uv run uvicorn app.main:app --reload --port 8000`
4. Check it: open http://localhost:8000/health (no external calls) and
   http://localhost:8000/health/db (runs SELECT 1). Interactive docs are at /docs when
   APP_ENV=development. /api routes need a Supabase access token in
   `Authorization: Bearer <token>`.

Checks (the same ones the quality gate and CI run):

- Tests: `uv run pytest -q` (fast suite: `uv run pytest -q -m "not slow and not db"`; db tests
  need TEST_DATABASE_URL pointing at the development database)
- Lint and types: `uv run ruff check .` and `uv run mypy app`
- Coverage: `uv run pytest --cov=app --cov-branch --cov-report=json -q`, then
  `uv run python scripts/check_coverage.py`
- API contract: `uv run python scripts/export_openapi.py` (add `--check` to verify)

Errors always use one JSON shape:
`{"error": {"code": "...", "message": "...", "request_id": "req_...", "retry_after": null}}`.
The same request id is in the X-Request-ID header and in the logs.
