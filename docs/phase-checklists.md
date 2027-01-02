# Phase verification checklists

Copied from the Build Guide. Used by /phase-check.

## Phase 0

- [ ] Both Supabase projects exist with Email and Anonymous sign-ins enabled and redirect URLs set.
- [ ] Lovable is connected to retailinsight-dev and to the salesinplain-web GitHub repository.
- [ ] The Anthropic spend limit is set; the Google Cloud budget alerts exist.
- [ ] The starter kit, docs/PRD.md and the completed .mcp.json are committed in the salesinplain-api repository; starting claude in its folder (retailinsight-api) shows the "Session context" block and /mcp shows supabase-dev after you sign in.

## Phase 1

- [ ] Register, confirm email, sign in, sign out and sign back in; the session survives a page reload.
- [ ] Forgot password sends an email; the link opens /reset-password and the new password works.
- [ ] Protected routes redirect when signed out.
- [ ] Create two test accounts. Account A cannot see Account B's profile (check in the app and in Supabase Table Editor with the RLS policies listed).
- [ ] Every table shows "RLS enabled" in Supabase.
- [ ] Search the Lovable code for "service_role", "secret" and "sk-" – nothing should be found.

## Phase 2

- [ ] Completeness check and the new lint safety rules pass; failure-path tests for JWKS and the database pass; adding a package triggers an approval prompt.
- [ ] Frontend types contract: WEB_TYPES_URL is set and uv run python scripts/check_frontend_types.py reports a match after the first paste into Lovable.
- [ ] Dependabot alerts and security updates are on in both repositories.
- [ ] Ubuntu and Windows CI jobs are green; git ls-files --eol shows i/lf for committed text files.
- [ ] Quality configuration merged: ruff complexity rules active, coverage check and scripts/fingerprints.py run locally and in CI.
- [ ] The Settings page shows your user id from the Render backend.
- [ ] Signed out, /api/me returns 401; a request from a non-allowlisted origin is blocked by CORS (check the browser console).
- [ ] CI is green on GitHub; gitleaks finds nothing.
- [ ] No secret appears in the Lovable code or bundle.
- [ ] Hooks proven: reading .env is blocked, a lint error is reported after an edit, and a failing test stops Claude Code from finishing.
- [ ] /agents lists the five subagents, the eight skills appear when typing /, sessions start with the Session context block, and /mcp shows supabase-dev connected (read-only).
- [ ] CI is green in both repositories, including the openapi.json check and the web secret scan.
- [ ] The security-reviewer subagent reports no high findings for the auth and db modules.

## Phase 3

- [ ] Refactoring checkpoint done: top candidates fixed with /refactor, scripts/fingerprints.py unchanged, coverage targets met, docs/tech-debt.md reviewed, entry in docs/build-log.md.
- [ ] Uploading demo_retail_messy.xlsx shows the expected warnings; numbers match tests/fixtures.
- [ ] A renamed .exe or an oversized file is rejected and nothing appears in Storage.
- [ ] Supabase Storage shows original and v1.parquet under your user id folder; the bucket is private.
- [ ] Account B gets "not found" for Account A's dataset URL.
- [ ] Column roles persist after reload.
- [ ] The security-reviewer subagent has reviewed the upload pipeline (file validation, storage paths, ownership); no high findings remain.

## Phase 4

- [ ] Display values are correct for en-CA and fr-CA (for example $1,234.50 in en-CA, 1 234,50 $ in fr-CA and CA$1,234.50 in en-US) and the formatter property test passes.
- [ ] Refactoring checkpoint done: top candidates fixed with /refactor, scripts/fingerprints.py unchanged, coverage targets met, docs/tech-debt.md reviewed, entry in docs/build-log.md.
- [ ] All tool tests pass, including the independent answer key.
- [ ] POST /analyze with top_bottom_n on the demo file returns a ranked table and a bar-chart spec.
- [ ] "last_month" on the demo data returns the last full month before the dataset's final date, not an empty result.
- [ ] Invalid column names or filter types return a 422 with a clear message.

## Phase 5

