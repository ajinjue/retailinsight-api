# Step 8.2, part A: the demo database (salesinplain-demo)

Owner decision, 2027-01-01: the paused project retailinsight-demo is not resumed. Its replacement
is **salesinplain-demo** (Supabase, us-east-1, North Virginia), created empty by the owner.
retailinsight-dev (us-west-2) stays the development project. Part B (Cloud Run) is in
[step-8-2-cloud-run.md](step-8-2-cloud-run.md); do part A first.

How to read this runbook:
- Each step is one command or one dashboard action, followed by **Expected:** what you should
  see. If you see something else, stop and ask before going on.
- PowerShell blocks: paste one block at a time into Windows PowerShell and press Enter.
- SQL blocks: paste into the **demo** project's SQL editor (Dashboard → SQL Editor → New query)
  and click **Run**. Every SQL check in this runbook only reads; the migrations in step A3 are
  the only SQL that changes anything.
- No secret goes into chat, into a file in the repository, or into a command line. Secrets are
  typed only into a dashboard page or into a masked prompt (step A5).

## A0. Before you start
1. Open the demo project: Dashboard → salesinplain-demo → Project Settings → General. Write down
   its **Project ID** (the ref, about 20 letters). It is not secret.
   **Expected:** the project shows region us-east-1 and the status is healthy.
2. Rule for the whole runbook: the dev ref and the demo ref never share a PowerShell window or a
   file. When a step needs dev, use the dev dashboard in a separate browser tab.

## A1. Check the project's options (before anything is created)
Run [db/queries/demo_project_check.sql](../db/queries/demo_project_check.sql) (paste the whole
file).

**Expected:** 16 rows, all with `OK`:

| n | item | expected value |
|---|---|---|
| 1 | SQL editor role | postgres |
| 2 | PostgreSQL version | 17.x (dev has 17.12) |
| 3 | pg_cron available | true |
| 4 | pg_cron installed | false now (true after A2) |
| 5 | automatic RLS (event trigger ensure_rls) | true on dev; false is acceptable |
| 6 | public.rls_auto_enable() exists | true on dev; false is acceptable |
| 7-8 | anon / authenticated: USAGE on schema public | true |
| 9-10 | new tables: default privileges of anon / authenticated | a list that includes SELECT (a new project shows all of them: DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE) |
| 11 | new tables: default privileges of service_role | includes SELECT, INSERT, UPDATE, DELETE |
| 12 | max_connections | a number (dev: 60), for information |
| 13-16 | empty: tables in public, schema ops, buckets, users | 0, false, 0, 0 |

Two checks in the dashboard:
- **Data API:** Project Settings → Data API (or API). **Expected:** the Data API is enabled and
  `public` is in the exposed schemas. The website reads tables through it.
- **JWT signing keys:** Project Settings → JWT Keys. **Expected:** the current key is an
  asymmetric key (ECC P-256 or RSA), not only the "Legacy JWT secret". The API checks tokens only
  with the public keys. Confirm from PowerShell (the address is public; replace `<demo-ref>`):

```powershell
curl.exe -s "https://<demo-ref>.supabase.co/auth/v1/.well-known/jwks.json"
```
**Expected:** JSON with `"keys":[{...` and at least one key with `"kty":"EC"` (or `"RSA"`).
`{"keys":[]}` means there is no asymmetric key.

### What to do when a row shows CHECK or a dashboard check differs
- **Only the Data API is off:** turn it on in Project Settings → Data API, with `public` exposed.
  Run A1 again. No need to recreate the project.
- **Rows 9 or 10 (anon or authenticated get no SELECT on new tables), or row 1 is not postgres:**
  001 and 004 expect Supabase's usual default privileges and only take privileges away. Fixing
  missing defaults would need SQL that is in no migration and would not be repeatable. **Delete
  and recreate the project while it is still empty** (same name and region), then start again
  at A0. When creating it, choose the option that exposes the `public` schema through the Data
  API with Supabase's default table privileges, if the form offers one. **Recreate at most
  once:** if rows 9 or 10 still show CHECK on the new project, stop and ask. More privileges
  than listed in rows 9 and 10 are fine: 001 and 004 revoke them.
- **Row 2 is not 17.x:** 004 needs PostgreSQL 15 or newer, and 17 for MAINTAIN. 18 would still
  work but differs from dev; tell Claude Code before going on. Recreating does not let you choose
  the version.
