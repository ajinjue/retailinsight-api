# Step 7.2: applying migrations 002 and 003 (guest purge and ops views)

## Emergency stop (read this first)
If anything looks wrong after applying, stop the purge **before the next :15 (UTC)**. In the
Supabase SQL editor of the development project, run:
```sql
select cron.unschedule('purge-guest-users');
```
Instead, you can switch the job off under Dashboard → Integrations → Cron. Both can be undone:
`cron.schedule` brings the job back. Afterwards, make the change permanent with a migration (see
"Undo" below).

## What the files do
- **db/migrations/002_guest_cleanup.sql:**
  - creates ops.feedback_archive and ops.run_archive (day-level numbers only, no text or ids,
    RLS on, no privileges for the browser roles);
  - creates ops.purge_guest_users();
  - schedules the job `purge-guest-users` every hour at :15 (UTC).
- **The purge:**
  - It deletes guests (is_anonymous) whose account is older than 48 hours, except owners of a demo
    dataset.
  - It stops with an error before doing anything if row-level security applies to the role
    running it on any table it touches (then it would archive nothing).
  - It locks the guests, then their conversations, ratings and runs, archives their ratings and
    run telemetry, then deletes their auth.users row. That delete removes their conversations,
    messages, runs, insights, ratings and usage counters.
  - Everything happens in one transaction.
- **db/migrations/003_ops_views.sql:** creates ops.daily_usage, ops.tool_usage, ops.llm_cost,
  ops.quality, ops.feedback_summary and ops.purge_health.

## Why Lovable for dev
- The project rule is that Lovable changes the schema, and it keeps the files in the frontend's
  migration history, as for 004 to 011.
- No public table changes, so the TypeScript types stay the same.
- The SQL editor is used only for the demo project, in step 8.3, because Lovable is connected only
  to dev. (2027-01-01: now step 8.2, docs/step-8-2-demo-database.md, for salesinplain-demo.)

## When to run the db tests
- The db tests run the purge inside their own rolled-back transactions. While a test holds the
  purge's locks, a real hourly run that starts at :15 waits, gives up after 5 seconds and is
  recorded as failed (the next hour retries), and real guests' API writes wait too.
- So never have a db test running between :13 and :17.
- The step d command takes a few minutes: start it after a :15 run has finished (about :16 to
  :20), or well before :13.
- The full db suite takes about 35 minutes: start it at about :20, so it ends before :13.

## The order
- **a.** The pull request is open, the security review is done and CI is green.
- **b.** Claude Code re-runs the guest count below (read-only), and the owner approves it.
- **c.** The owner applies 002 and 003 through Lovable shortly after a :15 run time, so there is
  almost an hour before the first purge (prompt below).
- **d.** Claude Code runs the read-only check below and `uv run python scripts/check_migrations.py`
  (nothing missing). At the same time, the owner runs:
  ```
  uv run --env-file .env pytest -q -m db tests/test_db_guest_purge.py "tests/test_db_datasets.py::test_the_guest_purge_removes_a_guest_with_history" "tests/test_db_demo_guard.py::test_the_guest_purge_works_with_the_guard"
  ```
  Expected: 22 passed (20 + 2), 0 skipped. Start it after :16 (see "When to run the db tests").
- **e.** If anything fails, the owner unschedules the job before the next :15 (the command at the
  top).
- **f.** After the first real run (the next :15), Claude Code checks cron.job_run_details and
  ops.purge_health (query below).
- **g.** The owner runs the full db suite once, started at about :20:
  `uv run --env-file .env pytest -q -m db`. Expected: 275 tests, 275 passed, 0 skipped. Then
  the owner merges.

