-- ===== RetailInsight AI - migration 007: insights and cost records survive deletes (TD-047) =====
-- Before: deleting a conversation cascaded to its analysis runs and, through them, to the saved
-- insights and ratings of those runs; deleting a dataset did the same through its versions.
-- The runs are also the cost records (ops.llm_cost, ops.tool_usage, ops.quality).
-- Owner decisions (2026-12-19):
-- - Conversation deleted: its saved insights stay, with their own copy of the answer
--   (saved_insights.answer_json) and analysis_run_id set to null. Its ratings (answer_feedback)
--   are deleted. Its runs stay with conversation_id set to null and keep only their telemetry
--   (model, effort, prompt version, tool, tokens, cost, latency, retries, grounding, status,
--   dates); parameters_json becomes '{}', result_json and chart_spec_json null. The question
--   text is in public.messages, which are still deleted.
-- - Dataset deleted: its saved insights are deleted (saved_insights.dataset_id cascades). Its
--   runs stay as above, with dataset_version_id set to null.
-- - User deleted (including the 48-hour guest purge): everything of theirs is still deleted.
--   The triggers below skip runs whose user row is already gone, so a user delete does not
--   clear rows its own cascade deletes later in the same statement. (The foreign keys' own
--   SET NULL actions may still update such a row first; each cascade step is its own command,
--   so that is harmless.)
-- Expand step of expand-contract (db/CLAUDE.md): columns are added and constraints relaxed;
-- nothing is renamed or dropped. A later migration makes saved_insights.answer_json and
-- dataset_id NOT NULL, once the insights API writes them (Phase 6).
-- One transaction: a failure part-way through rolls back everything, including the record below.
-- lock_timeout makes the migration fail and roll back instead of queueing behind a long
-- transaction; re-running it after a failure is safe.
begin;

set local lock_timeout = '5s';

-- ----- saved_insights: own copy of the answer, dataset link, nullable run link -----
-- answer_json: the assistant message's answer_json at save time (the whole QuestionResponse:
-- sanitised text, result rows capped at 50, chart spec and provenance). Written by the API.
-- dataset_id: a plain foreign key, not a composite owner key, because an insight on the demo
-- dataset belongs to a user other than the dataset's owner. Demo datasets cannot be deleted
-- (public.prevent_demo_delete), so only a user's own dataset delete removes insights this way.
alter table public.saved_insights
  add column answer_json jsonb
    constraint saved_insights_answer_json_object_check
    check (answer_json is null or jsonb_typeof(answer_json) = 'object'),
  add column dataset_id uuid
    constraint saved_insights_dataset_id_fkey
    references public.datasets(id) on delete cascade,
  alter column analysis_run_id drop not null;

create index saved_insights_dataset_id_idx on public.saved_insights (dataset_id);

-- Deleting a run clears only the insight's link; user_id is not null, so it is not in the
-- column list (PostgreSQL 15+, as messages_run_user_fk in 001). The unique constraint
-- saved_insights_run_user_key stays: NULL links never collide.
alter table public.saved_insights
  drop constraint saved_insights_run_user_fk,
  add constraint saved_insights_run_user_fk foreign key (analysis_run_id, user_id)
    references public.analysis_runs (id, user_id) on delete set null (analysis_run_id);

-- Backfill existing insights (none on the development database on 2026-12-19).
update public.saved_insights i
set dataset_id = v.dataset_id
from public.analysis_runs r
join public.dataset_versions v on v.id = r.dataset_version_id
where r.id = i.analysis_run_id
  and i.dataset_id is null;

update public.saved_insights i
set answer_json = (
  select m.answer_json
  from public.messages m
  where m.analysis_run_id = i.analysis_run_id
    and m.user_id = i.user_id
    and m.role = 'assistant'
    and jsonb_typeof(m.answer_json) = 'object'
  order by m.created_at desc
  limit 1)
where i.answer_json is null
  and i.analysis_run_id is not null;

-- ----- analysis_runs: a deleted conversation or dataset version clears only the link -----
alter table public.analysis_runs
  alter column dataset_version_id drop not null;

alter table public.analysis_runs
  drop constraint analysis_runs_conv_user_fk,
  add constraint analysis_runs_conv_user_fk foreign key (conversation_id, user_id)
    references public.conversations (id, user_id) on delete set null (conversation_id),
  drop constraint analysis_runs_dataset_version_id_fkey,
  add constraint analysis_runs_dataset_version_id_fkey foreign key (dataset_version_id)
    references public.dataset_versions(id) on delete set null;

-- ----- Detach runs: unlink their insights, delete their ratings, clear their text -----
-- The run itself stays (a cost record), so the insight's ON DELETE SET NULL never fires; the
-- triggers clear the link themselves (owner decision: the insight's run link becomes empty).
-- One function per table, so neither reads a field the other table's OLD row lacks (the
-- migration 005 lesson). Both run BEFORE DELETE, while the runs still point at the row.
-- The exists() on auth.users skips runs whose user is being deleted: in a user delete the
-- cascades run after the user row is gone (each cascade step is a later command that sees it
-- deleted), so those runs are left for the cascade to delete.
-- Both functions run with the caller's rights and read auth.users: the API's database role
-- and the table owner that runs cascades (postgres) can read it.
create or replace function public.detach_conversation_runs() returns trigger
language plpgsql set search_path = '' as $$
begin
  update public.saved_insights i
  set analysis_run_id = null
  from public.analysis_runs r
  where i.analysis_run_id = r.id
    and i.user_id = r.user_id
    and r.conversation_id = old.id
    and r.user_id = old.user_id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  delete from public.answer_feedback f
  using public.analysis_runs r
  where f.analysis_run_id = r.id
    and r.conversation_id = old.id
    and r.user_id = old.user_id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  update public.analysis_runs r
  set parameters_json = '{}'::jsonb, result_json = null, chart_spec_json = null
  where r.conversation_id = old.id
    and r.user_id = old.user_id
    and exists (select 1 from auth.users u where u.id = r.user_id);
  return old;
end $$;

create or replace function public.detach_version_runs() returns trigger
language plpgsql set search_path = '' as $$
begin
  update public.saved_insights i
  set analysis_run_id = null
  from public.analysis_runs r
  where i.analysis_run_id = r.id
    and i.user_id = r.user_id
    and r.dataset_version_id = old.id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  delete from public.answer_feedback f
  using public.analysis_runs r
  where f.analysis_run_id = r.id
    and r.dataset_version_id = old.id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  update public.analysis_runs r
  set parameters_json = '{}'::jsonb, result_json = null, chart_spec_json = null
  where r.dataset_version_id = old.id
    and exists (select 1 from auth.users u where u.id = r.user_id);
  return old;
end $$;

-- Trigger functions run only from their triggers; no role calls them directly.
revoke execute on function public.detach_conversation_runs() from public, anon, authenticated;
revoke execute on function public.detach_version_runs() from public, anon, authenticated;

-- Triggers on the same event fire in name order. The "zz" names make the demo guard
-- (trg_dv_no_demo_delete) refuse a demo version delete before any run is touched.
create or replace trigger trg_conv_zz_detach_runs before delete on public.conversations
  for each row execute function public.detach_conversation_runs();
create or replace trigger trg_dv_zz_detach_runs before delete on public.dataset_versions
  for each row execute function public.detach_version_runs();

-- Record this migration.
insert into ops.applied_migrations (name) values ('007_insights_survive_deletes') on conflict do nothing;

commit;
