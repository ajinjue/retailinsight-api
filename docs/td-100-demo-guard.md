# TD-100: a database guard against demo changes (proposal)

Status: decided (owner, 2026-12-27): B + D in one migration, db/migrations/011_demo_guard.sql
(branch feat/demo-guard), with D widened (see "Decision" at the end). Applied to dev first, then
the demo project before the next release: docs/lovable/td-100-demo-guard.md.
(2027-01-01: the demo project is now salesinplain-demo, set up from empty with docs/step-8-2-demo-database.md, which applies 011 in its place in the order.)

## What protects the demo today
- Browser tokens (anon, guests, registered users, the demo account itself):
  - no table-level write grant on datasets, dataset_versions or dataset_columns, so every
    insert, update or delete fails with 42501;
  - Storage: the bucket is private, RLS is on, and no storage policy admits a browser role.
  - tests/test_db_demo.py checks all of this, each case with an exact 42501 or a control.
- Deletes, from any connection: prevent_demo_delete (migration 005) refuses deleting a demo
  dataset, a ready demo version or the demo account.
- The API: every write in app/db/repositories/datasets.py filters `not is_demo`, so even the
  demo account gets 404 (tests/test_security_matrix.py; tests/test_db_demo.py and
  tests/test_db_prepare.py on the database).

## The gaps
1. **The demo's business profile can be changed by the demo account from a browser.**
   authenticated has column-level INSERT and UPDATE on business_profiles (business_name,
   business_type, industry, sales_channels, country, region, currency, locale, timezone,
   product_categories, goals; INSERT only on user_id), and bp_update allows any non-guest to
   update their own row. The demo account is a registered user, so with its token the profile
   that every demo user's AI reads (currency, locale, time zone, country for holidays, goals)
   can be changed. Guests, other users and anon cannot (tested). The demo account's password is
   random and never stored, so this needs a session for that account (for example a password
   reset to its reserved address, or a leaked token). Pinned by
   test_known_gap_td100_demo_account_can_change_the_demo_profile.
2. **The service connection is guarded only by the code.** The API, the scripts and the SQL
   editor connect with a role that bypasses RLS. Nothing in the database stops such a
   connection from doing any of these to the demo:
   - renaming it;
   - inserting a version or switching current_version_id;
   - inserting, updating or deleting dataset_columns;
   - moving a version (dataset_id) or a column (dataset_version_id) into or out of the demo;
   - flagging or unflagging is_demo;
   - changing or deleting its profile.
   Only the `not is_demo` filters in app/db and the reviewed scripts prevent it, so one
   forgotten filter in a future query would change what every guest sees.

## Options
- **A. Keep the code-only guard**, with this PR's tests. No schema change. Gap 1 stays open.
  Gap 2 depends on every future query remembering `not is_demo`, which only the tests catch.
- **B. Triggers on the dataset side.**
  - BEFORE INSERT, UPDATE and DELETE row triggers on datasets, dataset_versions and
    dataset_columns, plus a BEFORE TRUNCATE statement trigger on each.
  - They refuse any change that touches a demo row, judged on both OLD and NEW:
    - a datasets row whose OLD or NEW is_demo is true, so flagging and unflagging are both
      refused;
    - a version whose OLD or NEW dataset_id is a demo dataset, which covers inserting a
      version and moving one in or out;
    - a column whose OLD or NEW dataset_version_id belongs to a demo dataset, which covers
      insert, update, delete and moves.
  - The existing delete guards of 005 stay as they are.
- **C. Run the API as a least-privilege database role** instead of the RLS-bypassing one,
  with column grants per table. This is the strongest option and the largest: every
  repository, the scripts and the pool settings change. It is not specific to the demo.
- **D. B plus a business_profiles guard**: BEFORE UPDATE and DELETE refuse when a datasets
  row with is_demo = true references the profile (the same test bp_select uses to show the
  demo profile to everyone).

- **E. Check the demo's files**: store a sha256 for each demo version's Parquet file and
  compare it when the file is loaded. It covers what no database trigger can: an overwrite
  of the demo's files in Storage with the secret key.
