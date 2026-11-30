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
- Lovable applies migrations to the development project; afterwards verify with the
  supabase-dev MCP server.
  The same files are applied to the demo project before a release.
