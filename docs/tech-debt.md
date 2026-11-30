# Technical debt register
Shortcuts taken on purpose, so they are fixed on purpose. Reviewed by /phase-check; fixed with
/refactor.
A complexity noqa in the code must cite its TD id (for example: # noqa: C901  TD-003).

| ID | Area | Description | Why it was taken | Impact | Plan | Status |
|---|---|---|---|---|---|---|
| TD-001 | db tests | Test: insert, update or delete as authenticated on each API-owned table is denied (42501), including setting datasets.is_demo | No tests/ directory before Phase 2 | RLS and privilege regressions would go unnoticed | Phase 2: db-marked test, set role authenticated with request.jwt.claims | open |
| TD-002 | db tests | Test: a guest (is_anonymous) is denied insert and update on business_profiles | No tests/ directory before Phase 2 | Guests could write a profile unnoticed | Phase 2: db-marked test | open |
| TD-003 | db tests | Test: a browser update of id, user_id or updated_at on business_profiles is denied; an update of the profile fields succeeds and bumps updated_at | No tests/ directory before Phase 2 | Column grants could regress | Phase 2: db-marked test | open |
| TD-004 | db tests | Test: deleting a demo dataset, a ready demo version or the demo account raises; a demo version that never became ready can be deleted | No tests/ directory before Phase 2 | A demo delete could wipe every user's history | Phase 2: db-marked test | open |
| TD-005 | db tests | Test: each owner-matching foreign key (messages, analysis_runs, saved_insights, answer_feedback, messages.analysis_run_id, datasets.business_profile_id) rejects a row whose user_id differs from its parent's | No tests/ directory before Phase 2 | Cross-account rows could appear | Phase 2: db-marked test | open |
| TD-006 | db tests | Test: the 48-hour purge archives guest feedback, deletes guests, and leaves the demo and registered users intact | No tests/ directory before Phase 2 | The purge could lose ratings or delete real data | Phase 2: db-marked test | open |
| TD-007 | db tests | Test: a guest can read the demo dataset, versions, columns and profile but no other user's rows | No tests/ directory before Phase 2 | Demo-read policies could leak or break | Phase 2: db-marked test | open |
| TD-008 | db tests | Test: anon reads zero rows from every public table, and every public table has relrowsecurity = true | No tests/ directory before Phase 2 | A table without RLS would be readable | Phase 2: db-marked catalogue and role test | open |
| TD-009 | api tests | Test: the app/db repository functions only let a conversation or run use the user's own dataset or version, or the demo (the schema cannot enforce this because the demo is shared) | No app/db code before Phase 2 | A user could analyse another user's dataset | Phase 2: test with the repository functions | open |
| TD-010 | db schema | datasets.current_version_id and dataset_versions.parent_version_id can point at another dataset's version; add foreign keys matching (id, dataset_id) and a test that version links stay within one dataset | Deferred at the 1.3a review (needs a new migration once 001 is applied) | Mixed-up version links; API-written only, so low risk | Phase 2: new migration plus db-marked test | open |
