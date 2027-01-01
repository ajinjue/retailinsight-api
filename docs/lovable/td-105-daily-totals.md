# TD-105 and TD-106: applying migration 012 (daily question totals; is_guest fails closed)

Migration db/migrations/012_daily_question_totals.sql adds ops.daily_question_totals: one row per
UTC day with every question counted and the guests' part of it. Deleting a user (the hourly
guest purge, or an account deletion) never lowers it. Two triggers on public.usage_counters keep
it up to date, and the API compares the global cap and the guests' share with it. The migration
also changes public.is_guest() so that a token without the is_anonymous claim counts as a guest
(TD-106). Design and reasons: docs/build-log.md, 2026-12-29.

## The order
1. Pull request db/td-105-daily-question-totals is open and CI is green. The owner has the SQL
   checked.
2. **Just after :15** (the purge job runs at :15 every hour), around :16 to :20, the owner
   applies 012 to dev through Lovable (prompt below). The code that is live keeps working: it
   writes usage_counters as before, and the triggers carry its questions into the totals.
3. Claude Code runs the read-only check (below) through supabase-dev, then
   `uv run python scripts/check_migrations.py`. The owner asks one question on the dev site, and
   Claude Code confirms that today's totals rose by 1 (the old code, under the API's role).
4. Claude Code reads today's totals row (the snapshot). The owner then starts the full db suite
   at about :20 to :25, so it ends before the next purge (it takes about 45 to 50 minutes). Please
   don't use the dev site during the run. Afterwards Claude Code reads the row again: it must
   be unchanged.
   ```
   uv run --env-file .env pytest -q -m db
   ```
   Expected: 0 failed, 0 skipped.
5. The owner merges, then deploys the API. One live question: today's totals rise by 1.

(2027-01-01: superseded. The paused retailinsight-demo project is not resumed; the new, empty salesinplain-demo gets every migration in the order 001, 004-011, 002, 003, 012 with docs/step-8-2-demo-database.md. The text below is kept as it was written. Step 3's read-only check is still run there after 012.)
Before the next release (step 8.3), apply 012 to the demo project after 011, 002 and 003, check it
the same way, and deploy the new API there only after that. Without 012 the new API answers every
question with 503 service_unavailable and logs "database migration 012_daily_question_totals is
not applied".

## Step 2: the Lovable prompt
> Apply the following SQL as a new Supabase migration exactly as written. Do not modify it.
> Then regenerate the Supabase TypeScript types.

Paste the whole of db/migrations/012_daily_question_totals.sql after it. The TypeScript types
should not change: the ops schema is not exposed, and is_guest() keeps its signature. Report it
if they do.

## Step 3: the read-only check (supabase-dev)
```sql
-- 1. Recorded, objects present, RLS on, no policies.
select (select count(*) from ops.applied_migrations where name = '012_daily_question_totals') as recorded,
       (select relrowsecurity from pg_class where oid = 'ops.daily_question_totals'::regclass) as rls,
       (select count(*) from pg_policies where schemaname = 'ops' and tablename = 'daily_question_totals') as policies;
-- 2. No browser or service_role privileges on the table or the trigger function.
select r.role,
       has_table_privilege(r.role, 'ops.daily_question_totals', 'select, insert, update, delete') as table_priv,
       has_function_privilege(r.role, 'ops.add_question_totals()', 'execute') as fn_priv
from (values ('anon'), ('authenticated'), ('service_role')) r(role);
-- 3. Trigger names, order and state (the RI_ConstraintTrigger_* rows sort first).
select tgname, tgenabled from pg_trigger
where tgrelid = 'public.usage_counters'::regclass order by tgname;
-- 4. is_guest() fails closed.
select prosrc from pg_proc where oid = 'public.is_guest()'::regprocedure;
-- 5. The backfill equals the counter sums per day (before the next purge can change them).
select coalesce(t.day, s.usage_date) as day, t.questions, s.questions as summed,
       t.guest_questions, s.guest_questions as guest_summed
from ops.daily_question_totals t
full join (select c.usage_date, sum(c.questions) as questions,
                  coalesce(sum(c.questions) filter (where u.is_anonymous), 0) as guest_questions
           from public.usage_counters c join auth.users u on u.id = c.user_id
           group by c.usage_date having sum(c.questions) > 0) s on s.usage_date = t.day
where t.questions is distinct from s.questions
   or t.guest_questions is distinct from s.guest_questions;
```
Expected: (1) 1, true, 0. (2) false everywhere. (3) the two `trg_uc_question_totals_*` triggers
enabled (O), after every `RI_ConstraintTrigger_*`. (4) ends with `, true)`. (5) no rows. Then the
security advisors: no new warnings.

## If a db run is interrupted
Rolled-back tests leave nothing behind. A run stopped during a test that commits rows (the
simultaneous-claim tests, the dev_user tests) can leave marked test users, whose questions are
then still in the totals.
- See it:
  `select * from ops.daily_question_totals where day = (now() at time zone 'utc')::date;`
  (compare with the snapshot from step 4), and
  `select id, created_at from auth.users where email like 'db-test+%@example.invalid';`
  A row for 2026-01-01 with 0 / 0 after a completed run is expected: test_db.py commits
  questions on that day and the cleanup subtracts them but keeps the row. It counts as no row.
- Correct it: `uv run --env-file .env python -m tests.db_cleanup`. It finds only the marked users,
  subtracts their own counter rows from the totals per day (under the global question lock,
  never below 0), deletes them in the same transaction, and prints how many it removed. It touches
  no other rows. Then Claude Code reads today's row again.

## Emergency rollback (in this order)
1. **Redeploy the previous API version first** (main before this pull request), and confirm it
   is live: the version or commit it reports, and one question answered. The previous code still
   uses the old sums over usage_counters.
2. **Only then** drop the two triggers:
   ```sql
   drop trigger trg_uc_question_totals_insert on public.usage_counters;
   drop trigger trg_uc_question_totals_update on public.usage_counters;
   ```
Dropping the triggers while the new code is running weakens the caps. The stored totals stop
growing, the caps fall back to the live sums (the safety net), and the purge can lower those
sums again: the TD-105 hole. Leave the table in place: without it, the new code answers 503 to
every question. To undo TD-106 on its own, restore is_guest() from 001 (`coalesce(..., false)`).
