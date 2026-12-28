-- Run in the DEMO project's SQL editor (read-only query) for /review-feedback.
-- Lists thumbs-down answers on the demo dataset from the last 30 days, live and archived.
-- Only demo-dataset questions may be promoted to the evaluation set, and only after your review.
-- Archived guest ratings (migration 002) keep no question or comment, so they show only the
-- day, tool and prompt version; a guest's text is readable here for about 48 hours.
with live as (
  select (f.created_at at time zone 'UTC')::date as rated_on, f.comment, r.tool_name, r.prompt_version,
         (select m.content from public.messages m
          where m.conversation_id = r.conversation_id and m.role = 'user'
            and m.created_at <= r.created_at
          order by m.created_at desc limit 1) as question
  from public.answer_feedback f
  join public.analysis_runs r on r.id = f.analysis_run_id
  join public.dataset_versions v on v.id = r.dataset_version_id
  join public.datasets d on d.id = v.dataset_id
  where f.rating = -1 and d.is_demo
),
archived as (
  select rated_on, null::text as comment, tool_name, prompt_version, null::text as question
  from ops.feedback_archive
  where rating = -1
)
select rated_on as day, tool_name, prompt_version, question, comment
from (select * from live union all select * from archived) x
where rated_on > (now() at time zone 'UTC')::date - 30
order by rated_on desc
limit 100;
