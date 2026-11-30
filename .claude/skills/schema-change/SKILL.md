---
name: schema-change
description: Change the Supabase schema safely across Claude Code, Lovable and the development database (tables, columns, indexes, policies, views, scheduled jobs).
argument-hint: <short description, or the existing migration file to apply>
disable-model-invocation: true
---
Schema change: $ARGUMENTS
1. Read db/CLAUDE.md and the relevant PRD section (9 or 12). If the migration file already
   exists (for example
   from the starter kit), review it; otherwise write the next numbered file
   db/migrations/NNN_<name>.sql.
   Never edit an applied migration.
2. Ask the security-reviewer subagent to review the SQL; fix high and medium findings.
3. If entities or fields change, list the PRD section 9.1 edits I should make in the Word PRD.
4. Give me the exact Lovable prompt: "Apply the following SQL as a new Supabase migration
   exactly as written. Do not
   modify it. Then regenerate the Supabase TypeScript types." followed by the SQL. (For
   pg_cron jobs or the ops
   schema, I may run the file in the Supabase SQL editor instead.) Wait until I confirm it is
   applied.
5. Run uv run python scripts/check_migrations.py --lint (the file must end by recording itself
   in
   ops.applied_migrations) and, after it is applied, uv run python scripts/check_migrations.py
   for the dev
   database. Verify with the supabase-dev MCP server: the objects exist, new tables have RLS
   enabled, and there are no new
   security advisor warnings.
6. Update app/db repository functions, app/schemas models and tests; run the tests, including
   those marked db.
7. Run /regenerate-api-types if API models changed. Append the change to docs/build-log.md.
8. Remind me to apply the same file to the demo project before the next release; /release and
   the deploy workflow
   check it with scripts/check_migrations.py.
