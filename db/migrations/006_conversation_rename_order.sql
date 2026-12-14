-- ===== RetailInsight AI - migration 006: a rename keeps the conversation's place =====
-- 001's trg_conv_updated set updated_at on every update of public.conversations, so renaming a
-- conversation (PATCH /api/conversations/{id}) moved it to the top of the list, which is ordered
-- by updated_at desc. The trigger now fires only when the title is unchanged: a rename keeps
-- updated_at, and every other update (the API's touch after a question) still sets it.
-- Rule for later writers: an UPDATE that changes title never sets updated_at; set it explicitly
-- if the same update also changes other columns. The function public.set_updated_at() and the
-- other tables' triggers are unchanged.
-- CREATE OR REPLACE TRIGGER (PostgreSQL 14+) takes a SHARE ROW EXCLUSIVE lock, which does not
-- block reads, and lock_timeout makes the migration fail and roll back instead of queueing
-- behind a long transaction; re-running it is safe.
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;

set local lock_timeout = '5s';

create or replace trigger trg_conv_updated before update on public.conversations
  for each row
  when (old.title is not distinct from new.title)
  execute function public.set_updated_at();

-- Record this migration.
insert into ops.applied_migrations (name) values ('006_conversation_rename_order') on conflict do nothing;

commit;