- [ ] A double-clicked or retried question is answered once (same client_message_id); the smoke evaluation has passed once (run by you).
- [ ] Progress stages appear while an answer is prepared; answers show a headline, details and caveats; an injected HTML or link payload never appears in an answer; a forced grounding failure shows the Explanation simplified note.
- [ ] Refactoring checkpoint done: top candidates fixed with /refactor, scripts/fingerprints.py unchanged, coverage targets met, docs/tech-debt.md reviewed, entry in docs/build-log.md.
- [ ] Ask the starter questions; numbers match the answer key; the profit question is declined, naming the missing cost/profit definition.
- [ ] An ambiguous question ("show me sales") gets a clarifying question.
- [ ] The "How this was calculated" panel shows the dataset version and filters.
- [ ] analysis_runs rows contain model, tokens, cost and latency.
- [ ] docs/evaluation.md shows results for two configurations and meets the PRD targets.
- [ ] With data ending on a month's last day, "last month" is that month and "this month vs last month" compares it with the month before (PRD 10.5; S01, S19 and S19-FR pass in a paid run on PROMPT_VERSION v6); a margin question without a margin column is declined with the Enrich step named (E01).

## Phase 6

- [ ] Thumbs-up and thumbs-down are stored (one per user per answer); a CSV export neutralises a cell that starts with =.
- [ ] Refactoring checkpoint done: top candidates fixed with /refactor, scripts/fingerprints.py unchanged, coverage targets met, docs/tech-debt.md reviewed, entry in docs/build-log.md.
- [ ] Cleaning the messy file removes duplicates and merges category variants into version 2; version 1 and the original are unchanged.
- [ ] Enriching with date parts and calendar features adds the documented columns; Canada Day and other known holidays are flagged; "Which day of the week sells best?" now works.
- [ ] Questions after cleaning reference version 2 in the provenance panel.
- [ ] A saved insight appears on the dashboard; the exported CSV matches the displayed table.
- [ ] Deleting a dataset removes its files, versions, conversations and insights.
- [ ] The security-reviewer subagent has reviewed data preparation and insights; /regenerate-api-types has been run and Lovable uses the new types.

## Phase 7

- [x] e2e/ committed with package-lock.json; selectors match the Lovable wording (the workflow activates when DEMO_URL is set in Phase 8).
- [x] Browser and device check done: both journeys work on Chrome, Edge, Firefox and Safari (WebKit), at desktop width and 375 px, plus one real phone. Passed by owner decision (2026-12-30) with a limit: the guest journey on Chromium, Firefox, WebKit, iPhone 13 and Pixel 7; the registered journey in Edge only; the owner's manual check on a real Android phone and in Chrome and Edge.
- [x] In a private window: landing page → Try the demo → first answer in under 60 seconds (warm backend).
- [x] A guest cannot upload, clean or enrich; the API returns 403 even when called directly with the guest token.
- [x] The 16th guest question shows the daily limit message.
- [x] The security test suite passes in CI.
- [x] SELECT * FROM cron.job shows the purge job; ops views return rows in the SQL editor.
- [x] The security-reviewer subagent has reviewed guest rules and usage caps; no high or medium findings remain.
- [x] Step 7.4 security review: the owner has decided whether to pin the GitHub Actions by commit SHA instead of by tag; the decision is recorded in the build log.
- [x] Cloud Run question settings (step 5.1b, build log 2026-12-12): the owner has decided on CPU allocation: with request-based billing, CPU is throttled once a response ends, so a question whose browser disconnected may stall until its 130 s lease passes and a retry runs it again (counted again); "CPU always allocated" avoids that at a cost while instances are warm. The decision is recorded in the build log. Decided 2026-12-30: request-based billing, min instances 0 (build log 2026-12-30). The `--timeout-graceful-shutdown 4` start command moved to the Step 8.1 list below (no container before 8.1).
- [x] After step 7.1 seeds the demo: a guest asks S01 on the demo end to end (eval/ask_live.py covers a registered user's own upload until then).

## Step 8.1 and the Cloud Run deployment (carried from the Phase 7 check, 2026-12-30)

- [x] Step 8.1: the container's start command uses `--timeout-graceful-shutdown 4` (with SHUTDOWN_WAIT_S 2 and the 1 s mark-failed and pool-close limits, the shutdown fits Cloud Run's 10 s). Done 2026-12-31 (branch feat/step-8-1-container): tests/test_container.py ties it to GRACEFUL_SHUTDOWN_S; CI job "container (docker smoke)" stopped the image 0.8 s after SIGTERM with a clean exit (run 52948819798; build log 2026-12-31).
- [ ] Cloud Run uses request-based billing with min instances 0 (owner, 2026-12-30); nothing keeps it warm all day.
- [ ] The Cloud Scheduler job runs every 3 days (it stops Supabase pausing); one wake every 3 days is fine.
- [ ] The UptimeRobot monitor of /health/purge is reviewed when the API moves to Cloud Run: frequent pings would keep an instance warm (and billed for CPU and memory while it is up).