## Step b: the guest count (read-only, supabase-dev)
```sql
with g as (select u.id from auth.users u where u.is_anonymous and u.created_at < now() - interval '48 hours'
           and not exists (select 1 from public.datasets d where d.user_id = u.id and d.is_demo))
select (select count(*) from g) guests,
       (select count(*) from public.conversations where user_id in (select id from g)) conversations,
       (select count(*) from public.messages where user_id in (select id from g)) messages,
       (select count(*) from public.analysis_runs where user_id in (select id from g)) runs,
       (select count(*) from public.saved_insights where user_id in (select id from g)) insights,
       (select count(*) from public.answer_feedback where user_id in (select id from g)) ratings,
       (select count(*) from public.usage_counters where user_id in (select id from g)) usage_rows,
       (select count(*) from public.datasets where user_id in (select id from g)) datasets,
       (select count(*) from auth.users where is_anonymous
          and created_at between now() - interval '49 hours' and now() - interval '48 hours') due_next_hour;
```
The first run deletes exactly the `guests` counted here, plus any guest who reaches 48 hours
before it runs (`due_next_hour` covers the next hour).

`datasets` must be 0. Guests cannot upload, but a guest from early testing could own a dataset;
the purge would delete its database rows and leave its files in Storage. If it is not 0, stop:
delete those datasets through the API first (that removes the files), then count again.

## Step c: the Lovable prompt
> Apply the following two SQL files as two new Supabase migrations, in this order, exactly as
> written. Do not modify them. Then regenerate the Supabase TypeScript types.

Paste the whole of db/migrations/002_guest_cleanup.sql, then the whole of
db/migrations/003_ops_views.sql. The TypeScript types should not change.

- If 002 fails, nothing is created (it is one transaction), and 003 must not run.
- 002 uses a plain `create table`, so it fails on purpose if an older archive table already
  exists.

## Step d: the read-only check (supabase-dev)
```sql
select
  (select json_agg(name order by name) from ops.applied_migrations
     where name in ('002_guest_cleanup', '003_ops_views')) as recorded,
  (select json_agg(json_build_object('table', c.relname, 'rls', c.relrowsecurity,
          'anon', has_table_privilege('anon', c.oid, 'select'),
          'authenticated', has_table_privilege('authenticated', c.oid, 'select'))
          order by c.relname)
     from pg_class c where c.relnamespace = 'ops'::regnamespace
       and c.relname in ('feedback_archive', 'run_archive')) as archives,
  (select json_agg(table_name order by table_name) from information_schema.views
     where table_schema = 'ops') as views,
  (select json_build_object('definer', p.prosecdef, 'config', p.proconfig,
          'returns', p.prorettype::regtype,
          'anon', has_function_privilege('anon', p.oid, 'execute'),
          'authenticated', has_function_privilege('authenticated', p.oid, 'execute'))
     from pg_proc p where p.oid = to_regprocedure('ops.purge_guest_users()')) as function,
  (select json_agg(json_build_object('schedule', schedule, 'command', command,
          'active', active, 'username', username))
     from cron.job where jobname = 'purge-guest-users') as job,
  (select json_agg(json_build_object('role', r, 'usage', has_schema_privilege(r, 'ops', 'usage')))
     from unnest(array['anon', 'authenticated', 'service_role']) r) as ops_usage;
```
Expected:
- **recorded:** both names.
- **archives:** both tables, with rls true and anon and authenticated false.
- **views:** daily_usage, feedback_summary, llm_cost, purge_health, quality, tool_usage.
- **function:** definer false, config `search_path=""` and `lock_timeout=5s`, returns integer,
  anon and authenticated false.
- **job:** one row, `15 * * * *`, `select ops.purge_guest_users()`, active true, username
  postgres.
- **ops_usage:** false for all three roles.
- **Advisors:** no new security warnings.

## Step f: after the first real run (read-only, supabase-dev)
```sql
select h.*,
       (select json_agg(json_build_object('start', d.start_time, 'status', d.status,
               'message', d.return_message) order by d.start_time desc)
          from cron.job_run_details d join cron.job j on j.jobid = d.jobid
          where j.jobname = 'purge-guest-users') as runs
from ops.purge_health h;
```
Expected:
- job_active is true and last_status is `succeeded`;
- overdue_guests and skipped_demo_owners are 0;
- the newest run's status is `succeeded`; that is the pass condition (its return message
  differs between pg_cron versions, so it is shown but not checked).