- **Rows 5 and 6 false (no automatic RLS):** acceptable. Every migration turns RLS on for each of
  its own tables, and 004 skips rls_auto_enable() when it is missing. Record it at A6 as a
  platform difference.
- **Row 3 false (pg_cron not available):** stop; migration 002 needs it.
- **Rows 13 to 16 not empty:** stop; something was created already. Ask before going on.
- **No asymmetric signing key:** in JWT Keys, create a new asymmetric key (ECC P-256) and make
  it the current key, then run the curl command again.

## A2. Turn on pg_cron
Dashboard → Database → Extensions → search `pg_cron` → enable it (schema: the default the dialog
offers).

Check in the SQL editor:
```sql
select extname, extversion from pg_extension where extname = 'pg_cron';
```
**Expected:** one row, `pg_cron` and a version (dev: 1.6.4).

## A3. Apply the migrations, one at a time
Order (the order that was tested on dev; **not** the number order):
**001, 004, 005, 006, 007, 008, 009, 010, 011, 002, 003, 012.**
002 and 003 were rewritten after 007 to 011 and rely on them; 012 comes last.

For each file:
1. Open `db/migrations/<file>.sql` from the repository on `main`, select everything, copy.
2. Paste it into a new query in the demo SQL editor and click **Run**.
   **Expected:** "Success. No rows returned". Each file is one transaction: if it fails,
   nothing of it stays. Stop and ask on any error.
3. If the editor warns about tables without RLS and offers to **enable RLS** or change the
   query in any other way, choose the option that **runs the query exactly as written**. It
   may be labelled **"Run without RLS"**: that is the right button here, because the migration
   turns RLS on itself a few lines later in the same transaction, and the check in step 5
   proves it. Do not let it change the SQL: every migration turns RLS on for its own tables in
   the same transaction, and a changed query is no longer the reviewed file. If the dialog has
   no such option, cancel and ask.
4. Run the check:
   ```sql
   select name from ops.applied_migrations order by applied_at;
   ```
   **Expected:** the files applied so far, in the order above, one row each.
5. No table without RLS:
   ```sql
   select n.nspname, c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
   where n.nspname in ('public', 'ops') and c.relkind in ('r', 'p') and not c.relrowsecurity;
   ```
   **Expected:** no rows. Stop and ask if a table is listed.

Extra checks after certain files:
- After **001**:
  ```sql
  select id, public, file_size_limit from storage.buckets;
  ```
  **Expected:** one row `datasets | false | 10485760`.
- After **002**:
  ```sql
  select jobname, schedule, active from cron.job;
  ```
  **Expected:** one row `purge-guest-users | 15 * * * * | true`.
- After **012**: run the read-only check in
  [docs/lovable/td-105-daily-totals.md](lovable/td-105-daily-totals.md), "Step 3", queries 1 to 4.
  **Expected:** recorded 1, RLS true, 0 policies; every privilege false; the two
  `trg_uc_question_totals_*` triggers enabled (`O`); is_guest() uses `coalesce(..., true)`.
  Query 5 returns no rows (no data yet).

No longer needed for this project (it is new and empty):
- the "older 002 or 003" check in docs/lovable/step-7-2-guest-cleanup.md ("Demo project");
- the null check before 010 in docs/lovable/td-047-contract-step.md;
- applying 006 to 012 on top of an older schema.

## A4. Storage, Auth and the guest purge
### Storage
The bucket comes from 001 (A3). Check that browsers get no storage policy:
```sql
select count(*) as storage_policies from pg_policies
where schemaname = 'storage' and tablename = 'objects';
```
**Expected:** `0`. In Dashboard → Storage, the bucket `datasets` shows as private.

### Auth (Dashboard → Authentication)
Open the dev project's Authentication pages in another tab and make the demo match, except for
the redirect URLs (item 6):
1. **Sign In / Providers → Email:** enabled, with **"Confirm email" on**. The demo is public:
   without confirmation, scripted sign-ups would each get a registered user's 30 questions a
   day. If dev has it off, note that as a difference on purpose.
2. **Sign In / Providers → Allow anonymous sign-ins:** on.
3. **Rate Limits → anonymous sign-ins:** 10 per hour per IP address (the value set on dev,
   build log 2026-12-29). The Supabase default is 30.
4. **Attack Protection → CAPTCHA:** off on purpose (TD-108).
5. **URL Configuration → Site URL:** `https://salesinplain.lovable.app`
6. **URL Configuration → Redirect URLs:** only the live site's entry, as written on dev's list
   (for example `https://salesinplain.lovable.app/**`). Do **not** copy dev's Lovable preview
   addresses or `http://localhost:8080`: the demo is the public project, and previews and local
   runs stay on dev (build log 2026-12-29 already plans to remove localhost before launch).
