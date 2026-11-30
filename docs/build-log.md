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
