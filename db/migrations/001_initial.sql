-- ===== RetailInsight AI – migration 001 =====
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;

-- Migration tracking: every migration records itself here (checked by scripts/check_migrations.py).
create schema if not exists ops;
revoke all on schema ops from public, anon, authenticated;
create table if not exists ops.applied_migrations (
  name text primary key,
  applied_at timestamptz not null default now()
);

create or replace function public.set_updated_at() returns trigger
language plpgsql set search_path = '' as $$
begin new.updated_at = pg_catalog.now(); return new; end $$;

-- Business profiles (browser-writable, own row only)
create table public.business_profiles (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null unique references auth.users(id) on delete cascade,
  business_name text not null check (char_length(business_name) between 1 and 120),
  business_type text check (char_length(business_type) <= 80),
  industry text check (char_length(industry) <= 80),
  sales_channels text[] not null default '{}' check (cardinality(sales_channels) <= 10),
  country text check (char_length(country) <= 80),
  region text check (char_length(region) <= 80),
  currency char(3) not null default 'CAD' check (currency ~ '^[A-Z]{3}$'),
  locale text not null default 'en-CA' check (locale in ('en-CA', 'fr-CA', 'en-US', 'en-GB')),
  timezone text not null default 'America/Toronto' check (char_length(timezone) <= 64),
  product_categories text[] not null default '{}' check (cardinality(product_categories) <= 30),
  goals text check (char_length(goals) <= 1000),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  -- Target of datasets_bp_user_fk: a dataset can only link to its owner's profile.
  constraint business_profiles_id_user_key unique (id, user_id)
);

