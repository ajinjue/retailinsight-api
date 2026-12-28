-- ===== RetailInsight AI - migration 002: purge guest users after 48 hours (needs pg_cron) =====
-- Rewritten in step 7.2 (2026-12-27) before it was applied anywhere (dev checked read-only; the
-- demo project is checked in step 8.3 before this file runs there). Owner decisions:
-- - The archives keep no free text, no ids and no time of day: a guest's ratings and run
--   telemetry survive the purge as day-level numbers only. The question and comment text go with
--   the guest (PRD FR-39, D38; the website promises deletion after about 48 hours).
-- - ops.run_archive keeps the purged runs' telemetry, so the cost, tool and quality views
--   (migration 003) do not lose guest runs from past days.
-- - The job runs every hour at :15, so a guest's data lives 48 to 49 hours.
-- - Owners of a demo dataset are never purged, even if wrongly marked anonymous: 005 would refuse
--   the delete and abort the whole purge, so no guest would be deleted. ops.purge_health (003)
--   reports such an account.
-- Purge order, in one transaction (pg_cron runs each command in its own transaction, and the
-- function call is one statement, so any error rolls back the archive rows and the deletes):
-- 0. Refuse to run if row-level security applies to the caller on any table the purge reads,
--    locks, writes or deletes from (security review L2): under RLS the archive selects would
--    see no rows and archive nothing while the delete still cascades (foreign key actions
--    ignore RLS). Checked before anything is locked, archived or deleted.
-- 1. Lock the guests to delete (FOR UPDATE, in id order). A concurrent insert that references
--    one of them (a rating, a run, a message) waits and then fails its foreign key check, so
--    nothing new is saved between the archive step and the delete (the API answers 401,
--    TD-020).
-- 2. Lock their conversations, then their ratings, then their runs (FOR UPDATE, each in id
--    order; security review L1), so a rating changed or a conversation deleted at the same
--    moment either finishes before the archive step or waits until the purge has committed.
--    This is safe against a conversation delete because both sides lock the conversation row
--    first (the delete locks it before its 009 trigger touches insights, ratings and runs), and
--    against a re-rate because that locks only the rating row. Any API write whose foreign key
--    checks take key-share locks on a conversation or run and then need the user row (a first
--    rating, saving an insight, a question or message insert) can deadlock with the purge;
--    PostgreSQL then rolls back one side within about a second: either the whole purge (the
--    next hourly run retries) or the API request (503, "The service is temporarily
--    unavailable", nothing saved). Keep the conversation lock first if step 2 changes.
-- 3. Archive their ratings, then their runs (ratings first: test_db_guest_purge.py injects a
--    failure into the run archive to prove the ratings roll back).
-- 4. Delete their auth.users rows, by the ids locked in step 1. Every public table cascades on
--    user_id (001); the detach triggers (007 to 009) skip runs of a deleted user; the demo
--    guard (011) is not involved, because guests own no datasets or profiles.
-- Days are UTC dates, as in the 003 views.
-- One transaction with a short lock wait: a failure part-way through rolls back everything,
-- including the record below. Plain "create table": if an older archive exists, this migration
-- fails and rolls back instead of silently keeping the old columns.
begin;

set local lock_timeout = '5s';

-- Guest ratings: day, rating and what produced the answer. No user, run or conversation id, no
-- comment, no question.
create table ops.feedback_archive (
  archived_on date not null default ((now() at time zone 'UTC')::date),
  rated_on date not null,
  rating smallint not null check (rating in (-1, 1)),
  tool_name text not null,
  model text,
  prompt_version text
);

-- Guest runs' telemetry (the public.analysis_runs telemetry columns), one row per purged run.
-- No ids, parameters, results or chart specs.
create table ops.run_archive (
  archived_on date not null default ((now() at time zone 'UTC')::date),
  run_on date not null,
  tool_name text not null,
  status text not null,
  model text,
  effort text,
  prompt_version text,
  input_tokens int,
  output_tokens int,
  est_cost_usd numeric(10,6),
  llm_ms int,
  tool_ms int,
  validation_retries int not null,
  grounding_passed boolean,
  explanation_source text
);

-- Private: RLS on with no policies, and no privileges for the browser roles or service_role
-- (the ops schema itself is already closed to them, 001).
alter table ops.feedback_archive enable row level security;
alter table ops.run_archive enable row level security;
revoke all on ops.feedback_archive, ops.run_archive
  from public, anon, authenticated, service_role;

create or replace function ops.purge_guest_users() returns integer
language plpgsql
security invoker
set search_path = ''
set lock_timeout = '5s'
as $$
declare
  guest_ids uuid[];
  under_rls text;
  today date := (pg_catalog.now() at time zone 'UTC')::date;
  deleted integer;
begin
  -- Step 0: no row-level security for this role on any table the purge touches.
  select pg_catalog.string_agg(t::text, ', ' order by t::text) into under_rls
  from pg_catalog.unnest(array[
    'auth.users', 'public.datasets', 'public.conversations', 'public.answer_feedback',
    'public.analysis_runs', 'ops.feedback_archive', 'ops.run_archive']::regclass[]) as t
  where pg_catalog.row_security_active(t);
  if under_rls is not null then
    raise exception using
      errcode = 'P0001',
      message = pg_catalog.format(
        'ops.purge_guest_users: row-level security applies to role %s on %s; nothing was '
        'purged', current_user, under_rls),
      hint = 'run the purge as a role that bypasses row-level security (postgres)';
  end if;

  -- Step 1: the guests, locked in id order.
  select coalesce(pg_catalog.array_agg(g.id order by g.id), '{}') into guest_ids
  from (
    select u.id
    from auth.users u
    where u.is_anonymous
      and u.created_at < pg_catalog.now() - interval '48 hours'
      and not exists (
        select 1 from public.datasets d where d.user_id = u.id and d.is_demo)
    order by u.id
    for update of u
  ) g;

  if pg_catalog.cardinality(guest_ids) = 0 then
    return 0;
  end if;

  -- Step 2: their conversations, ratings and runs, in that order.
  perform 1 from public.conversations c where c.user_id = any (guest_ids)
    order by c.id for update;
  perform 1 from public.answer_feedback f where f.user_id = any (guest_ids)
    order by f.id for update;
  perform 1 from public.analysis_runs r where r.user_id = any (guest_ids)
    order by r.id for update;

  -- Step 3: archive the ratings, then the runs.
  insert into ops.feedback_archive (archived_on, rated_on, rating, tool_name, model, prompt_version)
  select today, (f.created_at at time zone 'UTC')::date, f.rating, r.tool_name, r.model,
         r.prompt_version
  from public.answer_feedback f
  join public.analysis_runs r on r.id = f.analysis_run_id and r.user_id = f.user_id
  where f.user_id = any (guest_ids);

  insert into ops.run_archive (archived_on, run_on, tool_name, status, model, effort,
                               prompt_version, input_tokens, output_tokens, est_cost_usd, llm_ms,
                               tool_ms, validation_retries, grounding_passed, explanation_source)
  select today, (r.created_at at time zone 'UTC')::date, r.tool_name, r.status, r.model, r.effort,
         r.prompt_version, r.input_tokens, r.output_tokens, r.est_cost_usd, r.llm_ms, r.tool_ms,
         r.validation_retries, r.grounding_passed, r.explanation_source
  from public.analysis_runs r
  where r.user_id = any (guest_ids);

  -- Step 4: delete the locked guests.
  delete from auth.users u where u.id = any (guest_ids);
  get diagnostics deleted = row_count;
  return deleted;
end;
$$;

-- Only the job (and the owner in the SQL editor) runs it; never the browser roles.
revoke all on function ops.purge_guest_users() from public, anon, authenticated, service_role;

-- Every hour at :15 (UTC). cron.schedule with a job name updates an existing job of that name.
-- Stop it at once with: select cron.unschedule('purge-guest-users');
select cron.schedule('purge-guest-users', '15 * * * *', 'select ops.purge_guest_users()');

-- Record this migration.
insert into ops.applied_migrations (name) values ('002_guest_cleanup') on conflict do nothing;

commit;