## Step 8.2: demo database and first Cloud Run deployment (owner decisions, 2027-01-01)

Runbooks: docs/step-8-2-demo-database.md (A) and docs/step-8-2-cloud-run.md (B).
- [ ] A1: db/queries/demo_project_check.sql shows OK on every row in salesinplain-demo (or each difference handled as the runbook says); Data API on; an asymmetric JWT signing key.
- [ ] A3: migrations 001, 004-011, 002, 003, 012 applied in that order, each followed by its read-only check; td-105 step 3 check after 012.
- [ ] A4: bucket datasets private with no storage policies; Auth matches dev except the redirect URLs (live site only) and Confirm email (on); Enforce SSL on; the purge job succeeded and ops.purge_health is healthy; legacy API keys disabled after A5.
- [ ] A5: seeded from an empty folder with no leftover variables; the dry run showed the demo ref; DEMO_DATASET_ID recorded; the demo account banned; the seed key deleted.
- [ ] A6: schema_parity.sql compared on dev and demo: no difference in section ours; every platform difference explained in the build log.
- [ ] B2: Artifact Registry cleanup with a delete rule and a keep rule for the 3 newest releases (keepCount 9: 3 versions per publish), dry run read before it was switched on; stored size checked against 0.5 GB.
- [ ] B3-B4: runtime service account with no project role and secretAccessor on its three secrets only; secret values entered in the Console only, pinned to version 1; database-url checked to hold the demo ref and sslmode=require (TD-117); Anthropic demo workspace with its own spend limit.
- [ ] B5: Workload Identity limited to repository_id 1475763758, owner 100845693, refs/heads/main, publish-image.yml and workflow_dispatch, with no other provider in the pool; only the push job has id-token: write; the pushed image is the smoke-tested one (same image ID).
- [ ] B6-B7: deployed by digest (1 vCPU, 2 GiB, concurrency 8, min 0, max 2, 120 s, request-based billing); /health, /health/db and /health/purge ok; /api/me 401; foreign preflight 400; /docs 404; no ERROR logs.
- [ ] B8: both budgets checked after the deployment; what the CAD 10 cap counts is recorded.

## Website switch (its own step after 8.2)
- [ ] TD-116 check: ask a question, close the tab within about 5 s, reopen after more than 130 s; compare /api/me usage before and after. Expected +1 (answer saved) or +2 after a retry (TD-116). A lost question, or any other count, stops the switch.

## Release (Phase 8)

- [ ] Functionality: All PRD §15.1 acceptance criteria pass on the live demo.
- [ ] Security: Security tests green; secret scan clean; storage bucket private; CORS restricted to the published domain.
- [ ] Cost: Section 8.5 checklist complete.
- [ ] Reliability: Cloud Scheduler keep-alive job exists; the weekly live check is green; demo-migration check passed in the deploy; cold start tested after 30 minutes idle.
- [ ] Evidence: Evaluation table and model comparison in README; CI badge; ops views screenshot.
- [ ] Docs: README, architecture, data model, API, evaluation, case study; both repositories linked.
- [ ] Readiness: CI green on the release commit; readiness-reviewer report saved in docs/reviews/ with no high findings; smoke evaluation passed; every new dependency was approved and passed dependency review.
- [ ] Contract: scripts/check_frontend_types.py reports that the frontend types match openapi.json (the latest frontend-contract run is green).
- [ ] Platforms: Ubuntu and Windows CI jobs green; container smoke test passed in the deploy workflow; browser and device check (Step 7.5) done.
- [ ] Quality: Coverage targets met in CI; no function over the complexity limits without a cited TD entry; docs/tech-debt.md reviewed; notable refactors recorded in docs/build-log.md.
- [ ] Presentation: Demo video linked; screenshots added; known limitations stated.
- [ ] Workflow: .claude workspace, CLAUDE.md and .mcp.json committed (no secrets; .mcp.json holds only the dev project ref); security-reviewer report saved in docs/reviews/ for this version; the deploy workflow's demo-migration check passed; docs/STATUS.md updated; release diff.
