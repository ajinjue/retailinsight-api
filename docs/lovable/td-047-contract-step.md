# Lovable prompt: TD-047 contract step (migration 010)

Paste the prompt below into Lovable (salesinplain-web). It applies
db/migrations/010_insights_contract_not_null.sql to the development project. Afterwards the
generated Supabase types show saved_insights.answer_json and dataset_id as non-null in Row
(and required in Insert); the website never writes saved_insights, so no page changes.

(2027-01-01: superseded. The paused retailinsight-demo project is not resumed; the new, empty salesinplain-demo gets every migration in the order 001, 004-011, 002, 003, 012 with docs/step-8-2-demo-database.md. The text below is kept as it was written. The null check below is not needed there: the project starts empty.)

Demo project: it does not have migrations 006 to 009 yet, so these columns do not exist there.
Apply 006 to 009 first; then, just before 010, run this read-only check in the demo project's
SQL editor and apply 010 only if both counts are 0:

```sql
select count(*) filter (where answer_json is null) as answer_json_null,
       count(*) filter (where dataset_id is null) as dataset_id_null
from public.saved_insights;
```

---

Apply the following SQL as a new Supabase migration exactly as written. Do not modify it. Then regenerate the Supabase TypeScript types.

```sql
-- ===== RetailInsight AI - migration 010: saved insights always carry their answer and dataset (TD-047) =====
-- Contract step of migration 007 (expand-contract, db/CLAUDE.md). 007 added
-- saved_insights.answer_json and dataset_id as nullable columns; the only writer,
-- app/db/repositories/insights.py (step 6.2), sets both on every insert: dataset_id from the
-- run's dataset version on the server, answer_json copied from the saved answer. Both columns
-- now become NOT NULL.
-- Existing rows: none may be null (development database on 2026-12-25: 2 insights, 0 null in
-- either column). If a null row exists, SET NOT NULL fails and the whole transaction rolls
-- back; no row is deleted or filled here.
-- The answer_json check keeps its name and loses its "answer_json is null or" branch, which
-- NOT NULL makes redundant: an answer must be a JSON object.
-- Deletes with migrations 007 to 009 and the foreign keys:
-- - Conversation delete: detach_conversation_runs() sets only the insight's analysis_run_id to
--   null; dataset_id and answer_json are untouched, so the insight stays valid.
-- - Dataset delete: saved_insights_dataset_id_fkey (on delete cascade) deletes its insights;
--   the detach triggers skip them (009).
-- - User delete, including the 48-hour guest purge: saved_insights_user_id_fkey cascades; the
--   triggers skip runs of a deleted user. A guest's insight on the demo goes with the guest.
-- No foreign key action or trigger sets dataset_id or answer_json to null. Nothing else
-- changes: the "i.dataset_id is null" branch in the 009 trigger functions can no longer match
-- and is left as it is.
-- One transaction; lock_timeout makes the migration fail and roll back instead of queueing
-- behind a long transaction. Re-running it after a failure is safe.
begin;

set local lock_timeout = '5s';

alter table public.saved_insights
  drop constraint saved_insights_answer_json_object_check,
  add constraint saved_insights_answer_json_object_check
    check (jsonb_typeof(answer_json) = 'object'),
  alter column answer_json set not null,
  alter column dataset_id set not null;

-- Record this migration.
insert into ops.applied_migrations (name) values ('010_insights_contract_not_null') on conflict do nothing;

commit;
```
