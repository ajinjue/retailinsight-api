-- Run in the DEMO project's SQL editor (read-only query) for /review-feedback.
-- Lists thumbs-down answers on the demo dataset from the last 30 days, live and archived.
-- Only demo-dataset questions may be promoted to the evaluation set, and only after your review.
with live as (
  select f.created_at as rated_at, f.comment, r.tool_name, r.prompt_version,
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
  select rated_at, comment, tool_name, prompt_version, question
  from ops.feedback_archive
  where rating = -1
)
select rated_at::date as day, tool_name, prompt_version, question, comment
from (select * from live union all select * from archived) x
where rated_at > now() - interval '30 days'
order by rated_at desc
limit 100;
