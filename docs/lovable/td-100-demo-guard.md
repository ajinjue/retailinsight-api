# TD-100: applying migration 011 (the demo guard)

Migration db/migrations/011_demo_guard.sql makes the demo's dataset, versions, columns and
business profile read-only in the database. A change passes only inside a maintenance
transaction (docs/td-100-demo-guard.md, "Decision"). Only 011 is applied now. 002 and 003 stay in
step 7.2.

## The order
1. Pull request feat/demo-guard is open and CI is green.
2. The owner runs the changed db test files on dev, before 011 (command and expected counts
   below).
3. The owner applies 011 to dev through Lovable (prompt below).
4. Claude Code runs the read-only check (below) through supabase-dev, then
   `uv run python scripts/check_migrations.py`. 002 and 003 are still reported missing, which is
   expected until step 7.2.
5. The owner runs the full db suite once, on this branch.
6. The owner bans the demo account in the dashboard (below), and the seed dry run confirms it.
7. The owner merges.

Later, before the next release, apply 011 to the demo project after 006 to 010.
(2027-01-01: superseded. The paused retailinsight-demo project is not resumed; the new, empty salesinplain-demo gets every migration in the order 001, 004-011, 002, 003, 012 with docs/step-8-2-demo-database.md. The text below is kept as it was written. The ban in step 6 is still how the demo account is banned; step A5 of that runbook uses it.)

## Step 2: the changed db test files, before 011
```
uv run --env-file .env pytest -q -m db tests/test_db_datasets.py tests/test_db_prepare.py tests/test_db_security.py tests/test_db_seed_demo.py tests/test_db_demo.py tests/test_db_demo_guard.py tests/test_db_questions.py tests/test_db_feedback.py tests/test_db_insights.py
```
Expected: 237 tests, 196 passed and 41 skipped. The skips are the 002 purge test in
test_db_datasets.py, plus the 40 tests of test_db_demo_guard.py, which skip with "migration 011
(TD-100 demo guard) is not applied to this database". The last three files are not edited, but
they flag a test demo through make_demo, whose body changed.

## Step 3: the Lovable prompt
> Apply the following SQL as a new Supabase migration exactly as written. Do not modify it.
> Then regenerate the Supabase TypeScript types.

Paste the whole of db/migrations/011_demo_guard.sql after it. The TypeScript types should not
change, because no table or column changes.

## Step 4: the read-only check (supabase-dev)
```sql
select
  (select json_agg(json_build_object('name', t.tgname, 'table', c.relname, 'type', t.tgtype,
                                     'enabled', t.tgenabled) order by t.tgname)
     from pg_trigger t join pg_class c on c.oid = t.tgrelid
     where t.tgfoid = to_regprocedure('public.guard_demo_rows()') and not t.tgisinternal)
    as triggers,
  (select json_build_object('definer', p.prosecdef, 'config', p.proconfig,
          'anon', has_function_privilege('anon', p.oid, 'execute'),
          'authenticated', has_function_privilege('authenticated', p.oid, 'execute'))
     from pg_proc p where p.oid = to_regprocedure('public.guard_demo_rows()')) as function,
  (select count(*) from ops.applied_migrations where name = '011_demo_guard') as recorded;
```
Expected:
- 8 triggers, all enabled `O`:
  - `trg_bp_`, `trg_dc_`, `trg_ds_` and `trg_dv_read_only_demo` with type 31 (row, before,
    insert, delete, update);
  - the same four names with `_truncate` and type 34 (statement, before, truncate);
  - on business_profiles, dataset_columns, datasets and dataset_versions.
- The function has definer false, config `search_path=""`, and anon and authenticated both
  false.
- Recorded is 1.
- No new security advisor warnings.

## Step 5: the full db suite, after 011
```
uv run --env-file .env pytest -q -m db
```
Expected: 255 tests, 253 passed and 2 skipped. The two skips are the 002 purge tests:
test_the_guest_purge_removes_a_guest_with_history and test_the_guest_purge_works_with_the_guard.
Step 7.2 applies 002 and must run both with 011 in place.

## Step 6: the ban (owner, in the dashboard)
Supabase's documentation describes banning through the Admin API (`ban_duration`, for example
`876000h`, about 100 years). It does not describe a dashboard control, so these steps may not
match your dashboard.
1. Open the project in the Supabase dashboard → Authentication → Users.
2. Search for `retailinsight-demo@example.com` and open the user.
3. If the panel offers "Ban user", choose the longest duration and confirm.
4. If there is no such control, stop and decide with Claude Code. The seed script does not ban.

Check: `uv run --env-file .env python scripts/seed_demo.py` (the dry run, changes nothing)
prints "Ban: the demo account is banned in Supabase Auth.". Without a ban it prints a warning;
that is not a failure, and the exit code stays 2.

## Undo
Never edit 011 once applied. If the guard has to go, apply a new migration
`012_drop_demo_guard.sql` through Lovable, with the same prompt:
```sql
begin;
drop trigger if exists trg_ds_read_only_demo on public.datasets;
drop trigger if exists trg_dv_read_only_demo on public.dataset_versions;
drop trigger if exists trg_dc_read_only_demo on public.dataset_columns;
drop trigger if exists trg_bp_read_only_demo on public.business_profiles;
drop trigger if exists trg_ds_read_only_demo_truncate on public.datasets;
drop trigger if exists trg_dv_read_only_demo_truncate on public.dataset_versions;
drop trigger if exists trg_dc_read_only_demo_truncate on public.dataset_columns;
drop trigger if exists trg_bp_read_only_demo_truncate on public.business_profiles;
drop function if exists public.guard_demo_rows();
insert into ops.applied_migrations (name) values ('012_drop_demo_guard') on conflict do nothing;
commit;
```
The 011 row in ops.applied_migrations stays, as a record that 011 was applied. The seed script
and the db tests work without the guard (the hatch setting then has no effect), and
test_db_demo_guard.py skips again.

## Changing the demo by hand after 011
Every transaction that changes a demo row must start with
`select set_config('retailinsight.demo_maintenance', pg_current_xact_id()::text, true);`.
See docs/build-log.md, "Demo seed: repairing a broken demo by hand". Without it the database
refuses the change with "the demo is read-only" (SQLSTATE P0001).
