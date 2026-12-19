-- ===== RetailInsight AI - migration 009: detach triggers skip insights of a deleted dataset (TD-047) =====
-- Fixes 007/008. Each statement inside a trigger function runs its own foreign key checks when
-- it ends. In a dataset delete the dataset row is already gone when the cascades (and so these
-- triggers) run. The triggers' "update saved_insights set analysis_run_id = null" touched
-- insights that still point at that dataset; when such an insight row was written earlier in
-- the same transaction, PostgreSQL re-checked saved_insights_dataset_id_fkey and raised a
-- foreign key violation. Those insights are deleted by the saved_insights.dataset_id cascade
-- anyway, so the update now skips them: it touches only insights whose dataset_id is null or
-- whose dataset still exists.
-- The other statements were checked for the same problem (rows written earlier in this
-- transaction, so every foreign key of the updated row is re-checked):
-- - delete from answer_feedback: a delete checks no foreign key of the deleted row, and no
--   table references answer_feedback.
-- - update analysis_runs: user_id -> auth.users exists (the auth.users check skips a user
--   delete's own cascade); the trigger's own link is set to null (nothing to check); the other
--   link is either already null (008: the other trigger ran first) or points at a conversation
--   or version that is still there (that cascade has not run yet).
-- - update saved_insights: user_id -> auth.users exists (same check, i.user_id = r.user_id);
--   analysis_run_id is set to null (nothing to check); dataset_id is the case fixed here.
-- Everything else is unchanged from 008.
begin;

set local lock_timeout = '5s';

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
    and exists (select 1 from auth.users u where u.id = r.user_id)
    and (i.dataset_id is null
         or exists (select 1 from public.datasets d where d.id = i.dataset_id));

  delete from public.answer_feedback f
  using public.analysis_runs r
  where f.analysis_run_id = r.id
    and r.conversation_id = old.id
    and r.user_id = old.user_id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  update public.analysis_runs r
  set conversation_id = null,
      parameters_json = '{}'::jsonb, result_json = null, chart_spec_json = null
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
    and exists (select 1 from auth.users u where u.id = r.user_id)
    and (i.dataset_id is null
         or exists (select 1 from public.datasets d where d.id = i.dataset_id));

  delete from public.answer_feedback f
  using public.analysis_runs r
  where f.analysis_run_id = r.id
    and r.dataset_version_id = old.id
    and exists (select 1 from auth.users u where u.id = r.user_id);

  update public.analysis_runs r
  set dataset_version_id = null,
      parameters_json = '{}'::jsonb, result_json = null, chart_spec_json = null
  where r.dataset_version_id = old.id
    and exists (select 1 from auth.users u where u.id = r.user_id);
  return old;
end $$;

-- create or replace keeps the existing grants; repeated so the file stands on its own.
revoke execute on function public.detach_conversation_runs() from public, anon, authenticated;
revoke execute on function public.detach_version_runs() from public, anon, authenticated;

-- Record this migration.
insert into ops.applied_migrations (name) values ('009_detach_runs_skip_deleted_datasets') on conflict do nothing;

commit;
