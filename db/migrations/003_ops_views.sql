-- ===== RetailInsight AI - migration 003: ops analytics views (private schema) =====
-- Rewritten in step 7.2 (2026-12-27) before it was applied anywhere; apply it after 002, whose
-- archives these views read.
-- - tool_usage, llm_cost and quality read live runs plus ops.run_archive (purged guest runs),
--   so guest runs stay in past days' numbers after the purge. Runs whose conversation or
--   dataset was deleted stay in public.analysis_runs as cleared cost records (007).
-- - feedback_summary reads live ratings plus ops.feedback_archive. The purge moves a rating in
--   one transaction, so it is never counted twice. Ratings deleted with their conversation (007)
--   are in neither.
-- - daily_usage reads live messages only: purged guests and deleted conversations drop out of
--   past days, and user_type is the account's current type (a guest who registered counts as
--   registered). Known limit, tracked in docs/tech-debt.md.
-- - purge_health shows whether the purge job (002) runs and whether guests are overdue.
-- Days are UTC dates.
-- The views run with their owner's rights; the ops schema is closed to the browser roles and
-- service_role (001), and every view's privileges are revoked below as a second barrier.
-- One transaction with a short lock wait; re-running it after a failure is safe.
begin;

set local lock_timeout = '5s';

create schema if not exists ops;
revoke all on schema ops from public, anon, authenticated;

create or replace view ops.daily_usage as
select (m.created_at at time zone 'UTC')::date as day,
       case when u.is_anonymous then 'guest' else 'registered' end as user_type,
       count(distinct m.user_id) as active_users,
       count(*) filter (where m.role = 'user') as questions,
       count(distinct m.conversation_id) as conversations_used
from public.messages m
join auth.users u on u.id = m.user_id
group by 1, 2;

create or replace view ops.tool_usage as
with runs as (
  select (created_at at time zone 'UTC')::date as day, tool_name, status, tool_ms
  from public.analysis_runs
  union all
  select run_on, tool_name, status, tool_ms
  from ops.run_archive
)
select day,
       tool_name,
       count(*) as calls,
       round(avg((status = 'success')::int), 3) as success_rate,
       percentile_cont(0.5) within group (order by tool_ms) as p50_tool_ms,
       percentile_cont(0.9) within group (order by tool_ms) as p90_tool_ms
from runs
group by 1, 2;

create or replace view ops.llm_cost as
with runs as (
  select (created_at at time zone 'UTC')::date as day, model, input_tokens, output_tokens,
         est_cost_usd, llm_ms
  from public.analysis_runs
  union all
  select run_on, model, input_tokens, output_tokens, est_cost_usd, llm_ms
  from ops.run_archive
)
select day,
       model,
       count(*) as runs,
       sum(input_tokens) as input_tokens,
       sum(output_tokens) as output_tokens,
       round(sum(est_cost_usd), 4) as est_cost_usd,
       round(avg(est_cost_usd), 5) as cost_per_run,
       percentile_cont(0.5) within group (order by llm_ms) as p50_llm_ms,
       percentile_cont(0.9) within group (order by llm_ms) as p90_llm_ms
from runs
where model is not null
group by 1, 2;

create or replace view ops.quality as
with runs as (
  select (created_at at time zone 'UTC')::date as day, status, validation_retries,
         grounding_passed, explanation_source
  from public.analysis_runs
  union all
  select run_on, status, validation_retries, grounding_passed, explanation_source
  from ops.run_archive
)
select day,
       count(*) as runs,
       round(avg(grounding_passed::int) filter (where grounding_passed is not null), 3)
         as grounding_pass_rate,
       round(avg((validation_retries > 0)::int), 3) as validation_retry_rate,
       count(*) filter (where status = 'failed') as failed_runs,
       count(*) filter (where status = 'clarification') as clarifications,
       count(*) filter (where status = 'unsupported') as unsupported,
       round(avg((explanation_source = 'template')::int)
             filter (where explanation_source is not null), 3) as template_rate
from runs
group by 1;

-- Feedback: live ratings plus guest ratings archived by the purge job (migration 002).
create or replace view ops.feedback_summary as
with all_feedback as (
  select (f.created_at at time zone 'UTC')::date as day, r.model, r.prompt_version, r.tool_name,
         f.rating
  from public.answer_feedback f
  join public.analysis_runs r on r.id = f.analysis_run_id
  union all
  select rated_on, model, prompt_version, tool_name, rating
  from ops.feedback_archive
)
select day, model, prompt_version, tool_name,
       count(*) as ratings,
       round(avg((rating = 1)::int), 3) as positive_rate
from all_feedback
group by 1, 2, 3, 4;

-- The purge job's health: one row, also when the job is missing (job_active is then null).
-- overdue_guests and skipped_demo_owners should be 0; last_status should be 'succeeded'.
create or replace view ops.purge_health as
select j.active as job_active,
       j.schedule,
       last_run.start_time as last_run_at,
       last_run.status as last_status,
       (select max(d.end_time) from cron.job_run_details d
        where d.jobid = j.jobid and d.status = 'succeeded') as last_success_at,
       (select count(*) from auth.users u
        where u.is_anonymous
          and u.created_at < now() - interval '50 hours'
          and not exists (select 1 from public.datasets d where d.user_id = u.id and d.is_demo))
         as overdue_guests,
       (select count(*) from auth.users u
        where u.is_anonymous
          and u.created_at < now() - interval '48 hours'
          and exists (select 1 from public.datasets d where d.user_id = u.id and d.is_demo))
         as skipped_demo_owners
from (select 1) as one_row
left join cron.job j on j.jobname = 'purge-guest-users'
left join lateral (
  select d.start_time, d.status
  from cron.job_run_details d
  where d.jobid = j.jobid
  order by d.start_time desc
  limit 1
) last_run on true;

revoke all on ops.daily_usage, ops.tool_usage, ops.llm_cost, ops.quality, ops.feedback_summary,
  ops.purge_health
  from public, anon, authenticated, service_role;

-- Record this migration.
insert into ops.applied_migrations (name) values ('003_ops_views') on conflict do nothing;

commit;
