# Status
Current phase: 1 - Frontend shell, auth and schema
Last completed step: 1.3 - Database migration 001 reviewed, applied in Lovable and verified (see build log 2026-11-30)
Next step: 2.2 - Continuous integration
Also done ahead of phase order: 2.1 - Backend skeleton (pull request #4 merged; see build log 2026-11-30); 2.1b - e2e/package-lock.json committed, hooks and fingerprints verified (see build log 2026-12-02)
Still open in phase 1: 1.4 - Business profile onboarding (Lovable)
Open issues:
- Paste the generated TypeScript types into Lovable (/regenerate-api-types steps 2 and 5; npm ci --prefix e2e now works with the committed lockfile).
- .claude/hooks/format_python.py runs ruff format before ruff check --fix, so a fix (for example a removed import) can leave the file unformatted; swap the order or format again after the fix.
- Run the db-marked tests against the development database once a TEST_DATABASE_URL is available (tests/test_db.py).
- Dependabot opened three GitHub Actions update pull requests; review and merge them once CI exists (Phase 2).
- Anthropic dev key expires about 90 days after 30 Nov 2026: replace it in .env and Render before then.
- Google Cloud free trial ends 1 Mar 2027: decide before then whether to upgrade so the demo keeps running.
- Before launch (Phase 7-8): set up custom SMTP (for example Resend, needs a domain) on the demo project, so emails come from "RetailInsight AI" and templates become editable; the built-in Supabase email has a fixed sender, low hourly limits and is for testing only.
- Build guide corrections pending: strip the BOM PowerShell adds in step 0.4; replace the /agents check in 0.5 and 2.1b (the command was removed from Claude Code).
- Build Guide Appendix A.1 no longer matches db/migrations/001_initial.sql.

## Phase log
| Phase | Completed | Verification | Notes |
|---|---|---|---|
| 0 - Accounts and setup | 2026-11-30 | 0.5 checklist passed: accounts, Supabase settings, budgets, kit committed, session context and supabase-dev MCP working | See build log 2026-11-30 |