7. **Leaked password protection:** turn it on if your plan offers it (open item in
   docs/STATUS.md).
**Expected:** each page saved without errors; items 2 to 5 match the dev tab; item 1 has
confirmation on; item 6 lists the live site only.

### The guest purge (made by 002)
The job runs every hour at :15 (UTC). After the next :15 has passed, run:
```sql
select status, start_time from cron.job_run_details
where jobid = (select jobid from cron.job where jobname = 'purge-guest-users')
order by start_time desc limit 3;
```
**Expected:** at least one row with status `succeeded`.
```sql
select * from ops.purge_health;
```
**Expected:** job_active true, last_status succeeded, overdue_guests 0, skipped_demo_owners 0.
The emergency stop is at the top of docs/lovable/step-7-2-guest-cleanup.md.

### Encrypted database connections only
Project Settings → Database → SSL Configuration → **Enforce SSL on incoming connections**: on.
**Expected:** the setting shows as enforced. Every connection string in this runbook and in
part B ends with `?sslmode=require`. (Dev can get the same setting later; it is not changed
here.)

### Legacy API keys
After the seed (A5), the demo needs no legacy JWT-based key: the API and the seed use the new
secret keys and check tokens with the asymmetric keys, and the website should use the
publishable key. Project Settings → API Keys → **Legacy API Keys** → disable them (this can be
turned back on; if the website switch turns out to need the legacy `anon` key, its runbook
turns them back on and records why). **Expected:** the legacy `anon` and `service_role` keys show as disabled.
Do this after A5 and before part B.

