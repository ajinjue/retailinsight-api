-- ===== RetailInsight AI - migration 008: detach triggers also clear the run's link (TD-047) =====
-- Fixes 007. A dataset delete cascades to dataset_versions and to conversations in one
-- statement; the cascades run in the order of their foreign keys' action triggers (on the
-- development database the versions cascade runs first). The foreign keys' own SET NULL
-- actions on analysis_runs are queued until the end of that statement. So with 007:
-- 1. the versions cascade deleted the version; detach_version_runs() cleared the run's text
--    but left dataset_version_id pointing at the deleted version;
-- 2. the conversations cascade then ran detach_conversation_runs(), which updated the same
--    run again; because the row was already modified in this transaction, PostgreSQL
--    re-checked analysis_runs_dataset_version_id_fkey and raised a foreign key violation.
-- Every dataset delete with a conversation run failed.
-- Fix: each function clears its own link in the same UPDATE that clears the text
-- (detach_version_runs sets dataset_version_id = null, detach_conversation_runs sets
-- conversation_id = null). Whichever cascade runs first, the second UPDATE then sees a null
-- link for the deleted parent, and a non-null link only to a parent that still exists.
-- The queued SET NULL actions later find nothing to change.
-- Everything else in 007 is unchanged: same ownership scope, the auth.users check that skips
-- a user delete's own cascade, security invoker, empty search_path and revoked execute.
-- The triggers keep their names and order (the demo guard trg_dv_no_demo_delete fires first).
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
    and exists (select 1 from auth.users u where u.id = r.user_id);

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
    and exists (select 1 from auth.users u where u.id = r.user_id);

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
insert into ops.applied_migrations (name) values ('008_detach_runs_clear_links') on conflict do nothing;

commit;
