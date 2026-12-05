-- ===== RetailInsight AI - migration 004: tightenings carried over from Phases 1-2 =====
-- TD-010 version links stay within one dataset; TD-011 indexes that cover the composite foreign
-- keys; TD-012 browser roles lose MAINTAIN and EXECUTE on rls_auto_enable(); TD-015 per-item
-- limits on the profile arrays; TD-016 client_message_id on user messages only, one saved
-- insight per run. Needs PostgreSQL 15+ (column lists in ON DELETE SET NULL) and 17 (MAINTAIN).
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;

-- ----- TD-010: a dataset's current version and a version's parent belong to the same dataset -----
alter table public.dataset_versions
  add constraint dataset_versions_id_dataset_key unique (id, dataset_id);

alter table public.datasets drop constraint datasets_current_version_fk;
alter table public.datasets
  add constraint datasets_current_version_fk foreign key (current_version_id, id)
    references public.dataset_versions (id, dataset_id) on delete set null (current_version_id);

alter table public.dataset_versions drop constraint dataset_versions_parent_version_id_fkey;
alter table public.dataset_versions
  add constraint dataset_versions_parent_fk foreign key (parent_version_id, dataset_id)
    references public.dataset_versions (id, dataset_id) on delete set null (parent_version_id);

-- ----- TD-011 (and the two new keys above): indexes that cover each composite foreign key -----
-- Most replace a single-column index on the key's leading column, which they also serve.
create index analysis_runs_conversation_id_user_id_idx
  on public.analysis_runs (conversation_id, user_id);
drop index public.analysis_runs_conversation_id_idx;

create index messages_conversation_id_user_id_idx on public.messages (conversation_id, user_id);
-- messages_conversation_id_created_at_idx stays: it serves the conversation history order.

create index messages_analysis_run_id_user_id_idx on public.messages (analysis_run_id, user_id);
drop index public.messages_analysis_run_id_idx;

create index datasets_business_profile_id_user_id_idx
  on public.datasets (business_profile_id, user_id);
drop index public.datasets_business_profile_id_idx;

create index datasets_current_version_id_id_idx on public.datasets (current_version_id, id);
drop index public.datasets_current_version_id_idx;

create index dataset_versions_parent_version_id_dataset_id_idx
  on public.dataset_versions (parent_version_id, dataset_id);
drop index public.dataset_versions_parent_version_id_idx;

-- saved_insights (analysis_run_id, user_id): covered by the TD-016 unique constraint below.
drop index public.saved_insights_analysis_run_id_idx;

-- ----- TD-012: privileges -----
-- rls_auto_enable() is Supabase's event-trigger function (SECURITY DEFINER, owned by postgres).
-- Event triggers do not check EXECUTE when they fire, so this only stops browser roles calling it
-- directly. Guarded: a project without the function (for example the demo) must still apply 004.
do $$
begin
  if pg_catalog.to_regprocedure('public.rls_auto_enable()') is not null then
    execute 'revoke execute on function public.rls_auto_enable() from public, anon, authenticated';
  end if;
end $$;

-- MAINTAIN (PostgreSQL 17: VACUUM, ANALYZE, REINDEX, REFRESH, CLUSTER, LOCK) is not in the 001
-- revokes; Supabase grants it to the browser roles on every public table.
revoke maintain
  on public.business_profiles, public.datasets, public.dataset_versions, public.dataset_columns,
     public.conversations, public.analysis_runs, public.messages, public.saved_insights,
     public.usage_counters, public.answer_feedback
  from anon, authenticated;
alter default privileges for role postgres in schema public
  revoke maintain on tables from anon, authenticated;

-- ----- TD-015: each profile array item is non-null, not blank, has no control characters and is
-- at most 80 characters -----
-- These values reach LLM prompts; the API also caps them before building a prompt. NULL items are
-- tested explicitly because bool_and skips NULLs; [:space:] also catches tabs and newlines.
create or replace function public.text_items_ok(items text[], max_len int) returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select coalesce(pg_catalog.bool_and(
           x is not null
           and x operator(pg_catalog.~) '[^[:space:]]'
           and x operator(pg_catalog.!~) '[[:cntrl:]]'
           and pg_catalog.char_length(x) <= max_len), true)
  from pg_catalog.unnest(items) as x
$$;
-- The check constraints run it as the caller, and browsers insert and update their profile.
revoke execute on function public.text_items_ok(text[], int) from public, anon;
grant execute on function public.text_items_ok(text[], int) to authenticated;

alter table public.business_profiles
  add constraint business_profiles_sales_channels_items_check
    check (public.text_items_ok(sales_channels, 80)),
  add constraint business_profiles_product_categories_items_check
    check (public.text_items_ok(product_categories, 80));

-- ----- TD-016: idempotency and duplicate insights -----
-- Only the user's message stores client_message_id (db/CLAUDE.md).
alter table public.messages
  add constraint messages_client_message_id_user_only_check
    check (role = 'user' or client_message_id is null);
-- One saved insight per run (a double click must not save two copies). The unique index also
-- covers saved_insights_run_user_fk.
alter table public.saved_insights
  add constraint saved_insights_run_user_key unique (analysis_run_id, user_id);

-- Record this migration.
insert into ops.applied_migrations (name) values ('004_tightenings') on conflict do nothing;

commit;