## A5. Seed the demo data safely
The seed script refuses to work when SUPABASE_URL and DATABASE_URL name different projects, does
nothing without `--confirm-project <ref>`, and shows the project it found first. One risk stays:
it reads a `.env` file in **the folder you run it from** and any matching **environment
variable** already set in the window, so a dev value could slip in. The steps below rule that
out. Use a **new** PowerShell window. (The script's own usage text, written for dev, runs it
from the repository with the repository's env file; for the demo, follow these steps instead.)

### Keys for the seed (dashboard)
1. Demo project → Project Settings → API Keys → Secret keys → **Create new secret key**, named
   `seed`. Keep the page open; you paste the key in step 8 below. You delete this key at the end.
2. Demo project → **Connect** (top bar) → **Transaction pooler**. Keep it open. You do not paste
   the whole string: step 7 asks for the **pooler host** (the part between `@` and `:6543`, for
   example `aws-1-us-east-1.pooler.supabase.com`; not secret) and, separately, the **demo
   database password**, and builds the string itself, with the password URL-encoded and
   `?sslmode=require` at the end (encrypted connections only). The user name looks like
   `postgres.<demo-ref>` and the port is `6543`. **Check the ref in the user name is the demo ref
   from A0.**

### In the new PowerShell window
1. A folder with nothing in it, outside the repository:
```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\salesinplain-demo-seed"
```
**Expected:** a line with the folder name.

2. Go into it:
```powershell
Set-Location "$env:USERPROFILE\salesinplain-demo-seed"
```
**Expected:** no output; the prompt ends with `salesinplain-demo-seed>`.

3. No `.env` here:
```powershell
Test-Path .env
```
**Expected:** `False`.

4. No setting left over in this window (names only, never values):
```powershell
Get-ChildItem Env: | Where-Object Name -match '^(SUPABASE|DATABASE|ANTHROPIC|DEMO|CORS|APP_ENV|ADMIN|STORAGE|LLM|PROMPT_)' | Select-Object -ExpandProperty Name
```
**Expected:** no output. (`PROMPT_` ends with an underscore on purpose: the app's setting is
PROMPT_VERSION, while `PROMPT` alone is a normal Windows variable for the command prompt.) If a
name is printed, close the window, find where it is set (for example Windows "Environment
Variables" for your user) and ask before going on.

5. Where the repository is (not secret):
```powershell
$repo = "$env:USERPROFILE\Desktop\Remote Work\AI Data Assistant System\retailinsight-api"
```
**Expected:** no output.

6. The demo project's address (not secret; replace `<demo-ref>`):
```powershell
$env:SUPABASE_URL = "https://<demo-ref>.supabase.co"
```
**Expected:** no output.

7. The demo database connection string, built from the host and the password. A password with
   special characters must be URL-encoded: in a connection string `@ : / ? # %` and similar
   characters would be read as parts of the address, so each is written as `%` and two hex
   digits (`@` becomes `%40`); the database library decodes them again. The password goes into a
   masked prompt, so it never appears on screen or in the command history. First the host (not
   secret; shown as you type):
```powershell
$dbHost = Read-Host 'Demo pooler host'
```
**Expected:** the prompt `Demo pooler host:`; type or paste the host, press Enter.
   Then the password and the whole string (replace `<demo-ref>` before pasting):
```powershell
$env:DATABASE_URL = 'postgresql://postgres.<demo-ref>:' + [Uri]::EscapeDataString([System.Net.NetworkCredential]::new('', (Read-Host 'Demo database password' -AsSecureString)).Password) + '@' + $dbHost + ':6543/postgres?sslmode=require'
```
**Expected:** the prompt `Demo database password:`; paste, press Enter; stars only.

8. The `seed` secret key, the same way:
```powershell
$env:SUPABASE_SECRET_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Demo seed secret key' -AsSecureString)).Password
```
**Expected:** the prompt, then stars only.

9. Two values the settings require but the seed does not use (it makes no AI call):
```powershell
$env:CORS_ORIGINS = "https://salesinplain.lovable.app"
```
```powershell
$env:ANTHROPIC_API_KEY = "not-used-by-the-seed"
```
**Expected:** no output.

10. Which values are set (names only):
```powershell
foreach ($n in 'SUPABASE_URL','DATABASE_URL','SUPABASE_SECRET_KEY','CORS_ORIGINS','ANTHROPIC_API_KEY') { '{0}: {1}' -f $n, $(if (Test-Path "Env:$n") { 'set' } else { 'not set' }) }
```
**Expected:** five lines, each ending in `set`.

11. The dry run (changes nothing):
```powershell
uv run --project $repo python "$repo\scripts\seed_demo.py"; "exit code: $LASTEXITCODE"
```
**Expected:**
- `Supabase project: <demo-ref> (<demo-ref>.supabase.co)`: **the demo ref from A0**.
- `Database host:` a `pooler.supabase.com` address.
- `Found: no account retailinsight-demo@example.com.` and "A real run would: create the account
  ..., write the business profile ..., upload demo_retail_clean.csv as version 1, make
  version 2 ...".
- `Dry run: nothing was changed. To run it: --confirm-project <demo-ref>` and `exit code: 2`.

**If the ref is not the demo ref, stop.** Close the window (that clears everything) and start
again.

If the two values name different projects, the dry run stops before anything else with
`Stopped: The settings are incomplete or invalid: DATABASE_URL names Supabase project <ref-a>
but SUPABASE_URL names <ref-b>; ...` and `exit code: 1` (TD-117: the same check the API runs at
start-up; it names the refs, never a value). Close the window and start again from step 1.

12. The real run. The `finally` part clears the values even when the script fails:
```powershell
try { uv run --project $repo python "$repo\scripts\seed_demo.py" --confirm-project <demo-ref>; "exit code: $LASTEXITCODE" } finally { Remove-Item Env:SUPABASE_URL, Env:DATABASE_URL, Env:SUPABASE_SECRET_KEY, Env:CORS_ORIGINS, Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue }
```
**Expected** (takes a minute or two): "Demo account created", "Business profile written",
"Version 1 uploaded", "Version 2 saved; the dataset is now the demo (Demo Retail Co.)", "The demo
is seeded and checked.", a warning that the account is not banned yet (normal at this point),
`DEMO_DATASET_ID=<uuid>` and `exit code: 0`. **Write down the DEMO_DATASET_ID** (not secret; part
B uses it). On `exit code: 1` the message says what was left; run the dry run again (repeat
steps 6 to 11) and ask before anything else.

13. Check that nothing is left in the window:
```powershell
Get-ChildItem Env: | Where-Object Name -match '^(SUPABASE|DATABASE|ANTHROPIC|DEMO|CORS|APP_ENV|ADMIN|STORAGE|LLM|PROMPT_)' | Select-Object -ExpandProperty Name
```
**Expected:** no output.

### Ban the demo account (TD-100)
Follow "Step 6: the ban" in [docs/lovable/td-100-demo-guard.md](lovable/td-100-demo-guard.md) in
the **demo** project's dashboard (Authentication → Users → `retailinsight-demo@example.com`).
Nobody signs in as this account; the ban makes sure a session for it cannot be made.

### Final dry run
Repeat steps 6 to 10, then run the dry run inside the same clean-up:
```powershell
try { uv run --project $repo python "$repo\scripts\seed_demo.py"; "exit code: $LASTEXITCODE" } finally { Remove-Item Env:SUPABASE_URL, Env:DATABASE_URL, Env:SUPABASE_SECRET_KEY, Env:CORS_ORIGINS, Env:ANTHROPIC_API_KEY -ErrorAction SilentlyContinue }
```
**Expected:** `Found: the demo account ...`, `Found: the demo dataset <DEMO_DATASET_ID>`,
`Check: the demo is complete.`, `Ban: the demo account is banned in Supabase Auth.` and
`exit code: 2`. Then repeat step 13 (no output) and close the window.

### Remove the seed key
Demo project → Project Settings → API Keys → the `seed` key → **Delete**.
**Expected:** the key is gone from the list. Part B creates its own key for Cloud Run.

## A6. Final check: the demo matches dev
[db/queries/schema_parity.sql](../db/queries/schema_parity.sql) lists every object our
migrations make, one row each with a fingerprint (section `ours`), and what Supabase itself set
up (section `platform`).

1. In the **demo** SQL editor: before running, set the editor's result limit to "No limit" (or
   1000) if it has one. Run the whole file. **Expected:** on 2027-01-01 dev has 418 rows (376
   `ours`, 42 `platform`); the demo should have a similar number. Export the result as CSV
   (the results panel's Export / Download CSV) and save it as
   `%USERPROFILE%\salesinplain-parity\demo.csv`.
2. In the **dev** SQL editor (another tab): the same, saved as
   `%USERPROFILE%\salesinplain-parity\dev.csv`.
   These files hold only object names and fingerprints, no data or secrets. Keep them outside
   the repository.
3. First check that neither export was cut off:
```powershell
(Import-Csv "$env:USERPROFILE\salesinplain-parity\dev.csv").Count; (Import-Csv "$env:USERPROFILE\salesinplain-parity\demo.csv").Count
```
**Expected:** dev 418 (on 2027-01-01), and demo the same apart from explained platform rows.
**Stop if either is exactly 100, 500 or 1000**: the editor cut the result off; raise its
limit and export again.

4. Compare them in PowerShell:
```powershell
Compare-Object -CaseSensitive (Import-Csv "$env:USERPROFILE\salesinplain-parity\dev.csv") (Import-Csv "$env:USERPROFILE\salesinplain-parity\demo.csv") -Property section, kind, name, value | Sort-Object section, kind, name | Format-Table -AutoSize
```
**Expected:**
- **No row with section `ours`.** Any `ours` row names an object that is missing
  (`<=` only: it is on dev only), extra (`=>` only: on demo only) or different (the same name
  twice, `<=` and `=>`). Stop and ask: the demo does not match the migrations.
- Rows with section `platform` can be explained instead of matched. Typical ones: a different
  PostgreSQL minor version, other extension versions, pg_graphql or other Supabase event
  triggers present on one side only, `max_connections`, or `ensure_rls` / `rls_auto_enable`
  missing (see A1). Write each one down with its explanation for the build log.

5. The demo data (only demo, not compared):
```sql
select (select count(*) from public.datasets where is_demo) as demo_datasets,
       (select count(*) from public.dataset_versions v
          join public.datasets d on d.id = v.dataset_id where d.is_demo) as demo_versions,
       (select count(*) from public.business_profiles) as profiles,
       (select count(*) from auth.users) as users;
```
**Expected:** `1 | 2 | 1 | 1`.

## A7. Keep the demo project from pausing (until the keep-alive exists)
Supabase pauses a Free plan project after a week with too little **database** activity; "a few
user requests to the database each day" is enough, and Supabase emails a warning about a week
before it pauses. Until the Cloud Scheduler keep-alive exists (a later Phase 8 step), without
upgrading:
- **Before Cloud Run is deployed:** once a day or every other day, open the demo project and run
  any read-only query in the SQL editor, for example `select count(*) from public.datasets;`.
- **After part B (B7):** once a day or every other day, run the API's database check; it runs a
  real query on the demo database and costs nothing:
```powershell
curl.exe -s https://<cloud-run-url>/health/db
```
**Expected:** `{"status":"ok","database":"ok"}`.
- If the warning email arrives anyway, open the project in the dashboard and run a query the same
  day.
- Do not count on the hourly purge job: it runs inside the database and is not user activity.
- If it is paused anyway: Dashboard → the project → **Resume project** (possible for a year).