From then on, check ops.purge_health before every release and whenever guest data is in doubt.
Nothing alerts on its own (docs/tech-debt.md).

## Lock waits and deadlocks with the site
The purge takes its row locks in a fixed order: the guests, then their conversations, ratings and
runs. A rating change or a conversation delete by the same guest at that moment either finishes
first (and the purge archives the result) or waits until the purge has committed (and then finds
nothing to change).

A deadlock with another API write is still possible, for example a question that holds its
conversation and then waits for the guest's user row. PostgreSQL resolves it within about a
second by rolling back one side:
- **The purge:** it rolls back completely, with no archive rows and no deletes.
  cron.job_run_details shows `failed` with a deadlock message, and the next hourly run retries.
- **The API request:** nothing is saved. The API answers 503 with the code `service_unavailable`
  ("The service is temporarily unavailable. Please try again shortly."). For a question it can
  instead be the busy message ("Too many questions are being answered right now. Please try
  again in a moment."). If the guest retries after the purge, the API answers 401 ("Sign in
  again to continue.").

The purge also stops after waiting 5 seconds for any lock (lock_timeout), with the same result: a
full rollback and a retry the next hour.

## A guest who is using the site when the purge runs
- Supabase Auth deletes their sessions and refresh tokens with the account.
- Their access token works until it expires (up to about an hour). The API answers 401 for any
  write (TD-020), and reads find nothing.
- The next token refresh fails, so the website signs them out. It should then start a new guest
  session, with a new id, empty history and fresh daily caps. Checking this is a step 7.3
  (Lovable) item.
- A guest who creates an account stays a guest (is_anonymous) until they confirm their email. If
  the 48 hours end before that, the purge deletes the account and its history (accepted by the
  owner, 2026-12-27). Step 7.3: the website asks guests who sign up to confirm their email soon.

## Undo
Never edit 002 or 003 once they are applied. To remove the purge and the views, apply a new
migration with the next free number through Lovable, using the same prompt:
```sql
begin;
set local lock_timeout = '5s';
select cron.unschedule('purge-guest-users')
  where exists (select 1 from cron.job where jobname = 'purge-guest-users');
drop view if exists ops.purge_health, ops.feedback_summary, ops.quality, ops.llm_cost,
  ops.tool_usage, ops.daily_usage;
drop function if exists ops.purge_guest_users();
insert into ops.applied_migrations (name) values ('<NNN>_drop_guest_cleanup') on conflict do nothing;
commit;
```
- Both archives stay, because dropping them loses the archived ratings and cost history. Drop them
  only by a separate decision.
- The 002 and 003 rows in ops.applied_migrations stay as the record that they were applied.
- Purged guests cannot be brought back by any migration. Only a Supabase backup could restore
  them, if the plan has one.

## Demo project (step 8.3)
2027-01-01: superseded. The paused retailinsight-demo project is not resumed; the new, empty salesinplain-demo gets every migration in the order 001, 004-011, 002, 003, 012 with docs/step-8-2-demo-database.md. The text below is kept as it was written. The check below is not needed there: the project starts empty, so no older 002 or 003 can exist.

The demo project is paused. In step 8.3, before 002 runs there, run this read-only query in its SQL
editor:
```sql
select (select json_agg(name order by name) from ops.applied_migrations) as applied,
       to_regclass('ops.feedback_archive') as archive,
       to_regprocedure('ops.purge_guest_users()') as purge_fn,
       (select json_agg(jobname) from cron.job) as jobs;
```
- If an older 002 or 003 is there (archive, function or job present), these files cannot be used
  as they are, and a new migration is needed.
- Otherwise, apply 002 and then 003 in the SQL editor, after 006 to 011.