-- Datasets and immutable versions (API-written)
create table public.datasets (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  business_profile_id uuid,
  name text not null check (char_length(name) between 1 and 200),
  original_filename text not null check (char_length(original_filename) between 1 and 255),
  file_type text not null check (file_type in ('csv','xlsx')),
  current_version_id uuid,
  is_demo boolean not null default false,
  status text not null default 'processing' check (status in ('processing','ready','failed')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  -- A dataset links only to its owner's profile (bp_select shows demo-linked profiles to everyone).
  -- Deleting the profile clears only the link (needs PostgreSQL 15+ for the column list).
  constraint datasets_bp_user_fk foreign key (business_profile_id, user_id)
    references public.business_profiles (id, user_id) on delete set null (business_profile_id)
);

create table public.dataset_versions (
  id uuid primary key default gen_random_uuid(),
  dataset_id uuid not null references public.datasets(id) on delete cascade,
  version_no int not null check (version_no >= 1),
  parent_version_id uuid references public.dataset_versions(id) on delete set null,
  kind text not null check (kind in ('original','prepared')),
  original_path text,
  parquet_path text,
  row_count int,
  column_count int,
  file_size_bytes bigint,
  profile_json jsonb,
  prep_steps_json jsonb,
  status text not null default 'processing' check (status in ('processing','ready','failed')),
  error_message text,
  created_at timestamptz not null default now(),
  unique (dataset_id, version_no)
);

alter table public.datasets
  add constraint datasets_current_version_fk
  foreign key (current_version_id) references public.dataset_versions(id) on delete set null;

create table public.dataset_columns (
  id uuid primary key default gen_random_uuid(),
  dataset_version_id uuid not null references public.dataset_versions(id) on delete cascade,
  position int not null,
  column_name text not null,
  source_name text,
  inferred_type text not null,
  suggested_role text,
  role_confidence numeric(4,3),
  confirmed_role text check (confirmed_role in ('date','revenue','net_revenue','quantity','unit_price',
    'discount','cost','profit','margin','product','category','channel','location','attribute',
    'identifier','other')),
  description text,
  unit text,
  is_derived boolean not null default false,
  derivation_json jsonb,
  null_count int,
  distinct_count int,
  sample_values_json jsonb,
  unique (dataset_version_id, column_name)
);

-- Conversations, runs, messages, insights, usage (API-written)
create table public.conversations (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  dataset_id uuid not null references public.datasets(id) on delete cascade,
  title text not null default 'New conversation' check (char_length(title) between 1 and 200),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  -- Target of the composite foreign keys that make child rows share the conversation's owner.
  constraint conversations_id_user_key unique (id, user_id)
);

create table public.analysis_runs (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid,
  user_id uuid not null references auth.users(id) on delete cascade,
  dataset_version_id uuid not null references public.dataset_versions(id) on delete cascade,
  tool_name text not null,
  parameters_json jsonb not null default '{}',
  result_json jsonb,
  chart_spec_json jsonb,
  status text not null check (status in ('success','failed','clarification','unsupported')),
  model text,
  effort text,
  prompt_version text,
  input_tokens int,
  output_tokens int,
  est_cost_usd numeric(10,6),
  llm_ms int,
  tool_ms int,
  validation_retries int not null default 0,
  grounding_passed boolean,
  explanation_source text check (explanation_source in ('ai', 'template')),
  created_at timestamptz not null default now(),
  -- A run belongs to the same user as its conversation (a null conversation_id skips the check).
  constraint analysis_runs_conv_user_fk foreign key (conversation_id, user_id)
    references public.conversations (id, user_id) on delete cascade,
  constraint analysis_runs_id_user_key unique (id, user_id)
);

create table public.messages (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid not null,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check (role in ('user','assistant')),
  -- Questions are user-entered and bounded; answers are written by the API.
  content text not null check (role = 'assistant' or char_length(content) between 1 and 2000),
  analysis_run_id uuid,
  answer_json jsonb,
  status text not null default 'complete' check (status in ('pending','complete','failed')),
  client_message_id uuid,
  created_at timestamptz not null default now(),
  -- A message belongs to the same user as its conversation and its run. Deleting the run clears
  -- only the link, since user_id is not null (needs PostgreSQL 15+ for the column list).
  constraint messages_conv_user_fk foreign key (conversation_id, user_id)
    references public.conversations (id, user_id) on delete cascade,
  constraint messages_run_user_fk foreign key (analysis_run_id, user_id)
    references public.analysis_runs (id, user_id) on delete set null (analysis_run_id)
);

-- Idempotent questions: a retried or double-submitted question returns the saved answer.
-- Only the user's message stores client_message_id, never the assistant's answer (db/CLAUDE.md).
create unique index messages_client_message_id_key on public.messages (conversation_id, client_message_id)
  where client_message_id is not null;

create table public.saved_insights (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  analysis_run_id uuid not null,
  title text not null check (char_length(title) between 1 and 120),
  note text check (char_length(note) <= 1000),
  pinned boolean not null default false,
  created_at timestamptz not null default now(),
  -- An insight belongs to the same user as its run.
  constraint saved_insights_run_user_fk foreign key (analysis_run_id, user_id)
    references public.analysis_runs (id, user_id) on delete cascade
);

create table public.usage_counters (
  user_id uuid not null references auth.users(id) on delete cascade,
  usage_date date not null,
  questions int not null default 0 check (questions >= 0),
  uploads int not null default 0 check (uploads >= 0),
  primary key (user_id, usage_date)
);

-- Answer feedback (thumbs up/down with optional comment; written by the API)
create table public.answer_feedback (
  id uuid primary key default gen_random_uuid(),
  analysis_run_id uuid not null,
  user_id uuid not null references auth.users(id) on delete cascade,
  rating smallint not null check (rating in (-1, 1)),
  comment text check (char_length(comment) <= 500),
  created_at timestamptz not null default now(),
  unique (analysis_run_id, user_id),
  -- Feedback belongs to the same user as its run.
  constraint answer_feedback_run_user_fk foreign key (analysis_run_id, user_id)
    references public.analysis_runs (id, user_id) on delete cascade
);
create index on public.answer_feedback (user_id);

-- Indexes on foreign keys and common filters
create index on public.datasets (user_id);
create index on public.datasets (is_demo) where is_demo;
create index on public.datasets (business_profile_id);
create index on public.datasets (current_version_id);
create index on public.dataset_versions (dataset_id);
create index on public.dataset_versions (parent_version_id);
create index on public.dataset_columns (dataset_version_id);
create index on public.conversations (user_id, updated_at desc);
create index on public.conversations (dataset_id);
create index on public.analysis_runs (user_id, created_at desc);
create index on public.analysis_runs (conversation_id);
create index on public.analysis_runs (dataset_version_id);
create index on public.messages (conversation_id, created_at);
create index on public.messages (user_id);
create index on public.messages (analysis_run_id);
create index on public.saved_insights (user_id, created_at desc);
create index on public.saved_insights (analysis_run_id);

create trigger trg_bp_updated before update on public.business_profiles
  for each row execute function public.set_updated_at();
create trigger trg_ds_updated before update on public.datasets
  for each row execute function public.set_updated_at();
create trigger trg_conv_updated before update on public.conversations
  for each row execute function public.set_updated_at();

-- The demo dataset is shared: deleting it (or a version) would cascade into every user's
-- conversations, runs and feedback. Re-seed the demo by adding a new version, never by deleting.
-- A demo version that never became ready (a failed re-seed) may be deleted, so no partial state
-- is left behind, but only if no analysis run uses it and it is not the current version.
create or replace function public.prevent_demo_delete() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_table_name = 'datasets' and old.is_demo then
    raise exception 'demo datasets cannot be deleted; re-seed by adding a new version';
  elsif tg_table_name = 'dataset_versions'
        and exists (select 1 from public.datasets d where d.id = old.dataset_id and d.is_demo)
        and (old.status = 'ready'
             or exists (select 1 from public.analysis_runs r where r.dataset_version_id = old.id)
             or exists (select 1 from public.datasets d where d.current_version_id = old.id)) then
    raise exception 'demo dataset versions cannot be deleted; re-seed by adding a new version';
  end if;
  return old;
end $$;
create trigger trg_ds_no_demo_delete before delete on public.datasets
  for each row execute function public.prevent_demo_delete();
create trigger trg_dv_no_demo_delete before delete on public.dataset_versions
  for each row execute function public.prevent_demo_delete();

-- ===== Row Level Security =====
alter table public.business_profiles enable row level security;
alter table public.datasets enable row level security;
alter table public.dataset_versions enable row level security;
alter table public.dataset_columns enable row level security;
alter table public.conversations enable row level security;
alter table public.analysis_runs enable row level security;
alter table public.messages enable row level security;
alter table public.saved_insights enable row level security;
alter table public.usage_counters enable row level security;
alter table public.answer_feedback enable row level security;

-- ===== Table privileges (a second barrier behind RLS) =====
-- Supabase grants every privilege on new public tables to anon and authenticated. Only
-- business_profiles is browser-writable.
revoke insert, update, delete, truncate, references, trigger
  on public.datasets, public.dataset_versions, public.dataset_columns, public.conversations,
     public.analysis_runs, public.messages, public.saved_insights, public.usage_counters,
     public.answer_feedback
  from anon, authenticated;
revoke insert, update, delete, truncate, references, trigger
  on public.business_profiles from anon;
revoke insert, update, delete, truncate, references, trigger
  on public.business_profiles from authenticated;
-- Browsers insert their own row once, then update the profile fields only; never id or the
-- timestamps, and user_id only on insert (bp_insert binds it to auth.uid()).
grant insert (user_id, business_name, business_type, industry, sales_channels, country, region,
              currency, locale, timezone, product_categories, goals)
  on public.business_profiles to authenticated;
grant update (business_name, business_type, industry, sales_channels, country, region, currency,
              locale, timezone, product_categories, goals)
  on public.business_profiles to authenticated;
-- Tables created later by postgres start with no browser write privileges; a future
-- browser-writable table needs an explicit grant.
alter default privileges for role postgres in schema public
  revoke insert, update, delete, truncate, references, trigger on tables from anon, authenticated;

-- Helper: is the current user a guest?
create or replace function public.is_guest() returns boolean
language sql stable set search_path = '' as $$
  select coalesce((auth.jwt() ->> 'is_anonymous')::boolean, false)
$$;

-- Function privileges: trigger functions are never called directly. is_guest stays executable
-- by authenticated, because the bp_insert and bp_update policies run it as the caller.
revoke execute on function public.set_updated_at(), public.prevent_demo_delete()
  from public, anon, authenticated;
revoke execute on function public.is_guest() from public, anon;
grant execute on function public.is_guest() to authenticated;
-- Functions created later by postgres are not callable by browser roles (for example through
-- /rest/v1/rpc) without an explicit grant; a future policy helper needs grant execute.
alter default privileges for role postgres in schema public
  revoke execute on functions from public, anon, authenticated;

-- business_profiles: own row; guests may read the demo profile only
create policy bp_select on public.business_profiles for select to authenticated
  using (user_id = (select auth.uid())
         or exists (select 1 from public.datasets d
                    where d.business_profile_id = business_profiles.id and d.is_demo));
create policy bp_insert on public.business_profiles for insert to authenticated
  with check (user_id = (select auth.uid()) and not public.is_guest());
create policy bp_update on public.business_profiles for update to authenticated
  using (user_id = (select auth.uid()) and not public.is_guest())
  with check (user_id = (select auth.uid()) and not public.is_guest());

-- datasets, versions, columns: read own or demo (writes only via the API)
create policy ds_select on public.datasets for select to authenticated
  using (user_id = (select auth.uid()) or is_demo);
create policy dv_select on public.dataset_versions for select to authenticated
  using (exists (select 1 from public.datasets d where d.id = dataset_versions.dataset_id
                 and (d.user_id = (select auth.uid()) or d.is_demo)));
create policy dc_select on public.dataset_columns for select to authenticated
  using (exists (select 1 from public.dataset_versions v
                 join public.datasets d on d.id = v.dataset_id
                 where v.id = dataset_columns.dataset_version_id
                 and (d.user_id = (select auth.uid()) or d.is_demo)));

-- user-owned history: read own rows only (writes only via the API)
create policy conv_select on public.conversations for select to authenticated
  using (user_id = (select auth.uid()));
create policy run_select on public.analysis_runs for select to authenticated
  using (user_id = (select auth.uid()));
create policy msg_select on public.messages for select to authenticated
  using (user_id = (select auth.uid()));
create policy ins_select on public.saved_insights for select to authenticated
  using (user_id = (select auth.uid()));
create policy use_select on public.usage_counters for select to authenticated
  using (user_id = (select auth.uid()));
create policy fb_select on public.answer_feedback for select to authenticated
  using (user_id = (select auth.uid()));

-- ===== Private storage bucket (API access only; no storage policies for browsers) =====
insert into storage.buckets (id, name, public, file_size_limit)
values ('datasets', 'datasets', false, 10485760)
on conflict (id) do nothing;

-- Record this migration.
insert into ops.applied_migrations (name) values ('001_initial') on conflict do nothing;

commit;
