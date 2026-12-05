-- ===== RetailInsight AI - migration 005: fix the demo-delete trigger function =====
-- 001's prevent_demo_delete() tested tg_table_name and a table-specific field of OLD in one IF
-- expression. PL/pgSQL evaluates the whole expression, so every delete from datasets
-- (OLD has no dataset_id) or dataset_versions (OLD has no is_demo) failed with UndefinedColumn,
-- and so did deleting a user, which cascades into their datasets. Nested IFs read only the
-- fields of the table that fired the trigger. Same rules, messages and triggers as 001.
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;

create or replace function public.prevent_demo_delete() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_table_name = 'datasets' then
    if old.is_demo then
      raise exception 'demo datasets cannot be deleted; re-seed by adding a new version';
    end if;
  elsif tg_table_name = 'dataset_versions' then
    -- A demo version that never became ready may be deleted, unless a run or the dataset's
    -- current-version link uses it.
    if exists (select 1 from public.datasets d where d.id = old.dataset_id and d.is_demo)
       and (old.status = 'ready'
            or exists (select 1 from public.analysis_runs r where r.dataset_version_id = old.id)
            or exists (select 1 from public.datasets d where d.current_version_id = old.id)) then
      raise exception 'demo dataset versions cannot be deleted; re-seed by adding a new version';
    end if;
  end if;
  return old;
end $$;

-- CREATE OR REPLACE keeps the existing grants; repeat the revoke so the function stays
-- uncallable by browser roles even where 001's revoke was missed.
revoke execute on function public.prevent_demo_delete() from public, anon, authenticated;

-- Record this migration.
insert into ops.applied_migrations (name) values ('005_fix_demo_delete_trigger') on conflict do nothing;

commit;
