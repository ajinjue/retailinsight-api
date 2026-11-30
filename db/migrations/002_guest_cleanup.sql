-- RetailInsight AI - migration 002: purge guest users after 48 hours (needs pg_cron).
-- Guest feedback is archived first, without user ids, so ratings are not lost with the purge.
-- Only guest (demo-dataset) feedback is archived; registered users' data is never copied.

create table if not exists ops.feedback_archive (
  archived_at timestamptz not null default now(),
  rated_at timestamptz not null,
  rating smallint not null,
  comment text,
  question text,
  tool_name text,
  model text,
  prompt_version text
);

create or replace function ops.purge_guest_users() returns void
language plpgsql
set search_path = ''
as $$
begin
  insert into ops.feedback_archive (rated_at, rating, comment, question, tool_name, model, prompt_version)
  select f.created_at, f.rating, f.comment, q.content, r.tool_name, r.model, r.prompt_version
  from public.answer_feedback f
  join public.analysis_runs r on r.id = f.analysis_run_id
  join auth.users u on u.id = f.user_id
  left join lateral (
    select m.content
    from public.messages m
    where m.conversation_id = r.conversation_id
      and m.role = 'user'
      and m.created_at <= r.created_at
    order by m.created_at desc
    limit 1
  ) q on true
  where u.is_anonymous = true
    and u.created_at < now() - interval '48 hours';

  delete from auth.users
  where is_anonymous = true
    and created_at < now() - interval '48 hours';
end;
$$;

revoke all on function ops.purge_guest_users() from public, anon, authenticated;

select cron.schedule('purge-guest-users', '15 3 * * *', $$ select ops.purge_guest_users() $$);

-- Record this migration.
insert into ops.applied_migrations (name) values ('002_guest_cleanup') on conflict do nothing;
