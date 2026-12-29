-- ===== RetailInsight AI - migration 012: daily question totals that survive deletes (TD-105);
-- ===== is_guest() fails closed (TD-106) =====
-- TD-105 (security review step 7.4, B-M1 and B-M2): the global daily cap and the guests' share
-- were sums over public.usage_counters, whose rows are deleted with their user, so the hourly
-- guest purge lowered the day's totals and reopened both caps. From here on:
--   - ops.daily_question_totals holds one row per UTC day: every question counted that day and the
--     guests' part of it. No user column and no foreign key: deleting a user (the purge or an
--     account deletion) never lowers it.
--   - A trigger on public.usage_counters adds every change in a row's questions to that row's day,
--     in the same statement and transaction: a counted claim adds 1, a refund takes 1 away (never
--     below 0). Deletes are not counted. The guests' part follows auth.users.is_anonymous at that
--     moment, as the old sum did.
--   - The API keeps writing usage_counters as before, so the code running when this is applied
--     keeps working and its questions reach the totals; the new code reads the totals.
--   - The backfill copies every day already in usage_counters, under a lock that holds back
--     counter writes until this transaction commits: none is lost or counted twice.
-- TD-106 (B-L4): public.is_guest() treated a token without the is_anonymous claim as registered; it
-- now treats it as a guest, as the API does. Only the bp_insert and bp_update policies on
-- public.business_profiles use it; Supabase sends is_anonymous = false to registered users.
-- One transaction: a failure part-way through rolls back everything, including the record below.
begin;
-- Short lock wait: the lock below holds back the API's question and upload counting.
set local lock_timeout = '5s';

create table ops.daily_question_totals (
  day date primary key,
  questions int not null default 0 check (questions >= 0),
  guest_questions int not null default 0 check (guest_questions >= 0)
);
alter table ops.daily_question_totals enable row level security;
-- The ops schema is closed to the browser roles and service_role (001); the table's privileges
-- are revoked too, as a second barrier. No policies: only the owner's role (the API and the jobs,
-- which bypass row-level security) reads or writes it.
revoke all on ops.daily_question_totals from public, anon, authenticated, service_role;

create or replace function ops.add_question_totals() returns trigger
language plpgsql set search_path = '' as $$
declare
  delta int;
  guest boolean;
begin
  -- OLD is read only for UPDATE (the 005 lesson).
  if tg_op = 'UPDATE' then
    if new.user_id is distinct from old.user_id
       or new.usage_date is distinct from old.usage_date then
      raise exception using
        errcode = 'P0001',
        message = 'usage_counters rows never move to another user or day';
    end if;
    delta := new.questions - old.questions;
  else
    delta := new.questions;
  end if;
  if delta = 0 then
    return null;
  end if;
  -- The foreign key check fires first (name order), so the user exists; strict fails loudly.
  select u.is_anonymous into strict guest from auth.users u where u.id = new.user_id;
  insert into ops.daily_question_totals as t (day, questions, guest_questions)
  values (new.usage_date, greatest(delta, 0), case when guest then greatest(delta, 0) else 0 end)
  on conflict (day) do update
    set questions = greatest(t.questions + delta, 0),
        guest_questions = case when guest then greatest(t.guest_questions + delta, 0)
                               else t.guest_questions end;
  return null;
end $$;
-- Trigger functions are never called directly.
revoke execute on function ops.add_question_totals()
  from public, anon, authenticated, service_role;

-- Hold back counter writes until commit: every earlier write is in the backfill below, every
-- later one fires the triggers.
lock table public.usage_counters in share row exclusive mode;

-- AFTER row triggers on one event fire in name order: the foreign key checks
-- ("RI_ConstraintTrigger_...") sort first, so a counter for a removed user still fails with 23503.
-- No delete trigger: deleting a user never lowers the totals.
create trigger trg_uc_question_totals_insert
  after insert on public.usage_counters
  for each row when (new.questions <> 0)
  execute function ops.add_question_totals();
create trigger trg_uc_question_totals_update
  after update on public.usage_counters
  for each row when (new.questions is distinct from old.questions
                     or new.user_id is distinct from old.user_id
                     or new.usage_date is distinct from old.usage_date)
  execute function ops.add_question_totals();

-- Backfill: every day already counted (days whose rows were purged before today stay lower).
insert into ops.daily_question_totals (day, questions, guest_questions)
select c.usage_date, sum(c.questions),
       coalesce(sum(c.questions) filter (where u.is_anonymous), 0)
from public.usage_counters c
join auth.users u on u.id = c.user_id
group by c.usage_date
having sum(c.questions) > 0;

-- TD-106: a token without the is_anonymous claim is a guest. create or replace keeps the owner
-- and privileges; they are restated so this file shows them.
create or replace function public.is_guest() returns boolean
language sql stable set search_path = '' as $$
  select coalesce((auth.jwt() ->> 'is_anonymous')::boolean, true)
$$;
revoke execute on function public.is_guest() from public, anon;
grant execute on function public.is_guest() to authenticated;

-- Record this migration.
insert into ops.applied_migrations (name) values ('012_daily_question_totals') on conflict do nothing;

commit;
