-- RetailInsight AI - migration 003: ops analytics views (private schema).
create schema if not exists ops;
revoke all on schema ops from public, anon, authenticated;

create or replace view ops.daily_usage as
select m.created_at::date as day,
       case when u.is_anonymous then 'guest' else 'registered' end as user_type,
       count(distinct m.user_id) as active_users,
       count(*) filter (where m.role = 'user') as questions,
       count(distinct m.conversation_id) as conversations_used
from public.messages m
join auth.users u on u.id = m.user_id
group by 1, 2;

create or replace view ops.tool_usage as
select created_at::date as day,
       tool_name,
       count(*) as calls,
       round(avg((status = 'success')::int), 3) as success_rate,
       percentile_cont(0.5) within group (order by tool_ms) as p50_tool_ms,
       percentile_cont(0.9) within group (order by tool_ms) as p90_tool_ms
from public.analysis_runs
group by 1, 2;

create or replace view ops.llm_cost as
select created_at::date as day,
       model,
       count(*) as runs,
       sum(input_tokens) as input_tokens,
       sum(output_tokens) as output_tokens,
       round(sum(est_cost_usd), 4) as est_cost_usd,
       round(avg(est_cost_usd), 5) as cost_per_run,
       percentile_cont(0.5) within group (order by llm_ms) as p50_llm_ms,
       percentile_cont(0.9) within group (order by llm_ms) as p90_llm_ms
from public.analysis_runs
where model is not null
group by 1, 2;

create or replace view ops.quality as
select created_at::date as day,
       count(*) as runs,
       round(avg(grounding_passed::int) filter (where grounding_passed is not null), 3)
         as grounding_pass_rate,
       round(avg((validation_retries > 0)::int), 3) as validation_retry_rate,
       count(*) filter (where status = 'failed') as failed_runs,
       count(*) filter (where status = 'clarification') as clarifications,
       count(*) filter (where status = 'unsupported') as unsupported,
       round(avg((explanation_source = 'template')::int)
             filter (where explanation_source is not null), 3) as template_rate
from public.analysis_runs
group by 1;

-- Feedback: live ratings plus guest ratings archived by the purge job (migration 002).
create or replace view ops.feedback_summary as
with all_feedback as (
  select f.created_at::date as day, r.model, r.prompt_version, r.tool_name, f.rating
  from public.answer_feedback f
  join public.analysis_runs r on r.id = f.analysis_run_id
  union all
  select rated_at::date, model, prompt_version, tool_name, rating
  from ops.feedback_archive
)
select day, model, prompt_version, tool_name,
       count(*) as ratings,
       round(avg((rating = 1)::int), 3) as positive_rate
from all_feedback
group by 1, 2, 3, 4;

-- Record this migration.
insert into ops.applied_migrations (name) values ('003_ops_views') on conflict do nothing;