- **Ban the demo account in Supabase Auth** (admin API, ban_duration effectively forever;
  security review M2). It needs no migration. It blocks sign-in and token refresh for that
  account (password reset, magic link, a leaked refresh token), which closes gap 1 at its
  source. scripts/seed_demo.py only uses the admin API and never signs in as the account,
  so seeding keeps working. A check (in seed_demo.py or an owner check) that the account is
  banned and not anonymous would keep it so. This is an owner action on Supabase and is not
  done in this pull request.

## Recommendation: B + D in one migration
It closes both gaps with one narrow, testable rule ("a demo row and its profile change only
in maintenance"), in the same style as the 005 delete guards. The account ban is worth doing
now as well, since it needs no migration; E is a later option for the Storage risk, and C
stays a later option.

### How it works
- One trigger function, `public.guard_demo_rows()` (or one per table where OLD/NEW differ).
- It is SECURITY INVOKER with `set search_path = ''`, like the functions of 008 and 009,
  with EXECUTE revoked from public, anon and authenticated. Trigger functions do not need
  the caller's EXECUTE privilege, and the revoke keeps
  test_browser_roles_can_call_only_the_two_invoker_helpers passing. SECURITY DEFINER is not
  needed: browser roles have no write grant on the dataset tables, so the trigger never runs
  for them there, and every signed-in caller can already see demo datasets (ds_select), which
  is all the profile guard reads.
- **Maintenance hatch, tied to one transaction** (security review M1). A plain `set`
  without LOCAL survives the transaction, and on the transaction pooler the next client of
  that server connection, possibly the API, would inherit it; `current_setting` cannot tell
  a session value from a local one. So the value is the transaction's own id:
  `select set_config('retailinsight.demo_maintenance', pg_current_xact_id()::text, true)`.
  The trigger lets a change through only when the setting equals
  `pg_current_xact_id()::text`, so a value left over from another transaction never
  matches. It also ignores the setting when `current_user` is anon or authenticated, since
  custom settings need no privilege to set. db tests: a session-level value from an earlier
  transaction is refused in the next one, and a browser role that sets it is still refused.
- The refusal raises a fixed message with its own SQLSTATE (for example `P0001` with
  `DETAIL 'demo is read-only'`), so tests and logs can tell it apart from 42501.
- Trigger order: triggers on one event fire in name order, but any refusal aborts the whole
  statement, so the order against trg_ds_no_demo_delete and trg_dv_no_demo_delete (005) and
  the "zz" detach triggers (007/008) only decides which message appears; it cannot leave
  partial state. The checks that matter are the user-delete cascades (security review L3):
  (a) deleting the demo account from auth.users is still refused cleanly, and (b) the guest
  purge of a guest with a conversation, run, insight and rating on the demo still succeeds,
  its cascades never reaching the guard. Both get db tests in the migration's pull request.

### The seed script with the guard on
- **First run**: it writes the profile, uploads version 1, confirms the roles and builds
  version 2 before any dataset is flagged, so none of these touch a demo row and the guard
  does not fire. The final step's transaction sets the maintenance setting before
  set_demo_flag, because flagging is_demo is itself guarded.
  app/db/repositories/demo.py gets a small `enter_demo_maintenance(conn)`, called only by
  the seed script; no API route imports that module (as today).
- **Later runs** are read-only ("already seeded") and never need the hatch.
- **A profile rewrite or a repair** of an existing demo (the build-log steps "repairing a
  broken demo by hand") starts its transaction with the same set_config call. Those steps are
  updated in the same pull request.
- Tests (db): the final step works with the guard on; without the setting it is refused;
  the setting does not leak to the next transaction on the same connection.

### Why ordinary users are not affected
- The profile guard fires only when a datasets row with is_demo = true references the
  profile. A user cannot flag their own dataset (no grant, tested by
  test_owner_cannot_flag_their_dataset_as_demo). API SQL never sets is_demo; only
  set_demo_flag does, inside the seed's maintenance transaction.
- The dataset guards fire only on demo rows, so uploads, cleaning, enrichment, column edits
  and deletes of a user's own datasets pass unchanged.
- Tests (db):
  - a registered user's own profile update from the browser still changes 1 row;
  - guests' profile rules are unchanged (0 rows, as today);
  - the API's own-dataset writes (create_prepared_version, update_columns, delete_dataset)
    still work;
  - the full db suite passes.

### What the guard must not break (checked by the full db suite and new tests)
Guest and registered activity on the demo writes only rows that reference it and never the
demo rows themselves:
- conversations, messages, analysis_runs, saved_insights and answer_feedback inserts;
- saved_insights takes the dataset row FOR KEY SHARE (a lock, not an update);
- the guest purge's cascades from auth.users;
- the detach triggers of 007/008, which update analysis_runs and saved_insights, not
  datasets;
- trg_ds_updated, which only fires on a datasets update, and every update of a demo row is
  refused by the guard.

## Risks
- **Legitimate demo changes need the hatch.** Refreshing the demo, fixing a description, or
  the manual repair now need the maintenance setting. Forgetting it gives a clear refusal,
  not a silent change.
- **A trigger that is too wide** could refuse a guest's normal activity (above). The new
  tests and the full db suite are the check, on dev before the demo project.
- **The user-delete cascades** (the demo account delete refused, the guest purge with demo
  history succeeding) must be tested with the guard in place; trigger order only changes
  which refusal message appears.
- **The hatch is open to any service-role connection.** That role can already drop the
  trigger, so the guard protects against mistakes (a missing filter, a wrong id in the SQL
  editor), not against someone holding the service key.
- **Outside any trigger**:
  - session_replication_role = replica (a superuser setting that skips triggers);
  - Storage objects: the demo's Parquet files can be overwritten with the secret key, and
    Storage has no database trigger hook (option E);
  - the demo account's auth.users row, through the service role: flipping is_anonymous makes
    the 48-hour purge try to delete it and abort (db/CLAUDE.md), and an email change allows
    a takeover. Neither is guarded; the account ban and a periodic owner or script check
    (registered, marked, banned) cover it;
  - ALTER TABLE or DROP by the owner role.
- **Rollout**: the migration (/schema-change, Lovable) is applied to dev first. After it:
  the full db suite, the seed script's dry run on dev, and
  test_known_gap_td100_demo_account_can_change_the_demo_profile inverted (the guard's own
  SQLSTATE and message, the row unchanged, a registered user's own update still 1 row).
  Then the demo project, after 006 to 010 and before the next release.
  (2027-01-01: superseded for the demo by docs/step-8-2-demo-database.md.)

## Decision (owner, 2026-12-27)
- **B + D in one migration (011)**, as recommended, with one change found while planning: the
  API reads the demo's profile by owner (`business_profiles.user_id = datasets.user_id`,
  app/db/repositories/business_profiles.py), not through `datasets.business_profile_id`. D as
  written would have left two paths open to a service connection: clear (or never set) the link
  and then edit the profile, or delete the profile and insert a new one. **Widened D:** the
  profile guard also matches a demo dataset's owner (old or new user_id) and refuses inserting a
  profile for that owner. test_business_settings_come_from_the_dataset_owners_profile was an
  example of the first path (its profile update after flagging now runs in maintenance).
- **Function and triggers:** one function, public.guard_demo_rows() (SECURITY INVOKER,
  `search_path = ''`, no EXECUTE for browser roles, only pg_catalog calls so ordinary users'
  profile writes need no new grant), and eight triggers named `trg_{ds,dv,dc,bp}_read_only_demo`
  (row, before insert/update/delete) and `..._truncate` (statement, before truncate). They sort
  after 005's `*_no_demo_delete` and before `*_updated` and `*_zz_detach_runs`.
- **The hatch** is the transaction id in `retailinsight.demo_maintenance`. It is ignored when
  `current_user` or the session's `role` setting is anon or authenticated; the role setting
  covers foreign-key cascades, which run as the table owner. Refusal: P0001, message "the demo
  is read-only", detail "demo is read-only".
- **The seed script** opens the hatch only around set_demo_flag (app/db/repositories/demo.py,
  demo_maintenance) and reports whether the demo account is banned. A missing ban is a warning.
- **The ban** is an owner action in the dashboard, after 011 is applied.
- **Order:** only 011 now. 002 and 003 stay in step 7.2 (TD-006 and TD-021 are still open, and
  002 starts a nightly permanent delete); step 7.2 tests the purge with 011 in place.
- **Later options:** E (file checksums) and C (least-privilege role).
