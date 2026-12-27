-- ===== RetailInsight AI - migration 011: the demo is read-only in the database (TD-100) =====
-- The shared demo (datasets.is_demo) was guarded only by the code's "not is_demo" filters, and
-- the demo account could change the demo's business profile from a browser. From here on the
-- database refuses every change to the demo's rows unless the change runs in a maintenance
-- transaction (docs/td-100-demo-guard.md, decision 2026-12-27: options B and a widened D):
--   - datasets: a row whose old or new is_demo is true (flag, unflag, rename, switch version,
--     delete);
--   - dataset_versions: a row whose old or new dataset_id is a demo dataset (insert, update,
--     delete, moves in or out);
--   - dataset_columns: a row whose old or new dataset_version_id belongs to a demo dataset;
--   - business_profiles: a row that a demo dataset links to (business_profile_id) or that
--     belongs to a demo dataset's owner (old or new user_id), the profile the API reads for the
--     demo; inserting a profile for such an owner is refused too;
--   - TRUNCATE of any of the four tables while a demo dataset exists.
-- Maintenance: select set_config('retailinsight.demo_maintenance', pg_current_xact_id()::text,
-- true) in the same transaction. The value is that transaction's own id, so a value left over on
-- a pooled server connection never matches another transaction. The setting is ignored for the
-- browser roles (custom settings need no privilege to set), also inside foreign-key cascades,
-- where current_user is the table owner but the session's role setting is still the browser's.
-- 005's delete guards are unchanged and still apply inside maintenance.
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;
-- Short lock wait: the triggers lock four tables the API and the website use.
set local lock_timeout = '5s';

create or replace function public.guard_demo_rows() returns trigger
language plpgsql set search_path = '' as $$
declare
  touches_demo boolean := false;
begin
  -- Nested IFs read only the fields of the table that fired the trigger, and OLD or NEW only
  -- for the operations that have them (the 005 lesson).
  if tg_level = 'STATEMENT' then
    -- TRUNCATE, the only statement-level event these triggers are created for.
    touches_demo := exists (select 1 from public.datasets d where d.is_demo);
  elsif tg_table_name = 'datasets' then
    if tg_op in ('UPDATE', 'DELETE') then
      if old.is_demo then
        touches_demo := true;
      end if;
    end if;
    if tg_op in ('INSERT', 'UPDATE') then
      if new.is_demo then
        touches_demo := true;
      end if;
    end if;
  elsif tg_table_name = 'dataset_versions' then
    if tg_op in ('UPDATE', 'DELETE') then
      touches_demo := exists (
        select 1 from public.datasets d where d.id = old.dataset_id and d.is_demo);
    end if;
    if not touches_demo and tg_op in ('INSERT', 'UPDATE') then
      touches_demo := exists (
        select 1 from public.datasets d where d.id = new.dataset_id and d.is_demo);
    end if;
  elsif tg_table_name = 'dataset_columns' then
    if tg_op in ('UPDATE', 'DELETE') then
      touches_demo := exists (
        select 1 from public.dataset_versions v join public.datasets d on d.id = v.dataset_id
        where v.id = old.dataset_version_id and d.is_demo);
    end if;
    if not touches_demo and tg_op in ('INSERT', 'UPDATE') then
      touches_demo := exists (
        select 1 from public.dataset_versions v join public.datasets d on d.id = v.dataset_id
        where v.id = new.dataset_version_id and d.is_demo);
    end if;
  elsif tg_table_name = 'business_profiles' then
    if tg_op in ('UPDATE', 'DELETE') then
      touches_demo := exists (
        select 1 from public.datasets d
        where d.is_demo and (d.business_profile_id = old.id or d.user_id = old.user_id));
    end if;
    if not touches_demo and tg_op in ('INSERT', 'UPDATE') then
      touches_demo := exists (
        select 1 from public.datasets d
        where d.is_demo and (d.business_profile_id = new.id or d.user_id = new.user_id));
    end if;
  end if;

  if touches_demo and not (
       pg_catalog.current_setting('retailinsight.demo_maintenance', true)
         is not distinct from pg_catalog.pg_current_xact_id()::text
       and current_user::text <> all (array['anon', 'authenticated'])
       and coalesce(pg_catalog.current_setting('role', true), 'none')
             <> all (array['anon', 'authenticated'])) then
    raise exception using
      errcode = 'P0001',
      message = 'the demo is read-only',
      detail = 'demo is read-only',
      hint = 'change the demo only in a maintenance transaction (docs/build-log.md)';
  end if;

  if tg_level = 'STATEMENT' then
    return null;
  elsif tg_op = 'DELETE' then
    return old;
  end if;
  return new;
end $$;

-- Trigger functions are never called directly; the browser roles must not be able to.
revoke execute on function public.guard_demo_rows() from public, anon, authenticated;

-- Row triggers fire in name order: each sorts after 005's *_no_demo_delete (its message stays
-- first for deletes) and before the *_updated and *_zz_detach_runs triggers. Any refusal aborts
-- the whole statement, so the order only decides which message appears.
create or replace trigger trg_ds_read_only_demo
  before insert or update or delete on public.datasets
  for each row execute function public.guard_demo_rows();
create or replace trigger trg_dv_read_only_demo
  before insert or update or delete on public.dataset_versions
  for each row execute function public.guard_demo_rows();
create or replace trigger trg_dc_read_only_demo
  before insert or update or delete on public.dataset_columns
  for each row execute function public.guard_demo_rows();
create or replace trigger trg_bp_read_only_demo
  before insert or update or delete on public.business_profiles
  for each row execute function public.guard_demo_rows();

create or replace trigger trg_ds_read_only_demo_truncate
  before truncate on public.datasets
  for each statement execute function public.guard_demo_rows();
create or replace trigger trg_dv_read_only_demo_truncate
  before truncate on public.dataset_versions
  for each statement execute function public.guard_demo_rows();
create or replace trigger trg_dc_read_only_demo_truncate
  before truncate on public.dataset_columns
  for each statement execute function public.guard_demo_rows();
create or replace trigger trg_bp_read_only_demo_truncate
  before truncate on public.business_profiles
  for each statement execute function public.guard_demo_rows();

-- Record this migration.
insert into ops.applied_migrations (name) values ('011_demo_guard') on conflict do nothing;

commit;
