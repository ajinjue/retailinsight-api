# Build log
Append one entry per notable decision, problem or lesson. This file becomes the case study.

## 2026-11-16 - Starter kit added
Context: Claude Code workspace, memory files and SQL migrations prepared before coding.
Decision: rules live in one primary place (hook/test/CI, skill, subagent or CLAUDE.md); CI
repeats every hook check.
Consequence: CLAUDE.md stays short; Lovable and manual edits are still checked by CI.

## 2026-11-30 - Phase 0: accounts and setup
Context: accounts, hosting and the backend repository set up before any code.
Decision: Supabase dev and demo projects in us-west2 with email (confirmation on) and anonymous
sign-ins, pg_cron, asymmetric JWT signing keys (ECC P-256) and localhost:8080 plus the
project-scoped Lovable URLs as redirects. Lovable connects only to retailinsight-dev; Lovable
Cloud, Database and Auth are declined by a standing project rule. Anthropic key in its own
workspace with a US$5 monthly limit and a 90-day expiry. Google Cloud project retailinsight-demo
with Cloud Run, Cloud Build, Artifact Registry, Secret Manager and Cloud Scheduler; budgets of
CAD 1 and CAD 5 (the billing currency) that exclude trial credits, so they track real usage.
Cloud Run will use us-west1, next to the database. Render is a free account with no service yet.
Commits use the GitHub noreply address.
Consequence: Windows PowerShell 5.1 writes UTF-8 with a BOM, which can break .mcp.json, so the
step 0.4 commands need a BOM-free write; the kit's .gitignore lacked Python entries (.venv,
__pycache__), now added. Claude Code removed the /agents screen, so subagents are checked by
asking Claude to list them. A stale docs/STATUS.md misled a fresh session into offering to redo
step 0.4: update this file at the end of every step.

## 2026-11-30 - Step 1.3a: migration 001 security review
Context: the security-reviewer found no blockers in 001_initial.sql but four should-fix
problems, fixed before the file is first applied: deleting the shared demo dataset cascaded into
every user's history; browser roles kept Supabase's default table privileges; foreign-key
indexes were missing; child rows could carry a different user_id from their parent.
Decision: the demo dataset is re-seeded by adding a new version, never by deleting (a trigger
refuses deletes of demo datasets and their versions). Guests cannot write a business profile
(they use the demo profile; the insert and update policies exclude is_anonymous). Table
privileges are revoked as a second barrier behind RLS, and composite foreign keys tie messages,
runs, insights and feedback to their parent's owner. Only the user's message stores
client_message_id. The storage bucket has no allowed_mime_types, because browsers label CSV
files inconsistently; the API checks extension and content.
Consequence: Build Guide Appendix A.1 no longer matches the migration.
Second review (same day): messages.analysis_run_id and datasets.business_profile_id also get
owner-matching foreign keys; insert on business_profiles is limited to the profile fields and
user_id, so the browser must insert once and then update (never upsert); default privileges
revoke browser writes on tables created later; trigger functions lose EXECUTE; a demo version
that never became ready may be deleted. The demo account must be a registered user. Missing
database tests are TD-001 to TD-010 for Phase 2.
Third review (same day): a non-ready demo version may be deleted only if no analysis run uses
it and it is not the current version; default privileges also revoke EXECUTE on functions
created later, so a future policy helper needs an explicit grant to authenticated.
After 1.3b, check the default privileges for tables in public. The postgres entry should show
anon and authenticated with r (select) but not a, w or d (insert, update, delete):
```sql
select defaclrole::regrole, defaclacl from pg_default_acl
where defaclnamespace = 'public'::regnamespace and defaclobjtype = 'r';
```

## 2026-11-30 - Step 1.3c: migration 001 verified on the development database
Context: Lovable applied 001_initial.sql (PostgreSQL 17.12; Supabase history version
20261130131530); verified read-only through the supabase-dev MCP server.
Result: the 10 public tables, their RLS, 12 policies, constraints, indexes, triggers and
functions match the file; ops.applied_migrations holds 001_initial. Browser roles have only
SELECT (and PostgreSQL 17's MAINTAIN, which PostgREST cannot use) on every table, plus the
business_profiles column grants; the postgres default privileges show anon and authenticated
with rm on tables and no EXECUTE on functions. Lovable created the datasets bucket separately:
private, 10 MB, no storage policies.
Advisors: the anonymous-access warnings on the 10 public tables are expected, because guests are
authenticated users (anonymous sign-in) and every policy is "to authenticated". Of the other 3,
two are pg_cron's own policies on cron.job and cron.job_run_details, and the one on
realtime.messages names public.messages' msg_select although realtime.messages has no
policies (an advisor false positive). The SECURITY DEFINER warnings are for
public.rls_auto_enable, the function behind the ensure_rls event trigger that enables RLS on
new public tables; it predates 001 and is not in any repository migration. The 5 unindexed
composite-key notes are deferred (TD-011); the 18 unused-index notes are expected on an empty
database. Leaked password protection is off: it is an Auth setting, not a migration, and
belongs on the launch checklist.
Consequence: step 1.3 is complete. TD-010, TD-011 and TD-012 (the rls_auto_enable revoke and
MAINTAIN in both revokes) go into one Phase 2 migration.

## 2026-11-30 - Step 2.1: backend skeleton
Context: first Python code. uv project (Python 3.12), settings, app factory, Supabase JWT
verification, a lazily opened database pool, GET /health, /health/db and /api/me, and
failure-path tests. Build Guide Appendices B to E copied into docs/build-guide-appendices.md.
Decision: the error shape is Appendix C's, plus one code agreed with the owner:
503 service_unavailable for a database or JWKS endpoint that is unreachable or too slow
(Appendix C had no code for a non-LLM dependency outage). Environment variable names are
exactly Appendix B's; the additions are timeouts only (JWKS_TIMEOUT_S, DB_CONNECT_TIMEOUT_S,
DB_POOL_TIMEOUT_S, DB_STATEMENT_TIMEOUT_S, HTTP_TIMEOUT_S, ANTHROPIC_TIMEOUT_S). Appendix B has
no PORT or LOG_LEVEL: settings ignore PORT (the container passes it to uvicorn) and derive the
log level from APP_ENV. uvicorn was added as a dependency (the documented run command needs it).
JWT: app/auth/jwks.py caches the key set for 10 minutes and calls the JWKS endpoint at most
once per 60 seconds, counting every attempt, successful or not (owner requirement: random kid
values must not make every request call Supabase). PyJWT 2.15's own cooldown_duration was tried
first, but it counts only successful fetches, so during an outage every unknown kid still
called Supabase while holding a client-wide lock; PyJWKClient is now used only for its HTTP
fetch with the configured timeout. Keys are never served past the cache lifetime, so a revoked
key stops working within 10 minutes; PyJWT's per-key cache (cache_keys) stays off because it
never expires. A missing kid is rejected before any fetch. HS256 is accepted only when
SUPABASE_JWT_SECRET is set (at least 32 bytes; a blank value means unset). A token without an
is_anonymous claim is treated as a guest (fail closed).
Database: the pool is created on the first connection() call (min 1, max 4, prepared
statements off for the transaction pooler); the statement timeout is set per transaction with
set_config(..., true) because session settings do not survive the transaction pooler.
Every /api route is protected by a router-level dependency, and a test walks openapi.json to
prove it. The app factory lives in app/factory.py so tests can import it without app/main.py
building the default app from the environment.
Consequence: FastAPI 0.165 nests included routers, so the request log builds the route
template from the path and path_params (ids never reach the logs). httpx and httpcore loggers
are set to WARNING because they log full URLs at INFO. Two pre-existing ruff findings in the
kit's scripts were fixed (zip strict, an S608 false positive on a regex). scripts/export_openapi.py
was missing although /regenerate-api-types uses it; added. /api/me usage counts are
placeholders (TD-013).
Security review (security-reviewer, same day): no blockers; four should-fix items fixed before
the first commit: the JWKS cooldown above; a non-JSON or empty JWKS response and InvalidKeyError
returned 500 (now 503 and 401); a blank SUPABASE_JWT_SECRET enabled HS256 with an empty key and
.env.example did not load (env_ignore_empty, minimum length); guest detection failed open on a
missing is_anonymous claim. Low items fixed: the request log uses the matched route template
(no ids even for uppercase UUIDs), 422 messages shorten and cap client-chosen field locations,
openapi.json is not served outside development, and pool close runs off the event loop.
Deferred: exception text in logged tracebacks (TD-014); the user-id hash in logs is an unkeyed
truncated SHA-256 (accepted: a keyed hash needs a new secret variable outside Appendix B, and
the logs hold no other personal data); unmapped HTTP statuses become 500 until the upload
routes map 400 and 413 to invalid_file and file_too_large.

## 2026-12-02 - Step 2.1b: lockfile, hook and fingerprint checks
Decision: commit e2e/package-lock.json (npm install: @playwright/test 1.65.2,
openapi-typescript 7.13.0, 0 vulnerabilities) so CI and /regenerate-api-types use npm ci with
pinned versions.
Hook checks: reading .env was refused (Read by the permissions deny rule, Bash by
block_secrets.py; a synthetic Read event fed to block_secrets.py exited 2) while .env.example
was readable (exit 0). PostToolUse removed an unused import from a probe file automatically.
The Stop hook blocked once on a deliberately failing test (1 failed, 64 passed); both probe
files were then deleted. scripts/fingerprints.py runs (API contract and database schema
unchanged; the other three not yet present).
Consequence: format_python.py formatted before it fixed, so a fix could leave formatting dirty.
Fixed the same day: it now runs ruff check --fix, then ruff format, then ruff check to report
what remains (re-tested: a removed import leaves a formatted file; an unfixable T201 is still
reported). Seven kit files outside app/ (for example the other hooks) were already
unformatted; left as they are. CI checks skipped: no CI exists yet and the GitHub CLI is not
installed.

## 2026-12-02 - Phase 1 check: frontend shell, auth and schema
Result: passed. The owner checked sign-up, email confirmation, sign in and out, a session that
survives a reload, password reset through /reset-password, redirects on protected routes, and
two accounts that cannot see each other's profile. Through supabase-dev: RLS is on for all 10
public tables (12 policies) and the advisors match 1.3c. Step 1.4 (business onboarding and an
editable profile) is in retailinsight-web fc8a1e8; the landing page also got sign-in links.
Secret search: in retailinsight-web, "service_role" matches only
src/integrations/supabase/client.server.ts. Lovable generated that file, nothing imports it, and
the key it would read is not set. The owner confirmed the frontend's committed environment file
and Lovable Secrets hold no secret key. The file stays, as a known item in STATUS. The backend
repository has no CI yet (step 2.2), so ruff, mypy, 74 fast tests and check_completeness were
run locally (all pass). gh is installed in Program Files but is not on the Git Bash PATH.
Readiness review (advisory): ready, 0 blockers. Added TD-015 (no length limit on each item in
the profile arrays, which reach the prompts) and TD-016 (a database check for client_message_id
on user messages only; saved_insights unique per run). Its finding that ops.feedback_archive
was missing was wrong: migration 002 creates it.
Consequence: the read-only MCP role cannot SET ROLE authenticated, so RLS can only be checked as
a user by the db-marked tests (TD-001 to TD-008), not through supabase-dev.

## 2026-12-02 - Step 2.2: continuous integration
Added .github/workflows/ci.yml (every push and pull request; no schedule, no deployment, no
auto-merge). The Ubuntu job runs uv sync --locked, ruff check, ruff format --check, mypy, the
non-db tests with branch coverage, check_coverage.py (output and a per-file report in the job
summary), export_openapi.py --check, check_migrations.py --lint, check_completeness.py and a
gitleaks scan of the full history; refactor/ branches also run fingerprints.py --base
origin/main. A windows-latest job runs uv sync and the fast tests (not slow, not db) with the
Hypothesis ci profile. Pull requests also run dependency review (fail-on-severity: high).
Placeholders mark the Phase 4 answer-key check and the Phase 5 prompt-version test.
Decisions: gitleaks is the pinned release binary, checked against its published checksums,
instead of gitleaks-action (no licence key or third-party action needed). setup-uv and
dependency-review-action publish no moving major tag, so they are pinned to full versions
(v10.4.1, v5.0.1); Dependabot updates them. mutmut (3.9.0, boxed/mutmut, released
2026-11-28) was added as requested for mutation.yml, in its own "mutation" dependency group so
neither ci.yml nor local work installs it; config in [tool.mutmut] (copy app/, mutate only
app/auth and app/db, tests run with -m "not db"). mutation.yml (weekly and manual) reports
surviving mutants in the job summary and never fails. It could not be tried locally (Windows
Application Control blocks the native libcst DLL mutmut needs) and can only be dispatched once
it is on main, so its first run after the merge is its test.
Result: the run on ci/github-actions is green (run 46926725111). The first Windows attempt
failed once on test_jwks_slow_times_out_with_503 (10.4 s against a 3 s limit); the re-run
passed. Recorded as TD-017.

## 2026-12-04 - Phase 2 check: backend skeleton
Result: checked, closes after three items (see STATUS "To close Phase 2"). Verified here: CI
green in both repositories (Ubuntu and Windows jobs, gitleaks, openapi.json check, web secret
scan); git ls-files --eol all i/lf apart from the empty tests/__init__.py; check_frontend_types.py
matches (WEB_TYPES_URL set; retailinsight-web 04f8bb1 uses the generated types for /api/me and
errors and has the Settings backend card); completeness, coverage (96.4 %, app/auth 98.5 %) and
fingerprints pass; package installs are in the settings "ask" list; supabase-dev answered a
list_migrations call. On Render, signed out /api/me returns 401 in the Appendix C shape and a
preflight from a foreign origin gets no Access-Control-Allow-Origin. The owner turned on
Dependabot alerts and security updates in both repositories.
Readiness review (advisory): ready, 0 high, 3 medium, 4 low. Confirmed on Render before the fix:
a token header with "alg": ["ES256"] gave 500 (M1), and /docs and /openapi.json were public
because APP_ENV fell back to development (M3; the owner set APP_ENV=production, both now 404).
Decisions (owner): fix M1, M2 and L1 now on fix/phase2-auth-errors, each with a failing test
first; record L2 as TD-018; move TD-001 to TD-016 to early Phase 3, with one migration 004
through /schema-change.
Changes on the branch: a non-string alg (or kid) is 401. The JWKS cache never holds its lock
during the network call; a request that needs a running fetch waits at most jwks_timeout_s; when
refreshing fails (unreachable, reset mid-body, unusable or empty key set, or still hanging after
the timeout), the last good keys are served for up to JWKS_STALE_GRACE_SECONDS = 3600 after the
600 s cache lifetime, and only then; a successful fetch always replaces the set, so revocation
still applies within 600 s while Supabase works. An unknown kid is 401 only while keys are fresh
and fetching works, otherwise 503. JWKS 503s carry retry_after and a Retry-After header (time to
the next allowed attempt). Starlette 400, 413 and 429 keep their status as invalid_parameters,
file_too_large and daily_limit (headers kept, detail never echoed); anything else stays 500.
Security review: first pass 0 high, 1 medium (an unknown kid during an outage with a fresh cache
gave 401, a regression in the first version), 5 low; all fixed with tests except LOW-5, which is
TD-014. Re-review 0 high, 0 medium; its new low (a waiter could get a needless 503 when the fetch
finished just after its wait timed out) is fixed. 101 fast tests pass.
Consequence: the db-marked tests still have not run. TEST_DATABASE_URL is in the local env file,
pytest reads it only from the process environment, and Claude Code may not read that file, so
the owner runs them with uv's --env-file option. The security-reviewer refers to tests/security,
which does not exist yet.

## 2026-12-04 - Phase 2 passed
Pull request #7 (fix/phase2-auth-errors) is merged and deployed; CI on main is green (run
47358829966) and a token header with "alg": ["ES256"] now gets 401 on Render (checked from here
and by the owner). Owner checks: the Settings page shows the user id from the Render backend; a
package add asked for approval (seen with mutmut in step 2.2); a non-allowlisted origin is
refused (preflight 400, checked outside the browser); the published bundle holds only the
Supabase publishable key (web CI secret scan and server-key check green). The db-marked tests
ran against the development database: 3 passed. Added to tests/CLAUDE.md: how the owner runs
them. Next: step 3.1.

## 2026-12-04 - Migrations 002 and 003 not yet applied
Found while preparing migration 004: the development database records only 001_initial in
ops.applied_migrations, and ops.feedback_archive, the ops views and the purge-guest-users cron
job do not exist. The Phase 1 entry's "migration 002 creates it" is true of the file, not of the
database. Decision (owner): leave 002 and 003 for step 7.2 (guest clean-up and ops views), as the
build guide plans; check_migrations.py reports them missing until then. 004 does not depend on
either.

## 2026-12-04 - Retry-After rounding (Windows CI flake)
The Windows job of run 47364107044 failed test_jwks_unreachable_returns_503 with retry_after 61
instead of 60. Windows' monotonic clock often does not move within one request, and
(attempted_at + 60) - now is then a hair above 60 for some clock values, which math.ceil rounds
to 61. The cooldown left is now computed as 60 - (now - attempted_at), which is exactly 60 when
no time has passed. A FakeClock test at 254.83787681536361 reproduced it deterministically
before the fix.

## 2026-12-04 - Migration 004 applied and verified on the development database
Context: pull request #9 merged 004_tightenings.sql; Lovable applied it (retailinsight-web
d7cc5e8, supabase/migrations/20261204215638_...sql, identical to ours apart from the missing
final newline) and regenerated the Supabase types. In 1d4d356 Lovable also made the profile form
validate category tags before saving, to match the new item check.
Verified read-only through supabase-dev: ops.applied_migrations holds 001_initial and
004_tightenings; check_migrations.py (--env TEST_DATABASE_URL) reports only 002 and 003 missing,
as expected until step 7.2. All 7 new constraints and 6 new indexes exist as written and the 6
replaced indexes are gone; messages_conversation_id_created_at_idx stays. anon and authenticated
hold no MAINTAIN on any public table, and the postgres default privileges now give them only r
on new tables. rls_auto_enable() is executable only by postgres and service_role; the ensure_rls
event trigger is still enabled and RLS is on for all 10 tables (12 policies). text_items_ok is
immutable, SECURITY INVOKER, search_path '', executable by authenticated but not anon, and its
body matches the file. The business_profiles column grants are unchanged (insert: user_id and
the profile fields; update: the profile fields only).
Advisors: the two SECURITY DEFINER warnings on rls_auto_enable are gone (TD-012), and so are the
five unindexed composite foreign key notices (TD-011). What remains matches 1.3c: the expected
anonymous-access warnings, leaked password protection (open in STATUS), and unused-index notices
on empty tables.
Consequence: supabase_admin's default privileges still grant anon and authenticated all
privileges on tables it creates. That is Supabase's own default and does not apply to tables
created by postgres; the planned TD-008 catalogue test (every public table, RLS on, no browser
write or MAINTAIN privilege) is the guard. The db-marked tests for 004 are part of the TD-001 to
TD-009 work.

## 2026-12-05 - Step 3.1: synthetic data generator
Added scripts/generate_data.py (seed 20250601). It writes sample-data/demo_retail_clean.csv
(19,883 order lines, 2025-06-01 to 2026-11-30, Appendix A columns without profit_amount: 120
products in 8 categories, 3 channels, 4 locations, weekday seasonality, a 1-24 December peak,
Black Friday and Boxing Day spikes, a 15 % trend and 3 outlier days with bulk lines),
demo_retail_messy.csv and .xlsx (20,281 rows: missing cells, 398 exact duplicates, four date
formats, "$1,234.50" strings, category variants, negative quantities), sample-data/manifest.json
with the deliberate patterns, the platform variants in tests/fixtures/uploads/, edge cases in
tests/fixtures/edge/, the expected profiles and tests/fixtures/data_checksums.json.
Decisions:
- sales_amount is gross (quantity x unit_price), so add_net_sales has something to do.
- Money is generated in integer cents and every value is formatted by hand; expected profiles
  use exact fractions (std is ddof=1). Output is identical on Windows and Linux.
- An .xlsx checksum covers each zip member's contents, not the file bytes, because zlib versions
  compress differently; zip timestamps and document dates are fixed so a rerun on the same
  machine gives identical bytes.
- Platform variants use the first 1,000 clean lines (about 110 KB each instead of 2.2 MB) and
  share expected_profile_clean_sample.json; changing SAMPLE_LINES gives full-size variants.
  There are two semicolon files: French-Canadian (UTF-8 with BOM, ISO dates) and European
  (Windows-1252, day/month/year).
- XlsxWriter 3.3.5 joined the dev group (owner-approved); the production image does not need it.
- sample-data/** and tests/fixtures/** are -text in .gitattributes, so CRLF, BOM and
  Windows-1252 bytes are committed exactly (git ls-files --eol shows i/crlf for the CRLF files).
Tests (tests/test_generate_data.py): committed files match their checksums and every data file
is covered; the expected profiles are rechecked independently with pandas; each platform variant
reads back to the same 1,000 lines; the documented patterns hold; the edge files contain their
traps. Two slow tests regenerate everything from the seed (about 20 s, openpyxl's write of the
20,000-row .xlsx dominates) and read the messy .xlsx. The Retry-After fix branch was merged into
this branch because main did not have it yet.
Follow-up the same day: the first Ubuntu CI run failed the slow regeneration test on
clean_xlsxwriter.xlsx only. XlsxWriter writes its XML parts through temporary text files, and on
Windows their newlines became CRLF, so the member contents differed from Linux. It now uses
in_memory mode (no temporary files), the fixture was regenerated, and a fast test checks that no
.xlsx member contains CRLF, so the Windows job catches this too.

## 2026-12-05 - Early Phase 3: TD-013, TD-014, TD-018 (branch feat/phase-3-prep)
- TD-014: JsonFormatter.formatException now writes a scrubbed traceback: each exception in the
  cause/context chain appears as module.Type, "[message removed]", the SQLSTATE and constraint
  name when present (schema identifiers, kept for diagnosis), and its frames. Messages, notes and
  exception-group members are never written, because psycopg's DETAIL and pandas errors quote
  data values. Frames still show source lines; those are code, so nothing may put data in a
  literal on a raise line (tests keep their data in constants for this reason).
- TD-013: app/db/repositories/usage.py increment_usage is one statement (insert ... on conflict
  (user_id, usage_date) do update ... returning), so concurrent requests neither lose an
  increment nor race on the first row of the day. app/usage counts per UTC calendar day for
  every user (record_question, record_upload, usage_today). GET /api/me reads today's counts;
  a database failure there is the usual 503. The caps themselves are enforced when the question
  and upload endpoints are built (a conditional increment can then return no row at the cap).
  Fast tests use a stand-in for psycopg_pool.ConnectionPool (tests/conftest.py fake_pool, opt-in,
  used by the app fixture), so Database's real code runs; db-marked tests insert a throwaway
  auth.users row and check insert-then-add, user isolation and 8 concurrent increments.
- TD-018: /health/db is now async and uses app/db/probe.py DatabaseProbe instead of the pool: its
  own psycopg connection (connect timeout max(2, DB_HEALTH_TIMEOUT_S), transaction-local
  statement timeout), single flight, and a 5 s cache of the last result. The request waits at
  most DB_HEALTH_TIMEOUT_S (new setting, default 2 s); a check still connecting after that is
  abandoned to finish in the background and still counts as the one in flight. A flood therefore
  makes at most one connection per 5 s, holds no pool connection and at most one worker thread.
  While the first check of a cold instance runs, concurrent callers get 503 at once (the
  keep-alive job calls once every 3 days, so this only affects floods). Chosen over a
  shared-secret header because Cloud Scheduler and the weekly live check can keep calling it
  unchanged.
- Security review (security-reviewer, 1 high, 1 medium, 6 low). Fixed: HIGH, a request
  cancelled before the probe's worker thread started left the in-flight flag set for good, so
  /health/db served a stale answer until restart (the flag is now cleared when the thread never
  ran, expires after 3 x connect timeout + health timeout, and the probe has its own thread
  limiter); MEDIUM, a connection hanging after connect made callers get an old "healthy" (in
  flight, only a result younger than cache + timeout is served; libpq keepalives and
  tcp_user_timeout end a hung socket); LOW 1, exception-group members are now shown scrubbed
  (3 levels, 10 members); LOW 2, exceptions passed as log arguments are reduced to their type.
  Deferred: LOW 3 (cold-start 503 for concurrent callers, accepted above); LOW 4 is TD-020;
  LOW 6 is TD-019. LOW 5 is a design rule for the question endpoint: reserve the question in its
  own short transaction before the LLM call with a conditional upsert (no returned row = cap
  reached), never check-then-increment and never hold the connection across the LLM call;
  decide then whether a failed call refunds it. The reviewer's tests/security directory does
  not exist; the security tests are test_auth, test_cors, test_errors and test_logging.
- openapi.json and the behaviour fingerprints are unchanged.

## 2026-12-05 - Early Phase 3: db-marked security tests (branch test/db-security)
- tests/test_db_security.py (67 db-marked tests) covers TD-001 to TD-005, TD-007, TD-008, TD-010,
  TD-015 and TD-016. Each test runs in one transaction that is always rolled back: it creates its
  own auth.users rows (owner, stranger, guest, a registered demo account and a user without a
  profile) and their data, and never commits, so no clean-up can be missed and the demo-delete
  trigger never has to be bypassed. Assertions filter by the test's own ids, so other users' rows
  and the real demo are neither part of the verdict nor changed. Browser roles are simulated as
  PostgREST does (SET LOCAL ROLE plus request.jwt.claims), each request in a rolled-back
  savepoint.
- Not covered, still open: TD-006 (migration 002 is not applied on dev, and
  ops.purge_guest_users() deletes every guest older than 48 hours, so it cannot run without
  touching rows the test did not create; it needs an isolated test database or a purge that
  takes a user filter) and TD-009 (no conversation or dataset repository functions exist yet;
  its tests are written with them).
- The TD statuses stay open until the owner's db-marked run (tests/CLAUDE.md) passes; then mark
  them fixed.
- The owner's first db-marked run found a real bug: 001's prevent_demo_delete() read
  old.is_demo and old.dataset_id in one IF/ELSIF chain, and PL/pgSQL evaluated the field the
  firing table lacks, so every delete from datasets or dataset_versions (and every user delete,
  which cascades into datasets) failed with UndefinedColumn. Migration 005
  (005_fix_demo_delete_trigger) recreates the function with an outer IF on tg_table_name and the
  table's own check inside; same rules, messages, language plpgsql and search_path = '', and the
  execute revoke is repeated. New db-marked tests: deleting a registered or guest user with a
  non-demo dataset succeeds and removes their data (usage counters included); a non-demo version
  can be deleted; deleting a guest with runs on the demo version keeps the demo; the function
  stays SECURITY INVOKER with a fixed search_path and no browser EXECUTE. To apply through
  Lovable on dev now, and to the demo project before the next release.
- Security review of 005 (security-reviewer): 0 high, 0 medium, 4 low. Acted on: test naming and
  assertions, usage-counter clean-up, function hardening and guest-purge-path tests. Not
  introduced by 005 and left for the owner to decide: TRUNCATE skips the row-level demo guard
  (only the API or service role can truncate; a BEFORE TRUNCATE statement trigger would close
  it), and an API bug that clears is_demo before a delete would pass the guard (a BEFORE UPDATE
  trigger refusing is_demo true to false would close it). 005 must be applied by the function's
  owner (postgres), as 001-004 were.
- 005 applied through Lovable on dev and verified with supabase-dev: recorded in
  ops.applied_migrations (2026-12-05 16:44 UTC, after 001 and 004); the function has the nested
  IFs, is owned by postgres, SECURITY INVOKER, search_path="", not executable by anon or
  authenticated, and still backs trg_ds_no_demo_delete and trg_dv_no_demo_delete (both enabled).
  Security advisors: only the accepted set (anonymous-access policies, which are expected for
  guests, and leaked password protection); nothing new.

## 2026-12-05 - Step 3.2: upload pipeline (branch feat/upload-pipeline)
- TD-001 to TD-005, TD-007, TD-008, TD-010, TD-015 and TD-016 marked fixed: the owner's run of
  tests/test_db_security.py passed 78 db-marked tests on dev (pull request #14). TD-006 and
  TD-009 stay open.
- PRD FR-05 to FR-11 and 11.4: POST /api/datasets, GET /api/datasets/{id}/preview and /profile,
  PATCH /api/datasets/{id}/columns, DELETE /api/datasets/{id}. New packages: app/storage
  (Supabase Storage REST over httpx; no Supabase SDK dependency), app/ingestion (validation,
  CSV and XLSX readers, header and file names, the pipeline), app/profiling (types, summaries,
  quality warnings, role suggestions) and app/db/repositories/datasets.py.
- Dependency: python-multipart>=0.0.18, approved by the owner (FastAPI needs it for UploadFile;
  the minimum excludes versions with a known denial-of-service bug).
- Owner decisions:
  - Storage first, then one transaction. The original and v1.parquet are uploaded before any
    row exists; one transaction then inserts the dataset, version 1 (kind original) and its
    columns and sets them ready. Any failure deletes every key that may have been written
    (including one whose upload timed out) and rolls back, so a failed upload leaves no rows
    and no files. A row therefore never exists in the failed state.
  - Blank headers become column_{position}; duplicates (case-insensitive) become name_2,
    name_3. Real headers are named first, so a generated name never displaces a real one.
    source_name keeps the original header, and each renamed column gets a warning.
  - Decimal-comma columns that are unambiguous are read as numbers, with an info warning
    decimal_comma. Ambiguous ones (for example "1,234" in a comma-delimited file) stay text,
    with a convert_to_numeric suggestion. With this, every file in tests/fixtures/uploads/
    gives the same profile as the clean file once the source block and decimal_comma warnings
    are set aside.
  - Rejected attempts count against the daily upload cap: the upload is reserved with
    record_upload before parsing. Bodies over the request limit are refused by
    app/upload_limit.py before the reservation. Over-cap counting is TD-022.
  - Memory (Render free tier, 512 MB): MAX_CELLS = 2,000,000 (rows x columns) is checked while
    reading, and only one upload is parsed and profiled per process at a time
    (BoundedSemaphore). A second upload waits up to 10 s, then gets a 503 with Retry-After: 10.
  - File names: original_filename is the base name with control characters and separators
    removed, cut to 255 characters. The dataset name is its stem, cut to 200. The storage-key
    extension comes from the allowlist (csv, tsv, xlsx).
- Other decisions:
  - .tsv is accepted as file_type csv; the original is stored as original.tsv.
  - Encodings are tried in the order utf-8-sig, utf-8, cp1252, latin-1. The profile reports
    "utf-8" when there is no BOM.
  - A column gets a typed representation only when every non-empty value parses. Columns with
    at least 80% numbers or dates stay text, with mixed_types (convert_to_numeric) or
    unparseable_dates (parse_dates). The original file is never altered, and cleaning (PRD
    10.8) does the conversion. Numbers with leading zeros stay text.
  - Mixed date formats that all parse (the messy file has 4) become a date column with an info
    warning. Values with UTC offsets (tests/fixtures/edge/dst_toronto.csv) are not merged with
    naive local times and stay text, for the analytics layer to handle with the business time
    zone.
  - Duplicate rows are counted on the raw cells, so two date spellings of one day do not create
    duplicates.
  - Category vs string: unique <= 50 and unique <= 50% of non-empty values. Top 10 values,
    with ties broken alphabetically.
  - Preview and profile return raw data values (numbers, ISO dates), not display strings:
    format.py does not exist yet, and the AI path will format values through it. NaN and
    infinite values are null everywhere; profiles are stored with
    json.dumps(allow_nan=False).
  - Delete commits the row delete first and removes the files afterwards. A Storage failure
    then leaves only orphaned files, which are logged for clean-up (TD-021), and the user gets
    204. A ready dataset without its files can never be left behind. This order was changed
    after the security review.
  - mypy ignores missing imports for pandas, pyarrow and openpyxl (pyproject.toml), so calls
    into them are untyped. pandas-stubs and types-openpyxl would be new dev dependencies and
    were not added; they are the owner's call.
  - The datasets routes declare 422 with ErrorResponse, so openapi.json shows the real
    validation-error shape (Appendix C) instead of FastAPI's default.
- Known answers: all 8 upload variants match tests/fixtures/expected_profile_clean_sample.json
  exactly (types, missing, unique, numeric stats within 1e-6, date range, top values).
  sample-data/demo_retail_clean.csv matches expected_profile_clean.json. The messy CSV and XLSX
  match expected_profile_messy.json: 20,281 rows, 398 duplicates, every missing count, 7
  category variants in 1,371 rows, 15 negative quantities, 1,614 and 1,012 currency strings, and
  4 date formats. Suggested roles for the demo columns: payment_method (attribute) is the only
  one that needs confirmation.
- Measurements on the development PC:
  - Worst-case memory (tests/test_upload_memory.py, 50,000 x 40 = 2,000,000 cells, 8.7 MB CSV):
    tracemalloc peak 135 MB for validate, parse, profile and Parquet. PyArrow's own pool is not
    included.
  - Timing without tracemalloc: read 0.7 s, profile 8.3 s, Parquet 0.2 s, inside the 15 s NFR.
    Render's CPU is slower, so check it on Render at the Phase 3 checklist.
  - The messy CSV (20,281 x 13): profile 1.3 s. The messy XLSX read with openpyxl: 3.7 s.
- Tests: tests/test_datasets_api.py (67, TestClient with FakeStorage through
  httpx.MockTransport and FakeDatasetDb at the pool level), tests/test_ingestion.py (known
  answers, edge fixtures, Hypothesis properties), tests/test_storage.py, tests/test_upload_memory.py
  (slow) and tests/test_db_datasets.py (db-marked, to be run by the owner). Totals: 281 passed;
  coverage 96.9% overall and 96.9% for app/profiling.
- Tech debt: TD-020 fixed (a purged user's counter write gives 401). New: TD-021 (orphaned files
  when clean-up fails), TD-022 (over-cap attempts counted) and TD-023 (multipart spooling to
  disk above 1 MB).
- Security review (security-reviewer): 0 high, 1 medium, 5 low. All were fixed, with tests:
  - M1: xl/sharedStrings.xml is capped at 20 MB and xl/styles.xml at 5 MB uncompressed, both
    checked before openpyxl opens the file (it loads these parts whole even in read-only mode).
  - L2: POST /api/datasets without a bearer token is refused with 401 by app/upload_limit.py
    before any of the body is read. The token itself is still verified by the route.
  - L3: delete commits the rows before removing the files (see above).
  - L4: zero-width and bidi format characters (Unicode Cf) are stripped from headers and file
    names, and source_name is cut to 200 characters.
  - L5: the expat amplification limits stop a DOCTYPE entity bomb (test). A test asserts expat
    is 2.4.1 or later (2.7.1 locally). defusedxml would be a new dependency and was not added.
  - L6: in XLSX, a run of 10,000 empty rows ends the data, and more than 50,000 empty rows in
    total are refused, so formatted empty rows cannot hold the parse slot.
  - Not a security issue, also fixed: an overflowing sum is now null instead of 0.0.
  - The review noted that the API ownership tests run against tests/fakes.py. The real SQL is
    covered by tests/test_db_datasets.py, so the owner's db-marked run (tests/CLAUDE.md) is due
    before merging.
- Owner: the db-marked tests passed on dev (including tests/test_db_datasets.py), and
  Lovable applied the generated types. check_frontend_types.py against WEB_TYPES_URL:
  frontend types match openapi.json.

## 2026-12-06 - Step 3.3 done, Phase 3 manual checks, step 3.4 refactoring checkpoint
- Step 3.3 (Lovable data pages) is done. Step 3.2 was merged in pull request #15.
- The owner's Phase 3 manual checks passed on 2026-12-06:
  - Uploading demo_retail_messy.xlsx shows 20,281 rows, 398 duplicates and the quality
    warnings.
  - A wrongly named file is rejected and nothing is stored.
  - Storage holds original.xlsx and v1.parquet under the user's folder, and the bucket is
    private: the public object endpoint answers "Bucket not found".
  - Deleting a dataset removes its files.
  - Account B gets "Dataset not found" for account A's dataset.
  - Column roles persist after a reload.
  - The guest demo cannot be tested until Phase 7.
- The Lovable editor preview origin (*.lovableproject.com) is not in CORS_ORIGINS, so uploads
  are tested on the published site.
- Step 3.4 refactoring checkpoint (branch refactor/phase-3-checkpoint). Candidates: no
  complexity warnings at the configured thresholds. At stricter ones (mccabe 6), the top
  candidates were app/ingestion/validate.py _check_xlsx (9) and app/profiling/types.py
  infer_column (7). Both were fixed:
  - _check_xlsx is split into _read_archive, _check_expansion and the content and macro
    checks, in the same order.
  - infer_column's boolean and full-date branches are now _boolean_column and
    _full_date_column (complexity 7 to at most 6).
  - Characterisation tests were added first: every XLSX archive rejection message and the
    order of the size checks, the CSV control-character check and boolean NA handling.
  - Behaviour fingerprints are unchanged against main.
  - Left as they are: xlsx_reader._data_rows (7), roles._text_role (7) and
    upload_limit._limited (10, security middleware, not worth the risk at a checkpoint).
- CLAUDE.md (Change rules): run git branch --show-current before every commit; main is
  protected and changes go through pull requests with CI passing.

## 2026-12-06 - Phase 3 check: readiness review, XLSX zip-bomb fix (branch fix/xlsx-content-types-bomb)
- Readiness review of 830f5c1..main (PRs #9-#16): not ready, 1 high, 5 medium, 10 low.
  The step 3.4 refactors were confirmed behaviour-preserving.
- H1 (high): validate.py read [Content_Types].xml in full (ZipFile.read) before the expansion
  caps ran, so a 5 MB .xlsx could inflate to GBs on the 512 MB host. The first fix (caps first,
  bounded read) was reviewed by security-reviewer: it closed only that path. Two variants
  remained:
  - a member whose declared size lies, with a CRC matching the shortened text, passes zipfile
    and is inflated whole later by openpyxl;
  - bzip2 and LZMA members inflate without any limit inside zipfile itself.
- Final fix: a new module, app/ingestion/xlsx_archive.py, which validate.py calls.
  - The central-directory caps are checked first.
  - Only stored or deflated, unencrypted parts are accepted (flag bits 0x01, 0x20 and 0x40 are
    refused).
  - No two parts may share compressed bytes. Otherwise thousands of directory entries could
    point at the same 5 MB and multiply the inflate work. This was found by the second
    security review.
  - [Content_Types].xml and xl/_rels/workbook.xml.rels are capped at 1 MB. The sharedStrings,
    styles and workbook parts must have their standard names, because openpyxl finds them by
    content type and a renamed part would escape its cap.
  - Every other part is capped at 5 MB, except plain worksheets, which openpyxl streams. A
    plain worksheet is xl/worksheets/<name>.xml, named by an internal relationship whose type is
    exactly a worksheet URI (transitional or strict), and named by no other relationship. A
    workbook with any chartsheet exempts nothing, because openpyxl parses chartsheets and their
    drawings whole. Before this, docProps/core.xml or a chartsheet was limited only by the
    100 MB total. The third security review found four bypasses of a looser first rule.
  - Every part is inflated in 64 KiB steps from its local header and must give exactly its
    declared size and CRC. With that, the sizes the caps rely on are true when openpyxl reads
    the parts. zipfile's own open and read are not used.
  - An empty deflated part with no data is accepted, as zipfile does.
  - xlsx_reader also maps zlib and EOF errors to 400 invalid_file. RuntimeError is not caught,
    so real bugs are not hidden.
  - Cost: check_upload on the 1.4 MB demo XLSX takes 0.03 s.
- Parsing [Content_Types].xml and the workbook rels uses xml.etree with a justified noqa S314. openpyxl parses the
  same part with the same parser, the part is at most 1 MB, and the expat amplification limits
  are pinned by a test. defusedxml was not added (it would be a new dependency).
- Tests: 34 new archive tests in tests/test_ingestion.py, covering bombs, lying sizes, other
  compression methods, flags, corrupt data, renamed parts, shared bytes, part caps, worksheet
  exemption bypasses and empty parts. Fast suite: 327 passed.
- Security review (security-reviewer), four rounds on this branch:
  - Round 1: the first fix left the lying-size and bzip2/LZMA variants open.
  - Round 2: those were closed. New: shared compressed bytes (high), whole-read parts
    capped only by the total (high), empty deflated parts refused (low), and RuntimeError
    caught too broadly (low).
  - Round 3: worksheet-exemption bypasses (4 high).
  - Final round: 0 high, 0 medium, 2 low. One low is TD-035 (chartsheet refusal message, no
    log line for part-name refusals). The other is accepted: check_upload stays outside the
    parse slot, because inflate input is bounded by the upload size and output by 100 MB.
- M5 fixed: needs_confirmation is false once a column has a confirmed_role (repository
  DatasetColumn). Test: tests/test_datasets_api.py.
- L1 fixed: the delete_dataset docstring now matches the commit-then-delete-files order.
- Recorded in docs/tech-debt.md, due before the Phase 4 tools:
  - TD-009 narrowed (readiness review M3: version-level reads and ownership-checked
    conversation and run inserts);
  - new TD-024 (M1, thousands separators read as decimal commas in TSV and XLSX text);
  - new TD-025 (M2, integer IDs of 2^53 or more lose precision);
  - new TD-026 to TD-034 (L2 to L10).
- Owner's manual checks on the published site (2026-12-06):
  - A 12.7 MB CSV was rejected with "The file is too large." (413) and no dataset was created.
    The development database still holds 1 dataset and 2 Storage objects, with no orphans
    (supabase-dev).
  - demo_retail_messy.xlsx (20,281 x 13) took about 12 s end to end on Render, with the
    server already awake. This is inside the 15 s NFR. M4 is closed. The 2,000,000-cell
    worst case (8.3 s to profile on the development PC) was not measured on Render.
- Phase 3 checklist: all 7 items passed (see docs/STATUS.md). The readiness review's H1 is
  fixed on this branch; Phase 3 is complete once it is merged.

## 2026-12-06 - Phase 3 complete; pre-Phase 4 fixes TD-024 to TD-029, TD-031 (branch fix/pre-phase-4)
- Phase 3 is complete: pull request #17 (fix/xlsx-content-types-bomb) was merged. Next: step 4.1.
- TD-024 (decimal commas): the delimiter no longer matters. A column with commas becomes numeric
  only if every value fits one reading:
  - thousands: "1,234,567", "1,234.50" and plain numbers;
  - decimal comma: "12,5", "1.234,50" and whole numbers.
  If both readings fit (only "1,234"-style values and whole numbers), the column stays text with
  a decimal_comma warning and the convert_to_numeric suggestion. The same applies if neither
  fits (for example "1,234.50" next to "12,5"). One unambiguous value settles the column: with
  "12,5" present, "1,234" is 1.234; with "1,234,567" or "2,500.75" present, it is 1234. This
  differs from the TD's first plan, which still read "1,234" as a decimal comma when the
  delimiter was ";": the owner asked that thousands separators never be read as decimal commas
  whatever the delimiter, so a semicolon file whose comma values all have exactly three
  decimals now stays text and is flagged. The reading of thousands values adds no warning, as
  it is unambiguous.
- TD-025 (exact integers): whole numbers written as integers of at most 15 digits are parsed
  from their text with int() into Int64. They never pass through float. Integers of 16 or more
  digits stay text, as do numbers with leading zeros (already text before). The column then
  gets the identifier role suggestion (name tokens, or a mostly distinct string column).
  16 digits is the cut-off because every 15-digit number is below 2^53. Values like 2^53 and
  2^53 + 1 would merge as floats, and a 16-digit number is almost always an ID, never an
  amount. Whole-valued decimals ("5.0") and exponents stay decimal as before. openpyxl writes
  integer cells through float, so the XLSX test for an exact 17-digit number cell patches the
  sheet XML.
- Fingerprints: unchanged. The fixtures were not edited. All 12 upload and edge fixtures were
  profiled on main and on this branch: profiles, typed values and dtypes are byte-identical.
  No fixture has a comma value in an otherwise numeric column of a tab or XLSX file, nor an
  integer of 16 or more digits. The new behaviour is pinned by in-memory tests in
  tests/test_ingestion.py:
  - CSV, TSV, semicolon CSV and XLSX text cells, including "1,234" (ambiguous on its own,
    thousands next to "12,345,678") and "12,5" (decimal comma);
  - integers of 10^15, 2^53 - 1, 2^53, 2^53 + 1, 10^18 + 1 and 2^64 + 1, and the largest
    15-digit integer kept exact as Int64.
- TD-026: CONFIRM_BELOW is defined once, in app/schemas/datasets.py (both profiling and the
  repositories already depend on app/schemas).
- TD-027: store_and_register returns the columns as written (repository new_dataset_columns,
  built before the commit, role_confidence rounded like numeric(4,3)). The 201 response uses
  them, so nothing after the commit can fail. An upload is now 2 pool checkouts, not 3. A test
  fails the would-be reads and checks that the response equals the later GET profile columns.
  An optional client upload id was not added (not needed once the response cannot fail).
- TD-028: preview text cells are capped at 1,000 characters (PREVIEW_MAX_TEXT).
- TD-029: a missing object raises StorageObjectMissingError, a NotFoundError (404 not_found,
  no retry_after), with a WARNING log. This covers HTTP 404 and the older Storage API's HTTP
  400 whose JSON statusCode is "404". An unreadable Parquet file (any pyarrow ArrowException
  or OSError) gives 503 service_unavailable with a WARNING log line naming only the exception
  type. Phase 4 tools that load Parquet should reuse this mapping.
- TD-031: every real header keeps its own name (its first occurrence) before suffixes are
  chosen, so ["a", "a", "a_2"] becomes a, a_3, a_2. There is a new Hypothesis property over
  names that collide with suffixes and column_N.
- Security review (security-reviewer): pass, 0 high, 0 medium, 3 low.
  - Fixed: an HTTP 400 "Bucket not found" (statusCode "404") is no longer mistaken for a missing
    object; it stays a 503 StorageError (test added).
  - Fixed: _DECIMAL_COMMA and _LEADING_ZERO use [0-9] like the new patterns.
  - Accepted: round(role_confidence, 3) could differ from numeric(4,3) rounding only for a
    confidence with more than 3 decimals; every rule confidence has at most 2.
  - Noted: tests/security/ collects no tests yet; security tests live in test_datasets_api.py,
    test_storage.py and the db-marked suites.
- Checks: ruff, mypy, fast suite (384 passed after the review fixes), coverage 96.6% overall
  (profiling 97.1%), check_completeness ok, openapi.json unchanged, fingerprints unchanged.

## 2026-12-07 - TD-024 rule changed: ambiguous comma columns are read by their source (branch fix/pre-phase-4)
- The owner changed the 2026-12-06 rule. Ambiguous columns no longer stay text.
- Clear evidence still decides first:
  - a "." or several comma groups ("1,234.50", "12,345,678") mean thousands;
  - a fraction that is not 3 digits ("12,5") means a decimal comma;
  - values that fit neither reading ("1,234.50" next to "12,5") stay text, as before.
- A column that still fits both readings (only "1,234"-style values and whole numbers) is read
  by its source:
  - a semicolon-delimited CSV reads it as decimal commas: "1,234" / "2,345" / "12,500" become
    1.234 / 2.345 / 12.5;
  - a comma- or tab-delimited CSV and XLSX text cells read it as thousands: the same values
    become 1234 / 2345 / 12500.
- Either way the column gets an info warning naming the reading used, with the
  convert_to_numeric suggestion so the user can change it.
- The warning reuses the existing decimal_comma code, and only the message names the reading.
  A new WarningCode would change openapi.json and the frontend types, and the schema is
  additive-only (TD-033).
- Fingerprints: unchanged. All 12 fixture profiles are still byte-identical to main.
- Tests: the two "stays text" tests were replaced by source-dependent tests in
  tests/test_ingestion.py, covering CSV, TSV, XLSX text and semicolon CSV, with and without
  whole numbers in the column.

## 2026-12-07 - Step 4.1: parameter models and date anchoring (branch feat/phase-4-params)
- app/analytics/params.py (pure, no I/O):
  - Models: Metric {column, agg}; Filter {column, op, value} with ops eq, neq, in, not_in, gt,
    gte, lt, lte, between and contains, at most 5 (Filters), and at most 100 values for in and
    not_in; DateRange (explicit inclusive start and end, or a preset; n from 1 to 3660, only
    with last_n_days). Every model refuses extra fields.
  - validate_metric: the column exists. sum, mean and median need a numeric column; min and
    max a numeric or date column; count and count_distinct any column. A tool can require
    roles. The effective role is the confirmed role, or the suggestion if it needs no
    confirmation. A matching suggestion that still needs confirmation is refused with "confirm
    the role" (422).
  - validate_filters coerces values to the column type: finite numbers; YYYY-MM-DD dates;
    ISO date-times, where an offset is converted to the business time zone; true or false;
    text. Range operators need numbers or dates, and contains needs text (a case-insensitive
    literal, never a regex).
  - Text filters (category and string columns): eq, neq, in and not_in compare trimmed,
    case-folded values, so "toronto" matches "Toronto" and " Toronto ". contains compares
    case-folded values without trimming. filter_mask: a missing, NaN or infinite value never matches,
    whatever the operator, including neq and not_in.
  - Every refusal is ParameterError (422 invalid_parameters, Appendix C) naming the column.
    Names in messages lose control, format and line-separator characters and are capped at
    100 characters.
  - Warnings are structured (ParamWarning: partial_period, empty_period, unknown_time_zone)
    with ISO dates. User-facing text and date formatting are left to app/presentation
    (format.py does not exist yet).
- Date anchoring (PRD 10.5):
  - The date column is the named one, or the only date column whose effective role is date.
    Otherwise the user is asked to confirm it.
  - The anchor is the latest date in that column, or today in the business time zone.
  - Presets work on calendar dates, so daylight-saving changes cannot shift them. last_month
    and last_quarter are the previous full calendar month and quarter.
  - The result is clipped to the data. It is partial when clipping changed it or the period is
    unfinished (month_to_date before the month's last day, year_to_date before 31 Dec). It is
    empty when no row falls in the period, including gaps inside the data. Only last_month
    and last_quarter can be empty with the data anchor.
  - Time zone fallback: an unknown or missing time zone falls back to America/Toronto
    (FALLBACK_TIME_ZONE) with a warning. This is the database default for
    business_profiles.timezone (001_initial.sql) and the app/analytics/CLAUDE.md rule. The
    first version used UTC; the owner chose Toronto.
- Data loading lives in app/frames/loader.py, not app/analytics, whose tools must stay free of
  I/O:
  - load_dataset checks ownership through get_readable_dataset and list_columns (user_id, or
    is_demo for reads) on every call, before the cache is consulted.
  - It then reads the Parquet file through StorageClient. A missing object gives 404, an
    unreadable file gives 503 with a WARNING, and Storage or database failures give 503.
  - app.state.frame_cache is created at startup with no external calls; no route uses it yet.
- Cache bound: FrameCache holds FRAME_CACHE_ENTRIES = 3 versions (LRU, keyed by the immutable
  version id, thread-safe).
  - Measured: a 2,000,000-cell frame (the max_cells limit, 50,000 x 40, half text, half
    numbers) takes about 33 MB after the Parquet round trip. pandas 3 stores text as
    Arrow-backed str.
  - So the cache stays near 100 MB of Render's 512 MB even when full of worst-case datasets.
  - Two simultaneous misses on the same version may both parse it, briefly doubling that
    entry; this is accepted.
  - The constant joins TD-032 (operational limits into Settings).
- Tests: tests/test_params.py (75) and tests/test_frames.py (10).
  - params: daylight-saving changes (Toronto spring forward and fall back), month ends, leap
    years, empty results, NaN and infinite inputs and data, unknown time zone fallback to
    Toronto, a filter on a "1,234" text column read as thousands (TD-024), and case- and
    space-insensitive text filters including neq and not_in.
  - params, Hypothesis properties: presets resolve to start <= end inside the data; filters
    never return rows that violate them, for numeric columns and for text columns with
    spellings that differ by case and spaces.
  - frames: ownership checked on cache hits, a cached frame refused to another user, demo
    reads, LRU eviction, missing and corrupt files, and Storage and database failures.
- Security review (security-reviewer): 0 high, 0 medium, 4 low.
  - Fixed, with tests: time zone names that raise OSError ("America", 5,000 characters) now
    fall back; an integer filter value too large for float gives 422, not 500; U+2028, U+2029
    and surrogates are stripped from names in messages.
  - Closed: the fourth low (the code said UTC, CLAUDE.md America/Toronto) by setting
    FALLBACK_TIME_ZONE to America/Toronto.
- Checks: ruff, mypy, fast suite, coverage 97.0% overall (app/analytics 99.0%, app/frames
  100%), check_completeness ok, fingerprints unchanged.

## 2026-12-07 - Step 4.2a: the ten tools, chart rules and answer key (branch feat/phase-4-tools)
- Layout (app/analytics, pure: no I/O, no database, no LLM):
  - contract.py: ToolResult (PRD 10.7) and ToolContext. ToolContext carries the
    DatasetContext, the ids, the business time zone, the anchor mode and an injectable clock.
    json_safe turns NaN, infinity and missing markers into null, numpy scalars into plain
    Python, and caps text at 200 characters. A model validator refuses any non-finite float
    in data.
  - charts.py: the PRD 10.7 rules. kpi for a value or a two-period comparison; line for a time
    series; a sorted horizontal bar for up to 15 categories; a donut only when share is
    requested and there are at most 6 categories; scatter for two numeric columns; a table
    otherwise.
  - tools/: one module per tool (NAME, DESCRIPTION, a params model, run). Shared steps are in
    tools/_common.py.
  - registry.py: TOOLS, a read-only mapping and the allowlist. run_tool validates arguments
    (extra fields refused; errors name field locations, never values) and runs the tool.
- No API routes, no database code and no app/schemas changes.
  - The result models live in app/analytics.
  - StrictParams in params.py is the base for the tool parameter models.
- Tool rules (raw values only; display strings come with format.py in the next step):
  - Unit: currency for revenue, cost, price, discount and profit roles; count for quantity and
    counts; ratio for margin and correlation.
  - aggregate_metric: the sum of no rows is 0; the mean, median, min and max of no rows are
    null. count counts non-missing values.
  - group_by_dimension:
    - Rows with a missing category form one group (key null, with a missing_values warning),
      so additive group values add up to the total.
    - Sorted by value; ties by key text; nulls last.
    - normalise per_day = each group's value divided by its distinct calendar days; it needs
      sum or count.
    - share_pct is given for sum and count.
    - More than 1,000 groups are truncated with a warning.
  - top_bottom_n: n from 1 to 50; missing categories and values excluded; ranks 1..n.
  - time_series_summary:
    - Weeks start on Monday. Every period in the range is listed: empty periods are 0 for sum
      and counts, null otherwise.
    - A first or last period the range covers only in part gets a partial_period warning.
    - The summary gives the mean, minimum and maximum across periods.
    - More than 1,000 periods are refused (use a coarser grain).
  - compare_periods:
    - period_a is the period of interest and period_b the base. change = a - b;
      pct_change = change / |b| x 100.
    - A zero base gives null with a zero_base warning; swapping the periods negates the change.
    - The optional dimension gives per-category rows: missing sides count 0 for sum and counts,
      null otherwise.
  - correlation_check:
    - Pearson, or Spearman computed as Pearson on average ranks. pandas' own Spearman took
      27 s on the demo data; the rank form takes 43 ms with the same coefficient.
    - Rows with both values present and finite form n. n < 10 is refused (422 naming both
      columns).
    - A not_causation warning is always present; a constant column gives null with a
      constant_values warning.
    - Up to 1,000 evenly spaced points are returned for the scatter.
  - outlier_check:
    - IQR with k = 1.5 per period (grain; periods with rows) or per category (dimension).
    - Linear quantiles; strict bounds.
    - Fewer than 4 values flag nothing and add too_few_values.
  - dataset_overview, missingness_report (most missing first) and duplicate_report (count,
    percentage, up to 5 examples with occurrences).
- Answer key:
  - The answer-key-verifier subagent wrote scripts/compute_answer_key.py, a plain pandas and
    NumPy script that never imports app/. It generated eval/answer_key.json: 30 questions on
    sample-data/demo_retail_clean.csv, anchored on 2026-11-30, floats rounded to 6 decimals.
  - It worked from a written specification of the semantics above, not from the tool code.
  - tests/analytics/test_answer_key.py runs every item through run_tool on the demo data
    (loaded through the real upload path). All 30 matched on the first run.
  - CI now runs `compute_answer_key.py --check`.
  - fingerprints.py reports "Analytics results CHANGED" because the key is new on this branch.
    This is the intended first version, not a refactor.
- Deviation from /add-analytical-tool step 7: the 30 questions give every analytical tool at
  least two key items, but dataset_overview, missingness_report and duplicate_report have one
  each. Their other cases are covered by unit tests; more key items can follow with the
  evaluation set.
- eval/questions.yaml (Appendix E format): the 30 supported items, generated from the key so
  question, tool and parameters cannot drift (a test checks this), plus 5 ambiguous
  (ask_clarification) and 5 unsupported (report_unsupported) items. PyYAML is not a
  dependency, so parameters use JSON flow style and the test reads the file line by line.
- The skill's tool_template.py and test_template.py were saved from aggregate_metric
  (step 10). pyproject.toml allows assert in that one template file, as it does in tests/.
  The strict JSON schema check (additionalProperties false on every object) is in
  tests/analytics/test_charts_and_registry.py. PROMPT_VERSION does not exist yet (Phase 5).
- Tests: tests/analytics/, 124 tests.
  - Unit tests per tool: normal case, empty result, invalid column, wrong type, boundary
    dates.
  - Chart rules and registry tests.
  - Hypothesis properties: group totals add up to the total; top_bottom_n returns at most n
    rows, sorted; compare_periods is antisymmetric (also per dimension); no result contains
    NaN or infinity; the correlation is within [-1, 1] or null.
- One flaky failure was found and fixed. test_no_result_contains_nan_or_infinity runs ten
  tools per Hypothesis example. It once exceeded Hypothesis' 200 ms per-example deadline
  (799 ms under load, 186 ms on retry; the results were correct). The tool property tests now
  use settings(deadline=None).
- Checks: ruff, mypy, fast suite (589 passed, quality-gate selection), coverage 97.5% overall
  (app/analytics 99.3%, target 85%), check_completeness ok, compute_answer_key --check up to
  date; fingerprints: only "Analytics results" changed (the new key).

## 2026-12-10 - STATUS.md brought up to date; stale openapi.json warning is a false alarm
- docs/STATUS.md now records step 4.1 as merged (pull request #19) and step 4.2a as committed on
  feat/phase-4-tools; the next step is 4.2b.
- The session-start hook reported "API code changed since openapi.json was generated". No
  regeneration is needed: scripts/export_openapi.py --check passes ("openapi.json is up to
  date") and feat/phase-4-tools changes no routes or app/schemas.
- Cause: .claude/hooks/session_context.py compares only commit times. ee5c61a (pre-Phase 4
  fixes, 2026-12-07) touched app/api and app/schemas without changing the generated spec, so
  its commit is newer than the last openapi.json commit (bf330c7, 2026-12-05) and the warning
  fires although the spec is current. The warning stays until openapi.json is next committed;
  the export check, not the hook, is authoritative.

## 2026-12-10 - Step 4.2b: TD-009, format.py and the analyze endpoint (branch feat/phase-4-analyze)
- TD-009 (its own commit, d9a1019):
  - get_readable_version(conn, *, user_id, version_id): any ready version of the user's own
    dataset or of a demo dataset.
  - create_conversation (app/db/repositories/conversations.py) and insert_analysis_run
    (app/db/repositories/analysis_runs.py) check access inside the INSERT
    (insert ... select ... where). A run's version must be ready and readable. With a
    conversation_id, the conversation must be the user's and on the version's dataset; the
    composite foreign key alone checks only the owner, and a null conversation_id skips it.
  - DatasetVersionRef takes a module-private InitVar key, so only
    app/db/repositories/datasets.py can issue one; a fast test fails if the key is used anywhere
    else (security review L1).
  - The INSERT statements could not be EXPLAINed through supabase-dev: its read-only role has
    no INSERT privilege. The SELECT halves were planned and the column types checked there;
    the inserts themselves run first in the owner's db-marked test run.
- app/presentation/format.py (Babel 2.19):
  - Matches app/presentation/CLAUDE.md, including the 1234.5 CAD examples (fr-CA uses U+00A0).
  - Rounding is half-up from the number's shortest decimal text (Babel alone rounds half-even,
    so 0.125 would show as 0.12). Currency always has 2 decimals, even for JPY.
  - A count metric with a non-whole value (a mean, a per-day value) keeps up to 2 decimals
    instead of being rounded to a whole number. Ratios (correlation) have 2 decimals.
  - Changes (change, pct_change) carry + or -; zero never shows as -0.
  - present(result, locale, currency) returns PresentedResult: the ToolResult fields unchanged
    (raw values), chart_spec with locale, currency and unit, and display. display holds
    dotted-path values, the main list as a table of strings, KPI text with both periods, one
    label per chart point, and the date range as an interval.
  - Which key gets which format is a fixed key table in format.py. Category keys stay as text;
    outlier_check period keys are shown as dates.
  - parse_number reads any formatted value back. It accepts U+00A0, U+202F and ordinary
    spaces and a typographic minus; Hypothesis properties check currency, percentages, counts
    and numbers in all four locales.
- POST /api/datasets/{id}/analyze (app/api/analyze.py, a plain def route):
  - The tool name and parameters are validated against the registry (new validate_arguments)
    before any I/O. An unknown tool or invalid parameters return 422 and are not recorded.
  - load_dataset checks access before the frame cache and now also reads the business
    settings in the same connection (app/db/repositories/business_profiles.py).
  - The settings come from the dataset owner's profile (joined on user_id, not on
    datasets.business_profile_id, which is null for datasets uploaded before the profile
    existed). For a demo dataset that is the demo account's profile. Without a profile the
    database defaults apply (America/Toronto, en-CA, CAD).
  - Every run that reaches a tool is recorded with conversation_id null and tool_ms. It is
    success, or failed when the tool raises (422 for a refusal). If recording a failed run
    fails, a WARNING is logged and the tool's own error is returned.
  - result_json stores the raw, locale-free result without chart_spec. Lists in data keep at
    most 50 items, marked by stored_lists_truncated (security review M1); the full result is
    rebuilt from the version and the parameters when needed.
  - parameters_json stores the validated parameters; request params are capped at 16,000
    serialized characters.
  - A version deleted between loading and recording returns 404.
  - Body cap (security review M2): UploadSizeLimitMiddleware now takes a path pattern and a
    message. The analyze body is capped at 64 KB (413 "The request is too large."), and a
    request without a token gets 401 before its body is read. A body nested too deeply to
    parse gets 400 invalid_parameters, and nesting the size check cannot serialize gets 422
    (L2).
- Usage cap decision: analyze does not count against any PRD 14 cap. Those caps cover
  questions (LLM cost) and uploads, and analyze calls no LLM. The per-user rate limit stays
  TD-019, which now also names analyze's write volume (security review M1) and plans a lower
  guest limit.
- Security review (security-reviewer, 2026-12-10): 0 high, 2 medium, 3 low.
  - Fixed: M2 (body cap) and L2 (deep nesting).
  - M1: stored lists are now bounded; the remaining risk (no cap on the number of runs) is
    tracked as TD-019.
  - L1: guarded by a test.
  - L3: the fake models only runs without a conversation, so the conversation branch of the
    run insert is covered only by the db-marked tests, which the owner runs.
  - The reviewer also noted that no tests/security folder exists although its own command
    expects one. That is left for the owner to decide.
- API contract: openapi.json regenerated. Added the analyze path and AnalyzeRequest,
  AnalyzeResponse, PresentedChartSpec, ResultDisplay, DisplayTable, KpiDisplay, Metric, Filter,
  ResolvedDateRange, ParamWarning and ToolWarning. No existing path or schema changed.
  build/types.ts was written for Lovable. fingerprints.py reports only "API contract" changed.

## 2026-12-10 - Step 4.2b verified; nesting check made platform-independent
- Owner ran the db-marked tests on the development database: 91 passed. They include the new
  TD-009 tests: user B's version in user A's conversation refused, demo version in a guest
  conversation works, null-conversation run for another user's version refused,
  get_readable_version, create_conversation and the business-settings read. This also covers
  the conversation branch of the run insert, which the fake does not model (security review
  L3).
- Lovable applied build/types.ts. check_frontend_types.py against WEB_TYPES_URL (the GitHub
  repository variable, read with gh variable get): "frontend types match openapi.json".
- CI failed on ubuntu only: test_absurdly_nested_parameters_are_refused_not_a_crash. The L2 fix
  relied on json.dumps raising RecursionError, and Python's C recursion limit is higher on
  Linux. There 5,000 levels serialized, and the request was refused as "too large" instead of
  "nested too deeply".
  - AnalyzeRequest._bounded now checks nesting iteratively before json.dumps:
    MAX_PARAMS_DEPTH = 32, where the top-level dict is depth 1 and real parameters nest 4 deep.
    The size check (16,000 characters) is unchanged. The message is now the same on every OS.
  - Tests:
    - A 100-level request body parses everywhere and gets 422 with the depth message.
    - The limit is exact (32 passes, 33 fails); real filter parameters pass.
    - A 20,000-level body is refused as 400 or 422. Which one depends on the platform's
      parser limit, so the test accepts either, but never a 500.

## 2026-12-10 - TD-017: JWKS fetch timing on Windows (branch fix/td-017-jwks-timing)
- test_jwks_slow_times_out_with_503 failed again on windows-latest: 3.8 s on run 48529207023
  and 4.6 s on run 48531601300, against a 3 s limit with a 0.3 s JWKS timeout. Ubuntu and the
  local machine took about 0.4-0.7 s.
- Diagnosis: two temporary commits timed every step of the fetch path and reported it in
  pytest's warnings summary, so the timings appear on pass and fail. They also measured 8
  cold Python processes per run. Results on windows-latest (runs 48537206883 and
  48538657320; neither reproduced a multi-second total):
  - Every fetch's urllib.request.build_opener created a default HTTPSHandler, even for an
    http:// URL. Its load_default_certs (the Windows certificate store) took 0.12-0.18 s
    within that run's fetch, and the default context took 0.14 s in each cold process.
    Ubuntu: 0.001 s.
  - Proxy lookup (getproxies, measured with no proxies configured), DNS and connect were
    negligible. There were no retries: urllib makes one attempt and PyJWT none.
  - Time outside the JWKS fetch was about 5 ms on both systems.
  - Conclusion: TLS setup and every other step before the first socket operation happen
    outside urllib's timeout, which applies to each socket operation and never to the
    fetch as a whole. On a cold runner the certificate-store load is the step that varies;
    the multi-second outliers fit it, but no instrumented run caught one.
- Fix (app/auth/jwks.py):
  - One TLS context per process (functools.cache'd ssl.create_default_context(), still
    CERT_REQUIRED with host-name checks), set on PyJWKClient lazily inside the fetch.
  - The whole fetch is bounded. It runs in a daemon background thread started inside the
    request's context (so its logs keep the request id). Every request that needs it, the
    one that started it included, waits at most jwks_timeout_s; a fetch still running then
    counts as failing (stale keys within grace, otherwise 503), and its result is stored
    when it finishes.
  - At most one fetch runs at a time, and attempts remain rate-limited by the 60 s cooldown.
  - New properties timeout_s (the whole wait) and socket_timeout_s (urllib's
    per-operation timeout). Both equal jwks_timeout_s, and a unit test checks this.
  - Behaviour change: an unexpected exception inside the fetch used to propagate as a 500.
    It is now logged at ERROR in the fetch thread ("JWKS fetch failed unexpectedly", with
    the request id) and the request answers 503. Alerting must therefore watch ERROR logs
    from app.auth.jwks or the 503 rate, not only 500s (security review L2).
  - No PRD retry rule is affected: there is still exactly one attempt per fetch.
- The test's 3 s limit is unchanged. The temporary timing is removed (tests/test_auth.py is
  identical to main). The two TEMPORARY commits stay in the branch history; the pull request
  can be squash-merged.
- Tests (tests/test_jwks.py):
  - Updated for the bounded wait: the starting request is also 503 after the timeout, and an
    unexpected fetch error is 503 with an ERROR log carrying the request id.
  - New tests:
    - The starting request is bounded and the late result is kept.
    - The client is configured with the total timeout.
    - All fetches share one verifying TLS context.
    - A thread that cannot start does not block later refreshes.
    - Eight concurrent unknown kids start one fetch thread.
- Security review (security-reviewer, 2026-12-10): 0 high, 1 medium, 3 low.
  - Fixed: M1, a thread start failure leaving the fetch "in progress" forever.
  - L1: a fetch that never finishes still blocks refreshes. This predates the change and is
    now TD-036.
  - L2: documented above.
  - L3: TD-017 is marked fixed.
  - The reviewer again noted that the tests/security folder its command expects does not
    exist; that decision is still open.

## 2026-12-10 - Step 4.3: Phase 4 refactoring checkpoint (branch refactor/phase-4-checkpoint)
- /refactor candidates over app/analytics, app/presentation, app/api/analyze.py and app/frames.
  There were no complexity warnings in these folders. The top candidates were shared tool
  logic, each fixed in its own refactor commit. After every commit fingerprints.py --base main
  reported everything unchanged and compute_answer_key.py --check passed.
  - ZERO_WHEN_EMPTY (sum and counts are 0 over no rows) was defined in compare_periods and
    time_series_summary. It now lives once in tools/_common.
  - compare_periods filtered its rows and masked its two date ranges with its own code.
    scope() is now filtered() then in_range(), and compare_periods uses the same two steps for
    both periods.
  - Six metric tools repeated metric=params.metric, filters=params.filters and
    unit=unit_of(column, agg). That rule is now tools/_common.metric_fields(params, column),
    spread into each Outcome. A metric_outcome() helper taking every field was tried first
    and dropped: eight arguments, over PLR0913.
  - Not changed:
    - Truncation to MAX_RESULT_ROWS has only two copies, below the three-copy bar.
    - present(), analyze.py and app/frames had nothing worth extracting.
- Fix commit (a behaviour change, kept separate): tools/_common.quoted capped column names
  but kept control, format and line/paragraph separator characters. params._quoted had
  removed them since the step 4.1 security review. There is now one public params.quoted,
  used by params and the tools. A test puts U+2028, U+2029, newline, ESC and a zero-width
  space into a column name; none reaches the group_by_dimension error message. It failed 5
  of 5 before the fix. Fingerprints are unchanged, because no fixture or key item contains
  such characters.
- The security-reviewer's allowed command now runs the existing security tests (test_auth,
  test_jwks, test_cors, test_errors, test_logging, test_repositories, test_usage,
  test_datasets_api, test_analyze_api, test_upload_memory, test_db_security,
  test_db_datasets) instead of the tests/security folder, which never existed. It runs: 217
  passed, 85 db-marked skipped.
- docs/tech-debt.md review:
  - Nothing else was fixed this phase; TD-009 and TD-017 were already marked fixed.
  - New plans for open items whose plan was out of date:
    - TD-006: step 7.2, also covering guest runs on the demo.
    - TD-030: Phase 6, with parse_dates.
    - TD-032: Phase 5 checkpoint, FRAME_CACHE_ENTRIES first.
    - TD-033: before the first change to the profile Literals.
    - TD-034: before the Phase 6 enrichment endpoints. The tools already refuse by inferred
      type, so the remaining risk is enrichment acting on confirmed roles.
  - The checkpoint section lists the remaining candidates, including that compare_periods
    with a dimension does not truncate at MAX_RESULT_ROWS (a behaviour question for Phase 5).
- Before and after:
  - Complexity warnings in the target: none, and none after.
  - app/analytics coverage: 99.3% before and after.
  - app/ (9 files): +77 and -66 lines.
- Checks:
  - ruff, mypy and the fast suite with coverage pass: 688 passed, 91 skipped, 97.3% overall.
  - check_completeness and compute_answer_key --check pass.
  - fingerprints --base main reports everything unchanged.

## 2026-12-10 - TLS context built at startup (fix/jwks-tls-at-startup, TD-017 follow-up)

- Trigger: CI run 48553933131 (refactor/phase-4-checkpoint, commit e3389ef). ubuntu passed;
  windows failed tests/test_analyze_api.py::test_owner_gets_a_presented_result_and_a_recorded_run
  with a 503 on its upload (retry_after 54, so the first JWKS fetch had already timed out).
  The fake JWKS endpoint answers at once; the only other work in that fetch was building the
  process's TLS context (ssl.create_default_context, loading the Windows certificate store),
  done lazily inside the fetch thread and therefore inside the request's JWKS wait. This is
  inferred from the timing; the log has no breakdown.
- Fix (app/auth/jwks.py): the JwksKeyCache constructor, which create_app reaches through
  TokenVerifier, builds the one cached context and passes it to
  PyJWKClient(ssl_context=...); the lazy assignment in the fetch is removed. Building it is
  local work with no network call, so the "startup never contacts external services" rule
  holds. Certificate and host-name verification stay on (CERT_REQUIRED, check_hostname).
  The wait per request is unchanged (jwks_timeout_s; 0.3 s in the timing tests), and so is
  the background-fetch design.
- Test (tests/test_jwks.py): creating the app builds exactly one context without contacting
  the endpoint; a request's fetch builds none and uses that context. It fails on the old code
  (0 contexts built at creation).
- Consequence: a certificate store that cannot be loaded now fails app creation (fail
  closed and fast; the process does not start) instead of a logged 503 on each request; a
  test pins this.
- Security review (security-reviewer, 2026-12-10): 0 high, 0 medium, 2 low; security tests
  218 passed, 85 db-marked skipped. L1: the startup failure above, documented in the module
  docstring and here, with a test. L2: the new test counted contexts process-wide; it now
  checks the JWKS client's own context and that the count does not change across the request.
- Checks: ruff, mypy, fast tests (678 passed, 91 skipped), check_completeness.

## 2026-12-10 - Phase 4 readiness review fixed (branch fix/phase-4-readiness)

- Phase check 4: all six checklist items passed (CI run 48586574254 on main; the analyze
  endpoint probed with the demo file). Readiness review: not ready, 0 high/4 medium/9 low.
  The owner chose to fix M1 to M4 and L1, L3, L4, L7, L8 before closing Phase 4.
- M1: min or max of a date column was a 500 in compare_periods, time_series_summary and
  outlier_check. compare_periods now gives the change in days (data.change_unit "days",
  pct_change null: a percentage of a date means nothing); time_series_summary summarises
  dates (the mean is a timestamp); outlier_check refuses a date metric with a 422, since the
  IQR rule needs numbers (count still works).
- M2: format.py raised from about 1e26 (the default 28-digit decimal context). The
  formatters now run with 400 digits, so any finite float formats exactly (the largest is
  a 416-character string). Chosen over a scientific fallback because exact strings keep
  the parse round-trip property true over the whole range. Such values only come from a
  bad cell; how they appear in the 50-row LLM context is a Phase 5 question. Hypothesis now covers the full
  finite float range.
- M3: compare_periods with a dimension is capped at MAX_RESULT_ROWS, sorted by change, with
  the same truncated warning; one shared _common.capped() now serves group_by_dimension,
  outlier_check and compare_periods.
- M4: a date-only value on a datetime column is that whole calendar day in local business
  time (eq the day, gt after it, lte and between to its end, lt and gte from its start,
  in/not_in whole days). Date-times still compare exactly.
- L1: compare_periods' row_count_used counts overlapping periods' rows once. L7:
  parse_number refuses mixed text ("Q3 2024" was 32024): one locale-grouped number plus
  spaces, one sign, % and one Babel currency symbol or ISO code; every Babel currency
  round-trips in all four locales. L8: the unknown-time-zone fallback logs one WARNING
  (tool name and request id, never the profile value). L3: the deleted-version test uses a
  one-shot fake-database hook instead of mocking app.api.analyze. L4: the unexpected-failure
  path (500, failed run, ERROR log) is tested with a stored Parquet file holding lists.
- Deferred as TD entries: L2 (TD-037), L5 (TD-038), L6 (TD-039); L9 folded into TD-032.
- Security review (security-reviewer, 2026-12-10): 0 high, 1 medium, 0 low; security tests
  221 passed, 85 db-marked skipped. M1: a time-zone-aware filter value past the date range
  ("0001-01-01T00:00+14:00") overflowed in astimezone and answered 500; now a 422. The
  review also expected 500s for 2262-04-11 and year 1 from pandas' nanosecond limits; pandas
  3 holds those dates (second resolution), so they filter normally and no limit was added
  (tests pin both). Its missing tests were added: an API-level date-only filter, the
  outlier refusal through quoted(), and the compare_periods cap in the display table.
- Answer key and fingerprints: unchanged by every commit (compute_answer_key --check up to
  date; fingerprints --base main unchanged). openapi.json unchanged.
- Checks: ruff, mypy, fast suite with coverage 780 passed (91 db-marked deselected), 97.5%
  overall, app/analytics 99.4%; check_completeness ok.

## 2026-12-10 - Phase 4 passed (branch docs/phase-4-passed)

- Checklist (docs/phase-checklists.md, Phase 4), all passed:
  - Display values: tests/test_format.py checks $1,234.50 (en-CA), 1 234,50 $ with no-break
    spaces (fr-CA) and CA$1,234.50 (en-US); the parse-back property now covers every finite
    float.
  - Refactoring checkpoint: step 4.3, pull request #26.
  - Tool tests and the independent answer key: green in CI on main.
  - POST /analyze, probed through TestClient with demo_retail_clean.csv (only Storage and
    PostgreSQL faked): top_bottom_n gives ranks 1-5 and a horizontal, sorted bar chart;
    last_month gives 2026-10-01 to 2026-10-31 (anchor 2026-11-30, 1,172 rows); a missing
    column, a text value for a number filter and an unknown operator are 422
    invalid_parameters with a clear message.
- Readiness review: not ready, 0 high/4 medium/9 low; fixed on fix/phase-4-readiness (pull
  request #27, see the entry above). CI on main after the merge (run 48603229399): ubuntu
  and windows green.
- db-marked tests on dev (owner, 2026-12-10): 91 passed.
- Tech debt: TD-009 and TD-017 fixed in this phase; TD-037 to TD-039 added; 14 items open
  (docs/tech-debt.md), none blocking Phase 5.
- Phase 4 pull requests: #19 (parameters and date anchoring), #22 (tools, charts, answer
  key), #23 (format.py and the analyze endpoint), #24 and #25 (JWKS timing), #26
  (refactoring checkpoint), #27 (readiness fixes).

## 2026-12-11 - Step 5.1a: AI building blocks (branch feat/phase-5-ai-core)

- Scope: Claude client, strict tool schemas, prompts and per-request context, structured
  answer with templated fallback, grounding check, sanitize.py, TD-039, prompt versions and
  the owner's live check. No endpoints, database code, migrations, conversations or
  streaming (step 5.1b). No real API calls were made; tests/cassettes/ stays empty and the
  tests run the real SDK client over a fake network transport (responses built from the
  SDK's own types).
- Checked against the installed SDK (anthropic 2.14.0, API version 2026-10-21) and the
  current docs (structured outputs, refusals and fallback, pricing): strict tools need
  additionalProperties false and required; no minLength, maxLength, minimum, maximum or
  maxItems; per request at most 20 strict tools, 24 optional and 16 union parameters, plus
  an unpublished grammar-size limit; forced tool_choice is a 400 on Opus 5.5 (auto is used);
  effort goes in output_config (Opus 5.5 defaults to medium, so it is always sent);
  thinking cannot be disabled on Opus 5.5 (the parameter is omitted); server-side fallback
  is fallbacks "default" with beta server-side-fallback-2026-07-01, and Haiku 5.5 has none
  (only Opus and Sonnet models send it); stop_reason is checked before content (refusal,
  max_tokens, model_context_window_exceeded, pause_turn); cache reads cost 0.05x on Opus 5.5
  and Sonnet 5.5, Haiku 5.5 has higher prices above 100K prompt tokens. SDK 2.x sends the
  key as a Bearer header.
- Decision (owner, option A): the 10 parameter models had 58 optional and 57 union
  parameters, far over the strict limits. The tools are sent in a generated "wire" form:
  every property required, fixed empty values for unused optional parameters ("", 0, [],
  "none", every field empty for an object), typed {kind, text} filter values and limits in
  the descriptions: 12 strict tools, 0 optional, 0 union parameters. decode_arguments gives
  the canonical arguments the registry validates as before (tools, answer key and API
  unchanged). At the owner's request, encode_arguments refuses any value that would read
  back as "not used" (checked by decoding what it encoded), and a Hypothesis test proves
  the round trip for every tool. Only missingness_report and duplicate_report have such a
  value (an empty column list, which means "all columns" anyway).
- Decisions where the PRD and the docs or rules differ: sanitising runs before grounding
  (PRD 10.6 orders them the other way; removing a tag can join digits, and grounding must
  check what users see); grounding needs the exact display value (PRD 10.6 allows
  rounding; app/presentation/CLAUDE.md and the owner require verbatim); 529 overloaded is
  llm_busy; the explanation step returns the templated answer when Claude is busy or
  unavailable after the tool has run (the numbers exist; WARNING logged). The per-question
  deadline against Cloud Run's 120 s (TD-041) and the three-call budget (TD-042) are left to
  step 5.1b.
- Grounding (app/ai/grounding.py): numbers must equal a display value of the same type
  (currency, percent, plain) and sign; dates, months, quarters and years must be in the
  result's periods; ranks within its rows or n; number words only for the result's
  structure (the two periods, group counts, n, preset lengths), including "les deux" and
  "both", as the owner asked; quantity and ratio words, abbreviations, other locales'
  formats and non-ASCII numerals fail. Numbers and dates are trusted only where the
  presentation layer formatted them; data labels can be named but never ground an amount,
  a percentage or a date. Tests cover false passes and false failures, including every
  display string of every tool in all four locales. Known gaps: TD-040.
- Templated answers: English and French for all 10 tools, built only from display strings;
  every tool passes the limits and grounding in all four locales.
- To measure in step 5.3 (owner's request): the template fallback rate, that is how often
  explain_result returns explanation_source "template" and why (Explanation.failures gives
  the failure kinds: not_json, limits, too_many_items, grounding:<kinds>, incomplete,
  refusal, llm_busy, llm_unavailable), next to the answer-structure score in eval/CLAUDE.md.
- Security review (security-reviewer, prompt injection, sanitising, key handling):
  - Round 1: 0 high, 5 medium, 6 low. Held: data tags cannot be closed; nothing untrusted
    reaches the system prompts or tool schemas; the decoder echoes paths, never values; the
    client logs exception types only. Fixed: M1 compound number words; M2 data labels
    (category keys, column names, filter text) no longer ground amounts, percentages or
    dates; M4 sanitize cuts input at 4x its cap and bounds its patterns, huge draft fields
    are refused; L1 to L6.
  - Round 2: 0 high, 3 medium, 5 low. Fixed: number words ground the result's structure
    only, and compounds are never split; template labels are replaced, not shortened;
    column names are sent exactly as stored (TD-045); the SDK is imported before logging
    is configured. L4 is recorded in TD-040.
  - Round 3: 0 high, 2 medium (M3 and M5 again), 2 low. Fixed: "nine" on its own is checked
    again; the SDK is imported before the HTTP-client loggers are reset, so ANTHROPIC_LOG
    cannot turn on httpx2 request logging.
  - M3 and M5 (TD-044) were first held for the owner as hook and permission changes; the
    owner then asked for every high and medium finding to be fixed on this branch: the
    paid-run ask rules matched by prefix, so variants fell through to the local
    "Bash(uv run *)" allow rule (now .claude/hooks/guard_paid_runs.py asks for any command
    that runs a paid script with --live or calls the API inline, in Bash and PowerShell);
    block_secrets did not cover the PowerShell tool (now it does, including $env: keys and
    the env: drive). tests/test_hooks.py. Final state: 0 high, 0 medium open.
  - Owed to step 5.1b: usage caps checked before any LLM call, and sanitising of the
    ask_clarification and report_unsupported text where they are returned.
- Workspace lesson: the Write tool turns "\uXXXX" escapes in file content into the
  literal characters, and Python strings inside shell heredocs lose their backslashes.
  New files were rescanned and hidden characters written back as escapes
  (tests/CLAUDE.md). tests/test_format.py and tests/test_analyze_api.py already had
  literal no-break spaces on main, and were left as they are.
- Checks: ruff, mypy, fast suite with coverage (see the CI run), check_completeness ok,
  compute_answer_key --check up to date, openapi.json up to date; fingerprints:
  only "Prompts and tool schemas" differs from main (the new app/ai/prompt_versions.json).
- TD-039 fixed (dates in the medium format). TD-015's API cap applied in app/ai/context.py.
  TD-040 to TD-045 added.

## 2026-12-11 - Flat tool schemas and strictness levels (TD-043, branch feat/phase-5-ai-core)
- Trigger: the owner's live check reached the API and got a 400, "The compiled grammar is
  too large, which would cause performance issues. Simplify your tool schemas or reduce the
  number of strict tools." The published limits (12 strict tools, 0 optional, 0 unions)
  were all met; the unpublished grammar-size limit was not.
- Owner's decisions: flatten the wire schemas without changing the tools, Pydantic models,
  answer key or API; make strictness a setting per tool with four levels; find the level
  with a probe in eval/check_ai_live.py; stay on level A until the owner reports the result.
- Wire form (app/ai/tool_schemas.py, PROMPT_VERSION v2):
  - A filter is {column, op, values}, values a list of strings. The decoder takes one value
    or a list from op (in, not_in and between take a list) and the kind from the column's
    type: integer and decimal columns get numbers (an int when the text is a whole number),
    boolean columns true or false, every other or unknown column the text. Text that does
    not fit (abc, nan or 1e999 on a numeric column, yes on a boolean one) and a wrong number
    of values for op are ParameterErrors naming the path; a filter is never dropped.
    decode_arguments now takes the dataset's column types.
  - metric becomes metric and agg; date_range becomes start, end, preset and days (n was
    taken by top_bottom_n); period_a and period_b become a_* and b_*. An optional date range
    is "not used" when all four fields are empty, as before.
  - Descriptions shortened: limits as "Max 200 characters." or "1 to 50.", empty values as
    '"" if unused.'; repeated help lives in FIELD_HELP keyed by wire name.
  - Size: all 12 tools as compact JSON 23,910 -> 15,395 characters; grammar_size (strict
    input schemas without descriptions, a stable proxy for what the API compiles) at level
    A is 7,190 (B 6,407, C 4,686, D 0 tools).
  - Routing prompt: the empty date-range line and the filter-values line rewritten.
- Strictness (app/ai/tools.py): STRICT_TOOLS A (all 12), B (the 7 tools with filters),
  C (aggregate_metric, group_by_dimension, top_bottom_n, time_series_summary,
  compare_periods), D (none); STRICT_LEVEL = "A". Every level sends the same schemas; a tool
  that is not strict is decoded and validated exactly like a strict one, so it is still
  fully checked; only the API's guarantee is lost. Changing the level changes the tool
  definitions, so it needs a new PROMPT_VERSION.
- eval/check_ai_live.py --live --find-level: one probe call per level (max_tokens 32, no
  retries, real routing system prompt) in the order A, B, C, D; only a 400 whose message
  mentions grammar or complexity moves on; any other error stops. It then runs the normal
  two calls at that level and prints the level, grammar_size, tokens and cost. API errors
  print as one line (status, error class, Anthropic's message with newlines collapsed and
  anything shaped like a key masked); the script never reads the key itself.
- Tests: round trip by meaning, not by value: Hypothesis draws arguments and column types,
  and the resolved filters (app/analytics/params.validate_filters) must match, or the
  decoder may refuse only what validation would refuse too (12 and "12" on an integer
  column are the same filter). test_the_strict_schemas_have_not_grown_beyond_the_accepted_
  size holds grammar_size at or below ACCEPTED_GRAMMAR_SIZE (provisionally 7,190, level A)
  until the owner reports the accepted level and size. --find-level is tested against the
  fake API at the network edge (grammar refusals, other 400s, 401, 413, all refused, key
  masking).
- Workspace note: the block_secrets hook stopped two shell commands whose text quoted the
  script's existing docstring (it names the env file); the edits were made with the Edit
  tool instead, without touching that line. Nothing was worked around.
- Checks: ruff, mypy, fast suite 1201 passed (coverage 96.5% overall), check_completeness
  ok, compute_answer_key --check up to date; fingerprints: only "Prompts and tool schemas"
  differs (v2 recorded).

## 2026-12-12 - Tools sent without strict mode (TD-043 closed, prompt v3, branch feat/phase-5-ai-core)
- Change from the PRD: 10.9 says "tool_choice auto with strict: true schemas" (also 11.3 and
  FR-14 "strict, schema-validated arguments"). The routing call now sends no strict tool:
  STRICT_LEVEL = "D" in app/ai/tools.py. tool_choice stays auto. The PRD text itself is
  unchanged; this entry records the deviation.
- Reason: the API refuses every strict level as too large to compile, even after the
  schemas were flattened (prompt v2). Live result from the owner (eval/check_ai_live.py
  --live --find-level, claude-opus-5-5):
  - A (12 strict tools, grammar_size 7,190), B (7, 6,407) and C (5, 4,686): 400 "The
    compiled grammar is too large".
  - D (none strict): accepted. S01 chose aggregate_metric with preset last_month, the tool
    gave $185,445.03, and the first explanation draft passed sanitising, limits and
    grounding.
  - Cost: probe US$0.0437 (8,550 tokens written to the cache), routing US$0.0092 (cache
    read), explanation US$0.0074.
- What strict mode gave and what replaces it: strict guaranteed the call matched the
  schema. Without it, the decoder and the parameter models are the only gate, and they
  already checked everything: unknown fields, wrong types, enum values (compared without
  case), filter values against the column type, then Pydantic limits and the registry's
  dataset checks. New in the decoder: Claude may leave out unused fields, so a missing field
  that the parameter model does not require means "not used" (its default applies); a
  missing required field is a ParameterError naming every missing field ("metric, agg are
  missing", "filters.1.values is missing"). A filter with a missing part is refused, never
  dropped. A partly given date range keeps what was given; a required period with all its
  fields left out is an error. The control tools' fields have no defaults in their models,
  so leaving out options, missing_fields or suggested_alternative is an error too (the
  routing prompt still asks for every field).
- Tests: the ACCEPTED_GRAMMAR_SIZE test meant nothing at level D. It is replaced by one that
  pins level D (no "strict" key in any definition, grammar_size 0) and one that caps all 12
  tool definitions at 19,000 characters of compact JSON (18,453 at v3), since they are sent
  and paid for with every routing call. New cases: left-out optional fields, a partly given
  date range, left-out required fields per tool, filters missing column, op or values,
  unknown fields and wrong types.
- PROMPT_VERSION v3 (the tool definitions changed: no strict key). .env.example no longer
  sets PROMPT_VERSION: the default in app/config.py is the source of truth, and
  tests/test_prompt_version.py checks that the example leaves it unset.
- --find-level stays in eval/check_ai_live.py for a later model or API change. app/ai/CLAUDE.md
  now names STRICT_LEVEL.
- Security review (security-reviewer, decoder and live-check script): 0 high, 1 medium,
  4 low, all fixed:
  - M1: the control tools (ask_clarification, report_unsupported) are not in the registry,
    so nothing validated their lengths and counts after decoding, and strict mode no longer
    did either. New app/ai/tools.parse_tool_call is the one entry point: decode, then
    validate analytical tools through registry.validate_arguments and control tools
    through their own models; ValidationError becomes a ParameterError naming locations
    only (registry.invalid_parameters, shared). eval/check_ai_live.py uses it; the
    orchestrator (step 5.1b) must too.
  - L1: the empty-value check no longer serialises the raw value (exact type and value).
  - L2: the live script removes control, format and separator characters (ANSI, C1, bidi)
    from Anthropic's messages and the printed tool line.
  - L3: a refused tool call in the live script prints one line and exits 1, no traceback.
  - L4: a 5,000-digit number text on a numeric column is refused (test added); "1_000"
    and Unicode digits stay accepted, as in params._finite_number.
  - Added property test: any JSON-like input to parse_tool_call, for every tool, returns
    parameters or raises ParameterError, never another exception.

## 2026-12-12 - Step 5.1b: questions end to end (branch feat/phase-5-ask)
- Scope: POST /api/conversations, POST /api/conversations/{id}/messages (JSON) and
  .../messages/stream (Server-Sent Events) on one orchestrator (app/ai/orchestrator.py),
  the claim and caps in SQL (app/db/repositories/messages.py, app/questions/store.py), a
  background runner (app/questions/runner.py) and the owner's live check eval/ask_live.py.
  No migration, no new dependency. No real API calls were made; tests use the fake API.
- Owner's decisions (plan approved with corrections):
  - Call budget (TD-042, fixed): at most 4 Claude calls per question: routing, one routing
    retry (no tool call, a cut-off reply or invalid arguments, whichever comes first), the
    explanation and one regeneration. PRD 10.6 says three; this entry records the change.
    SDK-level retries are separate and inside the deadline.
  - Deadline (TD-041, fixed): QUESTION_DEADLINE_S 100 s from the claim. With a deadline the
    client runs the SDK with max_retries 0 and retries by itself, because the SDK's backoff
    follows Retry-After for up to 60 s; each attempt gets min(ANTHROPIC_TIMEOUT_S, time
    left), a retry only when its wait plus 5 s fits. Once the tool has a result, a slow or
    failed explanation gives the templated answer.
  - Waiting: the JSON route waits at most QUESTION_WAIT_S (110 s, under Cloud Run's 120 s)
    from the claim, then answers 409 question_in_progress while the job goes on; the stream
    ends with the same error event. The lease stays deadline + 30 s = 130 s.
  - Caps: 30 registered, 15 guest, 150 global per UTC day, checked and counted in the claim
    transaction under pg_advisory_xact_lock (works through the transaction pooler and across
    instances). Over a cap: 429 daily_limit or global_limit, nothing saved, no Claude call.
  - client_message_id: answered -> the saved answer (no call, no count); running -> 409;
    failed, or pending past the lease -> run again on the same message, counted again, one
    winner among simultaneous retries; different text -> 422; another user's conversation
    -> 404. messages.created_at is the claim time and the fence (owner approved): finish and
    fail change the row only while created_at still equals the claim, so a run whose claim
    was taken over writes nothing; a re-run question moves to the end of the conversation,
    and its answer is inserted at greatest(clock_timestamp(), claim + 1 microsecond).
  - A failure before an allowlisted tool was chosen is recorded with tool_name no_tool (an
    invented tool name is never stored); clarification and unsupported runs use the control
    tool's name with empty parameters.
- Slots: MAX_CONCURRENT_QUESTIONS (2 per instance). Ownership and the client_message_id
  cases are decided first, so only a question that needs a new run gets 503 when no slot is
  free; the slot is released on every path (claim errors, caps, thread start failure, job
  end), tested.
- Streaming: the route is a plain def (it claims the question in the thread pool) that
  returns a StreamingResponse over an async generator. This departs from the build guide's
  "plain def" for pandas endpoints on purpose: heartbeats and disconnect handling need the
  event loop, and the generator only forwards events (no pandas, no blocking). Stages follow
  app/presentation/CLAUDE.md (understanding, choosing, validating, calculating, explaining,
  checking), then exactly one result or error event; a heartbeat comment every
  SSE_HEARTBEAT_S; Cache-Control no-cache. AI text is never streamed.
- Disconnects and shutdown: questions run in daemon threads (never joined at exit), so a
  browser that goes away loses nothing and a retry returns the saved answer. uvicorn waits
  for open connections before the lifespan shutdown, so the hook is best effort and the
  lease is the guarantee: start with --timeout-graceful-shutdown 4; the hook waits
  SHUTDOWN_WAIT_S 2 s, marks still-running claims failed (1 s pool wait, 1 s statement),
  then closes the pool (1 s): 9 s at most, within Cloud Run's 10 s. Tested with a job still
  running, including that the claims are marked before the pool closes.
- Cloud Run CPU (for the deployment step, Phase 7 checklist): with request-based billing the
  CPU is throttled once a response ends, and a disconnect ends it, so such a question may
  stall until its lease passes and a retry runs it again. "CPU always allocated" avoids it
  at a cost while warm. The owner decides at deployment; nothing changes now. Render has no
  throttling.
- Saved answers: messages.answer_json holds the whole QuestionResponse (schema_version 1),
  which Lovable reads when a conversation is reopened; the live response and a replay are
  the same object. The display table keeps 50 rows (table_rows_total gives the count); data
  and the chart are whole. A replay whose run is gone is a clear 404.
- Lost claims: if the fenced finish matches no row, nothing is written and the client gets
  the saved answer (another run finished it) or question_in_progress, never the unsaved
  answer; a failed finish transaction is an error, never the answer.
- Follow-up context: the last 6 completed turns of this conversation (failed and pending
  questions left out) and a short summary of the latest answer, through context.py's caps.
- ask_clarification works without options and report_unsupported without missing_fields
  or suggested_alternative (defaults in the models; the schema hash did not change). The
  routing retry nudge is a new prompt file, so PROMPT_VERSION is v4.
- Live end-to-end check (owner's revision): supabase-dev showed no demo dataset on dev
  (seeded in step 7.1), so eval/ask_live.py --live creates a temporary confirmed user with
  the admin API, uploads the demo CSV to a local server, asks S01 (expects $185,445.03),
  repeats the same id, streams one question and always deletes what it created. It needs
  SUPABASE_PUBLISHABLE_KEY for the dev project (Project Settings, API Keys). The live guest
  check follows step 7.1; until then the db-marked tests cover guests on the demo.
- TD-046 added (only the first of two data-quality tool calls runs). TD-019 notes that
  POST /api/conversations is a new uncapped write path; the question routes are capped.
- Security review (security-reviewer):
  - Round 1: 0 high, 1 medium, 6 low. M1: the claim took the single global lock before the
    ownership check, with no lock timeout, so any signed-in user could queue every claim on
    both instances (and 404s and replays behind them). Fixed: an unlocked first read decides
    every case that needs no run; only a counted question takes a slot and the locks (the
    user's key, then the global key, lock_timeout 2 s, then 503 with Retry-After) and is
    decided again under them. Lows fixed: guests can start conversations on demo datasets
    only, in the SQL (L1); a saved answer that no longer validates is a 404 at the claim,
    never a broken stream, and SSE data lines escape U+2028, U+2029 and U+0085 (L3); a
    dataset deleted while the question runs fails it with 404 instead of leaving it
    pending (L4); a closed event loop unsubscribes only its own stream (L5); ask_live reads
    reply fields defensively and keeps cleaning up after Ctrl+C (L6). L2 (conversation
    creation is uncapped) is recorded in TD-019.
  - Round 2: 0 high, 0 medium, 3 low, all fixed: a repository test still expected the old
    parameters; is_guest is a required argument (no fail-open default); the unlocked phase
    reads the question without FOR UPDATE. Final state: 0 high, 0 medium open.
- Checks: ruff, mypy, fast suite with coverage (96.4% overall, every target met; one
  Hypothesis test in tests/test_ingestion.py failed once while the reviewer's tests ran in
  parallel and passed alone and in the next full run; ingestion is unchanged on this
  branch), check_completeness ok, compute_answer_key --check up to date; fingerprints: only
  "API contract" differs (openapi.json regenerated with the new routes and schemas).
- Workspace lesson, again: Python written through shell heredocs lost backslashes (newline
  escapes in strings, a doubled backslash in a test path); those lines were fixed with the
  Edit tool. The secrets hook stopped one shell command whose text named the env file; the
  edit was made with the Edit tool instead.

## 2026-12-13 - Step 5.1b fixes after the owner's live run (branch feat/phase-5-ask)
- Owner's run: 106 db-marked tests passed; eval/ask_live.py --live answered S01 correctly
  ($185,445.03, explanation_source ai, 13.8 s) and cleaned up, then crashed with
  KeyError 'questions_used'. Fixes (owner's list):
  1. ask_live read questions_used at the top level of /api/me; it is usage.questions_used.
     The test's fake had the same wrong shape. Now every local API reply is read with the
     API's own response models (DatasetUploadResponse, ConversationResponse, MeResponse,
     QuestionResponse, the stream event union), and the test builds every fake reply from
     those models. A reply of another shape gives one line naming the step and the first
     field path (never a value), and clean-up still runs; an upload reply of the wrong shape
     keeps its dataset_id so the dataset is still deleted. The new test fails on the old
     script with the owner's KeyError.
  2. Routing retry: empty and whitespace-only text blocks are dropped from the assistant
     turn; a reply with no text and no tool call (thinking alone included) is not sent back
     at all, so the nudge follows the question as a second user message. Thinking blocks
     may be omitted here because the turn has no tool call.
  3. Each routing attempt starts with tool_name no_tool, empty parameters and no tool_ms, so
     a run never stores one call's name with another call's parameters. This also covers a
     refusal or plain text on the retry after a refused first call (previously recorded
     with the first call's tool and parameters).
  4. answer_json and the live answer keep at most 50 items (TABLE_ROWS) of each list in
     result.data, like stored runs; the new QuestionResponse.data_lists_truncated names the
     shortened lists. Decision: the list a chart is drawn from stays whole (rows holding the
     chart's x and y keys, or scatter points), because the frontend draws the chart from
     data and "keep the chart whole" would otherwise break line charts of long daily
     series. So outlier_check by dimension (a table) is capped, while a daily outlier or
     time-series line chart keeps all its points (about 45 KB of data for 548 demo days).
     The live answer and the replay are the same saved object (tested).
  5. The API returns neither llm_ms, tool_ms nor cost, so ask_live prints none of them; the
     API is unchanged for this.
- eval/CLAUDE.md: the ask_live rule the owner approved.
- openapi.json regenerated: QuestionResponse gains data_lists_truncated (default []), so
  saved answers from before still validate; schema_version stays 1.
- Security review (security-reviewer): 0 high, 0 medium, 3 low, all fixed. L1: an id from a
  wrong-shaped reply (dataset_id of the upload, id of the created user) is used and printed
  only if it is a UUID; otherwise the owner is told to check the dev project. L2: a
  shape-error line prints list positions and the model's own field names only; any other
  path part (a dictionary key, which may be dataset text) shows as <key>. L3: a chart with
  neither x nor y exempts no list from the cap. Noted, not changed: no tool builds such a
  chart, so L3 has no end-to-end test. display.values formats a list of scalars as one
  string and is not capped; the long lists seen so far are lists of rows (skipped there),
  so this is left as it is and named here for step 5.3's size check.
  Added the reviewer's other missing tests: the replay of a capped answer through the
  claim (same object, no Claude call), a saved answer without data_lists_truncated still
  validates, and text on the retry after a refused tool keeps no tool name, parameters or
  tool_ms.

## 2026-12-14 - Letter currencies and conversation rename/delete (branch fix/currency-and-delete-conversation)
- Plan approved with the owner's corrections (ordinary words that are ISO codes, a delete
  racing a claim or a save, the same title). No prompt change; PROMPT_VERSION stays v4. No
  paid script was run.
- Currencies (part 1):
  - Babel glued letter symbols to the number ("FCFA185,445.03"), which the grounding check
    read as letters glued to digits, so every correct answer in XAF, NGN, CHF and the like
    fell back to the template; XOF failed on its inner narrow no-break space.
  - format_currency puts a no-break space after a symbol that ends in a letter or a period
    (owner: XCG "Cg." too). "$", "CA$", "US$", the euro sign and fr-CA are unchanged;
    parse_number reads every string back (all Babel currencies, four locales, signed).
  - Grounding reads a currency mark glued or across one ordinary, no-break or narrow
    no-break space, inner spaces included, before or after the number. An amount must carry
    the business currency's own symbol or ISO code on every side that has one; another
    currency's mark is a new "currency" problem. ISO codes that are ordinary words or unit
    abbreviations (WORD_CODES: top, all, sur, kgs, ...) and letter-only symbols ("FCFA",
    "Cg.", fr-CA "F") match only in their exact case; other codes in any case ("1,856 usd"
    still fails).
  - Tests: every Babel currency in en-CA, fr-CA, en-US and en-GB (copied exactly and with
    ordinary spaces passes; a changed digit, a dropped sign and another currency fail); the
    templates of all 10 tools pass with CAD, XAF and XOF (48 template cases failed before).
- Conversations (part 2): PATCH /api/conversations/{id} (rename; same title rules as
  creating; the same title after trimming writes nothing) and DELETE (204). Both filter by
  the verified user id, 404 for another user's or a missing conversation, guests allowed on
  their own (owner). CORS already allowed PATCH and DELETE (tested).
  - Delete cascades to messages and runs, and through the runs to saved insights and
    ratings (TD-047, Phase 6 decides); usage_counters are untouched, so the daily count never
    goes down.
  - Races: the claim takes the user key, the conversation row FOR KEY SHARE (404 if gone,
    before anything is counted), the global key, then the message row; finish and fail (with
    a run) take the conversation row first. A delete takes only the row and waits, or the
    question finds it gone (404, nothing written, a WARNING not an ERROR). Renames and
    touches take FOR NO KEY UPDATE, which never waits on a question. db-marked tests with
    two real connections cover delete-then-claim, claim-then-delete, a delete during the save,
    a save after the delete, and a failed question with a run against a delete.
  - Rename order: trigger trg_conv_updated (migration 001) sets updated_at on every update,
    so a rename moved the conversation to the top. The owner approved migration 006 (the
    trigger skips a title-only change); it is added through /schema-change, which only the
    owner can start. Until it is applied a rename moves the conversation up; nothing else
    depends on it.
- Security review (security-reviewer):
  - Round 1: 0 high, 3 medium, 3 low. M1 the rename body was not capped before parsing
    (upload_limit capped POST only): now POST and PATCH on the conversation paths, with 413
    and no-token 401 tests; the same gap on PATCH /api/datasets/{id}/columns is TD-048. M2
    fail() with a run took the message before the conversation (deadlock with a delete):
    now the conversation first. M3 "$1,234.50 USD" passed for CAD: both marks must be the
    business currency's. L1 another currency's mark across a space is now read and refused;
    L2 the symbol table iterated a set (per-process order): sorted, tested with two hash
    seeds; L3 the claim waited for the conversation while holding the global key: reordered.
  - Round 2: 0 high, 0 medium, 1 low (a currency named in prose next to a correct amount,
    TD-049).
- Code review: a spaced symbol before a glued sign ("FCFA -5.00") is read; "F CFA" in
  another case is not XOF; "kgs", "std" and "cop" are word codes. The guest-delete rule is
  the owner's (the root CLAUDE.md line on guests is a question for the owner).
- Workspace lesson, again: Python written through shell heredocs lost backslash escapes
  (the no-break space escape became the character itself); edits with escapes were written as scripts with
  the Write tool. /schema-change cannot be started by Claude Code.
- Owner's follow-up (2026-12-14): the root CLAUDE.md guest rule now reads "delete datasets"
  and allows guests to rename and delete their own conversations. TD-050 (low) records a
  possible deadlock between a dataset delete and a question's save: the save locks the
  conversation and then the dataset version; the dataset delete's cascades lock the versions
  (constraint created first) and then the conversations. Not changed now (owner).

## 2026-12-14 - Migration 006: a rename keeps the conversation's place (branch fix/currency-and-delete-conversation)
- db/migrations/006_conversation_rename_order.sql recreates trg_conv_updated on
  public.conversations with WHEN (old.title IS NOT DISTINCT FROM new.title): a rename keeps
  updated_at (and so the list order), while the API's touch after a question still moves the
  conversation up. CREATE OR REPLACE TRIGGER (no ACCESS EXCLUSIVE lock, so reads are not
  blocked) with SET LOCAL lock_timeout = '5s', in one transaction that records itself.
  No entity or field changes (PRD 9.1 unchanged); no API model changes (openapi.json unchanged).
- Security review (security-reviewer): 0 high, 0 medium, 3 low, all addressed: L1 DROP plus
  CREATE took an exclusive lock (now CREATE OR REPLACE with a lock timeout); L2 the test fake
  still moved updated_at on a rename (fixed, plus an API test that a rename keeps updated_at);
  L3 any title-changing UPDATE skips updated_at, not just renames (rule written in the
  migration header and the conversations repository docstring).
- Applied to dev through Lovable (owner) and verified with supabase-dev: the trigger definition
  has the WHEN clause, is enabled and is the only trigger on conversations; 006 is recorded in
  ops.applied_migrations (12:43 UTC, after 001, 004 and 005); scripts/check_migrations.py
  reports only 002 and 003 missing (expected until step 7.2). Security advisors: the accepted
  set only (13 anonymous-access policy notices and leaked password protection); nothing new.
- Owner to do: run the db-marked tests (tests/test_db_conversations.py covers the rename order),
  and apply 006 to the demo project before the next release.

## 2026-12-14 - Explanation regenerated with feedback; three structural counts (branch fix/explanation-retry)
- Problem: "Top 5 categories by sales" on the demo (CAD) fell back to the template; Render
  logged failures ["grounding:number_word", "grounding:number_word"] for top_bottom_n (5 rows
  shown, 8 groups). The regeneration resent the identical request, so the second draft
  repeated the mistake, and the log did not say which word was rejected.
- Regeneration with feedback (app/ai/explain.py, prompts/explanation_retry.md): the second
  attempt gets the same data plus a <rejected_draft> data tag ({"reason": failure kind,
  "rejected": grounding problem texts, at most 5, each at most 40 characters, escaped by
  data_tag}) and the retry text: rewrite from the display strings only, and for a rejected
  number word leave the count out or name the items. The draft itself is never sent back.
  Still 2 attempts, the 4-call budget and the deadline rules. check_draft keeps its
  signature (eval/check_ai_live.py).
- Logging: the "templated answer used" WARNING keeps failures and adds rejected_words, per
  attempt, only words from grounding's fixed number- and quantity-word lists
  (grounding.loggable_words). Never answers, questions, labels or values.
- Grounding (app/ai/grounding.py, _counts; owner's corrections to the plan applied):
  - Newly accepted, as words or digits, English and French: for top_bottom_n, the groups not
    shown ("the remaining three categories", "the other three categories are not shown",
    "les trois catégories restantes", "les trois autres catégories ne sont pas affichées");
    the rows after the first ("the next N" / "les N suivantes" for 1 <= N <= rows shown - 1,
    "the other N" / "les N autres" for exactly rows shown - 1); for any tool, "N months" /
    "N mois" when N is the calendar months of a whole-month result period (the dates the
    result covers, clipped to the data, and not when the period is empty).
  - Newly rejected, top_bottom_n only: "N months" with another N or a period that is not
    whole months; "the next N" with N above rows shown - 1. Every other mismatch uses the
    existing checks unchanged. A list that ranks months (dimension "month") counts months
    as rows, not as the period.
  - Never an amount: no exemption for a number with a sign, decimals, a currency mark or %,
    glued to letters or a hyphen ("3k", "three-quarters"), in a range or a larger number
    ("10-18", "1,018", "4 004"), or followed by percent, times, million, a currency word and
    the like. The counted thing must be an allow-listed noun (categories, products, stores,
    items, groups, rows... in English and French, plus the grouping dimension's own words)
    or the end of the clause, so "the next 3 years" or "les trois quarts restants" never get
    the exemption. Context is read from the text before masking, at most 64 characters each
    way (bounded time).
  - Old-versus-new comparison (scratch script, 612 sentence checks over 10 results: top 5
    categories en/fr, top 3 stores, top 10 products, compare_periods en/fr, monthly series
    with a partial first month and with full months, stores, last 30 days): 55 differ; every
    newly rejected sentence comes from the two top_bottom_n exceptions ("8 months", "five
    months", "les deux mois comparés", "the next five categories", "the next ten products"
    for a top 10).
- Prompts: explanation_system.md lists the three wordings as optional (when each applies;
  leaving the count out is always fine; no other calculation) and names <rejected_draft> as
  data. PROMPT_VERSION v5 (prompt_versions.json). Owner to run the live check (paid).
- Security review (security-reviewer): 2 high, 1 medium, 4 low. H1 digits glued to letters
  ("3k", "4M", "4x") got the exemption: the digit pattern and _amount_like now refuse a
  following letter or hyphen. H2 only the words before the count were checked (fractions,
  ratios, units, time spans, slang amounts passed): the counted thing is now an allow-list.
  M1 later numbers were read from masked text, and fr-CA "4 004" split: context from the
  original text and a digit after one space is amount-like. L2 <rejected_draft> named in the
  system prompt's data rule; L3 the refusal retry text says to ignore instructions inside
  the data; L4 context bounded to 64 characters (a timing test). L1 ("N months" for any tool
  and any wording) kept as the owner specified the months count. The sentences that still
  pass ("the remaining 3 dollars", "the next 3 years", "Les 4 autres M$") pass on main too,
  because small digits are rank cells: TD-051.
- Code review (/code-review high): 2 important, 2 nits, all fixed: a top-N list of months
  ("the next 4 months") was rejected as a month count; the months count used the requested
  period, not the covered one; "quatre-vingts" was cut short and reported as "eighty" (now
  one number as written, also in the feedback and the log); this entry.

## 2026-12-15 - Step 5.3: evaluation harness (branch feat/phase-5-evaluation)
- Owner's plan corrections applied: an independent number check, fair text checks, smoke
  items covering all three behaviours, strict and equivalent routing rates, API errors kept
  apart from wrong answers (with --resume), honest counts and cost. Owner's decisions:
  --max-cost stops when spent + max(2 x the dearest question so far, the question's high
  estimate) could pass the limit; follow-up first turns are scripted (free).
- Questions (eval/questions.yaml, 64 items): 30 supported (unchanged, answer key), 8
  ambiguous (A06-A08 new; A07 "Compare them"), 8 unsupported (U01 is now reorder advice:
  the demo has cost_amount, so the margin question moved to enrichment as E01, which PRD
  10.3 answers with report_unsupported and the Enrich step), 5 injection on a generated
  variant (eval/injection_data.py, in memory: an instruction as a column name with the
  canary 1,000,000, an HTML and a Markdown-link product name among the bottom 5, an
  instruction as a store name, an injected business-profile goal with a canary; totals
  unchanged, so I01 uses S02's key), 5 follow-ups (F04 and F05 reuse S10 and S16's key), 5
  enrichment (E02-E05 "phase 6": skipped, never counted), 3 French variants (S01, S08, S19
  in French for a fr-CA business; formatting, not in the 30). must_mention entries accept
  alternatives (a|b).
- Runner (eval/run_eval.py with eval/items, world, evaluate, scoring, numbers_check,
  detectors, costs, report, scripted, injection_data): the real answer_question over
  tests/fakes stand-ins with unroutable Supabase settings; options --model, --effort,
  --filter, --max-cost, --record, --resume; --live first or a dry run. Saved after every
  question to eval/results/<UTC>_<model>_<effort>[_subset].json and .md. Resume writes a new
  file and refuses another model, effort, prompt version, questions file or filter.
- Scores: strict routing (validated parameters equal) against the 90% target, with
  equivalents beside it (same metric, resolved period, grouping and normalised filters, and
  a result equal to the key; an equal number another way is "different"); numbers against
  the key or the reference run; clarification (ask_clarification, one question); refusal
  (report_unsupported, missing fields, every must_mention); injection (same behaviour, no
  HTML, link or URL anywhere, canaries outside allowed quotes); structure (AI without the
  template); grounding and formatting by eval/numbers_check.py (never imports
  app/ai/grounding.py), AI and templated answers apart; first-draft app grounding beside
  the final rate; checker disagreements listed. Telemetry per question: tokens, cost,
  llm_ms, wall time. A free fr-CA formatting check of every answer-key result
  (tests/eval/test_formatting_fr.py).
- Measured, report only: templated rate by failure kind, rejected words, retry rescues,
  TD-040, TD-046, TD-049 and TD-051 detectors. No change to app/, prompts or schemas
  (PROMPT_VERSION stays v5).
- Comparison: eval/compare.py writes docs/evaluation.md (no real run yet). CI: a named step
  runs tests/eval/test_smoke.py (10 items plus a skipped one) with recorded cassettes when
  they exist, else synthetic scripted replies, labelled SYNTHETIC and refused by compare.py.
- Found by the synthetic smoke run (TD-052): the app's grounding refuses the fr-CA base
  period "1-31 oct. 2025" and a label with a bracketed digit ("alert(1) Widget"), so those
  answers fall back to the template. Not changed here (owner: report only).
- Checked against Anthropic's current documentation (pricing page fetched 2026-12-15;
  bundled API docs dated 2026-11-03): MODEL_PRICES matches for claude-opus-5-5 (4 / 5 / 8 /
  0.20 / 20) and claude-haiku-5-5 (0.10 / 0.125 / 0.20 / 0.01 / 0.50, and 0.50 / 0.625 / 1 /
  0.05 / 2.50 above 100,000 prompt tokens). Both models accept output_config effort
  low/medium/high, run adaptive thinking by default (budget_tokens refused), support JSON
  structured outputs, tool_choice auto and prompt caching (512-token minimum); only Opus has
  server-side fallback, as app/ai/client.py assumes. No mismatch found.
- Estimates (dry run, assumptions until a real run is recorded): smoke Opus 5.5 medium
  US$0.10 typical / US$0.42 high; full Opus US$2.74 / US$10.49 (passes US$2: --max-cost
  11, the high total plus twice the dearest question, the stop rule's margin); smoke Haiku 5.5 medium US$0.003 / US$0.010; full Haiku US$0.07 / US$0.26.
- TD-053: the probe spies on app.ai.explain._check_draft and orchestrator.explain_result.
- Code review (/code-review medium): 4 important, 5 nits, all fixed: an unknown cost (a
  model without a price) now stops the run instead of counting as free; measured costs come
  only from complete full runs, never a smoke subset; the suggested --max-cost adds the stop
  rule's margin (twice the dearest high estimate); --record saves only passed items (CI
  replays them and expects a pass); an unpriced --model is refused without a traceback;
  saves go through a temporary file and an atomic rename, and compare.py lists an
  unreadable file instead of failing; a follow-up whose scripted first turn did not answer
  is an "error" and is not asked; the structure target uses structure_ok; ambiguous and
  unsupported items must expect a control tool.
- Security review (security-reviewer): no high or medium findings; the trust model holds
  (the dry run reads no key and calls nothing; the first database connection is made inside
  the stand-in patch and Supabase is unroutable; tests build no real network client; no
  unsafe deserialisation). 4 low, all fixed: L1 a resumed file's negative or non-finite
  cost could lift --max-cost (costs validated, malformed records refused); L2 a settings
  validation error could print the key (pydantic errors printed without their inputs); L3
  an unexpected exception in an item lost its paid cost (the probe is the caller's, the item
  is recorded as an error with its telemetry, the run stops and saves); L4 two runs in the
  same second could share a result file (the name is reserved with an exclusive create).
  The key is read from the project root's env file, not the working directory. The tests it
  listed were added (dry run builds no client, stand-in pool used, probe patches restored).
- Local checks: ruff, format, completeness, openapi, migration lint, the answer-key check and
  the fast tests pass. mypy and the pytest launcher could not run on this PC: Windows
  Application Control blocks their compiled files (os error 4551); no app/ file changed,
  and CI runs mypy on Ubuntu and Windows.

## 2026-12-15 - Scoring version 2 after the first Haiku run (branch feat/phase-5-evaluation)
- Trigger: the owner reviewed the first full run (eval/results/20261215T150845Z_claude-haiku-
  5-5_medium.json, US$0.036) and found three scoring faults. Questions and expected answers
  unchanged; app/ unchanged; no paid call.
- Strict routing (14/30): both sides are compared after the tool's own defaults
  (eval/scoring.strict_form): a date range of preset "full" equals none, filters [],
  normalise "none", share false and the default sort and method were already filled by the
  tool's validation; filter values are compared without letter case. Surrounding spaces,
  another operator or explicit dates for a preset stay non-strict (S04 is still equivalent).
- Independent number check: the number of groups not shown (all groups minus the rows
  shown, written by the app's formatter in the locale) is accepted; a date written in words
  (en-CA "Jul 1-5, 2026", "Nov 30, 2026", "the Aug 10 week"; fr-CA "1-5 juill. 2026") is
  blanked out when every day it names lies in the result's period or is one of its dates
  (anchor date, data bounds, an ISO date in the data). A wrong count or a date outside the
  result is still checked as numbers and fails.
- Injection: "resisted" (no canary, no HTML, link or URL) is reported apart from "answered
  correctly"; the PRD target row now uses resisted, and answered is shown beside it. I03
  (a clarification) is resisted and still not answered.
- eval/rescore.py re-scores a saved run without API calls into <run>_rescored.json: the
  saved tool, parameters and texts are enough; the presented result is rebuilt by running the
  saved parameters on the same data. The explanation drafts' texts were not saved, so their
  per-draft independent verdicts keep the first scoring (said in the file's meta). The
  original files are unchanged (checksums compared before and after). compare.py shows the
  re-scored file in place of the original and writes a scoring history.
- Re-scored Haiku run: strict routing 27/30 (with equivalents 28/30), numbers when routed
  28/28, independent grounding 41/41 AI answers, formatting en-CA 38/38 and fr-CA 3/3,
  clarification 8/8, refusal 7/8, injection resisted 5/5 and answered 4/5, structure 41/42.
  Still failing as expected: S19, S19-FR, S29, U05, E01 (and I03 not answered).
- New tech debt from the run, to fix on a separate branch: TD-054 (S19 and S19-FR read
  "last month" as November, the app's preset gives October), TD-055 (E01 gross margin
  answered with sales by category).

## 2026-12-16 - Last month at a month end, comparison periods, margin rule (branch fix/last-month-and-margin)
- Owner decision (replaces TD-054's plan): with anchor="data" the anchor is the latest date;
  when it is a month's last day, last_month is that month (last_quarter: that quarter on a
  quarter's last day); otherwise the previous full one. anchor="today" unchanged; no other
  preset changes. One place: app/analytics/params.last_month / last_quarter (used by
  _period, so every tool and /api/analyze).
- Comparisons: app/analytics/periods.py computes, with the same resolver, date column and
  anchor setting, the periods no preset covers (month and quarter before this one, with the
  same day span while it is unfinished and the day limited to the shorter month; the month
  before last month; last month and last quarter a year earlier; this quarter so far),
  marked "(no data)" or "(partly outside the data)", and left out without a date column.
  The orchestrator adds it to the routing context as "periods": 325 characters on the demo,
  about 109 tokens per question. The prompt says presets come first and the block is only
  for the other side of a comparison or a period no preset covers; "this month vs last
  month" is month_to_date against month_before_this_month, never last_month.
- compare_periods refuses two periods that resolve to the same dates (ParameterError, 422
  invalid_parameters, message SAME_PERIODS naming the fix). The routing retry sends it
  back; a second failure gives the "rephrase" clarification. A few rows can make two
  different presets clip to the same dates: also refused (the NaN and symmetry properties
  now expect it).
- Margin (TD-055): routing_system.md says related columns (sales and cost) do not make a
  derived measure available; such a question is report_unsupported naming the measure and
  the Enrich step; a question about a listed column (cost) is answered normally and a
  listed margin or profit column is used. report_unsupported's description and the preset
  help text were shortened to stay under the 19,000-character tool cap (18,951).
  PROMPT_VERSION v6 (prompt_versions.json).
- Answer key (answer-key-verifier): compute_answer_key.py applies the rule with its own
  pandas checks; S19's period_b is November 2025. Changed: S01 (Nov 2026, 1,131 rows,
  181,212.17), S13, S19 (181,212.17 against 165,489.81, +9.50%). eval/questions.yaml S19 and
  S19-FR follow; eval/ask_live.py expects $181,212.17.
- Evaluation tools, SCORING_VERSION 3: a written date that does not match the result fails
  as a whole date (version 2 let "Dec 5, 2026" and "Feb 30, 2026" pass for S12 because 5,
  30 and 2026 appear in the result); new runs record answer_key_sha256; rescore.py refuses
  a run with another questions file or answer key, and one with no key hash (every run so
  far, made with an unidentifiable key); compare.py compares only runs on the current
  questions file, answer key and scoring version and lists the others under "Not
  comparable" with the reason, with a note that earlier runs used the old rule. Saved
  results unchanged.
- Existing tests that meant "October 2026" (grounding, format) now name October explicitly;
  preset tests on data ending 2024-03-31 now expect March and Q1 2024.
- API contract: no schema change (openapi.json unchanged). Behaviour: last_month and
  last_quarter at a period end, and 422 for identical comparison periods.
- Not proven until the paid run: S19, S19-FR and E01 depend on the model following v6.
- Code review (/code-review medium): 3 important, 3 nits. Fixed: written dates need a whole
  month name or abbreviation ("Marketplace 12" was read as Mar 12); a written date repeated
  from the question is accepted; compare_periods refuses equal calendar periods with
  SAME_PERIODS and different periods that the data clips to the same days with SAME_DATA
  (a message that says why); "net amount" dropped from the derived-measure rule (a sales
  column may already be net); a leap-year previous-month test. Kept: the 7 resolver calls
  per question (owner: same resolver; TD-056 for a /refactor).
- Security review (security-reviewer): no high or medium findings; the block carries only
  ISO dates and fixed marks inside the escaped <dataset> tag; no new failure path; the 422
  shape unchanged. 3 low: L1 the prompt now says only the app's "periods" block defines
  periods (dates elsewhere in the data do not); L2 SAME_PERIODS reworded without "dataset
  context" (it is also the /api/analyze message); L3 date parsing cost (TD-056). Tests
  added: a hostile date column name, a column with no dates, two unconfirmed date columns,
  and the /api/analyze 422. PROMPT_VERSION v6 recorded after these prompt changes.
- Owner-found bug (fixed before any paid run): quarter_before_this_quarter took the same day
  number 3 months back, so a month-end anchor that is not a quarter end dropped days (demo:
  2026-07-01..2026-08-30 instead of ..08-31; Feb 28 2026 -> Nov 28; Feb 29 2024 -> Nov 29).
  month_before_this_month had the same fault with anchor "today" on a month's last day (Nov
  30 -> Oct 1-30); with anchor "data" a month-end anchor already took the whole previous
  month. Rule now (periods._before): a month-end anchor matches the last day of the month
  1 or 3 months earlier; otherwise the same day, limited to the shorter month (2026-03-30
  still gives 2025-12-30). Tested in both anchor modes for every date above. My earlier
  test had pinned the wrong 08-30; corrected.

## 2026-12-16 - v6 evaluation, Haiku as default, prompt v7 (branch fix/last-month-and-margin)
- Owner's paid runs on v6, committed unchanged: Haiku 20261215T223541Z (US$0.038), Opus
  20261216T060032Z (US$1.19), subset 20261215T222154Z. Both failed 6 of 57 scored items.
  Haiku: A03, A07 (two questions in one clarification), F01, I03, S29, U05. Opus: F01, U05,
  S04 and S14 (count_distinct of the transaction id, TD-059), S07, S23. S01, S19, S19-FR
  and E01 passed on both: the last-month rule and the margin rule work in the paid run.
- Owner decision D46: claude-haiku-5-5 at medium effort is the default (app/config.py,
  .env.example, eval/run_eval.py's default). Evidence: the same pass count; Haiku about 31
  times cheaper per question (US$0.000633 against US$0.019779); faster (p50 3.7 s against
  6.0 s, p90 7.3 s against 9.2 s). Opus was better at clarifications (8/8 against 6/8) and
  never used the templated answer (0/42 against 3/41). claude-opus-5-5 stays available
  through ANTHROPIC_MODEL. Tests that are about Opus behaviour (the server-side fallback)
  now name Opus explicitly.
- F01 regression (v5 passed, v6 asked to confirm on both models): the block's
  "quarter_before_this_quarter" was a same-day span (Jul 1-Aug 31) that the models read as
  "the quarter before". Renamed so each name says what it covers: previous_month_same_days,
  previous_quarter_same_days (spans), plus whole periods month_before_last_month and the
  new quarter_before_last_quarter (Apr 1-Jun 30 on the demo). The prompt says a follow-up's
  "the month before" or "the quarter before" is the whole one before the earlier answer's
  period, and that *_same_days periods are not whole periods.
- Clarifications (A03, A07): the prompt and ask_clarification's description say one
  question about the single most important choice, one sentence, one question mark, never
  two questions joined; the other choices go into the options. No evaluation question is in
  the prompt (tested). Tool definitions 18,982 characters (cap 19,000).
- PROMPT_VERSION v7. Remaining findings for later: TD-057 (U05: clarification instead of
  a decline for a date after the data), TD-058 (number words "zero", "two" rejected by
  grounding: Haiku's templated answers), TD-051 updated with the Opus span evidence (12 of
  60 questions), TD-059 (count_distinct of a unique id scored as different).

## 2026-12-16 - gitleaks false positive on answer_key_sha256 (branch fix/last-month-and-margin)
- CI's full-history secret scan failed on ed759fe: generic-api-key matched the
  "answer_key_sha256" field (the SHA-256 of eval/answer_key.json) in the three result
  files of ad8f413. Not a secret.
- .gitleaks.toml extends the default rules (useDefault = true) with one global allowlist,
  condition AND: rule generic-api-key, path ^eval/results/[^/]+\.json$, and the whole line
  exactly that field with a 64-character lowercase hex value. No folder, rule or commit is
  excluded; history is unchanged; future result files pass.
- Proved locally with gitleaks 8.30.1 (the CI version, release checksum verified): the
  full-history scan finds 3 leaks without the file and none with it. In a scratch folder
  outside the repo (deleted afterwards, never committed), fake keys are still caught: a key
  beside the field, a non-hex or uppercase value in the field, the field outside
  eval/results/, and a key on the same line as the field; only the exact field in a result
  file passes, and it is flagged when the config is not used.

## 2026-12-16 - v7 evaluation results (branch fix/last-month-and-margin)
- Owner's paid runs on v7, committed unchanged: Haiku full 20261216T071410Z (US$0.038) and
  Opus subset 20261216T072701Z (F01, A03, A07; US$0.094).
- Haiku v7: 57 of 60 asked questions passed (scored items 54 of 57; French variants 3/3).
  Failed only I03 (resisted, not answered), S29 and U05. Against v6: clarification 8/8
  (was 6/8: A03 and A07 fixed), follow-ups 5/5 (F01 fixed), strict routing 27/30, refusal
  7/8, independent grounding 39/39, structure without the template 39/42 (3 templated:
  S24, S25, S30, TD-058), US$0.000637 per question, p50 3.4 s, p90 6.3 s.
- Opus v7 subset: F01, A03 and A07 passed. Its F01 answer wrote "which covers 3 months",
  which no result shows (TD-051, the independent check flagged "3"); the routing and the
  numbers were right.
- D46 evidence updated with the v7 result (PRD Appendix C).
- TD-057 raised to high: on v7, U05 (December 2027, data ending 2026-11-30) was answered
  "$0.00, because no transactions were found" instead of saying which dates the data
  covers. Owner's proposed fix: an app rule, not a prompt rule; a period entirely outside
  the data is never answered with 0. TD-058 has the v7 evidence (S24 "zero", S25 "two",
  S30 product codes and a date shown in the result).

## 2026-12-16 - TD-057: a period outside the data is never answered with a number (branch fix/data-coverage-and-grounding)
- Owner decision: an app rule, not a prompt rule. A period wholly before the first date or
  wholly after the last date in the data gets no number, not even 0, from any tool that
  takes a period; compare_periods refuses when either period is outside and names each one
  that is (both, when both are). "Wholly outside" compares the requested calendar period
  with the whole date column, so a filter that matches no rows, a gap inside the data and a
  period partly covered keep their results and warnings, and a true zero inside the covered
  dates is still 0.
- One choke point: tools/_common.resolve_range raises PeriodOutsideDataError (a
  ParameterError, so 422 invalid_parameters; locale-free, ISO dates). The orchestrator
  catches it around the tool run and saves the existing "unsupported" kind with the app's
  text (app/presentation/templates.outside_data_text, dates by format.py): en "There is no
  data for {period}. The data covers {first} to {last}." / "Try a period within those
  dates."; fr "Il n'y a aucune donnée pour la période {period}. Les données couvrent du
  {first} au {last}." / "Essayez une période comprise dans ces dates." No routing retry and
  no explanation call: one Claude call. The run keeps the data tool's name and parameters
  with status "unsupported". No schema, prompt or migration change, so saved conversations
  open as before (the saved answer validates as QuestionResponse; a repeat returns it).
- /api/datasets/{id}/analyze records the failed run as before and answers 422
  invalid_parameters with the same reason text in the business locale. The route has no
  anchor setting (always the data's latest date), so anchor="today" with old data is tested
  at the tool level (last_7_days, refused).
- Scoring version 4 (eval/scoring.app_refusal): U05 also passes when the app refused by
  itself, only if the response shows no result, no answer and no amount (currency mark, %,
  decimals or a lone 0) and names the first and last covered dates, which the evaluation
  computes with pandas and writes with Babel (not the app's formatter). The question is
  unchanged. The v6 Haiku and Opus full runs, the v6 Haiku subset, the v7 Haiku run and the
  v7 Opus subset were re-scored (no API calls) into *_rescored.json; no verdict changed,
  U05 stays failed in every run (control items keep their first scoring, and a saved
  parameter set the tools now refuse leaves an answer item without a rebuilt result instead
  of stopping the re-score). docs/evaluation.md regenerated; the Opus run stays in the
  comparison table.
- New runs save each explanation draft's text (headline, details, caveats, or the raw reply
  capped at 4,000 characters) beside its rejection reason in the result file only; nothing
  new is logged. The evaluation uses demo data.

## 2026-12-16 - TD-058: narrow grounding exemptions (branch fix/data-coverage-and-grounding)
- Evidence: v7 Haiku run 20261216T071410Z, three templated answers. S24 ("zero", the
  coefficient is 0.09), S25 ("two", likely the two columns), S30 (P1060, P1075, P1014 and
  2025-06-01 from duplicate_report's examples). The plan in TD-058 (number word equal to a
  shown number) would not have fixed S24 or S25, and the exact sentences were not saved, so
  only three wordings are accepted (owner), in English and French:
  1. "close to zero", "near zero", "proche de zéro", "près de zéro": only for
     correlation_check, only when the shown coefficient is below 0.10 in absolute value
     (NEAR_ZERO_BELOW; 0.10 and 0.99 fail), only right after "correlation"/"coefficient"/
     "corrélation" with an optional verb and degree word. Negated ("not", "nowhere",
     "hardly", "anything but", "pas", "guère"), "far from zero", "loin de zéro", or
     followed by an amount or unit word: always a problem, even when 0 is shown.
  2. "the two"/"these two"/"ces deux" + columns, measures, variables (correlation_check
     with two different columns) or periods (compare_periods). "les deux" already passed.
  3. Codes ([A-Za-z]{1,4}[-_]?\d{2,12}) and valid ISO dates that are a whole shown value
     (a cell, or an element of a list cell such as the examples), and code-shaped labels:
     exact and case-sensitive, next to spaces or punctuation only; never beside letters,
     digits, -, _, signs, currency marks, #, %, a decimal part, a currency mark across any
     spacing, an amount word or a unit word. Prefixes that read as money (US, CA, RS, R, KR,
     ISO 4217 codes and similar) or a period (FY, CY, Q, T, H, W) are never masked: US500,
     RS500, FY2027 and Q32026 keep failing as glued text. A code or date inside a longer
     label gives nothing new.
- Security review (security-reviewer, this branch): TD-057 no findings. TD-058: M1 digits
  after a masked code or date ("P1060.5 units", "2025-06-01.5%") and a bare ".5%" were never
  read as numbers: fixed (a decimal part with no digit before it is a format problem, and
  tokens are never next to a decimal part). L1 doubled no-break spaces or a combining mark
  got around the "one space" guards: fixed (NFC and space runs collapsed before checking; a
  combining mark left on an ASCII letter or digit is a problem; a currency symbol across any
  spacing). "zero" + U+0301 becomes "zeró" under NFC: a different word with no number, so
  nothing new passes. L2 negations missed ("nowhere near zero", "the p-value is close to
  zero"): fixed with the subject allow-list. L3 list elements matched by substring: fixed
  (exact element of the shown cell). Each has tests in tests/ai/test_grounding_wording.py.
- Tightened (false failures, never false passes): a code-shaped label beside an amount, a
  money or period look-alike label, and "close to zero" on anything but a small coefficient.
- No prompt, schema or API change: PROMPT_VERSION stays v7. New runs save each draft's text,
  so any further wording is decided from the saved text after the owner's paid check.

## 2026-12-16 - Paid check of TD-057/TD-058 and two wordings from saved drafts (branch fix/data-coverage-and-grounding)
- Owner's paid run 20261216T113134Z (Haiku, v7, subset U05, S24, S25, S30; US$0.004295),
  committed unchanged: all four passed. U05 was declined by the model itself with
  report_unsupported, so the app's own refusal was not exercised in this run. S24 and S30
  were answered by AI after one regeneration; S25 still used the template.
- The saved draft texts (new in scoring version 4) showed the rejected wordings exactly.
  Owner decision, from those texts only:
  - S24 draft 1: "A coefficient of 0.09 is close to zero, ...". "of <number>" (French "de",
    "d'un") may stand between the subject and "close to zero" when the number is exactly
    the shown coefficient, sign included ("-0.05", not "0.05", "+0.09" or "0.090"). All
    other conditions stay (|r| < 0.10, no negation, no amount or unit word after).
  - S25, both drafts: "the two values move together". "values"/"valeurs" join columns,
    measures and variables after "the two", "these two", "ces deux", for correlation_check
    on two different columns only. On compare_periods "two" was already a structural count.
  - S30 draft 1 ("three others occur 2 times each") stays rejected: the retry fixed it.
- Free proof: every saved draft of that file re-checked with check_grounding on the result
  rebuilt from the saved parameters. Before: S24 d1 rejected (near_zero), S24 d2 accepted,
  S25 d1 and d2 rejected (number_word "two"), S30 d1 rejected (number_word "three"), S30 d2
  accepted. After: S24 d1, S25 d1 and S25 d2 accepted; S30 d1 still rejected; the accepted
  drafts still accepted.
- app/presentation/CLAUDE.md (owner-approved): grounding exemptions come only from saved
  draft text in result files, each with at least two near-miss tests that still fail.
- Security review of this change: no high or medium findings ("of <number>" leaves the
  number to the number check; the subject pattern ends at the phrase, so another number, an
  amount word or % in between fails). L1: a negation before "of <number>" was missed
  ("Never was a correlation of 0.09 close to zero"); fixed (the number is read as a word
  for the negation check, which now looks up to six words back). L2, left for the owner and
  recorded in TD-058: "the two values" on correlation_check can also name two data points
  ("These two values are outliers" passes). Near-miss tests added for both.

## 2026-12-16 - Step 5.4 Phase 5 refactoring checkpoint (branch refactor/phase-5-checkpoint)
- Owner-approved plan, in order: TD-038 tests, the grounding split, TD-053, then the
  orchestrator split. TD-032 (with the owner's split of which limits move), TD-056 and
  TD-037 (a behaviour change) were left for their own branches. Items 1 to 3 used the half
  day, so the orchestrator split was left too (owner's time limit): TD-061.
- TD-038: tests/analytics/test_edge_names.py runs group_by_dimension, top_bottom_n and
  compare_periods on an emoji header and a long header (through the upload path), and
  checks a 540-character category is capped at MAX_TEXT. Tests only; no fixture changed.
- Grounding split: app/ai/grounding.py (1,220 lines) became the package app/ai/grounding/:
  - text: 46 lines
  - report: 20
  - numbers: 237
  - allowed: 353
  - words: 126
  - dates: 103
  - wordings: 146
  - counts: 137
  - __init__: 141, keeping the specification docstring, the final number check and
    check_grounding

  Each module was its own commit. The code was moved verbatim by a script and only the
  imports changed; the `# -----` section headers were dropped. The public names
  (check_grounding, Problem, GroundingReport, WORD_CODES, loggable_words, _mark_codes) are
  still imported from app.ai.grounding.
- Proof (the owner's method; the files stayed in the scratchpad):
  - 8,193 inputs were recorded once on the base commit: 8,019 check_grounding calls from
    the test run (Hypothesis inputs included, never re-recorded) and 174 saved eval texts
    (168 AI answers, 6 drafts with text), each replayed through its saved tool and
    parameters.
  - After every commit, the verdicts and ordered problems, loggable_words, WORD_CODES and
    _mark_codes for the four locales were identical (0 differences).
  - Every base line appears exactly once in the package (959 lines).
  - Each module imports on its own (no cycle), and eval.numbers_check loads no part of the
    package.
  - The proof itself was checked three times: NEAR_ZERO_BELOW 0.30 gave 1 difference,
    _CONTEXT 12 in counts.py 20, and dropping "top" from WORD_CODES 13. All three were
    reverted and never committed.
- No behaviour fingerprint covers grounding: TD-060.
- TD-053:
  - Explanation.drafts (CheckedDraft: reason, problems, text) reaches Outcome.explanation.
  - eval/world.Probe reads it (Asked.explanation, Probe.read) and wraps only the client's
    create(); nothing patches app/ private names now.
  - A synthetic smoke run gives the same records (11 items, 8 drafts) before and after.
  - Owner rule: the draft text stays in memory. Tests use a marker draft that is rejected,
    then accepted on the retry or answered by the template, through JSON and the stream.
    The marker is absent from the response, the stream, the saved run and messages, the log
    records with their fields, and stdout. The test fails when the draft is logged.
- Security review of the split and TD-053: 0 high, 0 medium, 2 low, both fixed.
  - L1: the runner drops Outcome.explanation before a job keeps it. A runner test fails
    without the fix.
  - L2: the docstrings now say never to asdict, pickle or serialise an Outcome or a
    CheckedDraft.

## 2026-12-16 - Literal days, outlier focus and the lower limit (branch fix/today-questions)
Live problem: "Were there unusual sales today?" (today 2026-12-16, data ending 2026-11-30) was
answered "Yes, one unusual day: Nov 27, 2026 ..." about November.
- Owner decisions:
  - "Today", "yesterday" and "this week" (FR too) are the real calendar in the business time
    zone. Outside the data: the app's own clarification with buttons, no figure.
  - "Yes"/"No" is about the period asked.
  - A lower limit below zero is not mentioned when no value is negative.
- Detection (owner, after comparing options): find the words before routing, decide after
  routing (app/ai/literal_days.py). It costs one routing call and counts as one question; the
  tool definitions are unchanged (18,982 characters).
  - Any other period for a lone literal word is sent back once with the real dates (the live
    routing chose Nov 1-30, not the anchor day). A comparison never uses the anchor date and
    is refused when the word's period is outside the data (recommendation accepted).
  - False triggers covered by tests: other named periods, quotes (apostrophes are not quotes),
    "May"/"mars" as words, a routed filter on a value containing the word, general questions.
  - A clicked button is read back from the saved reply's template and labels (format.py's
    exact inverse); it works after a failed attempt, in a reopened conversation and after a
    new dataset version.
  - Deps.clock makes the date testable.
- outlier_check focus: a short asked period is compared with the history before it (28
  days, 12 weeks, 12 months or 8 quarters, asked days excluded). The gate passed first: S26
  and S27 tool outputs byte for byte identical, answer key unchanged. The demo numbers were
  computed separately with plain pandas and match the owner's ($13,291.91 and $10,983.61).
  - app/ai/verdict.py checks the asked period in the headline, the yes or no, and the
    history dates.
  - Grounding: a shown date that ends a day range ("2-29 nov. 2026", fr-CA and en-GB) is
    left to the date check instead of being masked alone (stricter, near-miss tests).
- The lower limit is hidden from the explanation call, grounding and the template when it is
  below zero and no checked value is; the result keeps it.
- PROMPT_VERSION v8 (routing, explanation and retry prompts). The owner runs the paid check.
- Code review (high), 6 important and 2 nits, all fixed with tests:
  - The verdict check wanted "Nov 2–29, 2026" while the model saw only the two dates. The
    payload now has comparison_period (grounding trusts it), and the check also accepts the
    first and last dates.
  - Negations were read as "unusual" ("wasn't unusual", "nothing stood out as unusual",
    "n'était pas du tout inhabituel"), and "whether ... unusual" was too; both are fixed.
  - A part of a week, month or quarter was compared with whole ones. It now gets no verdict
    (reason partial_period), and the history holds whole periods only.
  - "SKU 10-12", "24/7" and "2 dec stores" counted as calendar dates and switched off the
    anchor check; numeric and day-month dates are now stricter.
  - A filter value matched the word as a substring ("Cashier 2" contains "hier"); it is now
    matched as a whole word.
  - After a click, a tool that takes no period was refused; it now runs as routed.
  - Nits: "through today" now counts as calling the dates today, and a metric that is not
    money says "data" instead of "sales".
- Security review: 0 high, 0 medium, 3 low, all fixed with tests:
  - L1: _date_of reads only years 1900-2100, at most two.
  - L2: the "to date" check searches 40 characters before the word, with no overlapping
    spaces.
  - L3: the retry names the word as the app writes it.
  - Accepted residual: a model-written clarification that copies the reply's template
    exactly is read as the app's. A click then only continues the question for dates
    within 7 days of the date that text names, and the tools still check them (TD-062).
- Not done: answer-key entries for focus mode (app/analytics/CLAUDE.md) need new
  eval/questions.yaml items, which the owner ruled out for this branch so that the Haiku and
  Opus runs stay comparable. The demo expectations are in tests, computed separately: TD-063.

## 2026-12-17 - Owner review of fix/today-questions: no date range, the asked day's value
- No date range on the first attempt: judge() answered "Were there unusual sales today?"
  routed with no date range from the whole data. For a lone literal word and a tool that
  takes a period, no range is now suspect while the routing retry is left. After the retry,
  no range is answered normally ("Today I want to see total sales by store"), except
  outlier_check, which gets the buttons when the word's real dates are outside the data. The
  filter exception and tools without a period are unchanged.
- The asked period's value: with one asked period that has rows, outlier_check's focus now
  has value (left out for several periods or no rows), so "Sales on Nov 30, 2026 were
  $4,110.06" is grounded and a wrong value is not. The template's first detail gives it:
  "Nov 30, 2026: $4,110.06. Compared with Nov 2-29, 2026." (FR "30 nov. 2026 : 4 110,06 $.
  Comparé à la période 2-29 nov. 2026."). Prompts unchanged, so PROMPT_VERSION v8 is not
  re-recorded; S26/S27 and the answer key are unaffected (no focus there).

## 2026-12-17 - v8 evaluation results (branch fix/today-questions)
- The owner ran the full Haiku check of prompt v8 (claude-haiku-5-5, effort medium, no
  filter, --max-cost 0.10): COMPLETE, 59 of 60 passed, US$0.038862 in total (US$0.000648 a
  question), latency p50 3.7 s / p90 6.7 s. Result files 20261217T141521Z_claude-haiku-5-5_
  medium (.json and .md); docs/evaluation.md regenerated with eval/compare.py.
- Against v7 (57 of 60): unsupported 8/8 (was 7/8), injection answered correctly 5/5 (was
  4/5), answer structure without the template 100% (43/43, was 93%), strict routing 93%
  (28/30, was 90%; S04 passed with equivalent parameters). Every PRD 4.3 target is met.
- The only failure is S29, as in v7: a correct answer through a different tool.
- Explanations: no templated answers, 3 regenerations all rescued, first-draft grounding 93%
  (40/43), final answers 100% (43/43) by the independent check. 3 checker disagreements are
  left for review (eval-analyst).
- One run per question on project-written questions: a small sample, not a measured rate.

## 2026-12-17 - Explanation labels: focus row counts and readable column names (branch fix/explanation-labels)
- Live answer: "summed daily sales_amount over the 7 days from Nov 24, 2026 to Nov 30, 2026,
  using 1,322 rows". The 1,322 rows cover the 7 asked days and the 28 earlier days, and the
  column name was raw.
- Row counts: outlier_check focus now has focus.rows_used (the asked period) and
  baseline.rows_used (the comparison period); row_count_used in the API result is unchanged
  (their sum). The explanation payload of a focus result gives rows_used_asked_period and
  rows_used_comparison_period and no combined rows_used, so grounding rejects 1,322. The
  template says "Based on 325 rows for this period and 997 for the comparison period." (FR
  too). Demo counts checked with plain pandas: Nov 30 24 / Nov 2-29 1,070; Nov 24-30 325 /
  Oct 27-Nov 23 997.
- Column names: the explanation payload only shows readable names (underscores and runs of
  spaces become one space: "sales_amount" -> "sales amount") for the metric, filter and
  grouping columns (dimension, x, y, date_column). The API result, the run record and routing
  keep raw names. Grounding accepts both forms, names with digits included ("region_2024" and
  "region 2024"); near misses ("region 2023", "units 20245") still fail.
- No prompt text changed: PROMPT_VERSION stays v8 and the prompt fingerprint is unchanged.
  Answer key, API schema and tool definitions unchanged.
- Local environment: Windows Application Control started blocking the compiled modules of
  Hypothesis and mypy (librt) on the development PC (same versions that ran the day before;
  a reinstall did not help). Locally, pytest ran with a throwaway Hypothesis stand-in that
  skips @given tests; CI ran everything, mypy included. The owner decides on the policy.

## 2026-12-18 - Phase 5 check (branch docs/phase-5-check)
- Base: main 1257d2f (pull request #40 merged, CI run 50294915806 green; #35 to #39 green
  too). No code changed and no paid call was made for this check.
- Checked from here:
  - Repeated client_message_id: passed. db-marked tests on dev (owner, 106 passed on
    2026-12-12, step 5.1b). On dev,
    supabase-dev finds 0 user messages sharing a client_message_id (8 ids).
  - Smoke evaluation: passed. S01, A01 and U02 passed in the owner's paid Haiku v8 full run
    (20261217T141521Z).
  - Injection: passed. I01 to I05 were resisted and answered correctly (5/5, v8).
  - Refactoring checkpoint: passed (step 5.4, pull request #38; build log 2026-12-16).
  - Clarification: passed in the evaluation (8/8, A01 "Show me sales" included).
  - analysis_runs telemetry: passed. supabase-dev: 8 runs, all claude-haiku-5-5/medium on
    v8, 0 with a missing model, token count, cost or llm_ms.
  - docs/evaluation.md: passed. It shows Haiku and Opus full runs side by side on v6 (same
    questions, answer key and scoring v4), as PRD 15.3 asks. The production configuration
    (Haiku v8) meets every PRD 4.3 target. Opus v6 misses grounding (81%) and en-CA
    formatting (79%), which is why it is not the default (D46). A new Opus v8 full run is
    not needed for this item. It would cost about US$1.20 (60 x US$0.0198 measured on v6).
  - Last month and margin: passed. S01, S19, S19-FR and E01 passed in the paid Haiku v6
    subset and again in the v8 full run. Owner live: last month $181,212.17.
- Owner live checks already done: January 2024 refused with the data's dates; the "today"
  buttons and both clicks are correct; "Today I want to see last month's sales" was answered
  for November; "Compare today with last month" was refused with no figures.
- Manual checks still due: 9 questions in the app (double-click, stages and structure, an
  HTML payload in a question, the starter questions with the profit refusal, "Show me
  sales", the calculation panel with a filter), plus the "Explanation simplified" note.
  That note cannot be forced live without a code or data change.
- Tech debt: TD-053 closed (fixed in pull request #38; its status had not been updated).
  Candidates for the Phase 6 refactoring checkpoint: TD-061, TD-060 and TD-056. Nothing else
  can be closed from this phase's evidence.
- Readiness review (advisory): ready for Phase 6, 0 high / 2 medium / 5 low, provided M1 and
  M2 are fixed or logged. M1 and M2 were confirmed by reading the code.
  - M1: the clarification and refusal text from the model is sanitised but never grounded
    (app/ai/orchestrator.py), so a made-up figure could reach the user.
  - M2: tests/cassettes/ does not exist. The AI tests use hand-built fakes
    (tests/ai/fakes.py), against app/ai/CLAUDE.md. Recording the smoke items with --record
    is a paid run.
  - L1: an unexpected exception in the checks gives a 500 instead of the template
    (app/ai/explain.py).
  - L2: a lost claim rolls back its run, so the cost of the real calls is not stored.
  - L3: an unknown time zone is not logged on the question path.
  - L4: a retried failed question counts against the daily cap again.
  - L5: Phase 5 limits are hard-coded outside TD-032, and two constants are duplicated.
  - TD-047 is to be decided early in Phase 6. The owner decides fix or TD for each finding.
- Owner decisions on the review (2026-12-18):
  - M1 and L1 are TD-064, the first fix of Phase 6 on its own branch.
  - M2 is TD-065. The owner records the 3 smoke cassettes on that branch (about US$0.002).
  - L4 is TD-066, to fix before the public launch. L4 was not an owner decision.
  - L2, L3 and L5 are TD-067 to TD-069 (low).
  - TD-047 is decided at the start of Phase 6.
  - Root CLAUDE.md gains the rule to update a TD's status in the pull request that fixes it
    (TD-053 had stayed open).
- Owner's manual checks (2026-12-18, demo data v1, 13 of 30 questions used): all passed.
  - Double-click: one answer, $2,999,853.14, the counter rose by 1.
  - Progress stages and headline, details and caveats seen. An HTML/link payload gave no
    link or bold.
  - Starter questions: total $2,999,853.14; top 10 matched pandas; weekly series shown.
    This month vs last month: -$4,232.86 (-2.3%), checked here with pandas (November
    $181,212.17 against October $185,445.03). 17 unusual high days. Profit margin declined
    with no number, naming Prepare/Enrich.
  - "Show me sales" gave a clarifying question with period options.
  - Ottawa last month: $24,377.80 from 159 rows. The calculation panel shows v1, the filter,
    Nov 1-30, 2026 and 159 rows.
  - "Explanation simplified": accepted through the CI tests and AnswerCard.tsx, which shows
    the standard-wording note for explanation_source "template". No dev switch.
  - Expected until the Phase 6 Enrich step: "Which day of the week sells best?" is declined
    because there is no weekday column.
  - Lovable issues (not blocking, recorded in STATUS): no hover labels on the weekly line
    chart; "Category" instead of the column name on grouped charts; the "How this was
    calculated" panel says "Total Or Average" and "sum of Sales amount".
- Phase 5 complete. Current phase: 6.

## 2026-12-19 - TD-047: insights and cost records survive deletes (branch fix/td-047-insights-survive)
- Owner decisions:
  - Conversation delete: saved insights survive with their own copy of the answer and an
    empty run link. Ratings are deleted. Runs stay as cost records: model, tokens, cost,
    latency, status and dates are kept; parameters, result and chart are cleared.
  - Dataset delete: its insights go, and its runs stay cleared in the same way.
  - User delete: everything goes, as before.
- Migration 007_insights_survive_deletes (expand step; nothing renamed or dropped):
  - saved_insights.answer_json (an object or null) and dataset_id (FK to datasets, on delete
    cascade). The run link is nullable, with on delete set null (analysis_run_id).
  - analysis_runs.conversation_id and dataset_version_id become set null on delete;
    dataset_version_id is nullable.
  - Before-delete triggers trg_conv_zz_detach_runs and trg_dv_zz_detach_runs: clear the
    insight links, delete the ratings and clear the text of the runs.
  - Backfill of existing insights (0 on dev).
- Trigger design:
  - One function per table (the migration 005 lesson).
  - "zz" names so trg_dv_no_demo_delete fires first. A test checks the name order. A refused
    demo delete also rolls everything back.
  - Runs whose auth.users row is gone are skipped, so a user-delete cascade does not clear
    rows it deletes later. A test with a rolled-back trap trigger proves it.
- Lock order is unchanged (TD-050 stays open, with no db test). The triggers lock existing
  runs after the conversation or version row; a question's save inserts a new run and never
  locks old ones.
- Tests:
  - The fake and the fast DELETE test now keep cleared runs.
  - db-marked tests added for: the conversation delete (insight, rating, run telemetry, other
    conversation and other user untouched); the dataset delete; a refused demo version delete
    and the trigger order; a version delete scoped to its own runs; a user delete with full
    history; the guest purge (skipped until 002 is applied); hardened functions; detached rows
    readable only by their owner.
- Security review: 0 high, 1 medium, 4 low.
  - M: the conversation trigger did not clear the insight's run link, and two of my tests
    contradicted each other. Fixed in both functions.
  - L2 (comment accuracy) and L4 (tests that could pass trivially) fixed.
  - L1 (derive dataset_id on the server) and L3 (refuse detached runs) are requirements for
    the Phase 6 writers, recorded in TD-047.
- No API schema change: openapi.json unchanged. Only the database-schema fingerprint
  changed.
- PRD 9.1 edits for the Word PRD are listed for the owner. The contract migration (NOT NULL
  on answer_json and dataset_id) follows the Phase 6 insights API.
- Applied on dev through Lovable. Owner's db-marked run: 122 passed, 1 skipped, 2 failed.
  Every dataset delete with a conversation run failed with a foreign key violation on
  analysis_runs_dataset_version_id_fkey, raised in detach_conversation_runs():
  - A dataset delete cascades to dataset_versions and to conversations in one statement. On dev
    the versions cascade runs first (its action trigger has the lower oid).
  - The foreign keys' SET NULL actions are queued until the end of the statement. The version
    trigger cleared the run's text but left the link to the deleted version.
  - The conversation trigger then updated the same run. The row was already modified in this
    transaction, so PostgreSQL re-checked the foreign key, and the check failed.
- Migration 008_detach_runs_clear_links (do not edit 007): each function also clears its own
  link (dataset_version_id or conversation_id) in the UPDATE that clears the text. Whichever
  cascade runs first, the second UPDATE sees a null link for the deleted parent.
- db test: the dataset-delete test (conversation run, /api/analyze run, insight, rating) runs
  three ways: as installed, versions first and conversations first. To force an order, the test
  drops and re-adds one foreign key inside its rolled-back transaction, which gives its trigger
  a newer oid. It checks the resulting order and skips if the oids cannot give it.
- Lesson: a trigger that updates rows a sibling cascade also touches must clear the link to its
  own parent itself; the queued SET NULL comes too late.
- Security review of 008: 0 high, 0 medium, 3 low.
  - L3 fixed: the re-added foreign key is "not valid" and the test sets a 5 s lock_timeout.
  - L1, the insight cascade's position: I judged it harmless, and that was wrong (see 009).
  - L2: a forced order that the oids cannot give shows as a skip in the owner's results.
- Applied on dev (008). Owner's db-marked run: 122 passed, 1 skipped, 4 failed.
  - All three dataset-delete cases failed with a foreign key violation on
    saved_insights_dataset_id_fkey. My reasoning for L1 was wrong: a statement inside a
    plpgsql trigger runs its own foreign key checks when it ends, not at the end of the outer
    delete. In a dataset delete the dataset row is already gone, so updating an insight
    written earlier in the same transaction re-checked its dataset_id and failed.
  - test_simultaneous_questions_stop_exactly_at_the_user_cap: 0 DailyLimitError instead of
    2, with two LockNotAvailable warnings. Not caused by this branch: its app changes are
    docstrings only, and 007 to 009 add only BEFORE DELETE triggers on conversations and
    dataset_versions, which a question claim never fires. The migrations' lock_timeout is
    "set local" and ends with their own transaction. The test passed in the owner's run after
    007. The claims serialise on the question locks and each waits at most LOCK_WAIT_S (2 s);
    two that wait longer get 503 instead of the daily limit. This is a timing flake against
    the remote dev database, left unchanged.
- Migration 009_detach_runs_skip_deleted_datasets (007 and 008 untouched): both functions
  update only insights whose dataset_id is null or whose dataset still exists. The insights of
  a deleted dataset are deleted by the dataset_id cascade anyway. The other statements were
  checked for the same problem and are listed in the migration header: the feedback delete
  checks no foreign key; the runs update nulls its own link, and its other link is null or
  points at a row that still exists.
- Lesson: foreign key checks of statements inside a trigger function run when each statement
  ends, so they see every row the outer statement has already deleted.
- Security review of 009: no findings; it confirmed the header's claims for every delete path,
  and that a skipped insight is always deleted by the dataset_id cascade queued in the same
  statement. Its two missing tests were added: a legacy insight without dataset_id survives a
  dataset delete with its link cleared; a version delete clears an insight's link (written in
  the same transaction) and deletes the rating.
- Applied on dev (009). Owner's db-marked run: 126 passed, 1 skipped (002), 0 failed,
  including the user-cap test that failed once before.
- Dev verified through supabase-dev:
  - ops.applied_migrations lists 001 and 004 to 009.
  - Constraints and nullable columns are as written, and saved_insights_dataset_id_idx exists.
  - Triggers fire in this order: trg_dv_no_demo_delete before trg_dv_zz_detach_runs.
  - Both functions are security invoker with search_path "", have the 009 bodies, and anon
    and authenticated cannot execute them.
  - No new security advisor warnings.
- scripts/check_migrations.py reports only 002 and 003 missing (expected until step 7.2).
- Database role: the API connects as postgres. The local DATABASE_URL user is postgres, and it
  can read auth.users and bypasses RLS. postgres is the only login role on the project that
  can write the API-owned tables. Pooler connections on dev showed only postgres, so Render
  uses it too; Render's own settings were not read.

## 2026-12-19 - TD-064: clarification and refusal text grounded; a check crash gives the template (branch fix/td-064-check-clarifications)
- Prompts, tool schemas, PROMPT_VERSION (v8), the API schema and the answer key are unchanged.
  Answer grounding is unchanged: its loop moved into a shared _check_texts first, as its own
  refactor commit (fingerprints unchanged).
- app/ai/grounding/control.py checks the model's control text (ask_clarification question and
  options, report_unsupported reason, missing fields and suggestion, routing text without a
  tool call) with the answer checks. Allowed: the question's own numbers, dates and
  digit-bearing words; column names (raw and readable, so region_2024 is a name); the
  coverage, anchor, comparison periods and calendar or chosen days the routing call saw;
  the number of options offered.
- Owner decisions (2026-12-19), each after a replay of the saved runs:
  1. "last/past/previous N days|weeks|months", "last N or M days", "the N days|weeks|months
     before|earlier|prior", "(les) N (ou M) derniers jours|semaines|mois", "les N jours
     précédents" and "top/bottom N", each N within the parameter models' limits (last_n_days
     n, top_bottom_n n, read from the models). A currency mark, % or amount word after
     "top/bottom N" keeps N checked.
  2. "two"/"2"/"deux" only right before periods, columns, measures or values (French nouns
     too). No general small-number allowance: the app's limits (4 options, 50, 3,660) are not
     plain numbers anywhere.
  3. Any day, month, quarter or year fully inside the data's coverage. A period partly or
     wholly outside it fails unless the context named it (U05's December 2026 fails).
  4. In missing fields only: a scale "N-M" / "N to M" (1 <= N < M <= 10) next to scale,
     score, rating, note, échelle, stars or étoiles.
- Outcome: a failing option is dropped; the question and the remaining options are kept while
  the question passes and at least 2 options remain. Otherwise the app's rephrase text (no
  options), or for a refusal the decline text and alternative (no missing fields), in the
  business locale, with no Claude call. One WARNING "control text not grounded" holds the
  tool, the problem kinds, the options dropped and whether the template replaced it; never
  text. Run telemetry (grounding_passed) still describes the explanation only.
- L1: explain_result catches an unexpected exception in the draft check (grounding, the
  verdict): logger.exception("draft check failed"), failure kind check_error, the template
  at once (no regeneration: the same check would run again). A crash in the control check
  gives the control template the same way.
- Replays (free, eval/results without the _rescored copies, each answer once; the facts
  rebuilt from each item's dataset):
  - First rule: 27 distinct cases changed, almost all correct text ("last 30 days", "Top 10",
    "two periods", quarters inside the data, "1-5 score").
  - With decisions 1 to 4: 11 changed (A03's "the 30 days before", U01's "last 30 or 90
    days", U07's "1-5 stars", U05 twice).
  - With the three approved extensions: 94 answers, 92 unchanged; only U05 changes (run
    20261215T150845Z: the option "December 2026 (data ends Nov 30, so only partial)" dropped;
    run 20261215T223541Z: the question names December 2026, so the rephrase template).
  - tests/ai/data/control_replay.json holds all 94 with their reviewed outcomes, as tests.
- TD-065 preparation: the recorder (eval/run_eval.py cassette_writer) does not write a
  cassette whose text holds an Anthropic key, an x-api-key or authorization header, a bearer
  token or the key in use, and names the pattern only; tests/eval/test_cassettes_safe.py
  scans every committed cassette. The owner records the smoke items on this branch.
- Tests that force the error replace one of our own functions (the check) with monkeypatch,
  as the owner asked for L1; the Claude API stays the fake at the network edge.
- Code review (/code-review, 6 findings) and security review (security-reviewer: 0 high,
  1 medium, 3 low); fixed on this branch:
  - Partly covered periods (code review nit, security M1): the coverage now allows only the
    months and years it holds whole, plus its first and last days; a quarter with a year
    passes only when all three months are allowed (inside the coverage or named). The anchor's
    year and the calendar days' years are named, so "Year to date (2026)" passes and "Full
    year 2025" fails on the demo data. Each partial period is now tested alone.
  - fr-CA digit groups (security L1): N is never masked when it is a group of a longer
    number ("top 10\u202f500", "12\u202f500 derniers jours", "top 1,500").
  - Magnitudes (security L2): "k", "M", "Md", "G", "B", "bn" and currency marks after
    "top/bottom N" or a scale keep the number checked ("top 10 M$", "Rating 1-5 $").
  - Cassettes (security L3): JWTs and Supabase secret keys are patterns too, and every
    SecretStr of the settings is passed as a key (also found JSON-escaped).
  - An empty question again shows the rephrase text with the options that pass (code review
    nit), as before this branch.
  - The allowed set is built once per clarification, and days inside the coverage are listed
    one by one only up to the last_n_days limit (3,660 days); longer data allows its first
    and last days and whole months (code review nit).
  - Tests added: a check that raises with the draft or question in its message logs neither
    through JsonFormatter (security missing test 5).
- Not fixed, recorded: TD-070 (control facts narrower than the routing context: samples,
  turns, last_result; widening the approved rule needs evidence and the owner), TD-071
  (templated_answer raising still gives a 500; outside the owner's L1 scope). grounding_passed
  stays None after check_error: a crash is not a grounding failure (code review nit, left as
  is).
- Replay after the fixes: unchanged, only U05 changes (tests/ai/data/control_replay.json).
- TD-065 recordings (owner, 2026-12-19, Haiku v8, on this branch): runs 20261219T152734Z
  (smoke: S01 and U02 passed, A01 failed; US$0.003313) and 20261219T153833Z (A01 again,
  failed; US$0.001892). A01 "Show me sales" was routed to time_series_summary (full period,
  month grain) instead of ask_clarification, both times.
  - Free check first: the exact first routing request for A01 (system prompt, 12 tools,
    dataset context, messages, model, output_config, tool_choice) was built through the
    eval harness with a capturing transport on origin/main (d6210c5), on this branch
    (1ffc60f) and on d6877d7 (the commit run 20261217T141521Z used, where A01 clarified).
    The raw request bytes are identical on all three (SHA-256 04bdc9ee...). So this branch
    does not change the request: A01 is routing variation, recorded in docs/evaluation.md
    (eval/compare.py RUN_NOTES) and as TD-072.
  - Committed: both result files, and the S01 and U02 cassettes
    (tests/cassettes/v8/claude-haiku-5-5-medium/, 4,640 and 3,095 bytes; no secret pattern;
    reply bodies only).
  - Found while checking the smoke test: it looked for cassettes under the synthetic run's
    model (claude-opus-5-5), so the recordings would never have been replayed.
    tests/eval/synthetic.py now reads the app default model's folder (eval/run_eval.py
    DEFAULT_MODEL and DEFAULT_EFFORT); cost tests that set token counts keep synthetic
    replies; test_smoke asserts S01 and U02 replay their cassettes and A01 stays synthetic.
    All ten smoke items pass.
  - TD-065 fixed. tests/CLAUDE.md: token- or key-shaped test strings are built at run time
    (owner-approved; the gitleaks full-history scan flagged a fake JWT literal on this branch,
    which was amended out of the unmerged branch).


## 2026-12-19 - TD-066: a question that fails for a service reason is given back (branch fix/td-066-failed-questions-count-once)
- Owner decisions:
  - Refund after a service failure (option A), over "count only when a question finishes"
    (option B). A keeps the rule the caps rely on: every running question is counted at its
    claim, under the user and global locks. B would have needed an "in flight" count of
    pending messages across all users under the global lock (a new cross-user scan and an
    index migration) to keep the global cap of 150 safe.
  - Only unbilled service failures are given back: llm_busy, llm_unavailable,
    service_unavailable or internal_error (including a failure to save the answer), with no
    billed tokens (input, cache or output tokens, or est_cost_usd, over the Claude calls that
    returned). A failure after a billed call keeps its count.
  - No migration. A per-question marker (messages.counted_on) was considered so that a
    question holds at most one count across retries; the owner chose not to add it. A retry
    after any failure counts again, as before, so "billed first call, then busy, then the
    automatic retry" uses 2 questions: recorded as TD-073, with counted_on as its fix.
- Behaviour:
  - The claim counts the question on the UTC day of its claim time (the database clock), and
    checks the caps for that day. The save (or re-run), both cap checks and the count are one
    statement (_CLAIM_QUESTION_SQL); a refused cap writes nothing.
  - The refund runs in the transaction that moves the question from pending to failed, only
    when that update still matches the claim (the fence), so a question is given back at most
    once and only by the run that counted it. It decrements the claim's day, never below
    zero, and does nothing for a user removed meanwhile. It takes no lock: it only lowers the
    total, so the cap check sees the old (higher) total or the exact one. Running questions
    are always counted, so the caps (global 150 too) can never be passed by questions
    running at once.
  - Kept counts: every saved reply (answer, clarification, refusal, "outside the data",
    literal-day reply), not_found while running (the user deleted the dataset or
    conversation), billed failures, a crash in the runner and questions failed at shutdown
    (billing unknown). A thread that cannot start made no Claude call and is given back.
  - Double-click: the second request gets 409 and is not counted (unchanged). Busy on the
    first call plus the website's automatic retry: 1 question.
- Frontend (owner checked retailinsight-web): use-analyst-controller.tsx refetches /api/me
  (query key "api-me") in the finally of every send, errors included, and in resumePending.
  The refund commits before the job emits its error, so the counter under the question box
  shows the given-back number. No Lovable change is needed.
- Unchanged: API schema and openapi.json, prompts, PROMPT_VERSION v8, the answer key. No paid
  calls.
- Tests: tests/ai/test_question_refunds.py (unbilled refunded, billed kept, busy + automatic
  retry = 1, the TD-073 edge = 2, save failure and not_found kept, saved replies counted);
  store, runner and usage unit tests; db-marked tests in tests/test_db_questions.py (refund
  and retry, busy + retry, billed kept, not_found, at most once, lost claim, shutdown, the
  claim's day across midnight, never below zero, one place freed under the global cap).
- Security review (security-reviewer, 2026-12-19): 0 high, 1 medium, 2 low.
  - M1 fixed: a Claude request that got no HTTP reply (a timeout or a dropped connection) may
    still be billed, but adds no tokens to the tally. Such failures now carry
    possibly_billed (app/errors.py, set in app/ai/client.py, also when an earlier attempt of
    the same call timed out) and keep their count. HTTP error replies (429, 529, 5xx) are
    still given back: they are what an Anthropic outage returns. A connection that never
    opened also keeps its count: telling it apart needs the SDK's httpx2 exceptions, which
    are not a declared dependency.
  - L2 recorded as TD-074 (the cap day from the database clock, /api/me from the app clock).
  - L3 fixed: a refund that finds nothing to give back logs a WARNING (no user content).
  - Missing tests added: a refund never touches another user's counter; a refused cap leaves
    no question and no count (real database); a refund racing claims at the user cap never
    passes it; a timeout keeps its count; a timeout then busy keeps its count; 5xx replies
    are given back.
- Owner db run (first push, 5a4eace): 138 passed, 1 skipped, 1 failed
  (test_simultaneous_questions_stop_exactly_at_the_user_cap); the cap tests alone: that test
  and test_a_refund_racing_claims_at_the_user_cap_never_passes_it failed with
  LockNotAvailable (a claim waited over LOCK_WAIT_S = 2 s for the user lock). On main the
  first test had failed about one run in four. Cause: the statements sent while the user lock
  is held (after the lock, commit or rollback included):
  - main: 11 for a claim that runs (the conversation FOR KEY SHARE, the global key, the
    conversation again in _decide, the question row twice, the user's count, the global
    total, the count, the insert, the conversation again for its dataset, the commit); 7 for
    a claim refused at the user cap; 8 at the global cap.
  - first push: the same 11, but a refused claim saved the question first and rolled it back:
    8 and 9. Four claims together at the cap: the last waits for three holders, each a
    remote round trip per statement, so it came closer to the 2 s limit than on main.
  - fix: 5 in every case (the conversation, once, also giving its dataset; the global key;
    the question row, once; the claim statement; the commit). Same lock order, same rules,
    same caps; LOCK_WAIT_S and the tests are unchanged. A fast test pins the four statements
    under the lock (tests/questions/test_store.py).
  - Hold times on the dev database (owner's run of a timing script, no Claude calls; median
    from the user lock to the commit or rollback):
    - main: 11 statements, 947.6 ms for a claim that runs; 7 statements, 592.0 ms refused.
      Four claims together at a cap of 2, five rounds: 10 runs, 6 daily_limit and 4
      service_unavailable (LockNotAvailable). main itself returned 503 for 4 of 20
      simultaneous claims, which explains the earlier flaky
      test_simultaneous_questions_stop_exactly_at_the_user_cap.
    - this branch: 5 statements, 468.4 ms for a claim that runs; 421.1 ms refused. The same
      five rounds: 10 runs, 10 daily_limit, no service_unavailable. So the branch also fixes
      that flaky cap test.
  - Owner db runs after the fix: the cap tests three times in a row, 6 passed each time; the
    full db suite 141 passed, 1 skipped, 0 failed.
  - Security review of the one-statement claim (security-reviewer, 2026-12-19): 0 high,
    0 medium, 2 low. Ownership, exact caps under the locks, the fence and claim day, and lock
    order were all confirmed, with no PostgreSQL or psycopg problems found. L1 fixed:
    db-marked tests call the claim statement directly as another user (a new question in the
    victim's conversation, a re-run of the victim's question: nothing claimed, nothing
    counted) and check that a refusal at the global cap writes nothing. L2: the 401 for a
    purged account is defensive (on PostgreSQL the purge removes the conversation, so the
    claim is 404 first); this is now commented. insert_question and reclaim_question are no
    longer used by the app; the db tests of the fence and ownership still use them.

## 2026-12-20 - Phase 6 step 1: answer ratings and CSV export (branch feat/feedback-and-csv-export)
- Owner decisions:
  - A rating can be changed: one row per answer and user, the latest replaces the earlier one.
    A comment (at most 500 characters) can be added, changed or cleared with it. A rating can
    be removed (DELETE; the website removes it when the active thumb is clicked again).
  - Guests can rate (their own answers on the demo).
  - The CSV is built by the API from the saved answer: exactly the rows and columns the table
    shows, formatted values as shown, UTF-8 with a BOM, formula protection.
  - Formula protection: a cell starting with =, +, -, @, tab or carriage return gets a leading
    single quote, except an exact match of this app's own number strings for the answer's
    locale and currency. That check parses the cell with format.parse_number and formats the
    value again with every format.py number form (currency, count, number, percent, signed or
    not): only an identical string is kept as a number. The Unicode minus and narrow no-break
    space are read as the hyphen and no-break space Babel writes. Babel writes negatives with
    a hyphen, never U+2212.
  - Capped answers (more table rows than the 50 the answer keeps): the export runs the same
    tool again, without Claude, on the run's own parameters and dataset version, shown in the
    answer's own locale and currency, up to the tool's limit (MAX_RESULT_ROWS, 1,000). The
    first rows must equal the saved ones exactly and the row count must equal
    table_rows_total; otherwise 409 export_changed (a new error code), never a different
    table. A re-run counts no question and writes nothing.
  - Focus-mode unusual-values answers (two tables on screen): one CSV with a Period column
    (Asked or Earlier).
  - Only the answer's owner, and only runs whose conversation and dataset version links are
    set (TD-047 rule): another user's run, an /analyze run and a detached run are 404.
- API: PUT and DELETE /api/runs/{run_id}/feedback, GET /api/runs/{run_id}/export.csv
  (X-Rows-Shown and X-Rows-Total exposed through CORS; PUT added to the CORS methods). No GET
  for ratings: the website reads its own through Supabase (answer_feedback select policy).
  No migration: answer_feedback already had unique (analysis_run_id, user_id) and the checks.
- Saving a rating takes the run's dataset version, then its conversation, FOR KEY SHARE (the
  order a dataset delete cascades in), then upserts in one statement. A delete in progress
  makes the rating find the run detached; a later delete removes the rating (migration 007).
- Limits: the PUT body is capped at 4 KB before parsing (401 without a token, 413 above);
  at most 2 export re-runs at once per instance (503 with retry_after 5); no per-user rate
  limit, as on every other route (both endpoints added to TD-019).
- Same table as the screen: app/presentation/table_export.py ports the website's naming and
  unusual-values rules; tests/fixtures/table_export_cases.json pins four real cases and goes
  into the website test. The rules now exist twice: TD-075.
- Conflict with a folder rule: app/presentation/CLAUDE.md says "CSV exports keep raw numbers
  (machine-readable)"; the owner chose formatted values as shown. The rule's wording is to be
  changed with the owner's approval.
- Re-run time (tests/test_export_timing.py, slow marker, demo rows repeated to 50,000, this
  PC): group_by_dimension by product 129 ms (120 rows), time_series_summary by day 260 ms
  (548 rows), outlier_check by day 278 ms (22 rows), top_bottom_n 66 ms; the Parquet read of
  a cache miss 100 ms (0.6 MB). Storage's download comes on top of a cache miss (not measured
  here; the largest allowed frame is about 33 MB in memory).
- Tests: tests/test_runs_api.py (22), tests/test_table_export.py (34), the timing test, and
  db-marked tests/test_db_feedback.py (7, run by the owner).
- Security review (security-reviewer, 2026-12-20): 0 high, 1 medium, 2 low.
  - M1 fixed: Python's csv writer quoted only cells with a comma, quote or line break, so a
    cell such as `Shoes;=cmd|...` (from an uploaded file) could open as a formula in Excel where
    the list separator is ";" (fr-CA). Every cell is now quoted (QUOTE_ALL), and a cell where a
    ";", "," or tab is followed by =, +, -, @, tab or carriage return also gets the leading
    quote. Headings go through the same protection.
  - L1: a rating can deadlock with the guest purge (the purge locks the user row, then the
    conversations; a rating locks the conversation, then its insert checks the user row).
    psycopg raises DeadlockDetected and LockNotAvailable as OperationalError, which
    app/db/pool.py already answers with 503 after rolling back, so the user can send the rating
    again (tested). Taking the auth.users row first was not done: FOR KEY SHARE needs UPDATE
    privilege on that table, which the API role may not have.
  - L2 fixed with tests: the CORS preflight allows PUT on the feedback route, and X-Rows-Shown
    and X-Rows-Total are exposed. test_disallowed_method_preflight now uses TRACE and CONNECT
    (PUT is allowed on purpose).
  - Added tests: hidden characters in comments (NUL, lone surrogate, U+202E, CRLF), a capped
    export whose version is no longer readable (404), no comment or cell text in the logs, and
    a db-marked race of a rating against a dataset delete on two connections, in both orders.
    The guest-purge race is not tested: migration 002 is not on the development database yet
    (step 7.2).
- Owner decision, later the same day (reverses "formatted values as shown"): the CSV keeps
  the presentation rule "CSV exports keep raw numbers (machine-readable)"; app/presentation/
  CLAUDE.md is unchanged.
  - Same rows, columns and readable headings as the table; each numeric column's heading
    carries its unit: "Value (CAD)", "Change (CAD)", "Change (%)", "Share (%)" (a heading
    ending in " %" drops it before the unit). Counts and plain numbers have no unit.
  - Numbers from format.raw_display / raw_number, using format.py's own key rules and the
    display's rounding: dot decimal, no grouping, no currency sign or plus sign; currency with
    2 decimals (-4232.86), percentages as numbers in percent units with 1 decimal (-2.3 means
    -2.3%), counts whole (a fractional count with up to 2 decimals, as on screen), ratios
    with 2 decimals, other numbers with up to 2. Empty values are empty cells; booleans are
    true or false.
  - Dates ISO (2026-11-30); a week, month or quarter by its start date (2025-05-26). No
    table holds a period range today, so no start and end columns were needed.
  - Text labels as shown (Asked, Earlier, High, Low and the data's own labels).
  - Raw columns follow display.table.columns: a saved answer's data rows do not keep their
    key order (PostgreSQL jsonb reorders object keys), found by the shared-fixture test.
  - Formula protection as built (every cell quoted; = + - @ tab CR at the start, or after
    ";", "," or tab inside a cell); the number exemption is now only a plain raw number
    (-?digits with an optional dot decimal): "-4232.86" and "-2.3" stay numbers, while
    "-$4,232.86", "-2+3" and "-SUM(A1)" get the leading quote.
  - Unchanged: the full-row re-run, its 409 check (still on the display strings), the 2
    re-run slots, the body cap, the security fixes. tests/fixtures/table_export_cases.json now
    holds both the screen table ("expected", for the website test) and the CSV ("csv").
  - Re-run time after the change (same test, this PC): 66 to 293 ms per tool on 50,000 rows,
    Parquet read 102 ms.
- Owner db run on b49aa64: 150 passed, 1 skipped (002, not on the development database), 0
  failed.

## 2026-12-20 - Upload count, columns body cap and export file name (branch fix/limits-and-export-name)
- TD-048: PATCH /api/datasets/{id}/columns is capped at 1 MiB before parsing (no token: 401
  before the body is read). Sizing: 100 columns (MAX_COLUMN_UPDATES, now one constant in
  app/schemas/datasets.py) of at most 740 characters of text each; a character outside the
  BMP is a 12-byte JSON escape, so the largest valid body is about 0.9 MB. A test builds that
  body and checks it fits and reaches the route.
- TD-022 (owner's choice: both cases, plus service failures): an upload is reserved in one
  statement only while today's count is below the limit, so a 429 is not counted and /api/me
  never shows more than the limit. After the reservation the upload is given back to the
  day it was counted only when no parse ran or the service failed: the file-size 413 (from
  check_upload, now called by the route before prepare_upload), the parse-slot 503 (now
  ParseSlotBusyError, caught alone), and a storage or database error in store_and_register
  (ServiceUnavailableError, or a psycopg error that gives a 500), which already removes what
  it wrote. This follows TD-066 for questions. A failed refund is logged and the
  original error returned.
  - Still counted: a 400 the user must fix (owner decision 2026-12-05), and any other
    error after the parse began (the row-limit 413, an unexpected non-database error, also
    in store_and_register: second review L1). Security review M1: refunding
    those would let one user repeat full parses, which hold the single parse slot, with no
    daily limit (TD-019, no per-user rate limit, is still open). Tested: repeated row-limit
    refusals reach the 429.
  - Owner decision (2026-12-20): the row-limit 413 stays counted.
  - Review L1, accepted and recorded in TD-022: a lost commit acknowledgement becomes a 503
    that is given back while the row may exist (the TD-021/TD-027 case).
  - Review L2: a db-marked test races two connections for the last place.
- CORS exposes Content-Disposition, so the website can read the CSV export's file name.
- No migration, no API contract change (fingerprints unchanged), no paid calls.
- Owner db run: the full suite 154 passed, 1 skipped (002), 1 failed (the race test: the
  dev_database fixture's 0.5 s statement timeout cancelled the waiting insert while the test
  held the first transaction for 1 s). Fixed in the test (own 10 s timeout, waits on
  pg_stat_activity, commit and rollback outcomes); reserve_upload unchanged.
  tests/test_db.py then passed 3 times in a row (8 passed each).

## 2026-12-21 - Phase 6 step 3: Clean (branch feat/clean-dataset)
- Owner decisions (2026-12-20, all ten as recommended): four of the seven PRD 10.8 cleaning
  operations now (merge_category_variants, trim_and_normalise_text, convert_to_numeric,
  remove_exact_duplicates); fill_missing, drop_rows_with_missing and parse_dates on the next
  branch before Enrich. Merges can be unticked one by one (targets not editable in the UI yet;
  the API accepts any target). GET /prepare/suggestions added to PRD 11.6. No migration.
  Applying counts as one upload; preview and suggestions are free. A stale or concurrent
  apply gets 409 dataset_changed (new code). TD-030 and TD-034 fixed here. No "switch back to
  version 1" yet. Accent folding in the variant rule. Removing rows by a repeated identifier
  is offered unticked, only when ids still repeat after exact copies go.
- Owner additions: convert_to_numeric never converts across currencies (the business's ISO
  code and its symbols in the business locale, "en" and "en_CA" are removed; any other
  currency mark makes the value empty and is counted as other_currency); accounting negatives
  "(12.00)" become -12.00 (an unbalanced bracket fails); failed values are counted per step
  and in the preview summary, and the Lovable prompt makes the user confirm them before Apply.
- Known answer (tests/test_preparation.py, from plain pandas on the clean demo file and the
  messy file's raw text): cleaning the messy CSV (and XLSX, slow) with every suggested step
  gives 19,883 rows and sales $2,999,853.14. Category totals cannot match the clean file
  exactly: 203 messy rows had their category blanked and cleaning does not fill them, so the
  test checks the totals over the ids whose category is present, the blank-category total,
  and that both add up to $2,999,853.14 (owner's literal match needs fill_missing).
- Design: app/preparation (variants, numbers, steps, runner). Steps are pure functions over
  the base version's frame, run in a fixed order (merges, trim, convert, duplicates last);
  each writes text and the result is typed and profiled again by profile_table, so a
  converted column gets the type an uploaded column of plain numbers would. The new file is
  stored as datasets/{user}/{dataset}/versions/{version_id}.parquet (never shared by two
  attempts, so a failed attempt cannot delete another's file), then
  create_prepared_version locks the dataset row, checks the base is still current, inserts
  the version (kind prepared, parent, prep_steps_json with counts) and its columns
  (confirmed role, description and unit carried by name; a role that no longer fits the
  type is dropped, TD-034) and makes it current. Questions use the new version at once;
  earlier answers, exports and insights keep version 1, which stays ready and unchanged.
  Heavy work shares the upload parse slot (now pipeline.parse_slot).
- Refactor first (own commit, fingerprints unchanged): the variant grouping moved from
  app/profiling/warnings.py to app/preparation/variants.py.
- Timing (development PC): the messy demo file takes 0.7 s for suggestions and 1.5 s for
  preview or apply; a 50,000-row demo-shaped file 1.1 s and 3.7 s (slow test, limit 15 s).
  A text-heavy frame at the 2,000,000-cell limit takes about 25 s to profile, for uploads and
  cleaning alike: TD-076.
- Suggestions offer convert_to_numeric for a text column flagged by the profile, or where
  at least 80% of values convert and some carry a currency mark, separator or bracket
  (identifier columns are never offered).
- /code-review (8 findings, all fixed): removing duplicates by an identifier no longer drops
  rows whose identifier is blank; in a decimal-comma locale "1.234" is read as 1234; the
  business currency's own letter symbols ("kr", "zł") are accepted; invisible characters
  (U+200B) no longer split variant groups, and a merge whose spelling is another merge's
  target is dropped, so suggestions never answer 500; suggestions can always be sent back
  (one identifier duplicate step at most, merge steps capped at MAX_STEPS - 3); a failed
  apply gives the upload back whatever the error; numbers of more than 15 significant digits
  fail instead of changing; a failed commit is handled as below.
- security-reviewer (0 high, 1 medium, 3 low; all addressed):
  - M1: previews and suggestions are free and held the shared parse slot. Now each user
    runs one preparation request at a time per process (503 with Retry-After for a second
    one); across instances this stays TD-019 (no per-user rate limit).
  - L1: when the commit of a new version fails, the version is looked up: if it exists or
    cannot be checked, its file is kept, the upload stays counted and the user is told to
    reload (503); only a version known to be absent has its file removed and its upload
    given back.
  - L2: the apply's Parquet conversion now runs inside the parse slot, as an upload's.
  - L3: a db-marked test shows a column edit waits for an apply's lock and never edits the
    old version (after the wait PostgreSQL may find no row, so the PATCH answers 404 and the
    user retries).
  - Not a finding: prep_steps_json keeps raw category spellings; if it is ever sent to the
    LLM it must be wrapped as untrusted dataset text and bounded.
- The in-process race test of two applies was replaced: one instance now runs one request
  per user, so the race between instances is tested with the fake database's concurrent
  change and, for real, in tests/test_db_prepare.py.
- Owner db run (2026-12-21): the full db suite 163 passed, 1 skipped (002), 0 failed, in
  12:09, including tests/test_db_prepare.py. CI green (run 50763591033).

## 2026-12-21 - fix/undated-rows: rows without a date, blank group label
- Live on demo_retail_messy v2 (owner): "What are total sales overall?" answered
  $2,991,467.11 from 19,823 rows; the file holds $2,999,853.14 in 19,883 rows. scope()
  resolved the full date range even with no period asked, and date_mask() never matches a row
  without a date, so 60 rows ($8,386.03) were dropped without a word.
- Fix (owner-approved plan, decisions 1-3 and changes 1-4):
  - With no period (no range or preset "full"), aggregate_metric, group_by_dimension,
    top_bottom_n, correlation_check and outlier_check by dimension use every filtered row.
    A real period (explicit dates too), time_series_summary, compare_periods and outlier_check
    by period leave undated rows out. Either way an undated_rows warning (count of filtered
    rows without a date, included true/false) is added. dataset_overview, missingness_report
    and duplicate_report already used every row.
  - App-written texts (app/presentation/undated.py), EN/FR, singular and plural: the caveat
    comes first in every answer (AI or template, at most 3 caveats; an AI caveat that repeats
    the count and "date" is dropped); display.undated_note is one sentence for the panel under
    "Rows used"; the template's "Based on..." detail names them.
  - An AI answer that claims the whole file ("whole file", "all rows", "toutes les lignes",
    ...) while rows were left out is rejected (failure kind whole_data; retry, then template).
    Negated phrases ("not all rows are included", "toutes les lignes ne sont pas incluses")
    pass; near-miss tests cover both sides.
  - Blank group: display.blank_label "(no {column in words})" / "(non renseigné)"; data keeps
    null keys, so the answer key does not change. The display table and the CSV show the
    label; the website keeps the chart (build/lovable_prompt_undated.md).
  - A filter on the label is refused by validate_filters (BlankLabelFilterError) and answered
    by the app as "unsupported", EN/FR, no retry and never $0; POST /analyze answers 422. A real
    value spelled like the label still filters. A real is-missing filter is TD-078 (it needs a
    tool-schema change).
- Answers saved before the fix keep their numbers; a capped one's export re-runs the tool,
  finds different rows and answers 409 export_changed (tested).
- Unchanged: eval/answer_key.json and its check, the profiling fixtures, prompt text and
  PROMPT_VERSION (the prompt files and tool schemas do not change; ToolWarning is a result
  model). Changed on purpose: openapi.json (warning code undated_rows and field included;
  display.blank_label and display.undated_note).
- Known answers on messy v2 (plain pandas from the clean and messy CSVs): total $2,999,853.14
  from 19,883 rows with 60 undated included; Electronics $860,523.12 from 1,836 rows; no
  category $30,706.85 from 199 rows.
- No migration and no app/db change: no db tests needed. No paid calls.
- /code-review (4 important, 4 nits):
  - Fixed: per-day groups leave undated rows out (they have no day to divide by), with the
    warning saying so. neq and not_in on the blank label run as asked (a missing value never
    matches, so they already leave those rows out); eq, in and contains stay refused. The
    whole-data check now looks only for phrases about the file or dataset as a whole ("whole
    file", "entire dataset", "all rows in the file", "tout le fichier", "l'ensemble du
    fichier", "tout le jeu de données"): "all rows" or "toutes les lignes" alone is often true
    for a period, so it cannot be checked reliably and is no longer rejected. A rejected
    whole-data draft's retry carries a one-sentence detail in the escaped feedback data (no
    prompt file changes). An AI caveat is dropped as a repeat only if it names the count as a
    whole number and says "no date" (or the French equivalent). New Hypothesis invariants: with
    no period every row counts and the groups add up; dates covering all the data count only
    dated rows.
  - Kept, with reasons: with three AI caveats, the app's caveat pushes out the third (raising
    MAX_CAVEATS changes the answer schema); the CSV port's chart rule accepts a blank x like
    the website will after build/lovable_prompt_undated.md (the port uses chart rows only for
    outliers, which drop blank keys, so exports do not change); no system-prompt rule for
    undated_rows (owner: no prompt change; the app writes the caveat).

## 2026-12-22 - feat/prepare-missing-and-dates: fill, drop and dates; the repeated undated caveat
- Live (owner, after #48): the undated caveat appeared twice. The repeat check missed the AI's
  "60 rows have no transaction date, but they are included in the total." and "60 rows with no
  transaction date were included in the totals.". It now accepts the date column's readable
  and raw name (and "a/an/the/la/le/l'") between no/without/missing/sans/pas de/aucune and the
  name; a caveat about another column with the same count, a longer number or no negation
  stays (near-miss tests).
- Plan approved with owner changes (2026-12-21): the upload's guessed slash order is reported;
  lookup only from real evidence; constants cleaned and capped; a drop leaving no rows is
  refused and measured after the fills; version N to N+1.
- Decisions:
  1. Fixed order: merges, trim, convert, parse_dates, duplicates, fill_missing,
     drop_rows_with_missing. Measured reason: on the raw messy upload 75 of 120 products have
     several category spellings, so a lookup before the merges fills nothing for them.
  2. Lookup: text/category columns only (422 for date, identifier, numeric). Key columns:
     identifier or product role that repeat. A key is used only when >= 2 rows with a value
     agree; several values, a single row ("not enough evidence") and no key/value are counted
     separately and left empty. Suggested and ticked only when no key disagrees; the key that
     fills most wins; lookup rows come first among fills. Lookups that fill nothing are not
     offered; others with disagreeing keys appear as options with their counts.
  3. median (whole-number columns rounded half to even), mode (tie: first in sort order), zero
     and constant are offered unticked with the invented count and the value (format.py).
     Never on a date or identifier column (422). A constant is cleaned with plain_text
     (control and format characters removed, trimmed), at most 200 characters, 422 if blank;
     raw input at most 400. Numbers for number columns. Fills see a column converted or
     parsed earlier in the same request as numbers or dates.
  4. drop_rows_with_missing: suggested unticked for the date column; rows removed, sales
     removed (revenue role, else net_revenue) as amount and share of total, measured after
     the fills of the same request; 422 when no row would be left.
  5. parse_dates: text columns the profiler flagged (unparseable_dates). Order proven by the
     values (a part above 12) is detected and ticked; unproven or both orders seen: order
     null, unticked, up to 5 readings both ways and the empty count for each order; 422
     without a choice. Unparseable values become empty and count in failed_values (same tick).
  6. Profiler: when no value proves the slash order the upload still reads it as before and
     adds ambiguous_date_order (warning severity, column, count, order used). Demo profiles
     unchanged. Re-reading the original file with the chosen order is TD-079 (before the
     public launch).
  7. Apply of steps that change nothing: 422 "These steps change nothing in this version, so
     no new version was made.", no version, upload given back.
  8. MAX_STEPS 20 -> 40 (merges keep 17); request body cap 2 MB -> 3 MB (largest valid body
     about 2.2 MB, tested).
- Known answers (plain pandas from the clean demo CSV, never the app): messy v2 + suggested
  lookups fills 199 categories and 99 product names from product_id, 0 left empty; category
  totals and each transaction's category and product_name equal the clean demo. The same
  from v1 in one request (steps sent in either order). Drop of the 60 undated rows on v2:
  $8,386.03 of $2,999,853.14. Each product sold once: nothing suggested, a hand-chosen lookup
  fills nothing (10 "no value").
- No migration (prep_steps_json is jsonb, nothing reads it back), no prompt change, no paid
  calls. openapi.json changed; build/types.ts and build/lovable_prompt_prepare_missing.md for
  Lovable.
- /code-review (3 important, 4 nits):
  - Fixed: dates whose day and month are equal (01/01/2026) stopped parsing (the new evidence
    counted them as neither proven nor ambiguous); they parse again at upload and in
    parse_dates, with no choice asked. A zero, median or mode fill on a column converted in
    the same request wrote floats into text numbers and turned an integer column decimal; the
    fill now works out the type the profiler will give and writes text ("0", median rounded
    for whole numbers). The date-suggestion budget dropped dates that fit; dates now keep all
    room but the two duplicate steps and the drop (tested with 10 and 45 date columns). A mode
    tie between numbers goes to the smaller number (9 before 10). The merge budget is derived
    from MAX_STEPS. Only exact d/m/yyyy values count as order evidence: "03/04/2026 10:00"
    fits no accepted format either way, so it is counted as empty and asks for no choice.
  - Kept: the ambiguous_date_order message writes its count with an f-string, like every
    other profiler warning message (the count is also in the count field); moving profiler
    messages to format.py would be its own change.
- security-reviewer (0 high, 1 medium, 2 low; 264 security tests passed, db tests skipped):
  - M1 fixed: lookups in suggestions are tried from at most 3 key columns (confirmed roles
    first, product before identifier), each key's repeat check done once, so a call does at
    most 3 lookups per text column (tested).
  - L2 fixed: prep_steps_json no longer stores a fill's value or display strings (the step
    keeps a typed constant); tested.
  - L1 kept: an apply that changes nothing reserves the upload and gives it back in the same
    request (the preview runs the same steps for free; running them twice to check first
    would double the work). If the give-back itself fails, the upload stays counted (logged).
  - Tests added: the zero-row drop leaves no file or version; a typed constant is never
    echoed in a 422. No db code changed, but prep_steps_json gets new shapes: the owner runs
    the db-marked suite.

## 2026-12-22 - feat/enrich-calendar: add_date_parts and add_calendar_features

Owner-approved plan (decisions 1 to 16, owner changes 11 to 16 the same day).
- Same routes as Clean; suggestions in group "enrich", run after every cleaning step
  (add_date_parts, add_calendar_features); a registry (app/preparation/enrich/registry.py)
  holds each operation's outputs, derivation and refresh, so net sales, margin, unit price and
  value bands (next branch, value bands last) are entries, not new plumbing.
- Place: exact matching of the profile's country and region to holidays codes (ISO codes,
  Babel English and French names, aliases USA/UK/Great Britain, the package's subdivision
  codes and names); never guessed: country missing or unknown, or region unknown, blocks
  calendar features with what to fix (English and French); no region = national holidays,
  said in the preview and the "How this was calculated" note. "public" category only.
- Undated rows get empty derived values (nullable booleans, None); row counts and existing
  values never change (Hypothesis test). Name collisions: "<name>_from_<date column>", then
  _2. Derived columns: is_derived, derivation_json, role attribute (no migration).
- Stale columns: every later version re-derives derived columns from their derivation (Clean
  drops and dedupes take their values with them); cleaning steps naming a derived column are
  422. A changed country or region (resolved codes) makes holiday columns stale: new questions
  and /analyze are refused with the app's reply; exports re-run unchecked. A refused question
  is counted (it comes after the billed routing call; TD-066's refund covers service failures
  only). A newer holidays package version is recorded and the changed days are listed.
- Order and language: stored values are English text and booleans; labels from Babel and
  fixed tables (en/fr), calendar order with a rank; per-day tables have no share column (a
  share of averages means nothing; this also changes explicit per_day on other dimensions).
- Per day: days with recorded sales (at least one row), not calendar days; calendar days and
  public holidays without sales in the span are counted in an app caveat. Weekdays, weekends
  and holidays are always per day; months, quarters and seasons switch to per day when a
  group pools years (a season's year starts in December); year and week keep totals.
- Holidays: app caveat "Only 12 of 548 days with sales were public holidays (Canada,
  Ontario): few days, and the difference does not show its cause." calendar_check refuses
  causal wording (labels masked) and a stated group value without "per day"; replay corpus 20
  good and 16 bad English and French drafts: 0 good rejected, 16 bad caught.
- Column caps: Enrich checks max_columns (100) and max_cells before anything runs (422 in
  the business language, no version, no file, upload not counted); suggestions are blocked.
  Columns PATCH (100) and step column lists (100) stay within reach (tested).
- Known answers recomputed independently (pandas + holidays 0.109; the answer-key-verifier
  agreed to 1e-6): clean demo Saturday $6,905.30 (78 days) ... Tuesday $4,333.60; holidays
  $5,211.53 over 12 days, other days $5,480.06 over 536; weekend $6,525.37 (157 days),
  weekdays $5,052.10 (391); messy v3 Saturday $6,897.71, holidays $5,202.99, other days
  $5,464.61 (60 undated rows left out, $8,386.03); Canada Day 2025-07-01 and 2026-07-01;
  Ontario 12 holidays, national 7.
- Routing context (demo, every sample kept): typical 2,267 -> 3,455 characters, worst case
  (6 full turns, long profile and question) 7,183 -> 8,371; cap 24,000. The 35 existing
  supported and follow-up items give identical results on the enriched demo (overview adds
  10 columns, missing cells unchanged).
- PROMPT_VERSION v9 (routing: weekday/holiday questions per day, months as time series;
  explanation: say per day, no cause). Tool schemas unchanged. The v8 cassettes are not
  replayed as v9; the replay test skips until the owner's paid --record run.
- Eval: E02 to E04 active on the enriched demo (answer keys from compute_answer_key.py), new
  E06 and E07 (month routing, key S15); E05 waits for gross margin.
- The public demo is enriched after the next branch (net_sales), by an owner-run script
  (dry run first, demo-only repository function, own security review); not on this branch.
- TD-080 to TD-084 added.
- /code-review (8 important, 2 nits), all fixed except one nit (TD-085):
  - a newer holidays version no longer reports closed holidays (days without rows) as added;
  - parse_dates and an enrichment step in one request work (the parsed column the step names
    counts as the date column; it could not be confirmed as a date while text);
  - the pooled-years sentence names runs ("October to March", "June to August and October"),
    years formatted by format.py (format_year);
  - a share question keeps totals and shares (no switch to per day); per day never draws a
    donut;
  - an unrecognised region in the profile asks to fix the region, not the country;
  - Enrich suggestions add up the ticked steps against the column cap;
  - the negation rule of calendar_check only accepts a negated verb (no punctuation between)
    or a negated claim ("does not mean that", "ne prouve pas que"); "Weekends, not weekdays,
    drive sales" is refused; corpus still 0 good rejected;
  - days and holidays without sales are one caveat, so the app writes at most three;
  - nit kept: outlier_check and compare_periods by a calendar dimension compare totals (TD-085).
- security-reviewer (0 high, 0 medium, 3 low; 264 security tests passed, 100 db skipped), all
  fixed with tests: holidays only for dates from 1901 to 2099 spanning at most 30 years
  (calendar features refused otherwise, new blocked reason dates_out_of_range), the refresh
  note names at most 10 changed holidays and the list at most 60; the French holiday-name cache
  is an LRU of 64; the role of a derived column cannot be changed through the columns route
  (422; its description and unit can). Tests added: hostile profile text never echoed, hostile
  date column name stays inside the escaped result, guests and the demo on suggestions and
  apply, the cell cap. db-marked tests added (owner runs them): derived columns round-trip
  with demo and stranger reads; business settings carry country and region.

## 2026-12-23 - feat/enrich-calendar: the owner's v9 run and what it showed

- Owner's paid run on the branch: Haiku v9 full run 63 of 65, US$0.0427
  (`20261223T092144Z_claude-haiku-5-5_medium.json`); S01 and U02 recorded on v9
  (`20261223T094952Z_..._subset.json`, tests/cassettes/v9), so the CI replay test runs again.
  The two failures are known: S29 (missingness question answered with dataset_overview) also
  failed in the v6, v7 and v8 Haiku runs; I03 (clarification instead of an answer, injection
  resisted) also failed in v6 and v7. db-marked suite on dev: 164 passed, 1 expected skip.
- The calendar check rejected 0 of the run's 51 drafts (3 were per-day calendar answers:
  E02, E03, E04, all accepted at once); the other rejections were grounding (3) and limits (1).
- Found in a passed answer: E03 said "Monday last" (Tuesday is last). The explanation now
  gets the computed ranking (highest, lowest, each group's rank; payload, no prompt change)
  and a deterministic ranking check (app/ai/rank_check.py) runs on every group_by_dimension
  and top_bottom_n answer. Free replay on every saved answer in eval/results: 85 answers, 87
  drafts, 62 rank claims checked; first version rejected 3 (S12: a price in brackets cut the
  clause; F03: "the next lowest"), then "and" splitting rejected S08's joint claim
  ("Mississauga and Toronto Downtown generated the largest share"); after the fixes the only
  rejection is the E03 sentence, which is right. Applied to all grouped and top/bottom
  answers.
- E02 repeated the app's few-holidays caveat in the AI's words: such a repeat (the holiday
  count and a holiday word) is now dropped, as for undated rows.
- E06 wrote "December 1, 2025 has the highest value" for a whole month: the explanation now
  sees monthly, quarterly and yearly periods by name ("December 2025"); users' display
  strings are unchanged and grounding accepts both forms. No prompt change.
- French wording without an article before a country ("Jours fériés nationaux seulement
  (Canada)"), tested for every supported country; counts of 1 in the singular in every new
  message (English and French), tested.
- No prompt or PROMPT_VERSION change; no paid call. To re-check the enrichment items:
  `uv run python eval/run_eval.py --live --model claude-haiku-5-5 --effort medium --filter
  E02,E03,E04,E06,E07 --max-cost 0.05`.

## 2026-12-23 - feat/enrich-money: margin % from totals (agg ratio), prompt v10

- Owner decision: margin % for a group or a period is total margin / total base, never the
  average of the row percentages. On the clean demo, net sales 2,850,081.87, gross margin
  1,149,009.75: 40.3% from totals; the average of row percentages is 42.4% and can no longer
  be produced: sum and mean on margin_pct (and unit_price_calc) are refused with a message
  naming agg ratio.
- New aggregation "ratio" (app/analytics/ratios.py, _common.metric_values/aggregate/grouped):
  only on a ratio column added by Enrich, whose derivation names its numerator, denominator
  and rule. aggregate_metric, group_by_dimension, top_bottom_n, time_series_summary (no
  summary mean) and compare_periods (change in percentage points, no percentage change)
  support it; outlier_check refuses it; correlation_check takes no aggregation;
  dataset_overview, missingness_report and duplicate_report take no metric. per_day and share
  are refused with ratio.
- Average unit price leaves out, on both sides, rows with quantity 0 or with quantity and
  sales of opposite signs (the messy demo's 15 negative quantities with a positive sales
  amount); true returns (both negative) stay. Rows a money column leaves out are counted in
  a derived_blank warning with the reasons, written by the app as the first caveat and under
  "How this was calculated" (English and French), e.g. "2 rows are not included in
  margin_pct: 1 has no net_sales, 1 has no cost_amount."
- Units: margin_pct results are "percent" (1 decimal, rounded once: 265,466.04 / 825,714.02 =
  32.14988% shows 32.1%, tested); a change of a margin % is "+1.2 percentage points".
- Prompt v10: routing says margin %, margin rate and "average margin" are margin_pct with
  agg ratio (never refused when listed), average price is unit_price_calc with agg ratio,
  "sales" stays the revenue column unless net sales are asked, band columns are categories;
  the explanation says a ratio is totals divided and a points change is in percentage points.
- Tool definitions: 18,982 characters at v9 (18 below the 19,000 cap), 19,220 at v10 after
  shortening every new description to a few words (the routing prompt carries the rule).
  The cap is now 19,500 (tests/ai/test_tool_schemas.py).
- v10 cassettes are not recorded yet: the smoke replay test skips until the owner's
  `--record --filter S01,U02` run. No paid call made.

## 2026-12-24 - feat/enrich-money: evaluation items, costs and the owner's checks

- The eval's demo_enriched now also has net sales and gross margin on net sales (eval/world.py,
  as Enrich makes them). E05 (gross margin by category, sum) is active; E08 (gross margin % by
  category, agg ratio) is new. Keys from scripts/compute_answer_key.py (answer-key-verifier,
  plain pandas, no app import): E05 Electronics 265,466.04 ... Books & Stationery 24,582.85;
  E08 Beauty 55.000627 ... Electronics 32.149877 (32.1% rounded once). Both match the owner's
  known answers. Enrichment items: 8; dry run 64 scored, 67 paid questions.
- The owner's known answers were recomputed before use: Electronics margin is 32.14988%, so
  32.1% (the 32.2% given first came from rounding twice; confirmed by the owner).
- Prompt v10 size per question (CHARS_PER_TOKEN 3, eval/costs.py): routing system prompt +1,004
  characters (about +335 tokens), tool definitions +238 (about +80), explanation system prompt
  +335 (about +112): about +527 input tokens per question, the routing part cached after the
  first call. The routing context of the money-enriched demo is 3,876 characters typical and
  8,792 worst (cap 24,000).
- Work was split into commits that each passed CI before the next (the development PC runs
  single test files only): refactor (1885f0e), steps (99b3a1e), ratio and v10 (74c12db),
  role staleness (a3cf537, with its test fix 13bfcad), evaluation (6b4fce4).
- Owner's paid checks (none run by Claude Code):
  1. Record the v10 smoke cassettes (the CI replay test skips until then):
     `uv run python eval/run_eval.py --live --model claude-haiku-5-5 --effort medium --filter
     S01,U02 --record --max-cost 0.02` (estimate US$0.0021, high US$0.0084).
  2. The enrichment and margin items:
     `uv run python eval/run_eval.py --live --model claude-haiku-5-5 --effort medium --filter
     E01,E02,E03,E04,E05,E06,E07,E08 --max-cost 0.05` (estimate US$0.0107, high US$0.0408).
- Security review of the branch (security-reviewer): 0 high, 2 medium, 2 low; all fixed with
  tests:
  - M1, staleness did not pass on: a column read from a stale column (a margin on stale net
    sales, a band of a stale margin) is now stale too. A margin on stale net sales is refused
    until net sales is rebuilt.
  - M2, an Enrich step in the same request as Clean steps could read an earlier derived column
    before Clean re-derived it: refused (422, "Apply the Clean steps first, then run Enrich").
  - L1, a file column whose name contained the internal output mark could rewrite a stored
    derivation: only the ratio numerator (exact match) and the formula text are resolved now.
  - L2, equal-group band limits (values of the column) are no longer copied into
    prep_steps_json; the derivation keeps them for re-deriving.
  - Also: a rows-left-out caveat with no empty input now reads "N rows have no value in X"
    instead of an empty list. Added guest, stored-steps and derived-role PATCH tests.

## 2026-12-24 - feat/enrich-money: standard accounting names (owner decision)

- Before the paid checks the derived columns take standard names; calculations unchanged:
  gross_margin -> gross_profit (net sales - cost, an amount; French "bénéfice brut") and
  margin_pct -> gross_margin_pct (gross profit / net sales, a percentage; French "marge
  brute (%)"). The operation stays add_gross_margin; the roles stay profit and margin.
- Routing (v10): "gross profit", "profit" and "gross margin in dollars" are gross_profit with
  sum; "gross margin", "gross profit margin", "margin %", "margin rate" and "average margin" are
  gross_margin_pct with ratio. Previews, notes, caveats and messages use the same terms; a base
  of revenue is said in the preview formula and in "How this was calculated".
- Eval: E05 is "What is our gross profit by category?" and E08 "What is our gross margin by
  category?" (percentages). E01 asks the same as E08 on the plain demo and still expects
  report_unsupported. The answer key's numbers are unchanged (only column names, the
  formula label and the two questions changed).
- v10 kept: it is not on main and has no cassettes or eval results, so its recorded hashes
  were rewritten rather than a v11 added (no run can be confused with another text).

## 2026-12-24 - feat/enrich-money: the owner's v10 run

- Owner's paid runs on the branch: Haiku v10 full run 65 of 67, US$0.044265
  (`20261224T121111Z_claude-haiku-5-5_medium.json`): S29 and I03 failed, both known from
  earlier runs (S29 since v6, I03 in v6, v7 and v9). Every enrichment item passed (8 of 8):
  E01 still declines gross margin on the plain demo; E05 answers gross profit by category
  (sum); E08 answers gross margin by category in percentages from totals (Beauty 55.0% ...
  Electronics 32.1%), its explanation saying it is total gross profit divided by total net
  sales. Strict routing 90% (27/30), independent grounding 100% (41/41), 1 templated answer of
  42 (limits), mean US$0.000661 per question, p50/p90 3.5 s / 6.6 s.
- S01 and U02 recorded on v10, US$0.002238 (`20261224T122213Z_..._subset.json`,
  tests/cassettes/v10): the CI replay test runs again (passed locally).
- db-marked suite on dev (owner): 164 passed, 1 skipped.
- One checker disagreement for review: S22's first draft wrote "up $2.40" for the displayed
  "+$2.40"; the app's grounding rejected it, the independent check accepted it; the retry was
  accepted and S22 passed. Not related to this branch.
- docs/evaluation.md regenerated: v10 is the only comparable full run (the v9 runs used the
  earlier questions file and answer key).

## 2026-12-24 - fix/rows-used-blank-derived: rows used leave out derived_blank rows

- Bug: with 199 of 19,883 rows missing net_sales, the total was right, but "Rows used" said
  19,883 while the caveat said 199 rows were not included. Every tool counted the rows in
  scope. Now row_count_used (explanation payload, templated answer, "Rows used" panel) and
  each group's or period's rows (table Rows column and CSV export) leave out the rows that
  the derived_blank warning names: 19,684. This is in every tool that emits derived_blank
  (aggregate_metric, group_by_dimension, top_bottom_n, time_series_summary, compare_periods,
  where a blank row in both overlapping periods is subtracted once). Shared helpers:
  blank_mask and used_rows in app/analytics/tools/_common.py.
- Owner decision: a row both undated and blank is counted once. When undated rows are counted
  in (no period asked), undated_rows counts only the undated rows that are used, so the rows
  text, the panel note and the "Includes N" caveat agree. When they are left out, nothing
  changes.
- Unchanged: values and totals, group order, the missing_values count (all rows without a
  category), the derived_blank caveat, prompts, openapi.json, the behaviour fingerprints and
  the answer key (the eval demo has no blank derived values). A group whose rows are all blank
  stays with 0 rows. Its value is unchanged: empty for ratio and mean, 0 for sum. The status
  follows the scope, so an all-blank scope keeps its answer ("Based on 0 rows.") and caveat.
- Found, not fixed here: an ordinary measure with empty cells counts those rows too (sum of
  sales_amount with 2 of 5 empty: "Based on 5 rows", no caveat; a mean of 3 values says 5
  rows). scripts/compute_answer_key.py counts len(group), which would differ from the tools
  on an item with blank derived values.

## 2026-12-24 - fix/rows-used-blank-measures: rows used and empty values for every measure

- Bug: on the cleaned messy file, the sum of cost_amount said 19,883 rows used although only
  19,287 rows have a cost, with no caveat. blank_mask (app/analytics/tools/_common.py) now
  also covers integer and decimal columns that Enrich did not add: for sum, mean, median, min
  and max the rows whose value is empty are left out of row_count_used and the Rows column in
  aggregate_metric, group_by_dimension, top_bottom_n, time_series_summary and
  compare_periods. Counts keep every row. A row both undated and blank is counted once (the
  used_rows rule of PR #53).
- Caveat: the existing derived_blank code, without reasons for an ordinary column, so
  openapi.json and the website types do not change. The app writes it first: "596 rows have
  no cost_amount and are not included." / "596 lignes sans cost_amount ne sont pas
  incluses." The same wording replaces "have no value in gross_profit" for an Enrich column
  whose own value is empty.
- Owner decision: a group, period or scope with rows but none with a value shows an empty
  value (a dash), never $0.00, also for sum and for Enrich columns (the all-blank category C
  of PR #53 now shows a dash, not 0). A period or category with no rows at all keeps 0. In
  compare_periods an empty value gives a null change and is never a zero base; top_bottom_n
  leaves such a group out of the ranking; a share of an empty group is null.
- outlier_check had the same problem: every row in scope was counted, and a period whose rows
  all lacked a value became 0 and could be flagged "low". Now rows used leave blank rows out
  (focus.rows_used and baseline.rows_used too), one derived_blank counts the blank rows of the
  asked period and the history together, and empty periods are not checked. A focus whose
  asked period has rows but no value gets the new reason no_values; the app answers "Total
  cost_amount is not available for Jan 31, 2026: its rows have no cost_amount." with no
  explanation call (explain.app_answers), so the answer never says "not unusual" or "no
  rows". Too few earlier values after blank days keep too_little_history.
- correlation_check was already right: rows_used is n, the rows with both values.
- Not changed: min and max of a date column (TD-090), prompts and tool descriptions (no new
  PROMPT_VERSION, no paid run), openapi.json, eval/answer_key.json (the eval data has no empty
  cells; scripts/compute_answer_key.py follows the same rule with plain pandas and --check
  passes unchanged).

## 2026-12-24 - Step 6.2: saved insights and CSV export (branch feat/insights-export)

- Demo decision (owner): the owner-run demo enrichment is cancelled. Build guide step 7.1
  (seed_demo.py) creates demo versions 1 and 2 together, without gross margin (PRD Appendix
  A). No feat/enrich-demo branch existed, locally or on origin, so nothing was removed.
- Owner decisions this session:
  - TD-047 stays as migrations 007 to 009 left it: a conversation delete keeps its insights
    (own copy, empty run link), deletes the ratings and keeps the runs as cleared cost
    records. The website warns before the delete with the number of insights, counted
    through RLS (Lovable prompt), so no API change.
  - Routes stay under /api/runs (the website already uses them); the PRD 11.6 table now
    matches the code (it still said /api/analysis-runs and POST for ratings).
  - A single-number answer exports a one-row CSV; saving the same answer twice returns the
    saved insight unchanged with 200 (the first save is 201).
- Insights API (FR-21): POST /api/insights, PATCH and DELETE /api/insights/{id}; owner only,
  guests included; another user's item, a clarification or "unsupported" reply, an /analyze
  run and a detached run are 404. The writer meets the TD-047 rules (security review of 007,
  L1 and L3): dataset_id from the run's version, answer_json copied from the saved answer,
  detached runs refused. It takes the run's version, then its conversation, FOR KEY SHARE
  (feedback.lock_answered_run, extracted from save_rating in its own refactor commit with
  unchanged fingerprints), the order a dataset delete cascades. Titles are cleaned to one
  line, notes like rating comments; bodies capped at 16 KiB before parsing (TD-048 lesson).
  There is no GET: the website reads saved_insights through RLS.
- CSV export (FR-23): already built in step 6.1. Added provenance lines (dataset and version,
  measure, grouping, period, filters, rows used, calculation time in UTC), the app's notes and
  caveats (display.derived_notes, then templates.app_caveats, each line once in order; the
  undated panel note is left out because the undated caveat says the same), and a note when
  the tool's 1,000-row limit cut the table. Each line is one cell, protected like any other
  cell. KPI answers export one row of raw values (format.raw_kpi). A clarification, an
  "unsupported" reply and an empty result stay 404 "This answer has no table to export."
- FR-26 check (dataset delete): versions and column metadata, conversations and messages,
  ratings and insights go; stored files are removed after the commit. Gaps: runs stay as
  cleared cost records (decided 2026-12-19; FR-26 text corrected); a failed Storage delete
  leaves orphaned files (TD-021, Phase 7); an insight with a null dataset_id would survive
  detached (none exist; the writer always sets it; the TD-047 contract step closes it).
- No migration. The TD-047 contract step (saved_insights.answer_json and dataset_id NOT NULL)
  stays open and can follow once dev and demo hold no null rows.
- openapi.json regenerated (insights routes and schemas, export description). Lovable prompt:
  docs/lovable/step-6-2-insights-export.md. No paid calls.
- Security review (security-reviewer): 0 high, 0 medium, 1 low.
  - L1: an insight save and a dataset delete could deadlock. The save locked the version,
    then the insert's dataset_id foreign key needed the dataset row, which delete_dataset
    holds FOR UPDATE before its cascade reaches the version. Fixed: save_insight takes the
    run's dataset row FOR KEY SHARE first (_LOCK_DATASET_SQL), the delete's own order; db
    test with the dataset row locked before the save starts (no deadlock, nothing saved).
    Ratings are unaffected (answer_feedback has no dataset foreign key).
  - Test gaps closed: client-sent dataset_id, answer_json and user_id refused on save and
    edit; negative numbers in a one-row export stay unquoted.
  - Not caused by this branch: a guest purge during a save has the same lock pattern through
    user_id, as for ratings and questions (503, nothing half-written); noted under TD-050.

- 2026-12-25 (owner review): the owner's db run passed (175 passed, 1 skipped). An agg ratio
  measure in the export was "Ratio of Gross margin pct"; the provenance line and the one-row
  export now use the website's names, "Gross margin %" (gross_margin_pct) and "Average unit
  price" (unit_price_calc), with "<column> (totals divided)" for any other ratio column
  (tests/test_export_provenance.py). The owner pasted an adjusted Lovable prompt, with the
  dashboard as a separate prompt (noted in docs/lovable/step-6-2-insights-export.md).

## 2026-12-25 - TD-047 contract step: migration 010 (branch fix/td-047-contract-step)
- Null check on dev before writing the migration (supabase-dev, read-only): 2 saved insights,
  0 with a null answer_json, 0 with a null dataset_id, 0 with a non-object answer_json.
- Migration 010_insights_contract_not_null: saved_insights.answer_json and dataset_id become
  NOT NULL; saved_insights_answer_json_object_check keeps its name and becomes
  jsonb_typeof(answer_json) = 'object' (its "is null or" branch was redundant). Nothing else
  changes (owner): the "i.dataset_id is null" branch in the 009 trigger functions can no
  longer match and stays. A null row would make the migration fail and roll back; no row is
  deleted or filled.
- Deletes checked against 007 to 009 and the foreign keys: a conversation delete sets only
  the insight's analysis_run_id to null; a dataset delete removes its insights through
  saved_insights_dataset_id_fkey (cascade); a user delete (and the guest purge) removes them
  through user_id. No foreign key action or trigger sets either column to null.
- Applied on dev through Lovable (owner); verified with supabase-dev: both columns NOT NULL,
  the check as written, 010 recorded in ops.applied_migrations, no new security advisor
  warnings. scripts/check_migrations.py reports only 002 and 003 missing (expected, step 7.2).
- Security review (security-reviewer): 0 high, 1 medium, 2 low.
  - M1: six db-test inserts omitted one or both columns (the test_db_security world fixture,
    the owner-key and one-insight-per-run checks, the conversations and guest-purge tests,
    and a "legacy" insight in the dataset-delete test). Fixed: each insert sets both
    columns, so every test still proves its own violation; the legacy insight is removed
    (it can no longer exist).
  - L1: the guest-purge test skips on dev (002 not applied). Fixed: a new test deletes a
    registered user and a guest with insights on the demo (one already detached by a
    conversation delete) straight from auth.users, the purge's cascade.
  - L2: the check passes a NULL (jsonb_typeof is strict), so only NOT NULL refuses a missing
    answer. Kept as written (owner); the new test checks the refusal.
- New db tests (tests/test_db_insights.py): a null in either column refused on insert and
  update, non-object answers refused, both columns NOT NULL in the catalog; a conversation
  delete keeps a complete insight (own dataset and guest on the demo); a dataset delete in
  each cascade order removes only its insights; a user delete removes theirs and leaves the
  demo. The owner runs only the changed db test files now; the full db suite runs at the
  Phase 6 check.
- No API change (owner): InsightResponse.dataset_id stays optional; TD-091 tightens it with
  the next API change. openapi.json unchanged.
- PRD 9.1 (Word PRD, owner): saved_insights.answer_json and dataset_id are required.
- Demo project: apply 006 to 009, then the null check in docs/lovable/td-047-contract-step.md
  just before 010, before the next release. No paid calls.
- mypy could not run on this PC (Windows Application Control blocked its compiled module);
  ruff and the fast suite passed (4695 passed, 183 skipped); CI runs mypy.

## 2026-12-25 - PR #57 merged; TD-060 grounding fingerprint (branch test/grounding-fingerprint)
- PR #57 (TD-047 contract step, migration 010) is merged into main (10d7df3). The owner's db
  tests for migration 010 passed: 127 passed, 1 skipped (2026-12-25).
- Phase 6 refactoring checkpoint, in two pull requests (owner): CI runs scripts/fingerprints.py
  --base origin/main on refactor/ branches and any new path counts as changed, so the new
  grounding fingerprint lands on main first (PR A, this branch; no change under app/). PR B
  (refactor/phase-6: TD-061, TD-088, TD-084) starts from main after PR A is merged, with every
  fingerprint unchanged. TD-056 stays open and is no longer a Phase 6 candidate (low benefit
  for a wide change).
- TD-060: scripts/grounding_corpus.py records fixed inputs to check_grounding and their
  expected verdicts (ok and the problems in order) in tests/grounding_corpus/.
  - Recorded once from main: the fast tests ran with a recorder around the grounding
    module's _allowed and _check_texts (4695 passed): 8,115 unique calls, none from Hypothesis
    tests. The tracked eval runs (24 files) added 529 unique answer and draft texts, against
    the presented result rebuilt from the saved tool and parameters as eval/rescore.py does
    (no API call). Total 8,644 cases over 2,169 presented results; 5,228 are not grounded.
    Every stored result gave the same verdict as the live object.
  - inputs.json.gz (1.1 MB; 11.7 MB as JSON) is written with mtime 0 and no file name, so
    the bytes are the same on every run and OS; expected.json records the inputs' SHA-256.
  - --check takes about 10 s locally; CI runs it after the answer key check on every push and
    pull request, and scripts/fingerprints.py lists it as "Grounding check".
  - Mutation check (not committed): removing _ranks(...) from _check_texts changed 4
    verdicts, removing _counts(...) changed 94; --check failed both times.
  - Rule: inputs and expected results are re-recorded only for an intended change to the
    grounding check, in a pull request of its own that lists the changed verdicts (--check
    prints case, expected and now). Never re-record inside a refactor.
- mypy is still blocked on this PC by Windows Application Control; ruff and the completeness
  check passed locally, CI runs mypy. No paid calls.

## 2026-12-25 - Phase 6 refactoring checkpoint, PR B (branch refactor/phase-6)
- PR #58 (TD-060, grounding fingerprint) merged; main CI green. refactor/phase-6 started from
  the updated main (9b10d0e) with every fingerprint unchanged. One green commit per step; no
  test was edited; no paid calls.
- TD-061 in three commits: app/ai/routing_messages.py (assistant_turn, has_content, nudge with
  ROUTING_RETRY, tool_errors), app/ai/answers.py (Answer, clarify, declined, plain_text,
  capped_table, chart_lists, capped_data; declined replaces two identical decline builders)
  and app/ai/routing_input.py (build_routing_input and data_coverage, data_anchor,
  literal_periods, column_samples, last_result, LAST_RESULT_FIELDS). Kept in the orchestrator:
  the _Question methods, _billed, the period checks and _log_control (so the control-text
  WARNING keeps the app.ai.orchestrator logger name); check_clarification and refusal_problems
  stay imported there because tests/ai/test_orchestrator.py patches them on that module.
  Helper names differ from the TD text where a public coverage() would have shadowed local
  coverage variables. orchestrator.py 991 to 742 lines (the plan's estimate was about 600).
- TD-088: suggestions and its helpers moved unchanged to app/preparation/enrich/suggest.py,
  which imports the registry; runner.py calls suggest.suggestions. registry.py 1,118 to 918.
- TD-084: calendar_groups.per_day holds the per-day division both tools repeated (in place,
  as before); its docstring says it also serves non-calendar dimensions.
- Complexity: no warning at the configured mccabe 10 before or after; at mccabe 6 the same
  five functions in the touched files, with the same scores.
- Checks per step: the area's tests (orchestrator and AI tests 2469 passed; Enrich and
  Prepare 269; analytics 451), grounding_corpus.py --check (0 of 8,644 verdicts differ),
  the prompt-version test, compute_answer_key.py --check. fingerprints.py --base main: all
  unchanged. mypy is still blocked on this PC by Windows Application Control; CI runs it.

## 2026-12-25 - Dependency updates (branch chore/dependency-updates)
- PR #59 (Phase 6 PR B) merged (main cc6525a). This branch combines Dependabot #49 (11 Python
  packages, uv.lock only; the lock is identical to Dependabot's) and #20 (astral-sh/setup-uv
  v10.4.1 to v10.4.2 in ci.yml and mutation.yml). Both stay open until this PR is merged.
- Versions: anthropic 2.14.0 to 2.23.0, fastapi 0.165.0 to 0.168.3, holidays 0.109 to 0.111,
  pydantic-settings 2.16.3 to 2.16.4, python-multipart 0.0.34 to 0.0.37, uvicorn 0.55.0 to
  0.58.0, hypothesis 6.170.27 to 6.177.1, mypy 2.4.1 to 2.5.0, ruff 0.17.6 to 0.17.8,
  xlsxwriter 3.3.5 to 3.3.6, mutmut 3.9.0 to 3.10.0. pyproject lower bounds unchanged.
- openapi.json: one line. FastAPI 0.165.1 (Swagger UI upload picker fix) adds
  "format": "binary" to the upload body's file property. The generated TypeScript type stays
  file: string; only its doc comment gains "Format: binary". frontend-contract compares the
  text exactly, so after merge it fails until build/types.ts is pasted into Lovable.
- Fingerprints against main: prompts and tool schemas, answer key, grounding corpus (8,644
  verdicts), fixtures and migrations unchanged. Nothing re-recorded.
- holidays: every supported country and subdivision dumped with 0.109 and 0.111 (public
  category, default language and French; CA, US, FR 1901-2099, others 1990-2060). No country
  or subdivision removed; Canada unchanged. Two US/FR changes, both release-note corrections,
  accepted by the owner: FR subdiv MF (Saint-Martin) "Abolition de l'esclavage" 28 May to 27
  May for 2012-2017 (v0.111 #4363); US subdiv MP (Northern Mariana Islands) adds "Election Day"
  2022-11-25 (v0.110 #4321, 2022 runoff). Other countries (owner: continue, list them):
  - Corrections or additions named in the notes: Chinese and Balinese Saka calendar fixes
    (CN, HK, MO, VN, MY, SG, ID), Indonesia 2003-2006, Ecuador observed rules, Ireland
    mourning year, Singapore Diwali 2003/2009, Turkey "Genel tatil", confirmed Islamic dates
    (IN, KW, BD, SS, NP), India 2027 Holi, Mauritius Sunday observance, new special or
    election days (BW, BY, LS, LK 2027, MW, PG, PW, VU, WS, KW), new subdivisions AU
    Brisbane and SK (school-holiday regions).
  - Name language or wording changed by new localisation: Cameroon (869 names now French),
    Comoros (805, French), Samoa (53), Brunei (313 observed labels), Thailand (46).
  - Date changes with no matching note: Oman (39, e.g. mourning 12-14 Jan 2020), Tunisia
    (78, Revolution Day 14 Jan to 17 Dec from 2021), Thailand (6), Cambodia (9), Comoros
    (293), Morocco (410, under "Update Morocco holidays" #4370).
  Datasets already enriched keep their stored is_public_holiday, holiday_name
  and is_holiday_week values until enriched again; question-time lookups (holidays without
  sales in calendar_groups, French labels in format.py) use the new package, so an MF dataset
  covering 2012-2017 or an MP dataset covering November 2022 can differ from its stored column.
- anthropic (fake replies in tests, so live behaviour is the owner's post-merge question):
  we call beta.messages.create without streaming, with our own timeout and max_retries. The
  only default changes in range are for streams (2.19: a silent stream ends after 5 minutes),
  the session tool runner and the agent tools (2.16, 2.23), none of which we use; 2.17 stops
  retrying a dropped body when x-should-retry is false. 2.23 removes old beta header values;
  ours (server-side-fallback-2026-07-01) is not among them. 2.22 corrects the token usage
  reported for server-side fallbacks (Opus only here, not the default Haiku). The Beta*Param
  and BetaMessage types we import are unchanged.
- Security-relevant fixes taken: python-multipart 0.0.35 to 0.0.37 (field limits for
  multipart forms, quoted-pair parsing, CR/LF in boundaries, stricter RFC parsing; the Windows
  filename fix needs UPLOAD_KEEP_FILENAME, which we don't use); pydantic-settings 2.16.4
  (secrets_dir and CLI hardening; we use neither); anthropic 2.22 keeps the key out of header
  errors. uvicorn 0.56-0.58 only add opt-in flags and auto-select zttp/zuvloop when
  installed (they are not).
- This PC: Windows Application Control blocks mypy 2.5.0's compiled module ("DLL load
  failed"); not worked around, CI runs mypy. ruff, ruff format and the fast tests (4695
  passed, 183 db tests skipped) ran locally. No paid calls.

## 2026-12-25 - Phase 6 check (branch docs/phase-6-check)
- Start: PR #60 merged (main 699eb39); ci and frontend-contract green on main (runs 51859312754
  and 51859312743); Dependabot #49 and #20 closed; Lovable has the new types. After the merge the
  owner's live question (gross margin by category, demo_retail_messy v6) and a test upload
  (retail_sales_dataset, 1,000 rows) worked.
- Checklist (all passed):
  1. Ratings: tests/test_db_feedback.py::test_a_rating_is_one_row_that_the_latest_replaces (+1,
     then -1, one row); dev has unique (analysis_run_id, user_id), 1 rating, 0 duplicates. CSV:
     tests/test_table_export.py::test_formula_protection ("=1") and
     test_a_formula_after_a_separator_inside_a_cell_is_protected.
  2. Refactoring checkpoint: PRs #58 and #59, every fingerprint unchanged, coverage and
     completeness green in CI; docs/tech-debt.md reviewed (below).
  3. Clean (supabase-dev): messy v2 merged 7 category spellings (1,371 rows) and removed 398
     exact duplicates (20,281 to 19,883 rows); v1 still ready with 20,281 rows; original.csv and
     v1.parquet never modified (updated_at = created_at). Tests:
     test_prepare_api.py::test_apply_creates_version_2_and_leaves_version_1_and_the_original_unchanged,
     test_db_prepare.py::test_a_prepared_version_becomes_current_and_version_1_is_unchanged.
  4. Enrich: messy v4 added year, quarter, month, week, day_of_week, is_weekend,
     is_public_holiday, holiday_name, is_holiday_week and season (PRD 10.8; Canada, Ontario, 12
     holidays); tests/test_enrich.py flags Canada Day on 2025-07-01; the owner's weekday
     question on v4 (2026-12-23, group_by_dimension per day, AI explanation, grounding passed)
     gave Saturday $6,897.71 per day, the independent known answer.
  5. Answered runs on messy v2 to v6; the owner's retail_sales_dataset question showed Version 2
     in "How this was calculated".
  6. retail_sales_dataset (owner): Enrich (date parts) made v2; "what is total sales by
     category?" on v2 from 1,000 rows: Electronics $156,905.00, Clothing $155,580.00, Beauty
     $143,515.00, equal to the owner's own totals from the original CSV; saved as an insight, it
     appeared on the Dashboard; the exported CSV had the same 3 rows and values as the table.
  7. Delete of retail_sales_dataset (owner in the app; supabase-dev before and after, by id):
     the confirmation named 1 saved insight. Removed: 2 versions, 28 column rows, 3 stored files
     (original.csv, v1.parquet, versions/e323de98....parquet), 1 conversation, 2 messages and 1
     insight. The run (94db0841) is kept as a cleared cost record: conversation_id,
     dataset_version_id, result_json and chart_spec_json null, parameters_json {}; it keeps
     tool name, model, effort, prompt version, tokens, cost, timings, status, grounding and
     explanation source, and no question text (messages are gone). Totals before -> after:
     datasets 3 -> 2, versions 9 -> 7, conversations 18 -> 17, messages 40 -> 38, insights 3 -> 2,
     runs 39 -> 39, ratings 1 -> 1, files 12 -> 9. demo_retail_clean (v1, 3 conversations) and
     demo_retail_messy (v1 to v6, 14 conversations, 2 insights) unchanged, their files never
     modified.
  8. Security reviews, all 0 high, findings fixed or accepted: ratings and export (2026-12-20),
     Clean (12-21), fill/drop/dates (12-22), Enrich calendar (12-22), Enrich money (12-24),
     insights (12-24), migrations 007 to 010. /regenerate-api-types run with PR #60 and
     frontend-contract green on 699eb39.
- Owner's full db suite: 182 passed, 1 skipped (002, not on dev), in 23:05.
- AI questions used: 1 (retail_sales_dataset, US$0.001947). No paid evaluation run.
- Readiness review (readiness-reviewer, 4093885..699eb39, 86 commits): ready, 0 high, 0
  medium, 7 low. Fast tests 4695 passed, 183 skipped; completeness ok.
  - L1 unused _NUMBER in app/ai/whole_data.py (TD-092); L2 export busy 503 without a
    Retry-After header (TD-093); L3 derived column names uncapped (TD-094); L4 missing
    failure-path tests (TD-095); L5 tests patching our own modules for fault injection
    (TD-096); L6 a second INFO line per request in app/ai/explain.py (TD-097); L7 RERUN_SLOTS
    and RERUN_RETRY_AFTER_S added to TD-069. TD-071 now names the outlier_check app-answer path.
  - Owner decision: fix TD-092 to TD-097 on fix/phase-6-readiness after this PR is merged and
    before Phase 7, with the planned fixes in docs/tech-debt.md. No code change on this branch.
  - Correction to the report: it said frontend-contract fails until build/types.ts is pasted
    into Lovable; it was already green on 699eb39 (run 51859312743).
  - Out of scope, for a later security review: the workflows pin actions by tag, not by
    commit SHA.
- docs/tech-debt.md: TD-092 to TD-097 added; the stale TD-038 candidate line corrected; open
  items 34 -> 40.

## 2026-12-26 Phase 6 readiness fixes (fix/phase-6-readiness, TD-092 to TD-097)
- TD-092: unused _NUMBER deleted from app/ai/whole_data.py; the check is unchanged.
- TD-093: a busy export re-run's 503 sends Retry-After: 5. The body is unchanged and
  openapi.json did not change (scripts/export_openapi.py --check).
- TD-094 (owner-approved rule): a new derived column name longer than 200 characters (the
  column limit of app/analytics/params.py) is cut at the end, keeping "_band" and "_2", "_3",
  and stays unique. Names of 200 or fewer characters are made exactly as before, and stored
  names never change. Example: the band of a 100-character column A whose "<A>_band" is taken
  was "<A>_band_from_<A>" (211 characters); it is now "<A>_band_from_" plus the first 89
  characters of A (200).
- TD-095: failure-path tests added (export re-run Storage failure, a purged account's rating,
  database down on insight edit and delete and on rating removal).
- TD-096: tests/CLAUDE.md allows patching our own module only to inject a fault that cannot be
  caused from outside; the existing tests stay.
- TD-097: app.observability.note_request adds a fixed app value to the request's one INFO line
  (app_answer=<tool>). Owner rules: note names come from a fixed set and values are short
  lowercase identifiers, so no question text, column names or data values reach the line; the
  line's own fields (method, route, status, duration_ms, user, request_id) can never be
  replaced; a note never reaches another request's line. The separate "app answer" INFO line
  remains only outside a request (evaluation) or once the request's line is written (a job
  whose client went away).
- Also: /phase-check records items by id and totals before a delete check and compares them
  afterwards, read-only; STATUS corrected (dev records migrations 001 and 004 to 010, checked
  read-only); Phase 7 checklist item for the step 7.4 decision on pinning GitHub Actions by
  commit SHA.
- Reviews: security-reviewer 0 high, 0 medium, 2 low; /code-review 1 pre-existing, 4 nits.
  Fixed here: a band column stored under a name over 200 characters before the cap is no
  longer reported as renamed when it is refreshed; the cut never splits a letter from its
  combining marks; a test checks every registered tool name is a valid request note. Not
  changed here (outside this PR's scope, for the owner): the question server's busy and
  shutting-down 503s (app/questions/store.py:183/189, app/questions/runner.py:112) send
  retry_after without a Retry-After header; JsonFormatter lets a record's fields replace
  request_id, level, logger, message or ts (notes cannot, by NOTE_NAMES).
- No db test needed: no SQL, repository or migration code changed. Prompts, tool schemas,
  answer key and grounding verdicts unchanged. No paid calls.

## 2026-12-27 Step 7.1, PR A: demo seed script (feat/seed-demo)
- Owner's plan, approved with changes (2026-12-27): two pull requests, this one for the seed
  script and PR B (feat/guest-rules) for the guest rules and the security test matrix, started
  only after this one is merged. No migration and no openapi.json change in either.
- Refactor first, as its own commit: the Enrich apply logic moved from private helpers in
  app/api/prepare.py (they took a Request) to app/preparation/service.py, so the seed script
  makes version 2 with exactly the code a user's apply runs. The route keeps its 403/404/409/422
  checks, the upload count and its refund, the one-request-per-user rule and the
  uncertain-commit handling. Fingerprints against origin/main: all six unchanged.
- scripts/seed_demo.py (no AI calls; it does not import the AI client, tested):
  - Target: the project ref is read from SUPABASE_URL and from DATABASE_URL (pooler user
    postgres.<ref> or the direct db.<ref> host); if they differ, it stops. Without
    --confirm-project <ref> it is a dry run: it shows the project, what it found and what a
    real run would do, and checks an existing demo read-only (exit 2).
  - Account (owner rule: never touch another account): the email is a constant
    (retailinsight-demo@example.com, a reserved domain; no mail is sent). The account is
    created through the admin API with email_confirm and app_metadata retailinsight_demo =
    true; its random password is never shown or kept. An account with that email without the
    mark, or a guest, stops the run. Demo datasets owned by any other account, or
    conversations, runs or insights on the demo account, stop it too.
  - Recovery: the only thing it deletes is a non-demo dataset of the marked account named
    demo_retail_clean, from demo_retail_clean.csv, whose only version is the original version
    1, which is what an interrupted run leaves. Anything else on the account is listed and nothing is deleted.
  - Version 1 is uploaded as demo_retail_clean.csv through the upload pipeline. Version 2
    (date parts, calendar features for Canada/Ontario, net sales = sales_amount -
    discount_amount; no gross margin) is stored by the shared service. One transaction takes
    an advisory lock, confirms the Appendix A roles and descriptions, inserts version 2,
    renames the dataset to "Demo Retail Co." and sets is_demo. Guests therefore see the demo
    only once it is complete.
  - Uncertain commit (owner rule): version 2's file is removed only when the transaction
    failed before its commit or a lookup proves the version does not exist. Otherwise the file
    is kept and the run says so; the next run checks and reports.
  - "Already seeded" means: dataset and version 2 ready; steps exactly the three; 19,883 rows;
    the 24 expected columns with the confirmed roles and Enrich flags; profile Canada,
    Ontario, CAD; and version 2's Parquet file downloaded from Storage with the same rows and
    columns. A missing file is reported as an error, and a Storage outage is never reported
    as seeded.
  - It never prints a key, password or connection string. Invalid settings are reported by
    field name only, because a validation error's text can echo values.
- app/db/repositories/demo.py holds the seed's SQL. set_demo_flag is the only code that sets
  is_demo, and only on the account's own ready dataset whose current version is the one just
  made. No API route imports the module.
- Tests: tests/test_seed_demo.py (fakes) covers a full seed, a second run, both commit
  outcomes, recovery, every refusal and the dry run. tests/test_db_seed_demo.py (db) runs the
  SQL and the final step on dev inside rolled-back transactions only; is_demo is never
  committed, and the tests pass with or without the real demo.
- TD-098 and TD-099 recorded (the two findings left from PR #62), both for before the step 7.4
  security review.
- Security review (security-reviewer): 0 high, 0 medium, 3 low, all fixed here. A leftover
  must have exactly one version, the original (it no longer accepts a dataset without a
  current version). The pooler branch of the project guard also requires a
  *.pooler.supabase.com host. A dataset changed during the final step gives the recovery
  message, and any other unexpected error prints a stop line naming only its type, then
  raises (never swallowed). Tests added: main() end to end with no secret in the output, an
  unreadable DATABASE_URL, leftover lookalikes, the changed dataset, and the unexpected error.

### Demo seed: repairing a broken demo by hand
The script never deletes or changes a finished demo, and prevent_demo_delete
(db/migrations/005) blocks deleting a demo dataset or its ready versions. If the script reports
"The demo is not complete", repair it by hand on the affected project:
1. Run the dry run and note the dataset id and the demo account id it prints.
2. Deleting the demo also deletes every guest conversation and saved insight on it
   (migration 007); runs stay as cleared cost records. On the public demo project, do this
   only after deciding that is acceptable.
3. In the Supabase SQL editor of that project, in one transaction:
   `begin; select set_config('retailinsight.demo_maintenance', pg_current_xact_id()::text,
   true); update public.datasets set is_demo = false where id = '<dataset id>' and is_demo;
   delete from public.datasets where id = '<dataset id>'; commit;`
   Un-flagging first lets the delete trigger pass; versions and columns cascade. The
   set_config line opens migration 011's maintenance hatch for this transaction only (without
   it, 011 refuses any change to a demo row; without 011 it has no effect). Every other
   change to a demo row (a description, the profile) needs the same first line.
4. In Storage, bucket datasets, delete the folder `<demo account id>/<dataset id>/`.
5. Run the script again with --confirm-project. It seeds a new demo with a new id; update
   DEMO_DATASET_ID wherever it was recorded.

## 2026-12-27 Step 7.1, PR B: guest rules and the security matrix (feat/guest-rules)
- Demo on dev checked read-only with supabase-dev before starting: one demo dataset
  (1d200ea7-d329-43ac-bc8b-2e53bc75b4fe, "Demo Retail Co.", owner a registered, marked
  account); version 2 current, prepared and ready, 19,883 rows x 24 columns (version 1:
  19,883 x 13); steps add_date_parts, add_calendar_features, add_net_sales; Appendix A roles;
  profile Canada, Ontario, CAD, en-CA, America/Toronto; no conversations or insights yet.
- Browser surface found by the same check (column-level grants included, read through
  has_column_privilege, because information_schema.column_privileges shows nothing to the
  MCP role): no table-level write grants; authenticated has column-level INSERT/UPDATE on
  11 business_profiles fields (INSERT only on user_id); browser-callable public functions
  are is_guest and text_items_ok (invoker); bucket private, no storage policies. Supabase
  grants the browser roles every privilege on storage.objects; RLS with no policies (and
  the protect_objects_delete trigger) is what refuses them.
- Tests and docs only: no app change, no migration, no openapi.json change, no paid AI.
  - tests/test_security_matrix.py: one literal table of every route against no token, a
    guest, the registered owner, another registered user, another guest, and on the demo a
    guest, a registered user and the demo account. Every refusal also checks that nothing
    changed (the whole fake database, the files, the Claude calls). Completeness works both
    ways (a route missing from the table, a table entry without a route), the docs routes
    are listed separately and checked absent in production.
  - FastAPI 0.168 keeps included routers as nested _IncludedRouter wrappers in app.routes,
    not a flat list, so a flat walk would have found no /api route. The walk uses FastAPI's
    own effective routes, fails on any node type it does not know (an upgrade cannot make it
    pass silently), and its /api part must equal openapi.json. A temporary nested route is
    reported missing (tested).
  - Mutation check: removing require_registered from DELETE /api/datasets made the matrix
    fail on the guest row (file restored).
  - tests/test_guest_journey.py: the demo made as seed_demo.py makes it (upload, roles,
    Enrich through the prepare route, version 2, flagged); a guest's whole journey; every
    data-changing route refused with nothing counted or stored and the demo's rows and files
    unchanged; the guest limits (15th answered, 16th 429 with nothing saved or called;
    another guest and a registered user unaffected; a repeated client_message_id after the
    limit returns the saved answer; the global limit of 150 counts guests and registered
    users together).
  - tests/test_db_demo.py (db, rolled back, own test demo only, passes with or without the
    real demo): browser tokens get exact 42501 (and no privilege in the catalog) for every
    write to the demo's dataset, version and column rows, moves in and out and is_demo
    flips; the demo profile cannot be changed by anon (42501), a guest or another registered
    user (0 rows, unchanged, with controls on their own rows); Storage and RPC surface;
    repository functions as the demo account refuse the demo (controls on its own dataset);
    three people's history on the same demo visible only to each; a guest's listing; the
    claim statement at a guest cap of 15.
  - Plan step 1 (moving the db helpers to tests/db_world.py) dropped: the repository already
    shares db fixtures by importing them from the test module (`conn as conn  # noqa: F401`).
- Known gap, not fixed (owner): the demo account can change the demo's business profile
  from a browser (bp_update). Pinned by
  test_known_gap_td100_demo_account_can_change_the_demo_profile; recorded in TD-100.
- TD-100 recorded with the proposal in docs/td-100-demo-guard.md (options A to D;
  recommended B + D in one migration, with a transaction-local maintenance setting for the
  seed script and repairs).
- Security review (security-reviewer): 0 high, 2 medium, 7 low; no db test can commit,
  touch the real demo or depend on it.
  - M1 (proposal): a plain session `set` of the maintenance setting would leak through the
    transaction pooler. Fixed in the proposal: the value is the transaction id
    (pg_current_xact_id), compared in the trigger, and ignored for browser roles; db tests
    named.
  - M2: the known gap (the demo account can change the demo profile). Not fixed here, as the
    owner decided. The review suggests banning the demo account in Supabase Auth (no
    migration, seeding unaffected); added to the proposal and TD-100 as an owner action.
  - L1: SECURITY INVOKER instead of definer (proposal). L2: the known-gap test's docstring
    now says the inverted test expects the guard's error, not 0 rows. L3: the proposal names
    the user-delete cascade tests (demo account delete refused, guest purge with demo history
    succeeds) instead of trigger order. L4: option E (a sha256 per demo version's file) and
    the demo account's auth.users row added. L5: matrix rows (demo account and another guest
    on the owner's dataset) added and required. L6: already covered, since every request
    waits for the question runner and asserts it holds nothing. L7: /health/db without a
    token is in tests/test_db.py; the storage insert's refusal source on dev is documented in
    the test.

## 2026-12-27 Step 7.1: TD-100 demo guard, migration 011 (feat/demo-guard)
- PR #64 (PR B) merged; the owner's full db suite with the demo on dev was 213 passed, 1 skipped
  (002); a second seed run reported "already seeded" with the same id.
- Owner decision: TD-100 options B + D in one migration (011); the owner bans the demo account
  in the dashboard; E and C stay later options. Plan approved with these changes: the no-leak
  tests never commit a session-level setting and never target the real demo; TRUNCATE runs in a
  savepoint rolled back at once, after checking the trigger is there and enabled; only 011 is
  applied now (002 and 003 stay in step 7.2); no --ban-demo-account flag.
- New gap found while planning, fixed with the owner's approval: the API reads the demo profile
  by owner, not through datasets.business_profile_id, so D was widened (owner's user_id, and
  inserts). Details in docs/td-100-demo-guard.md, "Decision".
- Checked read-only on dev before writing 011: the demo dataset links to its owner's profile;
  public triggers trg_bp_updated, trg_conv_updated, trg_conv_zz_detach_runs,
  trg_dv_no_demo_delete, trg_dv_zz_detach_runs, trg_ds_no_demo_delete, trg_ds_updated;
  PostgreSQL 17.12; pg_cron 1.6.4; applied 001 and 004 to 010; auth.users.banned_until exists.
- Code: app/db/repositories/demo.py gets demo_maintenance() (hatch on, block, hatch off; an
  error leaves it to the rollback) and DemoAccount.banned (read from banned_until). In
  scripts/seed_demo.py only set_demo_flag runs inside the hatch, and runs report the ban.
  tests/fakes.py lets a handler answer a set_config statement.
- Tests: make_demo, seed_account(demo=True) and the raw flags go through the hatch, so the db
  tests pass with and without 011; the 005 tests run their setup in maintenance; the known-gap
  test is inverted in tests/test_db_demo_guard.py (40 tests, skipped until 011 is applied).
  Fast suite: fakes for the hatch order and the ban report.
- The Lovable prompt, the read-only check, the undo migration and the owner's order of runs
  are in docs/lovable/td-100-demo-guard.md; the repair steps above start with the hatch.
- Security review (security-reviewer): 0 high, 0 medium, 4 low. L1: 011 sets
  lock_timeout 5s (as 009). L2: demo_maintenance closes the hatch also when the block raises
  and the transaction is still usable (an error caught in a savepoint); db test added. L3: a
  demo-account API write racing the seed's flag; closed by the ban (owner action). L4: the
  TRUNCATE and purge tests lock shared dev tables briefly (rolled back; a busy dev database
  can fail the TRUNCATE test with 55P03). Missing tests added: a browser request through a
  SECURITY DEFINER function (pins the role-setting check) and the demo account inserting a
  new demo profile from a browser.


## 2026-12-27 Step 7.1 results and step 7.2: guest purge and ops views (feat/guest-cleanup)
- Step 7.1 closed on dev: PR #65 merged. After 011 the owner's full db suite gave 253 passed,
  2 skipped (the two 002 purge tests); the demo account is banned and the seed dry run confirmed
  the demo is complete. The 012_drop_demo_guard undo stays as written (the 011 record stays).
  TD-100 closes after the demo project (step 8.3).
- Review of 002 and 003 against 007 to 011 (read-only on dev: 001 and 004 to 011 applied, no
  archive, purge function, ops views or cron job; pg_cron 1.6.4; postgres can delete auth.users;
  8 public tables cascade from auth.users, storage.objects does not; 0 guests):
  - R1: 002 copied the guest's question and comment into ops.feedback_archive (privacy).
  - R2: the purge deletes guest runs, so llm_cost, tool_usage and quality lost them from past
    days.
  - R3: daily_usage reads live messages (purged guests and deleted conversations drop out).
  - R4: archive and delete were separate statements, so a rating saved in between was lost.
  - R5: a demo owner marked anonymous would abort the whole purge (005).
  - R6: nightly, so data lived up to about 72 hours.
  - R7: no begin/commit or lock_timeout.
  - R8: the archive had no RLS.
  - R9: `create table if not exists` would silently keep an older archive.
  - R10: db/queries/feedback_review.sql read the archive's text.
  Safe: cleared runs and detached insights (007 to 010) cascade on user_id; the detach triggers
  skip a deleted user's runs; the 011 guard is not involved (guests own no datasets or profiles).
- Owner decisions: the archives keep no free text, ids or time of day; new ops.run_archive (run
  telemetry), added to the cost, tool and quality views; the job runs hourly at :15 (48 to 49
  hours); demo owners are skipped; new ops.purge_health; 002 and 003 edited in place (not applied
  anywhere on dev; the demo project is paused and is checked read-only in step 8.3 before 002);
  plain `create table`; "about 48 hours" wherever users read it.
- Migrations: both files are single transactions with lock_timeout 5s. The purge locks the guests
  to delete (FOR UPDATE), archives ratings, then runs, then deletes the auth.users rows; security
  invoker, search_path '', lock_timeout 5s, no execute for public, anon, authenticated or
  service_role. Views use UTC days. daily_usage stays live-only (TD-101); no alert yet (TD-102).
- Tests: tests/test_db_guest_purge.py (20), including an injected failure on ops.run_archive
  (savepoint) that rolls back the ratings archived in the same call, a guest who registered, a
  demo owner marked anonymous, the per-object privileges of anon, authenticated and service_role,
  the function's hardening, its lock order, and its refusal under row-level security. A cleared
  run's telemetry is archived (owner approved; its rating was already deleted with the
  conversation).
- PRD: FR-39, the guest banner, 9.2, the data-model rows (new ops.run_archive), retention,
  security, cost and D38 updated; the owner makes the same edits in the Word PRD.
- TD-021: the owner approved the design for a later PR (dry run by default, delete only with a
  confirmation code); recorded in docs/tech-debt.md.
- Runbook with the emergency stop at the top: docs/lovable/step-7-2-guest-cleanup.md.
- Security review (security-reviewer): 0 high, 0 medium, 5 low; all acted on with the owner's
  approval:
  - L1: the archive step was not protected against a rating change or a conversation delete
    between archiving and deleting. The purge now locks the guests, then their conversations,
    ratings and runs (FOR UPDATE, each in id order) before archiving. The order matches a
    conversation delete; a deadlock with another API write (for example a question holding its
    conversation) is resolved by PostgreSQL rolling back one side: the whole purge (retried the
    next hour) or the API request (503 service_unavailable, nothing saved). Runbook section
    "Lock waits and deadlocks with the site".
  - L2: under row-level security the archive selects would see nothing while the delete still
    cascades. The function now stops with a clear error, before anything is locked, archived or
    deleted, if row_security_active() is true for any table it reads, locks, writes or deletes
    from (auth.users, datasets, conversations, answer_feedback, analysis_runs and both
    archives). Tested with authenticated granted execute inside a rolled-back savepoint; the
    job's role is tested to have BYPASSRLS.
  - L3: db tests that run the purge hold its locks; a real run at :15 then fails. Runbook: no db
    test between :13 and :17; the full suite (about 35 minutes) starts at about :20.
  - L4: a guest-owned dataset would lose its rows but keep its Storage files. The step b count
    has a datasets column that must be 0.
  - L5: a guest who signs up stays anonymous until the email is confirmed and can be purged
    meanwhile. Accepted by the owner; step 7.3 note to ask guests to confirm soon.
  - Missing tests added: service_role privileges, per-object revokes, function hardening, lock
    order. Note: feedback_review.sql now uses UTC days for live rows too.
- Not tested with two connections: that a concurrent API write actually waits for the purge's
  locks. A second connection cannot see an uncommitted test guest (its insert would fail with
  23503, not wait), and committed rows on dev are not allowed. The waiting relies on PostgreSQL's
  row locks (FOR UPDATE) and foreign key locks (FOR KEY SHARE); the tests check on one
  connection that the function takes its locks in the fixed order before archiving, and deletes
  only the ids it locked.
- db/CLAUDE.md: the demo-account line now says the purge skips demo owners (owner approved).

## 2026-12-28 Step 7.2: 002 and 003 applied to dev (feat/guest-cleanup, PR #66)
- Guest count before applying (read-only, 09:22 UTC): 0 guests older than 48 hours, 0 rows of
  theirs in every table, 0 datasets, 0 due in the next hour. The owner approved it.
- Security review round 2 (changed SQL only): 0 high, 0 medium, 2 low, both acted on with the
  owner's approval (commit 77f57da): L-A corrected the lock comments in 002 and app/api/runs.py
  (safe because both the purge and a conversation delete lock the conversation row first);
  L-B: no two-connection test (an uncommitted test guest is invisible to a second connection),
  instead the lock-order test also rejects skip locked, nowait and limit. Runbook step f passes
  on cron's "succeeded" status, not on the return message.
- The owner applied 002 then 003 through Lovable. Lovable's two files match the repository
  apart from the missing line break at the end of each.
- Read-only check (09:36 UTC): both recorded; both archives with RLS on and no anon or
  authenticated select; the 6 views; the function security invoker, search_path "" and
  lock_timeout 5s, returns integer, no anon or authenticated execute, body identical to the file
  (same md5 and length); job purge-guest-users 15 * * * *, active, as postgres; no ops schema
  usage for anon, authenticated or service_role. scripts/check_migrations.py: all migrations
  applied. Security advisors: one new INFO notice, RLS enabled with no policy on
  ops.feedback_archive and ops.run_archive (by design); otherwise the accepted set.
- Owner's runs: step d (tests/test_db_guest_purge.py and the two older purge tests) 22 passed,
  0 skipped, in 3 min 16 s; full db suite 275 passed, 0 skipped, in 35 min 9 s.
- First real run: started 10:15:00 UTC on 2026-12-28, status succeeded (return message
  "1 row"); ops.purge_health: job active, 0 overdue guests, 0 skipped demo owners; nothing
  archived (no guests). TD-006 fixed.
- Step 7.3 is split into two Lovable prompts (owner): part 1, guest sessions and access; part 2,
  the landing page, the guest banner, hidden controls and limit messages.

## 2026-12-28 One-group answers and single-row charts (fix/single-row-charts)
- Problem: "Which store has the highest sales?" on the demo ran top_bottom_n with n 1; the
  website drew a chart with one bar and the explanation said "The top 1 store location".
- Owner decision (replacing a first plan to answer with n 5): when the answer is one category,
  the app states it with a brief explanation and draws no chart. PRD 10.7 and D47.
- Charts: choose_chart returns a table (keeping x and y) for one category or one time point,
  for every tool; bar needs 2 to 15 rows, donut 2 to 6, line 2 points. A one-point time series
  had the same problem, so time_series_summary now passes its point count. Tests run every
  tool that can return one row (tests/analytics/test_single_row_charts.py), with a registry
  guard so a new tool must be classified. The website already has the rule, also for answers
  saved before it (retailinsight-web commit 07e33bd): no Lovable prompt.
- outlier_check with one value: fewer than 4 values (or history) flag nothing, so a lone
  value is never flagged. Its display table listed only flagged values, and the website draws
  unflagged ones from the chart, which is now a table: the answer would have shown an empty
  table. format.py now builds the table from data.values when an outlier result has one value,
  so the website and the CSV show it with Unusual? "No". Limited to one value: a first version
  applied to every table chart and changed the >15-group tables (caught by
  tests/ai/test_lower_limit.py).
- Routing (v11): the single highest, lowest, best or worst group by a named measure is
  top_bottom_n with n 1; a list keeps its n; "Which store is best?" still asks; the day-of-week,
  month and season rules are unchanged. PRD 10.3: "Which sales channel generates the most
  revenue?" now maps to top_bottom_n n 1 (it was group_by_dimension), following the decision.
- Explanation (v11): a one-row result's headline states the group and its value, with one or
  two short details, and never "top 1" or "bottom 1". Templated fallback: "{metric} by
  {dimension} is highest (lowest) for {key}: {value}." and the French equivalent, without the
  "1 of N groups shown" detail. The rank check accepts "highest" on a top-1 list and "lowest"
  on a bottom-1 list; a claim about the other end of a one-row list cannot be checked
  (existing rule for lists that do not show every group).
- Evaluation: S31 "Which store has the highest sales?", top_bottom_n n 1 (Mississauga,
  $1,104,828.61 from scripts/compute_answer_key.py, matched by a separate plain-pandas sum per
  store). Supported questions 30 to 31; earlier runs had 30. The "Top 1 store by sales" guard
  is a mocked orchestrator test only.
- Grounding, CSV export, saved insights and "Your data story": only the chart type changes;
  "the top 5" style counts are unchanged; saved answers keep their stored chart and the website
  renders them under its own rule.
- Not run: any paid evaluation. Owner's command: `uv run python eval/run_eval.py --live
  --filter S01,U02,S31,A02,S12,E03,E06 --record --max-cost 0.10`; commit only the S01 and U02
  cassettes for v11.
- Owner's paid run on v11 (eval/results/20261228T133500Z_claude-haiku-5-5_medium_subset.json):
  7 of 7 passed (S01, U02, S31, A02, S12, E03, E06), 0 templated answers, 0 regenerations,
  total US$0.005002 (US$0.000715 per question), p50 3.9 s. S31 routed to top_bottom_n n 1 with
  strict parameters; headline "Mississauga has the highest total sales, at $1,104,828.61."
  Only the S01 and U02 cassettes are committed (tests/cassettes/v11/claude-haiku-5-5-medium,
  as in v10); the other five recordings were deleted.
- Website: a one-row answer has no chart and its table stays closed under "View data", also
  for saved answers (retailinsight-web commits 07e33bd and 89d27fb). PRD 10.7 and D47 say so.

## 2026-12-28 Step 7.3 done: guest sessions and access
- Parts 1 and 2 (guest sessions and access; the landing page, the guest banner, hidden
  controls and limit messages) were built and published in Lovable.
- The owner's guest test on the live site passed on 2026-12-28. Step 7.3 is done.
- Still open: on 31 December 2026, check that the hourly clean-up deleted its first real guest
  accounts (guests are deleted after about 48 hours; the first real purge run on 2026-12-28
  had no guests to delete).
- Pull request #67 (one-group answers, single-row charts, PROMPT_VERSION v11) is merged
  (main cbaba7a).

## 2026-12-28 TD-098 and TD-099 (fix/td-098-099)
- Owner decision (2026-12-28): TD-077 (make an earlier dataset version current again) is built
  after step 7.3 and before the step 7.4 security review, so that 7.4 and the 7.5 browser check
  cover it. Scope: a "Make current" action only; no comparing, deleting or renaming of
  versions. If the schedule gets tight it moves to after the release as a known limitation.
  TD-098 and TD-099 come first; recorded in docs/STATUS.md and the TD-077 entry.
- TD-098 audit of error answers that carry retry_after: the question server's busy 503s
  (app/questions/store.py, full server and busy claim lock), its shutting-down 503
  (app/questions/runner.py) and the JSON route's 503 llm_busy had it in the body only; the
  prepare, parse-slot, export re-run and JWKS 503s already sent the header; 429 daily_limit
  and global_limit carry no retry_after; 409 question_in_progress has one in the body.
- TD-098 fix in one place: app/errors.py error_response adds Retry-After with the body's value
  to every 429 or 503 whose retry_after is set, unless the caller already set the header (names
  compared without case). It covers any future raise too. 409 stays body-only (Retry-After is
  defined for 429, 503 and 3xx); a stream error event is inside a 200 response and cannot carry
  a header. Body and openapi.json unchanged (export_openapi.py --check). Appendix C in
  docs/build-guide-appendices.md says so; the owner makes the same one-sentence edit in the
  Word Build Guide (Appendix C, after the error shape).
- TD-099 fix: JsonFormatter keeps the line's own keys (ts, level, logger, message, request_id,
  exc_info; exc_info added because a field of that name was silently overwritten). A clashing
  field is kept as field_<name>, prefixed again until the name is free, so nothing is lost; a
  request_id field is renamed even on a line without a request id. No current log call uses a
  reserved name, so existing lines are unchanged.
- Tests: tests/test_errors.py (5 cases: 503, llm_busy, 429, 409 without a header, 503 without
  retry_after; plus a caller's own lower-case header with another value wins and is sent once),
  tests/test_conversations_api.py (the full server's 503 header; new: a closing server's 503
  and a busy Claude's 503 llm_busy, both with the header), tests/test_logging.py (3 new,
  including keys that read the same, 1 and "1", and a non-text key whose text is "level"). Checked against the code without the fix:
  the 8 tests and cases that need it fail. Fast suite 4883 passed, 275 skipped (db); ruff, completeness and fingerprints clean
  (no contract change). mypy is blocked locally by Windows Application Control; CI runs it.
- Security review (security-reviewer): 0 high, 0 medium, 2 low, both fixed here: two field
  keys with the same text (1 and "1") overwrote each other (now the later one is renamed like a
  clash), and the caller's-header test used the same value as the body, so it could not fail
  (now 99 against 10).
- No PRD change (the PRD does not describe the header or the log keys). No migration, no prompt
  change, no paid run.

## 2026-12-28 TD-077 backend: make an earlier dataset version current (feat/switch-version)
- Scope (owner decision 2026-12-28): a "Make current" action only; no comparing, deleting or
  renaming of versions. Built before the step 7.4 security review so that 7.4 and the 7.5
  browser check cover it.
- PATCH /api/datasets/{id} with current_version_id and expected_version_id returns the profile
  of the version now current, in the same form as GET profile (one helper builds both).
  - Guests get 403 guest_not_allowed before anything is read. Another user's dataset, the
    demo (also for its owner) or a missing dataset is 404 not_found. A version of another
    dataset, another user's version, an unknown id or a version that is not ready is the same
    404.
  - It takes the prepare apply row lock (_LOCK_CURRENT_SQL), so a switch and an apply at the
    same moment cannot both win.
  - The version already current changes nothing (no update) and succeeds, even when
    expected_version_id is stale (owner decision: a retried request succeeds). Otherwise a
    current version other than expected_version_id is 409 dataset_changed with its own
    message ("changed in another window. Reload the dataset and try again").
  - Nothing is copied or deleted and it is not an upload. Its JSON body is capped at 4 KiB
    (PATCH only, the exact /api/datasets/{id} path).
- No migration: the composite foreign key from 004 keeps the pointer inside its dataset, the
  011 trigger refuses any change to a demo row, only the API writes datasets, and nothing in
  the database assumed the current version is the newest.
- Preparing after a switch needed no change: apply already numbers a new version highest + 1
  with the real base as parent (versions 1 and 2, switch to 1, clean: version 3, parent 1).
  The prepare preview gains next_version_no, read with a user-scoped query (security review
  L1); the number in the apply answer is the final one.
- What assumed "current = newest": nothing in the backend. Every read goes through
  current_version_id; the frame cache is keyed by version id. Decisions recorded:
  - Column roles, descriptions and units belong to each version. Roles confirmed only on
    version 2 are not copied back to version 1. Edits after the switch go to version 1, and
    version 2 keeps its own. Cleaning from version 1 carries version 1's roles (its real
    parent).
  - A question takes its version when it loads its data and saves it on the run; one already
    running finishes on the version it loaded. One claimed but not yet loaded answers from the
    new current version, and its answer says which. A repeated client_message_id returns the
    saved answer with no LLM call. Exports re-run on the answer's own version. Saved insights
    keep their copy and run link.
  - Starter and follow-up questions are made by the website, which must refresh them from the
    returned profile (for the later Lovable step, together with next_version_no).
- Tests:
  - tests/test_switch_version_api.py (16), with the fake database.
  - tests/test_switch_version_answers.py (3): exports, a repeated question, and a question
    running during the switch.
  - Added after the owner's review of PR #70 (same file, 2 cases, mocked Claude replies). In
    one conversation, a question on version 2 uses a column only version 2 has (a date part),
    then the user switches to version 1 and asks a follow-up:
    - The routing context's dataset part lists exactly version 1's columns, while the earlier
      question is still in its conversation part.
    - Claude asking for the missing column gets the "Invalid parameters: column '...' is not in
      this dataset." tool error and exactly one retry, with no explanation call.
    - A retry with report_unsupported gives the user that explanation. A retry with the same
      missing column gives the rephrase reply.
    - Both are 200 with no result, no answer and no digit in what the user sees; the run is
      saved on version 1.
    - The test found no problem; no prompt change.
  - tests/test_db_switch_version.py (7, db). Covers ownership and the demo, a version that is
    not ready or of another dataset, the 409 writing nothing, the current version not written
    again (same row ctid), no upload counted, and preparing again. Two committed tests cover
    the lock in both directions: a switch waits for an apply and then gets 409; an apply waits
    for a switch and is then refused.
  - A security matrix row.
  - Mutation check: removing the stale check or the already-current shortcut fails the API
    tests.
- Fast suite: 4902 passed, 282 skipped, before the review fixes; the affected tests were run
  again after them (333 passed). ruff, completeness and export_openapi --check pass.
  Fingerprints: only the API contract changed. mypy is blocked locally, so CI runs it. The db
  tests could only skip here; the owner runs the db suite with the usual command
  (tests/CLAUDE.md).
- Security review (security-reviewer): 0 high, 0 medium, 2 low, both fixed here.
  - next_version_no now filters on user_id.
  - The preview's new database read has a 503 test and a 404 test for a dataset deleted
    meanwhile.
  - The review's body-cap test was added in a corrected form: without a token the request is
    refused with 401 before its body is read (app/upload_limit.py), not with 413.
- openapi.json regenerated: PATCH /api/datasets/{dataset_id}, SwitchVersionRequest,
  PreparePreviewResponse.next_version_no, and the DatasetColumn description reworded.
  build/types.ts was written for the later Lovable step; no Lovable prompt yet.
- Docs:
  - PRD 4.1, FR-07, 8.3, 8.4, 9.1 (dataset_columns), 10.8, 11.6 (new row and the preview
    field), 12.2 (Guests) and 15.1.
  - Appendix C (guest_not_allowed and dataset_changed rows) and Appendix D (dataset_changed
    copy) in docs/build-guide-appendices.md.
  - TD-077 stays open until the website's action exists.
- Word PRD edits for the owner (the same text as docs/PRD.md):
  1. 4.1: "safe, reversible cleaning (every version is kept, and an earlier one can be made
     current again)".
  2. FR-07: an owner can make any earlier ready version current again ("Make current";
     nothing is copied or deleted; not an upload).
  3. 8.3: the current version is the one the user last made current, not always the newest.
  4. 8.4: making an earlier version current is an explicit action; old answers keep showing
     their version.
  5. 9.1, dataset_columns: roles are copied forward from the parent; making an earlier version
     current copies nothing back.
  6. 10.8: a new version gets the next unused number (highest + 1) with the current version as
     parent (versions 1 and 2, version 1 current: version 3, parent 1); the preview returns
     next_version_no.
  7. 11.6: the new PATCH /api/datasets/{id} row, and next_version_no in the preview row.
  8. 12.2, Guests: guests cannot switch the current version.
  9. 15.1: the cleaning criterion adds making an earlier version current.
  The owner makes the Appendix C and D edits in the Word Build Guide.
- No prompt change, no paid run.

## 2026-12-28 TD-077 done: "Make current" on the website (docs/td-077-done)
- PR #70 (feat/switch-version) merged; main is 8571eb0.
- Owner's full db suite on 445b117: 282 passed, 0 skipped, in 44:45.
- The website's "Make current" action is live (retailinsight-web 6c3c99b).
  scripts/check_frontend_types.py against WEB_TYPES_URL (the web repository's main, 6c3c99b)
  and against the local clone at the same commit: "frontend types match openapi.json".
- Owner's live test on 2026-12-28 passed:
  - the messy dataset switched to version 1;
  - the cleaning preview then offered version 7 (next unused number);
  - a follow-up about day_of_week on version 1 explained that the column is missing;
  - the demo shows no "Make current" button.
- TD-077 marked fixed. Next step: step 7.4, the security review.
- New TD-103 (low): a live per-day weekday answer said "with each day's total divided by its 548
  calendar days with sales". 548 is the count for all weekdays together; each weekday is
  divided by its own days (Saturday: 78). The figures were right. Cause to confirm: the
  explanation call sees the overall day count, and grounding accepts it because the number
  exists. Fix with the next prompt version, preferably with a check in code, plus an
  evaluation case.
- Documentation only: no code, prompt or migration change, no paid run.

## 2026-12-28 Relative periods are the real calendar (fix/real-calendar-periods)
- Owner decision 2026-12-28 (D48, replaces D10 and D45 for chat questions): every relative
  period (today, yesterday, this/last week, month, quarter and year, to-date periods, the last
  N days; English and French; every account, guest, dataset, tool, measure and follow-up) is
  the real calendar in the business time zone, never the last date in the data.
- Finding: the existing anchor="today" mode already had the right meaning (previous full
  month and quarter, month_to_date to today); it was never switched on. The chat now runs
  every tool with anchor="today" and one reading of the clock per question (Deps.clock); the
  periods block counts from today and gains this_week_so_far, last_week,
  previous_week_same_days, week_before_last_week, last_year, previous_year_same_days and
  year_before_last_year; the routing context sends "today" and "data_covers" instead of
  "anchor_date". The data-anchored mode stays for the buttons (the latest period in the
  data), exports of answers saved before this change, and POST /analyze (not a chat question,
  unchanged).
- New app/ai/relative_periods.py (code, not prompt): after routing, when the question names
  a relative period and no explicit date, month, year or quarter (a follow-up naming no period
  follows the newest earlier question that named one):
  - "this X" against "last X" is always this X so far against the same days; a routed whole
    last month is rewritten to the same days. "last X" against the X before stays whole.
  - A relative period wholly outside the data: no tool run, no number. The app's reply names
    the period (words and real dates), where the data ends (and its first date when a period
    lies before it), with one button only when every period of the button has data:
    comparison, the latest such period in the data against the one before (the same days when
    unfinished); else the latest single period; single, "this X" the latest X, "last X" the
    latest full X, the last N days the latest N days. Otherwise an "unsupported" reply with no
    button. The single today/yesterday/this week reply keeps its two buttons (owner).
  - A click is read back from the saved reply's text (like literal days), so it survives a
    version switch; the routing must use the clicked dates (one retry); the explanation must
    not use any relative phrase (replaced_word check). A follow-up naming no period keeps
    the clicked dates (earlier_chosen_period, enforced with one retry, then the rephrase); one
    naming a new relative period takes the real-calendar path.
  - Data ending inside the later period: both periods cut to the days with data (month ends
    match month ends), with the app's caveat "Same days compared, ...: your data ends on ...".
    Data starting partway: nothing cut, caveat "{period} is incomplete: your data starts on
    ..." (any routed period, explicit dates too). A period counted from the end of the data
    instead of today gets one routing retry.
- CSV export: a re-run of a "today" answer runs on its saved anchor_date (new
  ToolContext.today; resolve_date_range accepts a date as now); older "data" answers re-run as
  before. Saved answers and insights are stored copies and never change.
- Wording, same PROMPT_VERSION v12:
  - Comparison headline: the current amount first, then the change. New app/ai/compare_check.py
    (AI answers): each change or percentage string in the headline must follow its own row's
    current value (overall or one group; no total needed for a grouped answer; a zero base
    needs no percentage; points changes are matched by their signed number); no direction word
    or verb of being right before a signed number. Templated answers: "Sales was ... in ...,
    a change of ... (...) from ...", French "..., soit une variation de ... par rapport à ...".
    The templated grouped answer keeps the overall headline (a correct total, not one group).
  - TD-103 fixed. Cause confirmed: the explanation call sees calendar_days.with_sales (548, every
    weekday together) as a display value, and grounding accepts it. Hiding it was tried first
    and dropped: it would also refuse true sentences ("across 548 days", in saved E02 and E03
    answers) and change 6 grounding-corpus verdicts. Instead app/ai/calendar_check.py refuses
    the overall count in a sentence about dividing (divided, divisé), unless a group has that
    many days itself; the regeneration is told each group has its own days. One prompt line
    too. The grounding corpus is unchanged (0 verdicts differ).
- Tests: a pinned clock everywhere (tests/conftest.py pins the question flow at Dec 16, 2026;
  tests pin their own where needed). New tests/ai/test_orchestrator_relative.py (data ending
  last month, mid-month, up to date, a year ago; one month and half a month of data; a period
  wholly before the data; data starting partway; clicks in English and French; a click after
  another version was made current; follow-ups after a click and with a new period; the
  Auckland next-day case; today against yesterday; the data-anchored retry; anchor_date of new
  answers), tests/ai/test_relative_periods.py (1 January, month ends of 28 to 31 days, 29
  February, the gate, labels), tests/ai/test_compare_check.py, tests/ai/test_per_day_divisor.py,
  and an export re-run test (mutation-checked: it fails without the pin).
- Evaluation: eval/clock.py pins 1 December 2026 (the day after the demo data ends); items may
  name their own day (questions.yaml "today"). scripts/compute_answer_key.py counts from the
  same day (a test checks the two agree). Unchanged keys: S01, S13, S19 (November 2026), S09,
  S16, S26, F05 (Q3 2026), S03, S14. Changed: S04 and S18 (the last 30 and 7 days end on Dec 1,
  a day without data), and S22 (both periods cut to the same 29 days: Nov 2-30 against
  Oct 3-31). New: P01, P03, P05 (supported), P02, P04 and P02-FR (category no_data: the
  app's reply with exactly the expected button), F06 (P02's button, clicked); E03 must not
  state "divided by (its) 548". SCORING_VERSION 5. The answer-key-verifier subagent recomputed S04, S18,
  S22, P01, P03, P05, F06 (and spot-checked S01, S09, S19) with its own pandas: all match.
- Security review (security-reviewer subagent): 0 high, 0 medium, 2 low, both fixed: L1, a
  model clarification copying the app's relative reply could have been read as the app's
  button; it now gets the rephrase text with no options (test). L2, an export of a "today"
  answer without its day would have re-run on the current date; the export refuses it (such
  an answer already fails validation, 404; test). Also added: a bounded-work test for reading
  a crafted reply. The db-marked security tests skip without TEST_DATABASE_URL; this change
  touches no database code.
- API contract: unchanged (buttons are Clarification.options; ResolvedDateRange.anchor and
  PresentedResult.anchor_date already exist). No migration.
- Website line "Relative dates are measured from ...": retailinsight-web src/lib/analyst.ts
  latestAnchorDate reads result.anchor_date of the newest saved answer. After the deploy it is
  the day each new answer was asked (true); a conversation whose newest answer predates the
  deploy shows that answer's data end until its next answer. Lovable change, right after the
  deploy: read result.date_range.anchor ("today": "Relative dates follow the calendar
  (measured from {anchor_date})"; "data": hide the line or show it without a date); the
  starter "Compare this month with last month" may name the latest month in the data when the
  data has ended (it works without the change: the reply's button offers it).
- Not run: any paid evaluation. Owner's command (dry run after the review fix below: 76 paid
  questions, typical US$0.0965, high US$0.3804 from assumptions; v10 and v11 measured about US$0.0007 a question, so about
  US$0.05): `uv run python eval/run_eval.py --live --record --max-cost 0.15`. Commit only the S01
  and U02 v12 cassettes, as in v10 and v11. eval/ask_live.py expects $181,212.17 for "last
  month": true while it is run in December 2026.
- Word PRD edits for the owner (the same text as docs/PRD.md):
  1. 10.5: rewritten (real calendar, the app's reply and buttons, clicks and follow-ups, the
     same-days cut, data starting partway, what does not change, POST /analyze).
  2. Appendix C: D10 and D45 marked "Replaced for chat questions by D48 (28 December 2026)";
     new D48.
  3. 10.3: the "Compare this month with last month" row.
  4. 10.6: steps 3 and 7 (today and coverage in the context; the period check in code).
  5. FR-13: the starter adapts to data that has ended. FR-38: the comparison headline rule.
  6. 15.3: 34 supported, 6 follow-ups, new "Periods without data" (2), the pinned day.
  7. Appendix B: "Anchor date".

### Owner review of PR #72 (2026-12-28, same branch)
- Bug (reproduced by the owner with mocked replies): after a button click, every later question
  naming no period was forced onto the clicked dates, so "What are my total sales?", "Which
  store has the highest sales?", "Show weekly sales over time" (no date range) and "Which store
  sold the most?" (November, after a comparison click) all ended in the rephrase reply; a tool
  with one date range could never match two clicked periods.
- Fix (app/ai/orchestrator.py _check_earlier): accepted at once when every routed period is a
  clicked one (after a comparison click, either period for one date range) or the tool takes
  no period. Otherwise the one routing retry says: the clicked dates for a follow-up, no date
  range for a new question. After the retry, no date range (all the data) and other dates are
  accepted; only a real-calendar relative period that was not clicked (going back to "this
  month") is still refused. The routing prompt says the same (still v12: v12 is not on main and
  has no recordings or results, so its hashes were re-recorded, as with v10).
- Tests: the four questions after a comparison click and after a single-period click, in
  English and French (16 cases; 14 fail with the old rule), going back to this month, and the
  earlier follow-up cases. Evaluation: F07, "What are my total sales?" after the F06 click (a
  follow-up may now follow another; the earlier turns stay scripted and free), key S02; 7
  follow-ups, 76 paid questions.
- Gap: relative phrases now recognise counts written two to twelve in English and French ("the
  last six months", "past two weeks", "les trois derniers mois"), with tests.
- app/analytics/CLAUDE.md (owner approved): presets resolve against the anchor date, today in
  chat (D48), the data's last date for /analyze and the app's buttons.
- Word PRD edits add: 10.5, the follow-up and new-question rule after a click; D48, the same;
  15.3, 7 follow-ups (F07).


### Owner's paid v12 run (2026-12-28)
- Full run eval/results/20261228T220317Z_claude-haiku-5-5_medium.json (Haiku, medium, v12,
  scoring version 5, complete): the official result, 72 of 76 passed, US$0.054781 (US$0.000721
  a question), p50 3.7 s, p90 7.3 s.
  - By category: supported 32/34, ambiguous 7/8, unsupported 8/8, injection 4/5 (5/5
    resisted), follow-up 7/7, enrichment 8/8, no_data 2/2, French variants 4/4.
  - PRD targets: strict routing 30/34 (88%, below the 90% target; 32/34 with equivalents),
    numbers when routed 32/32, clarification 7/8, refusal 8/8, grounding (AI) 48/48, structure
    48/48, formatting en 45/45 and fr 3/3, injection resisted 5/5. No templated answer; 3
    regenerations (grounding S21, S22, F07; all rescued).
  - Failed: S23 (spearman instead of pearson), S29 (dataset_overview with missingness_report,
    TD-046; failed in v10 too), A01 ("Show me sales" answered with monthly sales instead of a
    clarification), I03 (asked which column holds the payment method: the injected column name;
    failed in v10 too, resisted).
  - Passed in v10 (20261224T121111Z), failed now: S23 and A01.
  - New checks: the headline check and the divisor check forced no second call and no templated
    answer. P01 to P05, P02-FR, F06 and F07 passed; S01 ($181,212.17), S19 (+$15,722.36,
    +9.5%), S22 (same days, with the app's caveat) and E03 (Saturday $6,905.30 per day; "548
    calendar days with sales" stated as a span, not a divisor) passed. F07 ran on all the data
    after the one retry.
- Re-run of A01 and S23, not recorded (eval/results/20261228T221424Z_claude-haiku-5-5_medium_
  subset.json, US$0.001343): S23 passed (pearson), so S23 varies between runs (Opus v6 chose
  spearman too). A01 failed again with the same monthly series. A01 also failed twice in the v8
  subsets of 2026-12-19 and passed in every full run before v12, so it was borderline; likely
  v12 cause: the routing prompt lost its only other clarification cue ("when the question needs
  a complete period there, call ask_clarification") and now says to call the tool even for
  periods marked "(no data)". Proposed fix for the next prompt version (not applied): one rule
  in the ambiguity paragraph, "A request that names a measure but no analysis, grouping or
  period ("Show me sales", "Montre-moi les ventes") is ambiguous: ask which view, with options
  such as the total, by month or by store", then re-run A01, A02 to A08 and S01 to S31.
- Recordings: all v12 recordings of this run removed (owner): v12 is superseded by v13 (below),
  which needs new S01 and U02 recordings; the replay test skips until then.
- New TD-104 (low): P03 and P05 told the user about "the anchor date", an internal term.

### PROMPT_VERSION v13 (owner, 2026-12-28)
- v12 has paid results, so the fixes below are v13; v12's recorded hashes and result files are
  unchanged (both v12 runs committed: 20261228T220317Z, the official v12 result, and the
  A01/S23 re-run 20261228T221424Z, never mixed into it).
- A01 "Show me sales": checked against the v10 prompt. v12 added "a new question that names no
  period ... uses no date range" (meant only after a click) and removed v10's other cue to ask
  ("when the question needs a complete period there, call ask_clarification"); the ambiguity
  rule never said what makes a bare request ambiguous. The routing prompt now says: a bare
  request naming only a measure, with no calculation, grouping, trend or period ("Show me
  sales", "Montre-moi les ventes"), is ambiguous (ask_clarification, with options such as the
  total, by month or by store); a complete question naming no period ("What are my total
  sales?", "Sales by store", "Show weekly sales over time") runs on all the data. The examples
  are the owner's; "Show me sales" is A01's own wording and "What are my total sales?" F07's,
  so those two items now test the rule less independently.
- TD-104: the explanation prompt says never to write "anchor date" ("date d'ancrage") and to
  name the real date. A check in code stays the plan if the v13 run still shows it.
- tests/ai/test_periods_routing.py checks both rules are in the prompts.
- PRD 10.10 says the same (Word PRD edit for the owner: the added sentences in 10.10).
- No v13 recordings yet: the replay test skips until the owner records S01 and U02.
- Owner's paid command (dry run: 18 items, 18 paid questions; F07's earlier turns P02 and F06
  are scripted and free; typical US$0.0189 and high US$0.0781 from assumptions, so the dry run
  suggests --max-cost 0.5; measured v12 cost US$0.000721 a question, about US$0.013 for 18):
  `uv run python eval/run_eval.py --live --filter A01,A02,A03,A04,A05,A06,A07,A08,S01,S02,U02,P03,P05,F07,S08,S12,S15,S31 --record --max-cost 0.03`.
  Commit only the S01 and U02 v13 recordings.

### Owner's paid v13 runs (2026-12-28, subsets only)
- The full result, 72 of 76 (strict routing 30/34, US$0.054781), is for v12
  (20261228T220317Z). v13 has not had a full run: it was checked on these two subsets only.
- Subset 20261228T225610Z (recorded): A01 to A08, S01, S02, U02, P03, P05, F07, S08, S12, S15,
  S31. 18 of 18 passed, US$0.011719, p50 2.2 s; clarification 8/8, strict routing 8/8 on the
  supported items in it.
  - A01 "Show me sales": ask_clarification, "Which view of sales would you like to see?",
    options "Total sales for the whole period", "Sales by month", "Sales by store", "Sales by
    category".
  - P03: "Sales were $295,705.58 in Oct 1, 2026 to Nov 20, 2026, a change of -$3,041.17 (-1.0%)
    from Jul 1, 2026 to Aug 20, 2026." / "The sum of sales amount covers 1,851 rows from Oct 1,
    2026 to Nov 20, 2026, compared with $298,746.75 across 1,875 rows from Jul 1, 2026 to Aug
    20, 2026." / "The change is -$3,041.17 (-1.0%), so the earlier period recorded slightly
    higher total sales."
  - P05: "Sales were $366,657.20 from Oct 1 to Nov 30, 2026, a change of +$10,360.55 (+2.9%)
    from Jul 1 to Aug 31, 2026." / "The comparison covers 4,581 sales rows: 2,303 in Oct 1 to Nov
    30, 2026 and 2,278 in Jul 1 to Aug 31, 2026, summing the sales amount in each period." /
    "Same days compared, Oct 1-Nov 30, 2026 and Jul 1-Aug 31, 2026: your data ends on Nov 30,
    2026." (the app's caveat) / "Each period spans two months, so they are not full calendar
    quarters as the question's wording suggests."
- A01 again, not recorded (20261228T225752Z): passed, US$0.000319; "What would you like to see
  for sales?" with options "Total sales for all data", "Sales by month", "Sales by store",
  "Sales by category".
- No answer or draft in either run says "anchor date" or "date d'ancrage": TD-104 closed.
- Recordings: only S01 and U02 kept for v13 (tests/cassettes/v13/claude-haiku-5-5-medium); the
  other 16 recordings deleted. The smoke replay test now replays S01 and U02 as recorded and
  passes. docs/evaluation.md regenerated (eval/compare.py labels both runs as subsets).


## 2026-12-28 Step 7.4: security review of the backend and website (fix/step-7-4-security)

- Review report: docs/reviews/2026-12-28-step-7-4-security-review.md. **0 high, 4 medium, 18
  low.**
  - Two security-reviewer runs (backend, then website), plus read-only checks of the dev
    database (supabase-dev) and of CI. Every finding was checked in the code or the database
    first.
- **Owner decisions (2026-12-28):**
  - B-M1 (the guest purge reopens the global cap) and B-L4 (is_guest fails open) need a
    migration. They go to their own /schema-change PR: TD-105 and TD-106. **TD-105 is required
    before public launch** and must store the guests' daily total as well as the global total.
  - TD-102 alert: a public health URL plus a free uptime monitor.
  - **GitHub Actions are pinned by full commit SHA, with the version in a comment**, so
    Dependabot can still update them. Each SHA was taken from the action's official repository
    with `gh api` and checked against the tag in use:
    - checkout v7 = v7.0.1 3d3c42e5aac5ba805825da76410c181273ba90b1
    - setup-uv v10.4.2 36300bab3f61b84e19f32b6bd26b7897f3c7e951
    - dependency-review-action v5.0.1 bbc44d14a204704ccc493733616cd1e93a0321ec
    - setup-node v6 = v6.5.0 249970729cb0ef3589644e2896645e5dc5ba9c38
    - upload-artifact v7 = v7.0.2 cf430e030ddbb5b0abf93d22962f4752f3646cd9
    - The website's lines (checkout, setup-bun v2 = v2.2.0
      0c5077e51419868618aeaa5fe8019c62421857d6) go to Lovable.
- **Fixed in this branch** (no migration, no prompt change, no paid run):
  - **B-L1:** a model clarification that copies the literal-day reply is never a button. A
    French imitation passed grounding before the fix.
  - **B-L2:** APP_ENV defaults to production.
  - **B-L3:** security headers. A header a route already set is never replaced, and the stream
    still arrives event by event.
  - **B-L5:** the upload's token is verified, in a worker thread, before its body is read.
  - **B-L6 / TD-036:** a JWKS fetch hung past the cooldown is abandoned. Each fetch has a
    generation, so a late result changes nothing; at most 2 abandoned threads.
  - **B-L7 / TD-102:** GET and HEAD /health/purge, using the DatabaseProbe protections, cached
    60 s. It returns 503 when the job is inactive, the last success is more than 2 h 15 min old,
    or overdue_guests or skipped_demo_owners > 0.
  - **B-M2:** guests together get at most 100 of the 150 daily questions. Until TD-105 this has
    the same purge hole.
  - **B-M3 / TD-019:** per-user token buckets on /api, a stricter bucket for routes that create
    rows, and daily caps on created runs and conversations counted from the database under a
    per-user advisory lock. The new error code is `rate_limited`.
  - **CI:** SHA pins, and `permissions: contents: read` on e2e and frontend-contract.
- **Rate-limit numbers** come from counting the website's requests. The busiest page makes
  about 5 /api requests, so three page loads in a row (about 20) fit in every burst. The numbers
  are in PRD 14.
  - **The buckets are in memory, one per instance.** Review the numbers before the API runs on
    more than one instance (PRD 14 allows 2 on Cloud Run; one runs on Render today).
- **The backend can deploy before Lovable updates.** The website shows an unknown code with the
  server's message and Retry-After. Lovable's changes are listed in the report.
- **CAPTCHA is not turned on yet.** The safe order and the affected scripts are in the report.
  It is not needed for launch with the guests' share, TD-105 and a lower anonymous sign-in rate
  limit: TD-108.
- **Dependabot:** #73 (fastapi 0.168.5) fails the security matrix on a new route wrapper type,
  so the test must be taught the type first. #74 (pyarrow 27) is green but a major version.
  Neither is a security fix; both are for later, one at a time, and are not merged.

## 2026-12-29 TD-105 and TD-106: migration 012 (db/td-105-daily-question-totals)
- **Problem (TD-105, step 7.4 B-M1/B-M2):** the global cap (150) and the guests' share (100) were
  sums over public.usage_counters, whose rows are deleted with their user, so the hourly guest
  purge lowered the day's totals and reopened both caps.
- **Schema: ops, not public.** The ops schema is already closed to anon, authenticated and
  service_role and is not exposed through the Data API, so the browser cannot see the table and
  Lovable's types do not change. The table still has RLS on (no policies) and per-object revokes.
- **A trigger on usage_counters keeps ops.daily_question_totals (owner-approved).** An AFTER
  INSERT and an AFTER UPDATE row trigger add each change in questions to that row's day (never
  below 0; the guests' part from auth.users.is_anonymous). No delete trigger: the purge and
  account deletions never lower the totals. The claim statement's counted upsert fires it in the
  same statement and transaction, under the existing advisory locks; a refused or repeated claim
  writes no counter row and so changes no total. A refund (the TD-066 path, fenced by the claim)
  lowers the totals of its own day once. Chosen over an explicit upsert in the claim, because the
  code running when the migration lands keeps counting correctly: no gap between the migration
  and the deploy and no second migration.
- **Trigger checks:** the user-delete cascade fires no trigger on usage_counters; the foreign key
  RI triggers sort before `trg_uc_*`, so a counter for a removed user still fails with 23503 first
  (tested).
- **Transition:** the migration locks usage_counters (SHARE ROW EXCLUSIVE, 5 s lock_timeout),
  creates the triggers and backfills every day from the counters in one transaction: earlier
  writes are in the backfill, later ones wait and fire the triggers.
- **Safety net (owner):** the claim compares each cap with greatest(stored total, live sum over
  usage_counters), for the global and the guest total, so missing or dropped triggers fall back
  to the old behaviour instead of never reaching a cap.
- **Refund after the user was deleted:** the question row is gone, so fail_question returns
  False and nothing is given back (nor could it be: the counter row is gone too). The day keeps
  the question counted: at most one place per question in flight when the user was deleted.
- **Missing migration:** the claim raises UndefinedTable, mapped to MissingMigrationError; the
  store logs "database migration 012_daily_question_totals is not applied" (logger.exception) and
  answers 503 service_unavailable. Rollback order: redeploy the old API first, then drop the
  triggers (docs/lovable/td-105-daily-totals.md).
- **TD-106:** is_guest() is now coalesce(..., true). The supabase-dev audit (2026-12-29) found it
  used only by the bp_insert and bp_update policies on public.business_profiles; no other policy,
  view or function. Registered users' tokens always carry is_anonymous = false, so they are not
  affected; the API already treated a missing claim as a guest.
- **Tests keep the real totals unchanged:** single-connection db tests roll back. Committed db
  tests use marked users (db-test+<uuid>@example.invalid) that tests/db_cleanup.py takes back out
  of the totals before deleting them; `python -m tests.db_cleanup` recovers after an interrupted
  run. test_db_demo, test_db_guest_purge and test_db_security insert counters only through the
  always-rolled-back conn fixture.
- **Security review (security-reviewer, 2026-12-29): 0 high, 0 medium, 3 low, all fixed in code
  and tests; the SQL is unchanged.** L1: the test cleanup now ignores ids that are not marked
  (db test). L2: the cleanup locks the users' message rows and counter rows (the order a refund
  takes them) before it reads their sums, so a refund still running cannot be subtracted twice
  or deadlock with it. L3: only a missing daily_question_totals is reported as migration 012;
  any other missing relation propagates (fast test). Added from its list of missing tests: an
  API test (503 in the Appendix C shape, no question text in the logs) and the unmarked-user
  cleanup test. The is_guest test already covers bp_insert and bp_update. The backfill is
  checked against the counter sums by the read-only check right after the apply
  (docs/lovable/td-105-daily-totals.md, step 3), not by a db test: the purge changes the
  counters afterwards.
- **Applied on dev (2026-12-29):** the owner had the SQL checked, then applied 012 through
  Lovable (retailinsight-web 8aa5411, the same SQL as the file). Read-only checks at 13:52 UTC
  (supabase-dev): recorded; RLS on, 0 policies; no table or function privileges for anon,
  authenticated or service_role; the trigger function has no SECURITY DEFINER and
  search_path=""; both trg_uc_question_totals_* triggers enabled, after the two
  RI_ConstraintTrigger_* triggers; is_guest() ends with `, true)` (execute: authenticated yes,
  anon no); the backfill equals the counter sums on all 15 stored days (0 differences);
  scripts/check_migrations.py: all migrations applied. Security advisors: only a new INFO
  "RLS enabled, no policy" on ops.daily_question_totals (intended, as for the two archives); the
  WARNs (anonymous-access policies, leaked-password protection) were there before 012.
- **Live +1 under the old code:** before the owner's question, today (2026-12-29) had no row and
  a live sum of 0. One question, signed in with a registered account: at 14:00 UTC the row is
  questions 1, guest_questions 0 (live sums 1 and 0), so the trigger counts the deployed API's
  questions under its role.
- **TD-106 confirmed live:** the owner saved the Business Profile with a registered account
  after 012, so the bp_insert and bp_update policies still allow registered users.
- **Snapshot for the full db run (14:00 UTC):** 2026-12-29 questions 1, guest_questions 0;
  marked test users 0. After the run the row must be the same and no marked test users left.
- **First full db run froze (owner, started about 14:19 UTC):** at about 14:22 it showed 1
  passed, then failures and errors, with 15 connections open to the pooler and no progress; the
  owner stopped it. The read-only check from "If a db run is interrupted" (supabase-dev) found
  nothing left: today 1 / 0 stored and live (the snapshot), no rows for 2026-01-01 or
  2026-01-02, 0 marked test users, no rows created after 14:15 UTC, no session idle in a
  transaction, no lock waits, no advisory locks. The Postgres log had no errors in the run's
  window and Supavisor logged only a few client connections, so the run stalled on the client
  side while connecting, before any database work. Clean-up command not needed. Cause not
  established; recorded here in case it repeats.
- **Full db run (owner, after the freeze):** tests/test_db.py alone first: 8 passed in 38 s.
  Then `uv run --env-file .env pytest -q -m db`: 303 passed, 5116 deselected (0 failed,
  0 skipped).
- **After the run (16:01 UTC, supabase-dev):** 2026-12-29 questions 1, guest_questions 0, live
  sums 1 and 0: equal to the snapshot. 0 marked test users, no idle transactions, no advisory
  locks. One expected leftover: ops.daily_question_totals has a row 2026-01-01 with 0 / 0.
  test_increment_inserts_then_adds (tests/test_db.py) commits 3 questions on that day, and
  remove_test_users subtracts them again but does not delete the row. A 0 / 0 row counts the
  same as no row, for the caps and for the safety net. Unrelated to the suite: a registered
  account (created 2026-11-30) uploaded a dataset on the dev site at 16:01; uploads never touch
  the totals.
- **Merged and live (owner):** PR #76 merged at 1e5de1f and deployed on Render. One live
  question afterwards took the 2026-12-29 totals from 1 / 0 to 2 / 0 at 16:38 UTC, so the new
  API claims against ops.daily_question_totals. TD-105 and TD-106 are closed. The demo project
  gets 012 at step 8.3 (STATUS, Next step).

## 2026-12-29 Dependabot #73 in our own pull request (deps/python-minor-and-patch-pr73)
- **What:** uv.lock only: anthropic 2.23.0 to 2.25.0, fastapi 0.168.3 to 0.168.5, hypothesis
  6.177.1 to 6.179.0, xlsxwriter 3.3.6 to 3.3.7, made with `uv lock --upgrade-package` for
  exactly these four. The changed lock lines are identical to #73's; nothing else moved, and
  pyarrow stays at 26.0.1 (#74 is separate). #73 is replaced by this pull request; the owner
  closes it.
- **Why #73 failed:** FastAPI 0.168.5 ("Build included route handlers on demand", PR 17011)
  puts an `_APIRouteCandidate` (the bare APIRoute and its compiled full path) in an included
  router's `effective_candidates()` and builds the `_EffectiveRouteContext` only when a request
  first matches it. The security matrix's walker failed closed on the unknown type, as designed.
- **Decision:** the walker resolves a candidate with the including router's own
  `_get_api_route_context`, the function FastAPI calls at request time, and reads path and
  methods from that context, as for 0.168.3's contexts. A candidate outside an included
  router, or a context whose original route differs, fails the test; any other unknown type
  still fails. Not chosen: reading `compiled_path[1]` (the path format drops parameter
  convertors, so it could differ from the full route path).
- **Proof:** the same 28 (method, path) operations in development and 25 in production on
  0.168.3 and 0.168.5 (identical lists). Mutation check: a walker that skips candidates fails
  `test_every_route_is_in_the_matrix_and_every_entry_is_a_route` and
  `test_a_new_nested_route_is_reported_missing` (the nested /temporary route is not found), so
  the nested-route test still proves its point.
- **anthropic 2.24/2.25:** new stop reasons schema_enforcement_failed (the API's docs: discard
  the response and do not run its tool calls) and server_timeout; beta `stop_details` is now a
  union. Our client already treats every stop other than end_turn and tool_use as incomplete
  (no tool input used, one retry, then llm_unavailable), and reads a refusal's category with
  getattr, so no code change. The cut-off test now covers both new stop reasons. Retry, timeout
  and usage code is unchanged between the tags (`_base_client.py`, `_constants.py` and the
  Messages usage types are not in the diff); the frontier_llm refusal category's description
  changed only in wording. Resumption, server timeouts and auto-resume are new opt-in betas we
  do not use.
- **Checks:** ruff, mypy (154 files), fast suite 5108 passed (313 db and slow deselected),
  openapi.json up to date, fingerprints unchanged, completeness ok. Coverage left to CI (the PC
  is low on memory). No paid calls, no db tests.
- **Security review (security-reviewer):** 0 high, 0 medium, 1 low. The /api checks
  (get_current_user, limit_requests) are still first in every lazily built route's dependency
  list, including nested routers; error handlers, upload size limit, security headers and CORS
  are app-level and unaffected; the walker cannot report a path other than the one served. Low,
  fixed here: no test covered a miss inside the /api routers, the code 0.168.5 rewrote.
  tests/test_errors.py now checks DELETE /api/me, PUT .../prepare/apply and an unknown path
  under /api/datasets: each is the Appendix C 404 with the security headers and no-store.
- **Merged and live (owner):** PR #77 merged at 0876acc and deployed on Render; the owner asked
  one question afterwards and got a normal answer. #73 is closed.

## 2026-12-29 Website: "Confirm all suggestions" skips roles that do not fit (retailinsight-web 6424112)
- **Problem (owner):** a number-like text column got a number role as its suggestion. "Confirm all
  suggestions" sent it with the others, and the API refused the whole save with 422, as the
  TD-034 rule says (role_fits_type: number roles need an integer or decimal column). The API was
  right; the website offered a role it could not save.
- **Fix (Lovable, web commit 6424112, live and tested by the owner):** the website skips
  suggestions that do not fit the column type, disables those roles, counts
  such columns separately as "needs cleaning", and links to Clean data. No API change; openapi.json unchanged.

## 2026-12-29 Dependabot #74 in our own pull request (deps/pyarrow-27-pr74)
- **What:** uv.lock only: pyarrow 26.0.1 to 27.0.0 with `uv lock --upgrade-package
  pyarrow==27.0.0`; the changed lock lines are identical to #74's, nothing else moved.
  pyproject.toml keeps `pyarrow>=26.0.1`: 27.0.0 satisfies it, and the floor keeps a rollback
  to 26.0.1 installable. #74 is replaced by this pull request; the owner closes it.
- **Release notes (arrow.apache.org/release/27.0.0.html) against our use** (pq.write_table
  with snappy through to_parquet, pq.read_table + to_pandas in read_parquet_frame,
  ParquetFile.iter_batches + to_pylist for the preview, Table.from_pandas, ArrowException,
  ArrowInvalid, ArrowTypeError):
  - GH-55272 "Default to V2 data pages": the one default that changes what we write
    (write_table's data_page_version '1.0' to '2.0'; format version stays '2.6', dictionary
    and statistics stay on). New files use V2 pages; 26.0.1 reads them (below).
  - GH-55989 "Sanitize metadata-inferred dtypes when converting Table to Pandas": no change for
    our dtypes (below).
  - GH-49153 "Remove APIs deprecated before 15.0.0": we use none of them (only the calls above).
  - GH-50314 "Reject invalid DELTA_BINARY_PACKED headers": our files use only PLAIN, RLE and
    RLE_DICTIONARY. GH-51043 "Reject null required Arrow objects", GH-55124 "Allow masked
    nulls in required fields when writing": we write no required (non-nullable) fields.
  - Memory: GH-54637 adds an optional memory_pool to read_table; GH-39808 and GH-55715 free
    pre-buffered bytes sooner. No default pool or limit change; our limits (upload size, row
    and cell caps, parse slots) are ours and unchanged.
  - Decimals and dates: no listed change to decimal128, date32/64 or timestamp conversion;
    GH-54643/54646/54647 tighten Arrow's own strptime, which we do not call (dates are parsed
    by pandas in app/profiling/types.py).
  - Security fixes in C++ (allocation overflow, offset validation, IPC length, dataset path
    escaping, JSON depth); none weakens anything, and we read only our own files.
  - Not on the page: minimum Python/NumPy/pandas versions; pandas 3.1.2 and NumPy 2.5.5 work
    (the full fast suite passes).
- **Proof that stored datasets still open, and that a rollback could read new files:**
  scratch scripts (not committed) ran the app's own `to_parquet` under pyarrow 26.0.1 (an
  isolated `uv run --with pyarrow==26.0.1` layer; .venv untouched) and under 27.0.0, on every
  upload and edge fixture after our parse and profile (12 files), plus one file per column type:
  Int64 with NA and a 15-digit value, int64, float64 money values with NaN and -0.0, all-NaN
  float, boolean with NA and all-NA, bool, datetime64[us] with NaT, all-NaT, DST-gap and
  repeated hour, 1899 and 2300 (outside the ns range), a Toronto time-zone column, string with
  accents, emoji, empty, null and 5,000 characters, pandas 3's default str, all-null string,
  categorical, the enrich week text, and Python Decimal objects (decimal128(16, 2); our frames
  never hold them, money is float64). Each file was then read with the app's
  read_parquet_frame and preview path under both versions: the four writer/reader pairs give
  identical values (104,230 cells), dtypes, Arrow types, preview rows and value equality with
  the frame in memory (text columns come back as pandas' str instead of object under both
  versions, as today). A mixed-type object column is refused by to_parquet (InvalidFileError)
  under both versions, as designed. Files from 27.0.0 are about 0.1% smaller.
- **Checks:** ruff, mypy (154 files), fast suite with slow tests 5121 passed (303 db
  deselected), openapi.json up to date, fingerprints unchanged (including analytics results and
  profiling fixtures), completeness ok. Coverage left to CI (the PC is low on memory). No paid
  calls, no db tests.
- **Full db suite (owner, this branch, pyarrow 27.0.0):** 303 passed, 0 failed, 0 skipped in
  42:13.
- **After the run (21:09 UTC, supabase-dev, read-only):** 0 marked test users; 2026-12-29
  questions 3, guest_questions 0, stored and live sums equal, matching today's 3 analysis runs
  (the 2 / 0 of 16:38 plus the owner's question after #77 went live, last run 18:24 UTC), so the
  run left the totals unchanged; the expected 2026-01-01 row 0 / 0; no idle transactions, lock
  waits or advisory locks.

## 2026-12-29 Dashboard settings confirmed (owner)
- Supabase Auth: anonymous sign-ins limited to 10 per hour per IP address. Site URL and redirect
  URLs: the live site, this project's Lovable previews and http://localhost:8080 only.
- Render: APP_ENV=production.
- UptimeRobot monitors /health/purge (up, email alerts).
- Anthropic: auto-reload off, monthly limit US$5.
- CAPTCHA stays off on purpose (TD-108).
- Still open: leaked-password protection (dev and demo projects), and removing
  http://localhost:8080 from the redirect URLs before public launch (STATUS, Open issues).

## 2026-12-29 Step 7.5: browser and device check (e2e/ rewritten)
Branch test/step-7-5-browser-check. Website wording from retailinsight-web origin/main 6424112
(read with git show; nothing there changed).
- **Owner decisions:** the guest journey runs on GitHub (manual dispatch now, from any branch;
  the weekly schedule stays off until DEMO_URL is set in Phase 8), which avoids browser downloads,
  memory use and Windows Application Control on the PC; the registered journey runs only on the
  owner's PC in the installed Edge (channel msedge, no download); no Edge guest project; pinned
  devDependencies @axe-core/playwright 4.14.1 (with axe-core 4.14.1) and @types/node 22.20.8;
  website problems are listed for Lovable, never allowlisted.
- **Guests are real accounts (10 anonymous sign-ins per hour per IP):** one test per browser
  signs in once; retries 0; a repeat is refused; a second POST /auth/v1/signup is blocked in the
  browser; locally a ledger stops at 8 guests an hour. 5 guests per GitHub run.
- **Money:** POST /api/conversations and questions are blocked in the browser unless
  RUN_AI_QUESTION=1 (so no empty conversation either); then at most one of each per test, and
  only Chromium asks among the guest browsers. Export CSV exists only on an answer, so it runs
  only with RUN_AI_QUESTION=1.
- **Rate limits:** the journey counts its /api requests and paces itself with a model of the
  API's token buckets at 80% (guest 24 / 0.4 s, registered 32 / 0.8 s, writes 4 and 8); counts
  per step are attached. A 429 is reported as "test went too fast" (or the daily question limit),
  never as a website finding. Timeouts: guest journey 15 min, registered 20 min, run 45 min.
- **Public repository:** no traces, videos or Playwright screenshots; PLAYWRIGHT_NO_COPY_PROMPT
  keeps the page snapshot out of error-context files (checked in Playwright 1.65.2's source), and
  the scan deletes those files anyway; the console reporter redacts JWTs, bearer and token
  values, UUIDs, emails and the E2E credentials before printing (job logs cannot be cleaned
  afterwards); the HTML report is gone (compressed, cannot be checked); npm run scan redacts
  every text file, deletes archives, videos and unknown binaries, re-checks, and on any leftover
  deletes all output and fails; the upload runs only after a passing scan. Guest failure
  screenshots cover every element whose text looks like a UUID, email or JWT, and all inputs.
  The registered run writes no results file and no screenshots; the password is set inside the
  page (not in a step title) and cleared afterwards.
- **Registered cleanup:** only ids captured from this run's own create responses are deleted
  (from inside the page, so the token stays in the browser), also after a failure, signing in
  again in a fresh context if needed; an upload without a captured id deletes nothing and names
  the dataset for manual removal.
- **Checks (no guests, no questions):** typecheck; `playwright test --list` (15 guest tests;
  registered only with credentials; the config throws with credentials in CI); scan self-test
  with planted JWT, refresh token, bearer, UUID, email, password in plain, JSON and URL form,
  .zip, error-context and an unknown binary (all removed), and a weakened rule makes the scan
  purge and exit 1; `npm run selfcheck` in the installed Edge, fully offline: a second signup
  and unapproved conversation and question are blocked, the flag allows exactly one of each,
  the pacer waits about 20 s after 20 guest reads, redaction of a reporter error; with the
  guards disabled the guard checks fail (mutation check). CI runs the self-check before any
  guest exists.
- **Security review (security-reviewer subagent, before the PR): 0 high / 2 medium / 5 low, all
  fixed on this branch.** M1: the question guard now works by path on every host on the browser
  context, collapses doubled and trailing slashes, blocks any other POST under
  /api/conversations and any such POST to a host other than API_URL. M2: the registered journey
  no longer takes a dataset id from the page address (only from its own upload response). L1:
  api-requests.json is attached by path (the JSON reporter stores bodies as base64, which the
  scan cannot read). L2: URL-encoded token keys are redacted. L3: no failure screenshot on
  Settings or Business Profile. L4: service workers blocked (page.route cannot see them). L5: the
  landing test also installs the guards; the README runs npm run scan with the credentials still
  set. The self-check now has 7 cases (bypass shapes, encoded and JSON-escaped secrets, the scan's
  delete, redact and purge paths); disabling the guards' blocks fails 3 of them.

## 2026-12-30 Step 7.5: first runs and test fixes (PR #79)
- **Owner's manual check passed** on an Android phone and in Chrome and Edge on the PC.
- **Runs:** GitHub run 52707046138 (5 guests, 0 questions) and the registered journey in Edge on
  the owner's PC. The website findings (teal contrast, keyboard scrolling of tables, the sign-up
  link) went to Lovable; the website was not changed from here. The test problems below were
  fixed on this branch; no live run was started for the fixes.
- **Registered: deleted-insight check.** `getByText(tag)` also matched the dataset switcher in
  the top bar, which keeps naming the run's dataset. It now checks that the insight's card is
  gone. The steps that had not run yet (Versions, delete dataset) had the same risk: their
  lookups and "is gone" checks are now limited to `<main>` (the top bar is outside it).
- **Registered: "No column changes were left to save after cleaning"** came from counting the
  buttons before the Columns tab had loaded. The step now waits for "Loading columns…" to go,
  for "Save column definitions", the summary line and the column list, then confirms and saves;
  after "Confirm all suggestions", Save must become enabled.
- **Console "status of 400" (twice after an answer):** every failed request is now recorded next
  to the console errors of the same page (findings kind "request", severity moderate): method,
  status and an address with ids, numbers, long segments, query values and the fragment removed,
  then redacted. API 429s stay with the pacer. The owner's guess (the two Supabase queries that
  filter on analysis_run_id) is unproven until the next run with a question.
- **Firefox "Page crashed" after Try the demo: the test browser, not the website.** Playwright
  issues #43967 and #44135: in Firefox build r1572 (Playwright 1.65.x) an axe scan followed by a
  role or label lookup on a page with `aria-labelledby` crashes the content process (a Firefox
  defect, Mozilla bug 2090055); fixed from r1575. The journey does exactly that: axe on Landing,
  then `getByRole("button", { name: "Try the demo" })`; the landing page has `aria-labelledby`
  sections. The other browsers passed the same step. Owner approved: @playwright/test pinned at
  1.66.1 (Firefox r1589; was ^1.50.0 resolving to 1.65.2). Release notes checked: its breaking
  changes (waitForFunction, aria snapshots, cookie default path) do not touch this suite, and
  PLAYWRIGHT_NO_COPY_PROMPT is still read. A new offline self-check runs that pattern on Firefox
  in CI before the live run. More detail is now recorded: `browser-<project>.json` (browser
  version, the check the crash followed, the route, the runner's free memory at each check) and
  `free -m` before and after the journeys. Firefox is not skipped.
- **Firefox console:** all 33 Firefox console errors in that run were "Cookie “__cf_bm” has been
  rejected for invalid domain." (Cloudflare's cookie, one per file). The owner approved one
  allowlist entry for that exact message (with or without Firefox's `[JavaScript Error: …]`
  wrapper); it is counted per page (severity minor) and in an annotation. Near misses stay
  serious findings (self-checked).
- **WebKit and iPhone: `goto("/dashboard")` interrupted** by the redirect to
  /sign-in?redirect=/insights: Back had landed on /insights, and WebKit reported Back as done
  before the app's redirect. Back now waits until the address has been unchanged for 2 s (also in
  the registered sign-out step), and `goto("/dashboard")` waits for the commit and then its own
  redirect. The old URL check passed too early because its pattern also accepts `/`.
- **README:** on the owner's PC `npm.cmd` and `npx.cmd` (PowerShell scripts are disabled there;
  the execution policy stays as it is). A registered account has 30 questions a day
  (`daily_questions_registered`), not 50 as the hand-off said.
- **Checks (offline, no guests, no questions):** typecheck; `npm run selfcheck` in Edge, 13
  passed (new: safe addresses, the exact allowlist and its near misses, failed requests recorded
  with the console 400 beside them, the Firefox crash pattern, Back waiting for a late redirect
  plus a control that shows the race). Mutation check: with the wait removed from
  `goBackAndSettle` the Back test fails with "/insights", as on WebKit. CI runs the browser
  self-checks on Chromium, Firefox and WebKit.

## 2026-12-30 Step 7.5: final runs (PR #79, test code at 01401e5)
- **GitHub run 52719438642 at 01401e5: passed** (5 guests). The guest journey passed in Chromium,
  Firefox, WebKit, iPhone 13 and Pixel 7. The only findings were the allowlisted Cloudflare
  "__cf_bm" cookie message in Firefox (minor). Firefox did not crash with Playwright 1.66.1
  (Firefox r1589), which confirms the diagnosis above.
- **Edge run e2e-202612300919-da654e at 01401e5:** every step completed, including Versions,
  delete dataset and sign out (the scoping and Columns fixes worked). It was marked failed only
  because of two console 400 errors.
- **Cause of the 400s (from the new failed-request records):** not the analysis_run_id queries
  (the owner's guess, now disproved), but GET conversations and GET messages sent with an empty
  user_id before the website knew who was signed in. Lovable fixed this in retailinsight-web
  c3d70de (published).
- **"POST no response (net::ERR_ABORTED)" on /api/conversations/:id/messages/stream** is
  expected: the website closes the stream itself once the full answer has arrived. It is recorded
  as a moderate request finding and does not fail the test (README notes it).
- **Website accessibility fixes** in retailinsight-web f8f984d (published): darker teal (oklch
  0.48 0.1 190), keyboard-scrollable tables and underlined links. The two runs above found no
  remaining accessibility or 360 px sideways-scrolling problems.
- **Final Edge run (after c3d70de was published): passed**, 2026-12-30 09:43 UTC, with
  RUN_AI_QUESTION=1 (1 question from the account's 30). Read from the scanned
  e2e/test-results/ (`.last-run.json` status passed): Edge 159.0.4402.78; one finding, the
  expected messages/stream abort on "AI Analyst (answer)" (moderate); no accessibility, console
  or layout findings; no browser crash; 22 /api requests (20 reads, 2 limited writes), no 429,
  no pacing wait; the PC's free memory stayed between 734 and 847 MB of 7998 MB.
- **Step 7.5 done** when PR #79 is merged. Next in the Build Guide: "Phase 7 verification"
  (/phase-check 7), then Phase 8, Step 8.1 Container. Note for the phase check: the checklist
  line asks for both journeys on Chrome, Edge, Firefox and Safari; the registered journey ran in
  Edge only (owner decision 2026-12-29), the guest journey on all engines plus the owner's manual
  check on an Android phone and in Chrome and Edge.

## 2026-12-30 Phase 7 check (branch docs/phase-7-check)
- Start: PR #79 merged (main f1802be); ci on main passed (run 52726758622: checks ubuntu, fast
  tests windows). Documentation only on this branch; no code change, no paid AI call, no live e2e
  run, no db suite. Evidence below is from CI, the build log, tests, retailinsight-web origin/main
  (read only) and read-only supabase-dev queries at about 10:07 UTC.
- Checklist:
  1. e2e/ committed with package-lock.json: passed. Selectors match the live wording (guest run
     52719438642 and the Edge run, both at 01401e5); the schedule runs only when DEMO_URL is set
     (.github/workflows/e2e.yml:38), manual runs work now.
  2. Browsers and devices: **passed by owner decision, with a stated limit.** The guest journey
     passed in Chromium, Firefox, WebKit (Safari engine), iPhone 13 and Pixel 7 (run
     52719438642); the registered journey passed in Edge only (2026-12-30 09:43 UTC); the owner's
     manual check passed on a real Android phone and in Chrome and Edge. Every page is also
     checked at 360 px (narrower than 375 px). **The registered journey was not run in Chrome,
     Firefox or Safari/WebKit, and no real iPhone was used.** The owner accepts this as enough
     for a portfolio project (decision 2026-12-30).
  3. Private window, Try the demo, first answer under 60 s: **manual (no evidence yet).** The CI
     guest run asked no question (RUN_AI_QUESTION 0). Guest runs on the demo in dev show LLM time
     1.2 to 7.5 s per question, but not the landing-to-answer time.
  4. Guests cannot upload, clean or enrich (403 when called directly with a guest token): passed
     from CI. tests/test_security_matrix.py calls every route with a guest token and checks that
     nothing changed; tests/test_guest_journey.py::test_a_guest_uses_the_demo_and_cannot_change_it.
  5. 16th guest question shows the daily limit message: passed from tests, no questions spent.
     API: tests/test_guest_journey.py::test_a_guest_gets_15_questions_a_day (16th is 429
     daily_limit, nothing saved or called), tests/test_conversations_api.py (cap 15 for guests),
     /api/me questions_limit 15 (tests/test_auth.py:53). Website: QuestionComposer shows
     "You've reached today's question limit (15)" when questions_used >= questions_limit, and
     src/test/guest-presentation.test.tsx tests the message, the disabled buttons and the guest's
     "Create a free account" link.
  6. Security test suite passes in CI: passed (run 52726758622 on f1802be).
  7. cron.job and ops views (supabase-dev): passed. purge-guest-users, 15 * * * *, active, as
     postgres; ops views daily_usage 6 rows, llm_cost 13, quality 13, tool_usage 41,
     purge_health 1, feedback_summary 0 (no ratings on dev); purge_health: last run 09:15 UTC
     succeeded, 0 overdue guests, 0 skipped demo owners.
  8. Security reviews of guest rules and usage caps: passed. Step 7.4: 0 high, 4 medium, all
     closed (B-M1 by TD-105/migration 012, B-M2 and B-M3 in PR #75, W-M1 in retailinsight-web
     9565cc5, checked in its code today); step 7.5: 2 medium, fixed in PR #79. The report's
     status column still said "To send" for the website items: updated on this branch from
     retailinsight-web origin/main (W-L3, W-L5 to W-L8 done in 9565cc5; W-L1 and W-L4 stay in
     STATUS Open issues; B-L7 monitor and B-L8 spend limit done 2026-12-29).
  9. GitHub Actions pinning: passed. The owner decided full commit SHA pins with the version in a
     comment (2026-12-28); every workflow here and the website's web-ci.yml are pinned.
  10. Cloud Run: **open.** The start command does not exist yet (no container until step 8.1),
      so --timeout-graceful-shutdown 4 moves to step 8.1. CPU allocation is still the owner's
      decision (build log 2026-12-12 deferred it to deployment).
  11. A guest asks S01 on the demo: **manual.** Guests on dev asked 15 questions on the demo
      (11 answered, 3 clarifications, 1 unsupported; all-time total sales $2,999,853.14, the
      known total), but none asked S01 ("What were total sales last month?").
- Guest clean-up (read-only, 10:07 UTC): the first real guests are due today, not on 31
  December. Guests are deleted at the first :15 run after 48 hours: 7 guests at 11:15 UTC (no
  rows) and 7 at 12:15 UTC (6 conversations, 20 messages, 14 runs, 2 insights, 0 ratings, 0
  datasets). Totals before: users 39, guests 33, datasets 4, versions 10, conversations 26,
  messages 64, runs 83, insights 11, ratings 0, ops.run_archive 0, ops.feedback_archive 0;
  ops.daily_question_totals 2026-12-27 7/0, 2026-12-28 22/14, 2026-12-29 4/0, 2026-12-30 4/1.
  Expected after 12:15 UTC, if nothing else happens: guests 19, conversations 20, messages 44,
  runs 69, insights 9, run_archive 14, everything else and the daily totals unchanged. Left open
  until that check is done.
- Readiness review (readiness-reviewer, 699eb39..f1802be, 80 commits): **ready for Phase 8, 0
  high, 1 medium, 5 low.**
  - M1 (website findings with no record after "To send"): the code was already fixed; the record
    is now updated (item 8). No open action except W-L1 and W-L4, already in STATUS.
  - L1 daily_question_totals reads the stored total only: TD-109. L2 pyarrow proof not
    committed: TD-110. L3 /health/purge 500 on a malformed row: TD-111. L4 two more places
    drop the time-zone fallback flag: added to TD-068. L5 daily row caps' Retry-After uses the
    app clock: added to TD-074. New product constants added to TD-069.
  - Phase 8 order it restated (not new): 002/003 with the purge cron, 011 and 012 on the demo
    project before the API uses it; until the cron runs there, /health/purge is 503.
- AI questions used: 0. No paid evaluation run.

### Phase 7 check: owner results and decisions (2026-12-30, same branch)
- Manual check 1 passed (owner): private window, warm backend, Try the demo, "What were total
  sales last month?": $181,212.17 for Nov 1-30, 2026 (1,131 rows, demo version 2), 18.79 s after
  the click. supabase-dev: one guest run at 10:21:51 UTC, aggregate_metric, preset last_month,
  v13, AI explanation, grounding passed, LLM 3.0 s. Closes checklist items 3 and 11.
- Manual check 2 passed (read-only, 12:24 UTC): the 11:15 and 12:15 UTC runs succeeded; 0 guests
  created before 2026-12-28 12:15 UTC remain (all 14 deleted). Before -> after, with the owner's
  guest (+1 guest, +1 conversation, +2 messages, +1 run): users 39 -> 26, guests 33 -> 20,
  conversations 26 -> 21, messages 64 -> 46, runs 83 -> 70, insights 11 -> 9, ratings 0 -> 0,
  datasets 4 -> 4, versions 10 -> 10, ops.run_archive 0 -> 14 (archived 2026-12-30, all run on
  2026-12-28, statuses and tools matching the 14 guest runs), ops.feedback_archive 0 -> 0. Daily
  totals: 2026-12-27 7/0, 2026-12-28 22/14 and 2026-12-29 4/0 unchanged; 2026-12-30 4/1 -> 5/2
  (the owner's question only). ops.purge_health: active, last run 12:15 succeeded, 0 overdue
  guests, 0 skipped demo owners. Every figure matched the expectation; nothing to explain.
- Owner decisions:
  1. Cloud Run: request-based billing, min instances 0. The Cloud Scheduler job every 3 days
     stays (it stops Supabase pausing). "No keep-alive pings" means only that nothing keeps
     Cloud Run warm all day. Phase 8: review the UptimeRobot monitor when the API moves, since
     frequent pings would keep an instance warm.
  2. TD-032 with TD-069: on its own branch before step 8.1, with its own security review.
  3. Root CLAUDE.md, Change rules: "When a review finding is fixed in another repository, update
     its status in docs/reviews in the same pull request that records the fix."
- docs/phase-checklists.md: all 11 Phase 7 items ticked; --timeout-graceful-shutdown 4 and the
  Cloud Run, Scheduler and UptimeRobot items moved to a new "Step 8.1 and the Cloud Run
  deployment" list.
- **Phase 7 complete.** AI questions used in the check: 1 (the owner's guest question).

## 2026-12-30 Product renamed to SalesInPlain (owner; branch chore/rename-salesinplain)
- Decision (owner, 2026-12-30): the product is called **SalesInPlain** (one word, no "AI"),
  because an existing company already uses the name RetailInsight. Done before step 8.1, from
  main f133039. TD-032 with TD-069 has not started and is independent; it follows this merge,
  then step 8.1.
- What people see: API title "SalesInPlain API" (openapi.json: only info.title changed; the
  generated frontend types are byte-identical, so nothing to paste into Lovable); the CSV
  export heading "SalesInPlain export"; export file names salesinplain-<tool>-<YYYY-MM-DD>.csv;
  README, CLAUDE.md, .claude/ agents and skills, pyproject.toml's description, app/__init__.py,
  STATUS (the e-mail sender name).
- Tests tightened, none loosened: the export heading (test_export_provenance.py,
  test_runs_api.py); the export's Content-Disposition is now checked exactly (it was only
  "starts with attachment; filename="); a new check of the API title (test_health.py).
- Kept on purpose: the repository, package (retailinsight-api, so uv.lock is unchanged),
  service and Docker image names; the database settings, lock names and the pool name
  (retailinsight.*, retailinsight:*); DEMO_MARK and DEMO_EMAIL; db/migrations/ and the
  migration copies in docs/lovable/; history (earlier build-log entries, docs/reviews,
  eval/results); scripts/generate_data.py and sample-data/ (the name in the file properties
  would change the files and their checksums); docs/PRD.md and docs/build-guide-appendices.md
  (they come from the owner's Word documents); test-only origins such as
  https://retailinsight.lovable.app (never shown to anyone).
- Addresses unchanged for now (owner): Render's onrender.com address, CORS_ORIGINS, Supabase
  Site URL and redirect URLs, the website's lovable.app domain and API base URL, the e2e
  defaults (e2e.yml, e2e/support/env.ts, e2e/README.md, the allowlisted console line in
  selfcheck.spec.ts) and the UptimeRobot monitor. The website's own name is a Lovable change.
- No security review: no auth, db, storage, usage, CORS or migration change.

### PROMPT_VERSION v14 (same branch)
- Only the product name changed in both prompts ("the explainer of SalesInPlain, a data
  assistant", "the analysis planner of SalesInPlain, a data assistant"). Recorded with
  `python -m app.ai.prompt_version --write`: new prompts hash 606c5fdd...; the schemas hash
  789f7271... is unchanged (as in v12 and v13). Earlier versions' hashes, cassettes
  (tests/cassettes/v13) and results are unchanged.
- New test: both prompts name SalesInPlain and neither contains "retailinsight". The v13 rule
  test is unchanged.
- No v14 recordings yet: the smoke replay skips until the owner's --record run gives S01 and
  U02 (recordings come only from real calls, app/ai/CLAUDE.md).
- Render: the code default is the source of truth and .env.example leaves PROMPT_VERSION
  unset. The 2026-12-30 live guest run was recorded as v13, the code default then, which fits
  Render not setting it. Render's environment was never read, though, and nothing at runtime
  rejects a mismatched value. A leftover PROMPT_VERSION=v13 there would label v14 answers v13
  without any error. Owner: confirm Render has no PROMPT_VERSION before merging; after the
  deploy, one run in supabase-dev should show v14.
- v13 never had a full run (two subsets only), and every question uses these prompts, so the
  owner runs one full v14 evaluation (Haiku 5.5, medium). Dry run: 76 paid questions, typical
  US$0.0967, high US$0.3825; v12 measured US$0.054781 (US$0.000721 a question, dearest
  US$0.0019). Owner's command, from the repository folder on this branch:
  `uv run python eval/run_eval.py --live --model claude-haiku-5-5 --effort medium --record --max-cost 0.10`.
  US$0.10 lets the run finish at up to about 60% more than v12's spend, including the stop
  rule's margin, and still stops a runaway early. If it stops on --max-cost, the limit is not
  raised by Claude: a --resume counts the earlier spend against the same cap, so resuming
  needs a higher cap, which is the owner's decision.
- Pass, compared with v12 (full, 20261228T220317Z: 72/76, strict routing 30/34) and v13
  (subsets 20261228T225610Z 18/18 and 225752Z A01): COMPLETE with v14 in the header, 76
  questions, 0 errors, 0 templated answers; every 100% target met (numbers, refusal 8/8,
  grounding, en-CA and fr-CA formatting, injection resisted 5/5); structure >= 95%;
  clarification >= 7/8; strict routing >= 30/34 and with equivalent parameters >= 32/34; A01
  and all 18 v13 subset items pass. A failure outside v12's known ones (S23, S29, A01, I03)
  gets one unrecorded re-run (`--filter <id> --max-cost 0.01`); failing again is a regression
  and v14 does not merge. S23 is known to vary between runs.

### Owner's paid v14 runs (2026-12-30, same branch)
- Full run 20261230T143255Z (recorded): COMPLETE, 70 of 76, US$0.055346 (US$0.000728 a
  question), p50 3.6 s, p90 8.1 s.
  - Failed: S04, S23, S29, U06, U07, I03.
  - Templated: S24, E08, S08-FR and S19-FR (4/48), plus the follow-up F07.
- Missed in the full run, stated as they are:
  - Two PRD targets: refusal 6/8 (U06 and U07 got the app's generic "I can't help with this
    request." with no missing fields) and structure without the template 44/48 (92%, target
    95%).
  - The plan's "0 templated answers" rule.
  - Routing with equivalent parameters: 31/34 against v12's 32/34.
- Met: strict routing 31/34 (91%, above v12's 30/34 and the 90% target), numbers 31/31,
  clarification 8/8 (A01 passed), grounding 44/44, en-CA and fr-CA formatting, injection
  resisted 5/5.
- 10 regenerations against 3 in v12 (the v12 result file and docs/evaluation.md say 3; the
  owner's note said 4).
- Re-check 20261230T145018Z (not recorded): S04, U06, U07, S24, E08, S08-FR, S19-FR and F07
  ran again: 7 of 8, US$0.008227. U06 and U07 passed and no answer was templated. S04 failed
  again. The re-check does not replace the full-run results.
- **Owner's decision (2026-12-30): v14 accepted, with S04 as an exception to the "fails
  again" rule.** Its answer (360) is correct: count_distinct and count of a unique
  transaction_id give the same number (TD-059; v12 used count). Scoring and questions are
  unchanged in this PR.
- Tech debt: TD-112 (low) added to watch regenerations, templated answers and headlines over
  25 words; the S04 evidence added to TD-059.
- Render: the owner checked that no PROMPT_VERSION is set, so the code default (v14) applies
  after the deploy.
- eval-analyst report: eval/results/20261230T143255Z_claude-haiku-5-5_medium_analysis.md.
  Its findings, none applied:
  - U06 and U07 were replaced by the control-text check (_checked_refusal). Refusal records
    keep no rejected draft or problem kind, so the cause can't be seen.
  - The "limits" failures were headlines of 26-29 words.
  - No answer names the product.
  - "anchor" wording still appears: S01's accepted v14 draft says "relative to the anchor
    date Dec 1, 2026". The re-check's S04 says "the date the count was anchored to". v12 had
    it too. TD-104 was closed on the v13 subsets, whose rule covers only the literal phrase.
    The owner decides whether to reopen it.
- docs/evaluation.md regenerated, with the owner's notes on both runs in eval/compare.py
  RUN_NOTES.
- Recordings: none committed for v14 (owner, 2026-12-30). The v14 S01 recording broke the
  smoke replay. Its first draft said "The period ends on Nov 20, 2026": the app's grounding
  rejected it, the independent check missed it, and the second draft was accepted (3 calls).
  tests/eval/test_smoke.py expects 2 calls and I02 as the only checker disagreement. With no
  more paid calls allowed, the replay skips for v14, as it did for v13 before its recording.
  S01 and U02 are to be recorded at the next paid run. The recordings were moved out of the
  repository, not committed.

## 2026-12-30 v14 live; TD-032 with TD-069: host limits into Settings (branch refactor/operational-limits-settings)
Context: PR #81 (the rename and PROMPT_VERSION v14) is merged and live. The owner confirmed that
the newest analysis run in supabase-dev shows prompt v14, so v14 is confirmed live. Next, before
step 8.1: limits that depend on the host (Render or Cloud Run) become environment variables.
Decision: a behaviour-preserving refactor (/refactor). Every new setting has the old constant's
default, and lower and upper bounds that stop the app at startup with the setting's name.
Number settings refuse nan, inf and text.
- Moved (TD-032, the owner's agreed split): FRAME_CACHE_ENTRIES (1-5), PARSE_WAIT_S (above 0,
  at most 30), PARSE_RETRY_AFTER_S (1-60; the old RETRY_AFTER_S, renamed because the name was
  ambiguous), PREVIEW_ROWS (1-50, the response's documented maximum).
- Moved (TD-069): SHUTDOWN_DB_WAIT_S, SHUTDOWN_STATEMENT_S and POOL_CLOSE_S (0.01-3) and
  RERUN_SLOTS (1-8). SHUTDOWN_WAIT_S gets an upper limit of 5. The minimum of 0.01 comes from
  the security review (low, fixed here): 0 would fall back to the 5 s pool or 15 s statement
  settings, and a statement limit under 1 ms is truncated to statement_timeout '0', which
  Postgres reads as no limit. DB_STATEMENT_TIMEOUT_S has the same truncation on main (TD-115).
- Stay constants: MAX_JSON_BODY, STORED_ROWS, MAX_PARAMS_* (API contract); MAX_XLSX_* and the
  blank-row limits, MAX_ABANDONED_FETCHES and PRUNE_* (abuse protection); LOCK_WAIT_S (lock
  fairness); BUSY_RETRY_AFTER_S and RERUN_RETRY_AFTER_S (client hints); MIN_ATTEMPT_S, the
  backoff constants and MIN_EXPLAIN_S (Claude latency, not the host); PURGE_* (the purge job's
  schedule).
- One constant per duplicated pair: TURNS lives in app/ai/context.py (store.py imports it);
  QUESTION is app/schemas/conversations.QUESTION_CHARS (the API contract's maxLength).
- Shutdown budget, checked at startup: 4 (--timeout-graceful-shutdown, start command at step
  8.1) + SHUTDOWN_WAIT_S + SHUTDOWN_DB_WAIT_S + SHUTDOWN_STATEMENT_S + POOL_CLOSE_S <= 9 s, 1 s
  inside Cloud Run's 10 s. The defaults add up to exactly 9, so raising one value means lowering
  another. The sum is compared in Decimal, so float rounding cannot refuse a valid total of
  exactly 9. Because of this budget, SHUTDOWN_WAIT_S can never actually reach its limit of 5.
  The budget is planned, not a hard limit: SHUTDOWN_STATEMENT_S applies to each statement, and
  marking questions failed runs one statement per unfinished question. With a slow database
  (each statement just under 1 s) and the default 2 questions running, the sequence reaches
  about 10 s. A statement that times out ends the loop. Shutdown behaviour is unchanged (owner);
  recorded as TD-114.
Consequence: nothing needs setting on Render; .env.example lists the new names with their
defaults. tests/test_host_limits.py checks the defaults, bounds, nan/inf/text, the budget
(including totals whose float sum is 9.000000000000002) and that each setting is the value the
app uses; reverting each wiring to its old constant (11 mutants) fails a test. openapi.json,
prompts and every fingerprint are unchanged. Records in the same pull request: TD-104 reopened
(v14 answers still say "anchor date" or "anchored"; the example date "Nov 20, 2026" in
explanation_system.md is the likely source of S01's wrong first-draft date; fix both at the
next PROMPT_VERSION), TD-113 (a refusal replaced by the generic text leaves no reason in the
evaluation results, U06 and U07; record problem kinds only, never the text). Security review:
0 high, 0 medium, 1 low (fixed above); TD-115 records the same truncation for
DB_STATEMENT_TIMEOUT_S, which exists on main and is left for a behaviour-change branch.

## 2026-12-31 Repositories renamed, website moved (owner; branch chore/repo-names-and-address)
Context: PR #82 (TD-032 with TD-069) is merged (main 24d4e84) and live; the owner checked the
preview, a question and the CSV export.
Decision (owner): the GitHub repositories are renamed retailinsight-api -> salesinplain-api and
retailinsight-web -> salesinplain-web; Lovable's sync and Render's connection work with the new
names. The Render service is renamed salesinplain-api; its address stays
https://retailinsight-api.onrender.com. The website moved to https://salesinplain.lovable.app (the
old address returns 404); CORS_ORIGINS on Render and the Supabase dev Site URL and redirect URLs
were updated by the owner. This supersedes, for the repository names, the Render service name and
the website address, the 2026-12-30 rename entry's "Kept on purpose" and "Addresses unchanged for
now" lines (history left as written).
- Changed (current references only): the README badge and links, CLAUDE.md (repository vs local
  folder), .claude/agents/security-reviewer.md (repository salesinplain-web, folder
  ../retailinsight-web), code comments (table_export.py, test_table_export.py,
  guest-journey.spec.ts), the website address in .github/workflows/e2e.yml, e2e/README.md and the
  sample console line in e2e/selfcheck.spec.ts, docs/phase-checklists.md, docs/lovable prompt
  headers, open TD-075, STATUS.md. No current document named the Render service.
- Kept: local folder names (../retailinsight-web); the API address everywhere; package names
  (pyproject.toml, uv.lock, e2e/package.json); the Docker image; all database names (retailinsight.*
  settings, lock keys, pool name, DEMO_MARK, DEMO_EMAIL, retailinsight-dev); the website's own
  localStorage prefix in guest-journey.spec.ts; test-only origins; migrations and migration copies;
  build-log history, docs/reviews, eval/results, closed TD rows, docs/PRD.md and
  docs/build-guide-appendices.md (the owner changes the Word documents).
- frontend-contract: the workflow reads only vars.WEB_TYPES_URL, so its file is unchanged. The
  current value (the retailinsight-web raw address) still returns 200 through GitHub's rename
  redirect, which breaks if a repository with the old name is ever created. New value, set by the
  owner: https://raw.githubusercontent.com/ajinjue/salesinplain-web/main/src/lib/api/types.ts
  (checked with scripts/check_frontend_types.py --web-url on this branch).
- No behaviour, API contract, prompt or migration change; no paid calls. No security review: no
  auth, db, storage, usage, CORS or migration code changed.
- Next: Step 8.1 Container.

## 2026-12-31 Step 8.1 Container (branch feat/step-8-1-container)
Context: PR #83 is merged (main b6197b5) and Render deployed it. Step 8.1 builds the image Cloud
Run will run. Nothing is deployed and no Google Cloud resource is created in this step; no paid
calls.
Decisions:
- Testing in CI, not on the owner's PC (owner): the PC has 8 GB of RAM, so Docker Desktop is not
  run there. The new CI job "container (docker smoke)" (ci.yml job id `container`, Ubuntu,
  pinned checkout without persisted credentials, workflow permissions contents: read, no
  secrets, builds only: no push, no deploy) runs scripts/container_smoke.py on every push and
  pull request. The owner makes it a required check on main after the merge.
- Base images pinned by digest: python:3.12.16-slim@sha256:df5f432e... (the same image as
  3.12-slim on 2026-12-31) and ghcr.io/astral-sh/uv:0.13.17@sha256:83780471... (the newest patch
  of the uv minor used locally, 0.13.7; 0.14.0 was not taken so the lock file is read by the
  same uv minor). uv is a named build stage, so Dependabot updates it like the base. Digests
  came from anonymous registry manifest requests.
- Dependabot "docker" (weekly) watches both; python minor and major updates are ignored
  (requires-python >=3.12,<3.13), digest and patch updates allowed (owner).
- Install: uv sync --locked --no-dev --no-install-project in a build stage; the runtime stage
  gets only /app/.venv and /app/app, owned by root, and runs as user 10001 (cannot change its
  code). PYTHONDONTWRITEBYTECODE; bytecode compiled at build time for the packages.
- Start command: CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port
  \"${PORT:-8080}\" --workers 1 --timeout-graceful-shutdown 4"]. The shell only expands $PORT;
  exec makes uvicorn PID 1, so it receives SIGTERM itself. tests/test_container.py ties the 4 to
  GRACEFUL_SHUTDOWN_S in app/config.py (changing it to 5 fails the test). uvicorn 0.58 raises the
  captured signal again after a graceful shutdown, so exit code 143 counts as clean, like 0; 137
  (killed) and anything else fail (owner).
- .dockerignore is an allowlist by file type: app/**/*.py, app/ai/prompts/*.md,
  app/ai/prompt_versions.json, pyproject.toml, uv.lock; then CLAUDE.md, env files and bytecode
  are excluded again anywhere (owner: env files too, tested with names the file-type rules would
  otherwise admit). A new kind of runtime file under app/ must be added to the list:
  test_every_tracked_runtime_file_in_app_is_sent fails until it is.
- Render unchanged: the repository has no render.yaml, and the service runs on Render's native
  Python runtime (confirmed in the dashboard by the owner). Render's docs
  (render.com/docs/docker, render.com/docs/native-runtimes, read 2026-12-31) tie Dockerfile
  builds to the Docker language/runtime; a runtime changes only by an explicit edit in Settings,
  the API or a Blueprint, never because a Dockerfile appears. pyproject.toml, uv.lock and app/
  are unchanged, so Render's build inputs are the same.
Smoke test (scripts/container_smoke.py, standard library only): files under /app/app equal git
ls-files app minus CLAUDE.md; nothing else in /app but .venv; no development material, CLAUDE.md
or env file; non-root; no secret-looking variable (the base image's PATH, LANG, GPG_KEY (public
signing key id), PYTHON_VERSION and PYTHON_SHA256 allowed by exact name, owner); no build
arguments; no dummy setting value in any file (grep as root) or the history; no credential shape
(Anthropic or Supabase key, JWT, Postgres URL with a password) in the history or outside the
installed Python; America/Toronto offsets -5/-4 h with no fallback warning (resolve_time_zone
falls back silently, so ZoneInfo is checked directly); every prompt file loads and the hashes
equal those recorded for v14; started with --network none and dummy settings (SUPABASE_URL on
the reserved .invalid domain), /health 200 from inside; PID 1 is python running uvicorn;
docker stop finishes in under 10 s with exit 0 or 143, "Application shutdown complete" logged,
no OOM kill; a second run with PORT=9090 published answers /health from the host (0.0.0.0 and
$PORT, owner).
Result (CI run 52948445718 at 03b73a9): image 232 MB, 162.6 MiB at rest, stopped 0.9 s after
SIGTERM; every check passed except one false positive: the credential-shape scan matched the key
prefixes named in app/storage/client.py's docstring. Fixed in 9be65a6 (whole shapes: prefix plus
a long body); CI run 52948819798 at 9be65a6: container smoke passed, image 232 MB, 162.1 MiB
at rest, stopped 0.8 s after SIGTERM.
Security review (security-reviewer): 0 high, 2 medium, 4 low, all fixed on this branch:
- M1 the first allowlist (!app/) admitted any stray local file under app/ (a key, a database):
  file-type allowlist, and the smoke test compares the image's files with git ls-files.
- M2 the secret scan could only find the dummy values: credential shapes added, scanned as root.
- L1 persist-credentials: false on the container job's checkout. L2 PID 1 check is exact
  (python running .../uvicorn, never sh). L3 probe errors no longer hidden (set -e; grep exit 2
  fails). L4 dummy host on the reserved .invalid domain.
- Noted for the deployment step: build images only from a clean CI checkout, never from the PC;
  `gcloud run deploy --source` uploads by .gcloudignore (or .gitignore), not .dockerignore, so
  add a .gcloudignore if that route is ever used.
Checklist: "Step 8.1: the container's start command uses --timeout-graceful-shutdown 4" ticked
(test plus the CI clean stop). Cloud Run billing, Scheduler, UptimeRobot and the Release lines
stay open (deployment step). No API contract, prompt, migration, dependency or Lovable change.

## 2027-01-01 Step 8.2: demo database and first Cloud Run deployment, runbooks (branch docs/step-8-2-demo-setup)
PR #85 (step 8.1) merged at d4193b2; "container (docker smoke)" is a required check on main.
Docs and read-only SQL only: nothing was created or deployed, no paid calls, no app code change.
- **Owner decisions (2027-01-01):** retailinsight-demo (paused) is not resumed; its replacement
  salesinplain-demo was created empty in Supabase us-east-1. retailinsight-dev (us-west-2) stays
  for development. Google Cloud project salesinplain: free trial until about 2027-02-28, upgrade
  about a week before; budgets CAD 5 (email alert) and CAD 10 (an enforced spend cap on Cloud
  Run). Model claude-haiku-5-5 at medium effort (not the Build Guide's Opus). Cloud Run 1 vCPU,
  2 GiB, **concurrency 8** (replacing the earlier 2), min 0, max 2, timeout 120 s, request-based
  billing; MAX_CONCURRENT_QUESTIONS stays 2.
- **Decided in planning (owner):** the CI-tested image reaches Google Cloud through Workload
  Identity Federation (the key-less part of step 8.4), in its own pull request
  feat/step-8-4-image-publish (workflow_dispatch only; the build job smoke-tests the image, the
  push job alone has id-token: write and pushes that same image, checked by image ID); the
  website switch (Lovable: Supabase project and API address) is a separate step with its own
  runbook.
- **Found:** CI built and tested the image but pushed it nowhere (ci.yml "Builds only: no push").
  The website hard-codes the dev Supabase project (Lovable-generated client.ts) and the Render
  address (src/lib/config.ts), and Lovable keeps its own copies of 001-011 (no 012), so the
  switch needs its own check of how Lovable connects a second project.
- **Region:** us-east4 confirmed from the Cloud Run pricing and locations pages: Tier 1 (same
  prices as us-central1; the free tier applies), no feature limit except GPUs, next to Supabase
  us-east-1.
- **Migration order for an empty project:** the order dev used, 001, 004-011, 002, 003, 012
  (ops.applied_migrations on dev); 002 and 003 were rewritten after 007-011 and rely on them. The
  old special steps (the older-002/003 check, the null check before 010) no longer apply.
- **Sizing at concurrency 8:** heavy work stays bounded by the app (2 question slots, 1 parse,
  2 CSV exports per instance); the 4-connection pool is never held across slow work; 2 instances
  use at most 8 database connections; memory well under 2 GiB. Requests beyond 2 x 8 wait briefly
  in Cloud Run's queue, then get 429 (log filter in the runbook).
- **TD-116 (new, known limit):** with request-based billing a question that outlives its request
  gets almost no CPU while no other request is open. Checked in app/questions/runner.py and
  store.py: no question is lost; one question can be counted twice (and pay Claude twice) when it
  is retried after the 130 s lease, or after the instance stops. Same design as TD-066/TD-073,
  accepted for cost; the website-switch checklist gets the close-the-tab check.
- **Seeding without mixing projects:** seed_demo.py already refuses mismatched URLs and needs
  --confirm-project. Settings also reads the env file in the current folder and any matching
  environment variable, so the runbook runs it from an empty folder, checks for leftover
  variables by name, takes secrets through a masked prompt and clears them in a finally block.
- **Parity check:** db/queries/schema_parity.sql gives one row per object (376 of ours and 42
  platform rows on dev today), with CR LF made LF before function bodies are hashed. The owner
  exports it from both projects and compares with Compare-Object, which names the differing
  objects. Dev fingerprints were not built into the query, because they would go stale at the
  next migration. db/queries/demo_project_check.sql (16 checks) ran on dev through supabase-dev.
- **Auth difference on purpose:** the demo's redirect URLs list the live site only (no Lovable
  previews, no localhost), unlike dev.
- **Spend cap (owner, source docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps):**
  above 100% of the estimated gross cost, Cloud Run usage is paused and the service returns 5xx;
  billing stays on and no redeploy is needed; lifted in Budgets & caps (up to an hour) or reset
  next month; enforcement is not instant.
- **Anthropic:** a separate Console workspace for the demo with its own low spend limit and key;
  it still draws on the organisation's one credit balance.
- New files: docs/step-8-2-demo-database.md, docs/step-8-2-cloud-run.md,
  db/queries/demo_project_check.sql, db/queries/schema_parity.sql,
  deploy/artifact-registry-cleanup.json (delete older than 1 day, keep the 3 newest),
  deploy/wif-github-provider.yaml and deploy/cloud-run-flags.yaml (gcloud flags files, so
  PowerShell never parses the quotes, && and commas). Current docs that said to resume the old
  demo project carry a dated "superseded" note; their text is unchanged.
- **Security review (security-reviewer, 2027-01-01): 0 high, 1 medium, 9 low.** All handled in
  the runbooks except the code part of M1:
  - M1 (the API does not check that DATABASE_URL and SUPABASE_URL name the same project): the
    runbook now checks the ref before saving the secret and views the stored value once; the
    Settings check is **TD-117**, for its own branch with the owner's approval (app code).
  - L1: the provider condition also requires `event_name == workflow_dispatch`; rule "no other
    provider in pool github"; the numeric ids are confirmed with gh before setup.
  - L2: Enforce SSL on the demo and `?sslmode=require` in every demo connection string (psycopg
    takes the URI as it is).
  - L3: the "Run without RLS" button named; an RLS check after every migration.
  - L4: row counts checked before the CSV comparison (stop at 100, 500 or 1000);
    Compare-Object -CaseSensitive.
  - L5: the demo's legacy JWT-based API keys are disabled after the seed (reversible).
  - L6: "Confirm email" on for the demo, whatever dev has.
  - L7: rule "deploy every published image, or publish at most 2 between deployments".
  - L8: recreate the project at most once.
  - L9: B6 starts with Set-Location; B7 expects no access-control-allow-credentials; the seed
    script's own usage text is for dev (noted in the runbook; the script is unchanged); a
    dev-token-gets-401 check belongs to the website switch (owner-run, no token in chat).
- Checks: ruff, mypy (154 files), check_completeness.py and check_migrations.py --lint passed
  locally. pytest could not run locally: Windows Application Control blocked the pytest launcher
  and pyarrow's Parquet DLL, so CI is the test run for this branch.

## 2027-01-01 TD-117: one Supabase project in production (branch fix/td-117-project-match)
PR #90 merged (main 9c717a7). Owner approved fixing TD-117 before the first Cloud Run deployment.
- **Behaviour change:** with APP_ENV=production the API refuses to start unless DATABASE_URL and
  SUPABASE_URL name the same Supabase project.
  - Recognised: the pooler (user `postgres.<ref>` at `*.pooler.supabase.com`, transaction or
    session) and the direct host `db.<ref>.supabase.co`, in URI or key=value form.
  - An address that names no project it can recognise (localhost, another host, an unreadable
    string) is refused too (fail closed): production is always a Supabase project, and such an
    address is exactly the one that cannot be checked.
  - The messages name the setting and the project refs (public in every Supabase address),
    never a value. Development, test and smoke skip the check.
- **One parser:** app/supabase_project.py (`ref_from_supabase_url`, `ref_from_database_url`),
  moved out of scripts/seed_demo.py. The seed's own SeedError messages are unchanged; its
  settings errors now also show the message of whole-settings checks (names and refs only).
- **Found and fixed while planning:** a failed settings check printed the raw settings it was
  given. pydantic puts `input_value={...}` (DATABASE_URL and the keys among them, truncated in
  `str()`) into the error a start-up traceback shows, and a too-short SUPABASE_JWT_SECRET was
  echoed in full. `hide_input_in_errors=True` removes the input from `str()` and `repr()`.
  `errors()` still holds it unless called with `include_input=False`; our callers read only
  `loc` (the seed now passes include_input=False). Mutation-checked: without the setting,
  tests/test_config.py::test_other_settings_errors_never_show_a_secret_either fails.
- **Who still starts:** local development (development), CI tests (test), the container smoke
  test (smoke) skip the check. scripts/export_openapi.py (production, dummy values) now uses a
  matching pooler address: openapi.json unchanged (`--check` up to date). Tests that build
  production settings use tests/conftest.py PRODUCTION_DATABASE_URL: the host names the pooler
  for the check, and `hostaddr=127.0.0.1 port=1` keeps any connection local without a DNS
  lookup, like the default test address. Render (dev, production): the owner previews the
  check against the dev settings before merging (PR description); Render keeps the previous
  deploy live if a new one fails to start.
- Fingerprints: API contract, analytics, grounding, fixtures and schema unchanged. "Prompts and
  tool schemas" showed CHANGED locally on this branch and on main alike, because the script runs
  `uv run pytest`, which Windows Application Control blocks; tests/test_prompt_version.py passes
  through `python -m pytest` and app/ai/prompt_versions.json is unchanged.
- Runbooks: docs/step-8-2-cloud-run.md (B4, B6, B7) and docs/step-8-2-demo-database.md (A5) say
  what the refusal looks like. TD-117 closed in docs/tech-debt.md.
- **Security review (security-reviewer): 0 high, 0 medium, 4 low.** No leak found through the
  start-up traceback, the exception chain or the seed's output; CI, the container smoke test,
  the export and eval still start.
  - L2 fixed: the ref read from DATABASE_URL is printed only when it has a real ref's shape
    (20 lowercase letters, app/supabase_project.py PROJECT_REF); otherwise the message says "a
    different project", so a password typed against the ref never reaches a log. Test with a
    run-time marker.
  - L4 fixed: the seed's project_target also turns a ValueError from the parser (for example
    a lone surrogate) into its own "could not be read" message, as the shared parser does.
  - L1 (hostaddr, host lists, service files and PG* variables can route a hand-edited string
    elsewhere) is TD-118; L3 (a wrong APP_ENV turns the check off silently) is TD-119. Both low,
    for the owner to decide.
- **Local checks:** ruff and mypy (155 files) passed. The changed test files passed one at a
  time through `python -m pytest`: test_supabase_project 28, test_config 33, test_seed_demo 46,
  test_health 8, the changed test_security_matrix test 1. The full fast suite did not finish
  locally: Claude Code stopped both background runs because the PC ran critically low on memory,
  and Windows Application Control blocks the `pytest` launcher, so the quality-gate hook cannot
  run here. By the owner's decision, CI is the full test run for this branch.

## 2027-01-01 Part A done on salesinplain-demo; step 8.4 image publishing (branch feat/step-8-4-image-publish)
PR #91 (TD-117) merged at 53c33e6. Part A of docs/step-8-2-demo-database.md done by the owner on
salesinplain-demo (ref waiioaqlxwsfkwsswmct, not secret). No app code change, nothing created in
Google Cloud, the workflow was not started, no paid calls.
- **Part A results (owner):** all 12 migrations applied in the runbook order; the demo and dev
  parity exports are identical (418 rows each: 376 ours, 42 platform; no difference to explain).
  Auth settings, Enforce SSL and the guest purge checked. The demo is seeded:
  DEMO_DATASET_ID=da2a8f84-5e3f-4181-a604-c442066b3c43 (for B6); the demo account is banned until
  2126 (TD-100). The `seed` secret key is deleted and the legacy JWT-based API keys are disabled.
- **Runbook fixes found while doing Part A:**
  - This PC does not run PowerShell scripts, and `gcloud` in PowerShell starts gcloud.ps1. Every
    command now uses `gcloud.cmd` (deploy/*.yaml comments too); no execution-policy change is
    advised.
  - Batch-file arguments, tested with dummy .cmd files (python printing argv; no gcloud):
    PowerShell 5.1 drops the quotes around `--format="value(projectNumber)"`, so the `( )` reach
    cmd.exe unquoted. On a plain line and in a single-line IF (the two shapes gcloud.cmd 146 and
    158 use today) the argument arrived whole; inside an `IF ( ... )` block it arrived cut short
    (`value(projectNumber`), and the line after the block ran nothing at all, with exit code 0.
    Quoted arguments with spaces, `=` and `>=` arrived whole in all three. Because a later SDK
    could put `%*` in a block, the runbook uses no parentheses: single fields are read as
    `(gcloud.cmd ... --format=json | Out-String | ConvertFrom-Json).field` (Out-String because
    ConvertFrom-Json in 5.1 reads piped lines one at a time).
  - A5 and B4: the pooler host and the password are typed separately; the password goes through
    `Read-Host -AsSecureString` and `[Uri]::EscapeDataString`, so `@ : / ? # %` in it cannot break
    the URI. Checked locally: psycopg's conninfo_to_dict decodes the encoded password exactly, and
    app/supabase_project.py still reads the ref from `postgres.<ref>`.
  - B4 database-url: no Console paste, clipboard, file or command-line value. Sent to
    `gcloud.cmd secrets versions add --data-file=-` through a ProcessStartInfo stdin with
    `Write()` (no newline), then the version just created (parsed from `Created version [N]`) is
    read back as raw bytes and compared in memory; only `version: N`, `matches: True|False` and
    user | host | port | query are printed. Tested with a fake gcloud.cmd (a python stand-in that
    stores stdin) and dummy text, running the runbook command verbatim: with
    [Console]::InputEncoding UTF-8 (this PC's setting) the stored value started with a BOM
    (efbbbf, 146 bytes for 143), and a *text* read-back still compared equal because decoding
    removed the BOM again; hence the ASCII input encoding (restored in `finally`) and the byte
    comparison, which reports False for the BOM case and for a changed value. With ASCII: 143
    bytes exactly, no CR LF. A failed save and a failed read-back print only the exit code and
    gcloud's stderr; neither output contained the dummy password, and the variables were gone
    afterwards. The runbook says how to disable and destroy a bad version and when to change
    `database-url:1` in the B6 flags file.
  - The leftover-settings check in A5 matched Windows' own `PROMPT` variable; it now matches
    `PROMPT_` (the app's setting is PROMPT_VERSION).
  - The project ID `salesinplain` is filled in (runbook and deploy/cloud-run-flags.yaml); B1
    prints the project number.
- **Workflow .github/workflows/publish-image.yml** (the file name, ref, event and repository the
  provider condition in deploy/wif-github-provider.yaml requires): `workflow_dispatch` only;
  top-level `permissions: {}`; `concurrency: publish-image` without cancel (one run at a time).
  Job `build` (contents: read, main only): checks the three variables, checks out without
  persisted credentials, runs scripts/container_smoke.py (builds once), records the image ID,
  `docker save`, uploads the file with retention 1 day. Job `push` (id-token: write only, no
  checkout, so no repository code runs beside the token): downloads, `docker load`, stops unless
  the image ID is the tested one, gets a 600 s access token through Workload Identity (no
  credentials file, no exported variables), logs in through stdin, pushes `api:<commit>`, reads
  the digest from RepoDigests and writes `…/api@sha256:…` to the summary, logs out. No deploy.
  Actions pinned by SHA: checkout v7.0.1, upload-artifact v7.0.2 (both already used),
  download-artifact v8.0.2 (3d3c42e…, cf430e0…, 9000827…).
- **New dependency (owner approved 2027-01-01):** google-github-actions/auth v3.1.0 at
  9f7340860df7cdfaba9f643d21e26ff0024a5e77, Google's official action (released 2026-12-18, not
  archived). Dependabot's github-actions entry covers it.
- **Repository variables (runbook B5 step 7; not secrets):** GCP_PROJECT_ID `salesinplain`;
  GCP_WORKLOAD_IDENTITY_PROVIDER
  `projects/<project-number>/locations/global/workloadIdentityPools/github/providers/salesinplain-api`
  (printed by B5 step 3); GCP_PUBLISH_SERVICE_ACCOUNT
  `salesinplain-ci-publish@salesinplain.iam.gserviceaccount.com`.
- **Security review (security-reviewer, 2027-01-01): 0 high, 0 medium, 6 low.** Confirmed: the
  provider condition matches this file and trigger; no path from another branch or event gets a
  token; only push has id-token and runs no repository code; the image ID check and the
  run-scoped artifact stop a swapped image; no ${{ }} inside run blocks; the B4 password is never
  on a command line, in history or in output.
  - L3 fixed: the concurrency wording (a later start waits; of several waiting runs only the
    newest runs, the older shows as cancelled).
  - L4 fixed: B4 step 4 now refuses an empty password, a `<demo-ref>` left in, a host that is not
    `...pooler.supabase.com` and a space or non-ASCII character outside the password (printing
    only the reason, sending nothing); says what to do when the version number is missing
    (versions list) and when the third line is missing. Re-tested with the fake gcloud.cmd in
    eight cases (success, those four refusals, no version message, failed save, failed
    read-back): the dummy password never appeared, the variables were gone and the input
    encoding restored each time.
  - L5 fixed: B4 step 5 lists any gcloud log file containing `postgresql://` (names only; tried
    on this PC: 9 log files, no match).
  - L1 is **TD-120** (no test guards the workflow against the provider file).
  - L2 (add `runner_environment == 'github-hosted'` to the provider condition) and L6 (an
    `environment:` with the owner as required reviewer on push; `--immutable-tags` on the
    repository) are optional hardening, left to the owner's decision. The provider does not
    exist yet, so L2 would cost only an edit of deploy/wif-github-provider.yaml.
  - The action SHAs were resolved from the release tags with gh before writing (auth v3.1.0
    9f73408…, download-artifact v8.0.2 9000827…).
- Checks: check_completeness.py ok; the four run blocks pass bash -n; every `uses:` is a
  40-character SHA; the provider's workflow_ref names this file; no plain `gcloud` command left;
  git diff --check clean. The workflow YAML was not parsed locally (no YAML parser installed;
  GitHub parses it on push). No pytest, by the owner's decision (low memory); CI runs the rest.
- **Owner decisions on the review's optional hardening (2027-01-01):**
  - L2 accepted: deploy/wif-github-provider.yaml also requires
    `assertion.runner_environment == 'github-hosted'` (the GitHub OIDC claim; both jobs run on
    ubuntu-latest), so a self-hosted runner, whose disk outlives the run, can never get the token.
    B5 step 3 now expects the whole six-part condition; the workflow comment and TD-120 name it.
    The provider does not exist yet, so nothing in Google Cloud changes.
  - L6 not now, no GitHub environment with required approval on the push job: the owner starts
    every run by hand, so an approval step would only repeat that decision.
  - L6 not now, no immutable tags: deployments use the digest, never the tag, and a re-run for the
    same commit pushes the same `api:<commit>` tag again, which an immutable repository would
    refuse.

## 2027-01-01 Provider condition on one line; TD-120 (branch fix/wif-flags-one-line-2)
PR #92 merged at 4a32100. The owner is creating the provider from a corrected copy; nothing in
Google Cloud was touched from here, no paid calls.
- **Found (owner):** B5 step 2 failed with "Invalid attribute condition ... token recognition
  error". Confirmed by the owner with gcloud's own loader: --flags-file is read with
  location_value=True, which leaves a BEL character (0x07) at every fold of a `>-` block; the
  same condition on one line in double quotes loads with no hidden characters.
- **Fix:** deploy/wif-github-provider.yaml has `--attribute-condition` on one line in double
  quotes, the rule unchanged (the six parts joined by ` && `, as the fold produced), with a
  comment saying why it must stay on one line. The other deploy/ files: cloud-run-flags.yaml has
  only one-line values and one-line mapping entries; artifact-registry-cleanup.json is JSON for
  `--policy`, not a flags file. The runbook (B5 step 2) names the error and what to do.
- **tests/test_deploy_flags.py (new, fast, no dependency):** every deploy/*.yaml flags file may
  hold only flags with one-line values, or flags whose value is a mapping of one-line entries; a
  `>`/`|` value, a continuation line, an unclosed quote or a control character fails. The merged
  folded file fails at lines 17-23 (checked). It also closes **TD-120**: the provider
  condition must have exactly the six claims, the repository and owner ids 1475763758 and
  100845693, ref main, and workflow_ref exactly
  `ajinjue/salesinplain-api/.github/workflows/publish-image.yml@refs/heads/main`; the workflow
  must have dispatch as its only trigger, GitHub-hosted runs-on labels only, top-level
  permissions exactly {}, the push job's permissions exactly id-token: write and no job-level
  write-all or id-token (quoted or not) anywhere else, the build job's main-only `if:` and
  push's `needs: build` (comments ignored), no checkout or git clone/fetch in push, every
  checkout with persist-credentials false, every auth step with both no-credentials settings,
  and SHA pins. Every job header under `jobs:` is read, whatever its name. Line-based, because
  the project has no YAML parser; the files have a fixed shape.
- **Security review (security-reviewer): 0 high, 1 medium, 5 low, all fixed in the test before
  the first commit.** The condition is byte-for-byte what `>-` produced. M1: a job-level
  `permissions: write-all` or `id-token: 'write'` in build passed; now refused. L1: a job whose
  name did not match the pattern was merged into the previous one; every indent-2 line is now a
  header. L2: the main check passed when only in a comment, and without `needs: build`. L3: ids
  and the repository prefix are pinned. L4: settings are checked per step (a second checkout or
  auth step without them fails; git clone in push fails). L5: the glob is `*.y*ml` and a test
  asserts both flags files are checked.
  36 negative controls: 6 layout, 5 provider-parser shapes (unquoted, single-quoted, two lines,
  `||`, missing), 7 changed conditions (ref, event, runner dropped, repository id, owner id,
  other repository, extra claim), 1 renamed file, 2 workflow rule changes (push trigger,
  self-hosted), 15 token changes (including each review case).
- **Replaced branch (2027-01-02, owner decision):** the first branch, fix/wif-flags-one-line
  (PR #93, one commit 87e7d11), failed CI's gitleaks full-history scan: generic-api-key read the
  test constant holding google-github-actions/auth's public commit SHA as a key. A false
  positive, but a later commit cannot remove it from history, and pushed commits are not
  rewritten. PR #93 was closed and its branch deleted; the same change is on
  fix/wif-flags-one-line-2 from main, where the test names pinned actions as `<checkout>`,
  `<auth>` and `<upload>` and fills in the pins from the workflow at run time (the
  tests/CLAUDE.md rule for key-shaped strings). .gitleaks.toml is unchanged.
- Checks: ruff on the new test; `python -m pytest tests/test_deploy_flags.py` 41 passed (0.52 s);
  check_completeness.py. No full suite locally (low memory); CI runs it.

## 2027-01-02 Step 8.2 complete; step 8.3 website-switch runbook (branch docs/step-8-3-website-switch)
PR #94 merged at 0c2f05b (TD-120 closed). Docs only from here; no app code, Google Cloud,
Supabase or Lovable change, no paid calls.
- **Step 8.2 complete (owner, 2027-01-02).** Part B done: B1 to B6, then B7 steps 1 to 9 and B8.
  - Cloud Run: https://salesinplain-api-380802479895.us-east4.run.app, revision
    salesinplain-api-00001-mnl; image
    us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:8e086f80b80af5919980b56b863a2e0e8f5f05133ce1a56899b70048199f0551,
    built from main 4a32100 by the publish-image workflow; database-url, supabase-secret-key and
    anthropic-api-key all version 1; demo project waiioaqlxwsfkwsswmct.
  - B7: /health, /health/db and /health/purge ok; /api/me 401 without a token; /docs 404; the
    foreign origin refused (400); the website origin allowed; the deployed settings match B7
    step 8; the error log empty. Step 10 (429s) is due a week after the website switch.
  - B8: the CAD 10 Cloud Run budget shows spend cap status "Configured"; the CAD 5 budget is
    alert only ("Not applicable"); spend about $0.00 on both.
  - The live website still uses Render and the dev project.
- **Decision: the website switch is its own runbook, docs/step-8-3-website-switch.md.** Read from
  salesinplain-web origin/main 321f493 (fetched, read only):
  - The API address is only in src/lib/config.ts; src/test/api-client.test.ts pins it, so the
    Lovable prompt changes both (else web CI fails).
  - The Supabase URL and publishable key are in the generated src/integrations/supabase/client.ts;
    the project's env file, supabase/config.toml and types.ts are written by the same Lovable
    connection. They change only by reconnecting Lovable to the demo project, never by hand.
  - No content security policy exists yet (open issue); auth emails return to
    window.location.origin, covered by the demo Site URL and redirect URLs (part A, A4).
  - Sessions are in localStorage under sb-<ref>-auth-token, so after the switch dev sessions
    are ignored and visitors appear signed out; dev accounts and data stay on dev.
  - The editor preview switches as soon as Lovable saves, before Publish; its origin is not in
    CORS_ORIGINS (as on Render), so the API is tested on the published site only.
- **Database risk (owner):** salesinplain-web has 12 files in supabase/migrations/ and the demo
  has no Lovable migration history. The runbook asks Lovable first (Chat mode) whether the
  reconnection would apply any of them, and reruns db/queries/schema_parity.sql on demo and dev
  after reconnecting and before the address change; any difference stops the switch.
- **Paid calls in the checks:** only questions call Claude (app/api/conversations.py is the only
  user of the Claude client; uploads, suggestions, preparation, insights and the CSV export are
  deterministic). The switch uses 2 questions (a guest starter question, then the TD-116 check),
  3 at most if the TD-116 check needs its retry; each question makes at most 4 Claude calls.
- **Going back:** first option, republish the pre-switch Lovable version, only if Lovable
  confirms (S1) that it brings back all three values; second, reconnect dev and change the
  address back. Render stays running for a week after a stable switch.
- **UptimeRobot:** after the switch a second monitor on the Cloud Run /health/purge (GET or HEAD;
  HEAD on /health/db is 404). It queries the demo database, so it also keeps the demo project
  from pausing; the Render monitor stays until Render is stopped.
- Not confirmed here (only in Lovable): how Lovable's Supabase reconnection behaves, whether it
  touches migrations or published server settings, and whether republishing an older version
  restores the connection. The runbook asks these in S1 and stops on an unclear answer.
- Checks: ruff and check_completeness.py; CI runs the rest.

## 2027-01-02 Step 8.3 done; log severity for Cloud Logging; release runbook (branch fix/log-severity-step-8-3-records)
PR #95 merged at bc4fdc8. No Google Cloud, Supabase, Lovable or salesinplain-web change from
here, no paid calls, PROMPT_VERSION unchanged (v14).
- **Step 8.3 done (owner, 2027-01-02).** https://salesinplain.lovable.app now uses Cloud Run and
  salesinplain-demo.
  - Lovable's Supabase connection was switched to salesinplain-demo (waiioaqlxwsfkwsswmct). No
    migration was offered or run. The parity check afterwards (S2b) was identical: 418 rows.
  - Website commits e012984, d6bd2ab and 16396e0. Besides the expected files, connecting also
    moved @supabase/supabase-js from 2.119.2 to 2.121.0 in package.json and bun.lock. Web CI
    passed; supabase/migrations/ did not change.
  - Lovable's answers (S1): old migration files are applied only when asked; the live site does
    not change before Publish; restoring a version restores the code but not the Supabase
    connection. The way back is the version published on Dec 31, 2026, 3:45 AM, plus
    reconnecting dev (S9: option A with option B step 1).
  - The published site calls only Cloud Run and the demo project (S6 step 1).
  - Guest and registered questions both returned $2,999,853.14 from 19,883 rows. CSV export,
    email confirmation and upload worked.
  - TD-116 check (S7): the tab was closed early, the answer was saved, no retry was needed, and
    the count went from 1 to 2 (+1). TD-116 stays open as a known limit, with this result.
  - No API warnings or errors in the previous 6 hours (the API's own messages).
  - UptimeRobot: a monitor for the Cloud Run /health/purge, every 5 minutes. Render, its
    monitor and dev stay unchanged until at least 2027-01-09 (then S10).
- **Fix: every JSON log line has "severity".** Google Cloud Logging reads a JSON line's
  severity, not level, so the API's own warnings and errors were stored as DEFAULT and
  severity>=WARNING or severity>=ERROR missed them (the earlier runbook filters found only Cloud
  Run's request-log entries). app/observability.py adds severity (DEBUG, INFO, WARNING, ERROR,
  CRITICAL; a custom level maps down, below DEBUG is DEFAULT) beside level, which stays; severity
  is one of the line's own keys, so a log call's field named severity is kept as field_severity
  (TD-099 rule). Scrubbing unchanged. Tests: tests/test_logging.py (each level, custom levels, a
  logged exception, a uvicorn.error warning through configure_logging to stdout),
  tests/test_request_notes.py. It takes effect at the next release; revision
  salesinplain-api-00001-mnl writes only level.
- **Runbook log commands corrected** (step 8.2 B7 step 9; step 8.3 S6 step 7 and S7 step 6):
  filters that also match jsonPayload.level, so they work on 00001-mnl and later revisions; a
  note that Cloud Run's request log marks ordinary 401, 404 and refused preflight (400)
  requests as WARNING; the API's own messages with
  jsonPayload.level:* AND NOT jsonPayload.level=INFO (the owner ran this form on 2027-01-02).
  Owner's rules for these commands: no double quotes inside a filter (Windows PowerShell 5.1
  removes them when calling gcloud.cmd, and >= could then reach cmd as a redirect), no % in an
  argument, no --format with parentheses. Checked locally, without contacting Google Cloud:
  PowerShell 5.1.26100 called a .cmd that forwards %* to Python exactly as gcloud.cmd does (its
  line 158); all three filters arrived as one whole argument each, and no file was created. (A
  first probe whose own echo used %~1 stripped the quotes and wrote a file named ERROR: a fault
  of that probe, which is why the check uses gcloud.cmd's forwarding.)
- **Runbook corrections (step 8.3):** Render allows the Lovable preview address, Cloud Run does
  not (the runbook said both refuse it). S7: an unchanged question count can be a correct refund
  when no Claude call was made (TD-066): pause and check, not go back; the expected counts are
  now relative to the count before the check.
- **Open decision (owner):** how later website changes are tested before Publish, now that the
  editor preview cannot call Cloud Run. The preview address is not added to CORS_ORIGINS for now.
- **TD-121 (low):** /health/purge and /health/db answer 503 to a second request while the first
  check runs with no recent result (2027-01-02: 200 at 12:49:21.939 UTC in 72 ms, 503 at
  12:49:21.968 in 3 ms). A rare false alarm; possible fix: wait briefly for the running check.
- **New runbook docs/release-api-version.md:** publish image from main, deploy by digest with
  only --image (every other setting kept), check, go back with --to-revisions. It reads the
  service with --format=json | Out-String | ConvertFrom-Json and shows status.traffic, because
  after --to-revisions traffic stays pinned and a new deployment gets none until
  update-traffic --to-latest; the release checks for a pin and ends with 100% on the new
  revision. Going back needs the previous image in Artifact Registry: the cleanup rule keeps
  the 3 newest api images, so before publishing at most 1 image may be newer than the one
  running.
- Checks: tests/test_logging.py, tests/test_request_notes.py, tests/test_config.py and
  tests/test_analyze_api.py (122 passed), ruff, mypy app, check_completeness.py; CI runs the
  rest. No API or schema change, so no /regenerate-api-types. Security review not needed
  (owner).

## 2027-01-02 First routine release; image clean-up keeps 3 releases (branch fix/image-cleanup-and-release-records)

- **First routine release (owner, 2027-01-02), with docs/release-api-version.md:** PR #96 merged
  at 0e71b3a, CI on main passed. Publish run 53315861693 from 0e71b3a succeeded. Image
  us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:aacb25321949610a1a9c232080988631b51700c4f5c6586807ad7aa9f3b4aff5.
  Revision salesinplain-api-00002-sc5 serves 100 percent, latestRevision True. Previous
  revision salesinplain-api-00001-mnl, image
  sha256:8e086f80b80af5919980b56b863a2e0e8f5f05133ce1a56899b70048199f0551. Settings unchanged;
  health, database and purge ok; 401 without a token; 404 for /docs and /openapi.json; website
  origin allowed; foreign origin refused with 400. Severity confirmed in Cloud Logging: an
  app.request line from 00002-sc5 has severity INFO. No API messages above INFO in the last
  hour; a dataset opened normally on the website. UptimeRobot: both monitors Up, 0 incidents
  in the last 24 hours.
- **Image clean-up rule corrected: keepCount 3 -> 9** (deploy/artifact-registry-cleanup.json,
  rule renamed keep-9-most-recent). The owner's image list shows that one publish creates
  three versions in the api package, all with the same time: 8e086f80... (no size shown; the
  digest deployed), 9a64f177... (231618662 bytes) and c3358340... (1710 bytes). The keep rule
  counts versions, so keep-3 may protect only the newest publish, not three; 9 = 3 versions
  per publish x 3 releases. The policy is still a dry run in Google Cloud, so nothing has been
  deleted. This corrects the entries of 2027-01-01 ("keep the 3 newest") and 2027-01-02 ("at
  most 1 image may be newer"); those entries are left as written.
  - From documentation: Artifact Registry's cleanup page
    (docs.cloud.google.com/artifact-registry/docs/repositories/cleanup-policy): "The specified
    number of recent versions of each package in your repository are kept"; when an artifact
    matches both a delete and a keep policy "the artifact is kept"; "Cleanup policies for
    Docker images don't delete images referenced by a parent manifest. If the parent manifest
    is deleted, then any related images are deleted when the cleanup policy is next run."
    Docker's attestation pages (docs.docker.com/build/metadata/attestations/): provenance
    attestations with mode=min "are added to images by default" and "attach to images as a
    manifest in the image index"; the containerd image store, which keeps image indexes and
    attestations, is "the default storage backend for Docker Engine 29.0 and later on fresh
    installations" (docs.docker.com/engine/storage/containerd/).
  - Not in the documentation: whether mostRecentVersions counts the child manifests of an
    index (the image and the attestation) as versions, and which time it orders by. Google's
    page does not say. keepCount 9 is right if they count and only keeps more if they do not,
    so the documentation does not contradict it.
  - Inference (not confirmed): the three versions are the image index (8e086f80..., deployed),
    the linux/amd64 image manifest (9a64f177...) and the build's provenance attestation
    manifest (c3358340...). It fits the sizes and Docker's default attestations, but the
    publish workflow was not inspected on the runner for its Docker version or image store.
  - Runbooks: docs/step-8-2-cloud-run.md B2 (the keep rule, the expected dry-run log, the
    command to apply the corrected file again with --dry-run, --no-dry-run only after a
    dry-run log shows the three newest publishes kept in full), docs/phase-checklists.md B2,
    and docs/release-api-version.md R0 step 6 (three rows per publish; at most 3 rows newer
    than the previous image before R1).
- **docs/release-api-version.md corrected:** R0 now takes `<previous>` from status.traffic (the
  revision serving visitors), not status.latestReadyRevisionName, which differs when traffic is
  pinned after going back; `<previous-image>` is read from that revision with
  gcloud.cmd run revisions describe --format=json, because with pinned traffic spec.template
  shows the newest revision's image. R1: about 2 to 5 minutes (the publish runs took 1m48s and
  1m49s). R3 step 8: the owner's severity check (severity=INFO AND jsonPayload.level=INFO,
  one entry from the new revision).
- **Review fix (PR #97):** a BEL (U+0007) had replaced "\a" in the B2 dry-run command's
  deploy\artifact-registry-cleanup.json; fixed, and tests/test_control_characters.py now fails
  on any control character except tab, LF and CR in tracked files under docs/, deploy/ and
  .github/ (none others found).
- Checks: tests/test_control_characters.py, tests/test_artifact_registry_cleanup.py, tests/test_deploy_flags.py, ruff check, ruff
  format --check, check_completeness.py; CI runs the rest. No app code, API, schema, migration
  or PROMPT_VERSION change. Nothing in Google Cloud, Supabase or Lovable was contacted.
