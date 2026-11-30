-- ===== RetailInsight AI – migration 001 =====
create extension if not exists pgcrypto;

-- Migration tracking: every migration records itself here (checked by scripts/check_migrations.py).
create schema if not exists ops;
revoke all on schema ops from public, anon, authenticated;
create table if not exists ops.applied_migrations (
  name text primary key,
  applied_at timestamptz not null default now()
);

create or replace function public.set_updated_at() returns trigger
language plpgsql as $$ begin new.updated_at = now(); return new; end $$;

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
  updated_at timestamptz not null default now()
);

-- Datasets and immutable versions (API-written)
create table public.datasets (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  business_profile_id uuid references public.business_profiles(id) on delete set null,
  name text not null,
  original_filename text not null,
  file_type text not null check (file_type in ('csv','xlsx')),
  current_version_id uuid,
  is_demo boolean not null default false,
  status text not null default 'processing' check (status in ('processing','ready','failed')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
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
  title text not null default 'New conversation',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.analysis_runs (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid references public.conversations(id) on delete cascade,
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
  created_at timestamptz not null default now()
);

create table public.messages (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid not null references public.conversations(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null check (role in ('user','assistant')),
  content text not null,
  analysis_run_id uuid references public.analysis_runs(id) on delete set null,
  answer_json jsonb,
  status text not null default 'complete' check (status in ('pending','complete','failed')),
  client_message_id uuid,
  created_at timestamptz not null default now()
);

-- Idempotent questions: a retried or double-submitted question returns the saved answer.
create unique index messages_client_message_id_key on public.messages (conversation_id, client_message_id)
  where client_message_id is not null;

create table public.saved_insights (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  analysis_run_id uuid not null references public.analysis_runs(id) on delete cascade,
  title text not null,
  note text,
  pinned boolean not null default false,
  created_at timestamptz not null default now()
);

create table public.usage_counters (
  user_id uuid not null references auth.users(id) on delete cascade,
  usage_date date not null,
  questions int not null default 0,
  uploads int not null default 0,
  primary key (user_id, usage_date)
);

-- Answer feedback (thumbs up/down with optional comment; written by the API)
create table public.answer_feedback (
  id uuid primary key default gen_random_uuid(),
  analysis_run_id uuid not null references public.analysis_runs(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  rating smallint not null check (rating in (-1, 1)),
  comment text check (char_length(comment) <= 500),
  created_at timestamptz not null default now(),
  unique (analysis_run_id, user_id)
);
create index on public.answer_feedback (user_id);

-- Indexes on foreign keys and common filters
create index on public.datasets (user_id);
create index on public.datasets (is_demo) where is_demo;
create index on public.dataset_versions (dataset_id);
create index on public.dataset_columns (dataset_version_id);
create index on public.conversations (user_id, updated_at desc);
create index on public.conversations (dataset_id);
create index on public.analysis_runs (user_id, created_at desc);
create index on public.analysis_runs (conversation_id);
create index on public.analysis_runs (dataset_version_id);
create index on public.messages (conversation_id, created_at);
create index on public.saved_insights (user_id, created_at desc);
create index on public.saved_insights (analysis_run_id);

create trigger trg_bp_updated before update on public.business_profiles
  for each row execute function public.set_updated_at();
create trigger trg_ds_updated before update on public.datasets
  for each row execute function public.set_updated_at();
create trigger trg_conv_updated before update on public.conversations
  for each row execute function public.set_updated_at();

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

-- Helper: is the current user a guest?
create or replace function public.is_guest() returns boolean
language sql stable as $$
  select coalesce((auth.jwt() ->> 'is_anonymous')::boolean, false)
$$;

-- business_profiles: own row; guests may read the demo profile only
create policy bp_select on public.business_profiles for select to authenticated
  using (user_id = (select auth.uid())
         or exists (select 1 from public.datasets d
                    where d.business_profile_id = business_profiles.id and d.is_demo));
create policy bp_insert on public.business_profiles for insert to authenticated
  with check (user_id = (select auth.uid()) and not public.is_guest());
create policy bp_update on public.business_profiles for update to authenticated
  using (user_id = (select auth.uid()) and not public.is_guest())
  with check (user_id = (select auth.uid()));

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
