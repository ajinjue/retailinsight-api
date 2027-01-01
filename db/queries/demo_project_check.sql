-- Demo project options check, before migration 001 (docs/step-8-2-demo-database.md, step A1).
-- Read-only. Run it in the NEW demo project's SQL editor. One row per check: what the project
-- has, what the migrations expect, and OK or CHECK. The runbook says what to do for each CHECK.
-- On the development project (already migrated and in use) the "empty" rows show CHECK; that is
-- expected there.
with def_tables as (
  -- default privileges that tables created by postgres (the SQL editor's role) receive in public
  select x.grantee::regrole::text as grantee, x.privilege_type
  from pg_default_acl d
  join pg_namespace n on n.oid = d.defaclnamespace
  cross join lateral aclexplode(d.defaclacl) x
  where pg_get_userbyid(d.defaclrole) = 'postgres' and n.nspname = 'public'
    and d.defaclobjtype = 'r'
),
checks(n, item, value, expected, ok) as (
  select 1, 'SQL editor role', current_user::text, 'postgres',
         current_user = 'postgres'
  union all
  select 2, 'PostgreSQL version', current_setting('server_version'), '17.x (dev: 17.12)',
         current_setting('server_version') like '17.%'
  union all
  select 3, 'pg_cron available', (exists (select 1 from pg_available_extensions
                                          where name = 'pg_cron'))::text, 'true',
         exists (select 1 from pg_available_extensions where name = 'pg_cron')
  union all
  select 4, 'pg_cron installed', (exists (select 1 from pg_extension
                                          where extname = 'pg_cron'))::text,
         'false before step A2, true after', true
  union all
  select 5, 'automatic RLS (event trigger ensure_rls)',
         (exists (select 1 from pg_event_trigger where evtname = 'ensure_rls'))::text,
         'true on dev; false is acceptable', true
  union all
  select 6, 'public.rls_auto_enable() exists',
         (to_regprocedure('public.rls_auto_enable()') is not null)::text,
         'true on dev; 004 handles false', true
  union all
  select 7, 'anon: USAGE on schema public',
         has_schema_privilege('anon', 'public', 'USAGE')::text, 'true',
         has_schema_privilege('anon', 'public', 'USAGE')
  union all
  select 8, 'authenticated: USAGE on schema public',
         has_schema_privilege('authenticated', 'public', 'USAGE')::text, 'true',
         has_schema_privilege('authenticated', 'public', 'USAGE')
  union all
  select 9, 'new tables: default privileges of anon',
         coalesce((select string_agg(privilege_type, ',' order by privilege_type)
                   from def_tables where grantee = 'anon'), '(none)'),
         'includes SELECT (001 and 004 revoke the rest)',
         exists (select 1 from def_tables where grantee = 'anon' and privilege_type = 'SELECT')
  union all
  select 10, 'new tables: default privileges of authenticated',
         coalesce((select string_agg(privilege_type, ',' order by privilege_type)
                   from def_tables where grantee = 'authenticated'), '(none)'),
         'includes SELECT (001 and 004 revoke the rest)',
         exists (select 1 from def_tables
                 where grantee = 'authenticated' and privilege_type = 'SELECT')
  union all
  select 11, 'new tables: default privileges of service_role',
         coalesce((select string_agg(privilege_type, ',' order by privilege_type)
                   from def_tables where grantee = 'service_role'), '(none)'),
         'includes SELECT, INSERT, UPDATE, DELETE',
         (select count(distinct privilege_type) from def_tables
          where grantee = 'service_role'
            and privilege_type in ('SELECT', 'INSERT', 'UPDATE', 'DELETE')) = 4
  union all
  select 12, 'max_connections', current_setting('max_connections'), '60 on dev (information)',
         true
  union all
  select 13, 'empty: tables in public',
         (select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace
          where n.nspname = 'public' and c.relkind in ('r', 'v', 'p'))::text, '0',
         not exists (select 1 from pg_class c join pg_namespace n on n.oid = c.relnamespace
                     where n.nspname = 'public' and c.relkind in ('r', 'v', 'p'))
  union all
  select 14, 'empty: schema ops', (to_regnamespace('ops') is not null)::text, 'false',
         to_regnamespace('ops') is null
  union all
  select 15, 'empty: storage buckets', (select count(*) from storage.buckets)::text, '0',
         not exists (select 1 from storage.buckets)
  union all
  select 16, 'empty: users', (select count(*) from auth.users)::text, '0',
         not exists (select 1 from auth.users)
)
select n, item, value, expected, case when ok then 'OK' else 'CHECK' end as result
from checks
order by n;
