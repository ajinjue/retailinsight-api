# Database migration rules
- db/migrations/NNN_name.sql is the reviewed source of truth for the schema. Change it only
  with /schema-change.
- Never edit a migration that has been applied; add a new numbered file.
- The Lovable frontend reads tables directly, so renames and removals use expand-contract: (1)
  add the new
  column or table and backfill it, (2) switch the API and Lovable to it, (3) drop the old one
  in a later migration.
- Every new table: enable RLS. Browser roles get SELECT policies only where the PRD allows.
  API-owned tables get no
  INSERT, UPDATE or DELETE policies.
- Only the user's message stores client_message_id, never the assistant's answer (the unique
  index on messages (conversation_id, client_message_id) would reject the second row).
- business_profiles from the browser: insert the row once, then update only the profile fields.
  Never upsert, and never send id, user_id or the timestamps in an update (column grants refuse
  them).
- The demo account must be a registered (non-anonymous) user; the purge skips any demo owner,
  and ops.purge_health reports one marked anonymous.
- Changing demo rows needs `select set_config('retailinsight.demo_maintenance',
  pg_current_xact_id()::text, true)` in the same transaction (011).
- Lovable applies migrations to the development project; afterwards verify with the
  supabase-dev MCP server.
  The same files are applied to the demo project before a release.
- The supabase-dev MCP role cannot SET ROLE authenticated; verify RLS as a user only through
  db-marked tests, never through MCP queries.
