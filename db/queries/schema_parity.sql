-- Schema parity: one row per object, to compare the demo project with the development project.
-- Read-only. Run it in each project's SQL editor, export each result as CSV, and compare the two
-- files with Compare-Object (docs/step-8-2-demo-database.md, step A6).
-- section 'ours': objects our migrations make; value is an md5 fingerprint. Every row must match.
--   Function bodies and the cron command have Windows line endings (CR LF) turned into LF before
--   hashing, so a paste from Windows does not count as a difference.
-- section 'platform': what Supabase sets up; value is shown as it is. A difference may be
--   explained instead of matched.
-- Data (row counts) is not compared here.
with ours(kind, name, value) as (
  -- tables and views in public and ops (owner, RLS, options, privileges, view text)
  select 'relation', n.nspname || '.' || c.relname,
         md5(concat_ws('|', c.relkind, pg_get_userbyid(c.relowner), c.relrowsecurity,
                       c.relforcerowsecurity, c.reloptions::text,
                       (select string_agg(a::text, ',' order by a::text) from unnest(c.relacl) a),
                       case when c.relkind = 'v' then pg_get_viewdef(c.oid) end))
  from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where n.nspname in ('public', 'ops') and c.relkind in ('r', 'v', 'm', 'p', 'f', 'S')
  union all
  -- columns (type, not null, default, identity, generated, column privileges)
  select 'column', n.nspname || '.' || c.relname || '.' || a.attname,
         md5(concat_ws('|', format_type(a.atttypid, a.atttypmod), a.attnotnull,
                       pg_get_expr(d.adbin, d.adrelid), a.attidentity, a.attgenerated,
                       (select string_agg(x::text, ',' order by x::text) from unnest(a.attacl) x)))
  from pg_attribute a
  join pg_class c on c.oid = a.attrelid
  join pg_namespace n on n.oid = c.relnamespace
  left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
  where n.nspname in ('public', 'ops') and c.relkind in ('r', 'v', 'm', 'p', 'f')
    and a.attnum > 0 and not a.attisdropped
  union all
  -- constraints
  select 'constraint', n.nspname || '.' || c.relname || '.' || k.conname,
         md5(pg_get_constraintdef(k.oid))
  from pg_constraint k
  join pg_class c on c.oid = k.conrelid
  join pg_namespace n on n.oid = c.relnamespace
  where n.nspname in ('public', 'ops')
  union all
  -- indexes
  select 'index', i.schemaname || '.' || i.indexname, md5(i.indexdef)
  from pg_indexes i
  where i.schemaname in ('public', 'ops')
  union all
  -- row-level security policies; storage.objects is included because it must have none
  select 'policy', p.schemaname || '.' || p.tablename || '.' || p.policyname,
         md5(concat_ws('|', p.permissive, p.cmd, p.roles::text, p.qual, p.with_check))
  from pg_policies p
  where p.schemaname in ('public', 'ops')
     or (p.schemaname = 'storage' and p.tablename = 'objects')
  union all
  -- functions (Supabase's rls_auto_enable is in the platform section)
  select 'function',
         n.nspname || '.' || p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
         md5(concat_ws('|', pg_get_function_result(p.oid), l.lanname, p.prosecdef, p.provolatile,
                       p.proconfig::text, pg_get_userbyid(p.proowner),
                       (select string_agg(a::text, ',' order by a::text) from unnest(p.proacl) a),
                       replace(p.prosrc, E'\r\n', E'\n')))
  from pg_proc p
  join pg_namespace n on n.oid = p.pronamespace
  join pg_language l on l.oid = p.prolang
  where n.nspname in ('public', 'ops') and p.proname <> 'rls_auto_enable'
  union all
  -- triggers
  select 'trigger', n.nspname || '.' || c.relname || '.' || t.tgname,
         md5(concat_ws('|', pg_get_triggerdef(t.oid), t.tgenabled))
  from pg_trigger t
  join pg_class c on c.oid = t.tgrelid
  join pg_namespace n on n.oid = c.relnamespace
  where not t.tgisinternal and n.nspname in ('public', 'ops')
  union all
  -- cron jobs (the guest purge, migration 002)
  select 'cron job', j.jobname,
         md5(concat_ws('|', j.schedule, replace(j.command, E'\r\n', E'\n'), j.active,
                       j.username, j.database))
  from cron.job j
  union all
  -- storage buckets (migration 001)
  select 'bucket', b.id,
         md5(concat_ws('|', b.name, b.public, b.file_size_limit, b.allowed_mime_types::text))
  from storage.buckets b
  union all
  -- default privileges of postgres in public for tables and functions (001, 004)
  select 'default acl', 'postgres.public.' || d.defaclobjtype::text,
         md5((select string_agg(a::text, ',' order by a::text) from unnest(d.defaclacl) a))
  from pg_default_acl d join pg_namespace n on n.oid = d.defaclnamespace
  where pg_get_userbyid(d.defaclrole) = 'postgres' and n.nspname = 'public'
    and d.defaclobjtype in ('r', 'f')
  union all
  -- the ops schema's owner and privileges (001)
  select 'schema', n.nspname,
         md5(concat_ws('|', pg_get_userbyid(n.nspowner),
                       (select string_agg(a::text, ',' order by a::text) from unnest(n.nspacl) a)))
  from pg_namespace n
  where n.nspname = 'ops'
  union all
  -- the migrations the project recorded
  select 'migration', m.name, 'applied'
  from ops.applied_migrations m
),
platform(kind, name, value) as (
  select 'postgres', 'server_version', current_setting('server_version')
  union all
  select 'postgres', 'max_connections', current_setting('max_connections')
  union all
  select 'extension', e.extname::text, e.extversion from pg_extension e
  union all
  select 'event trigger', t.evtname::text, t.evtevent || ' ' || t.evtenabled::text from pg_event_trigger t
  union all
  select 'function', 'public.rls_auto_enable()',
         coalesce((select string_agg(a::text, ',' order by a::text) from unnest(p.proacl) a), '(default)')
  from pg_proc p join pg_namespace n on n.oid = p.pronamespace
  where n.nspname = 'public' and p.proname = 'rls_auto_enable'
  union all
  select 'default acl',
         pg_get_userbyid(d.defaclrole) || '.' || coalesce(n.nspname, '(all schemas)') || '.'
           || d.defaclobjtype::text,
         (select string_agg(a::text, ',' order by a::text) from unnest(d.defaclacl) a)
  from pg_default_acl d left join pg_namespace n on n.oid = d.defaclnamespace
  where not (pg_get_userbyid(d.defaclrole) = 'postgres' and n.nspname = 'public'
             and d.defaclobjtype in ('r', 'f'))
  union all
  select 'schema', 'public',
         (select string_agg(a::text, ',' order by a::text) from unnest(n.nspacl) a)
  from pg_namespace n where n.nspname = 'public'
)
select 'ours' as section, kind, name, value from ours
union all
select 'platform', kind, name, value from platform
order by section, kind, name;
