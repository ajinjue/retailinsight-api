# Step 8.2, part B: the first Cloud Run deployment

Do [part A](step-8-2-demo-database.md) first: the demo database must be migrated (012
included; without it every question gets 503) and seeded before the API points at it.

What this step does and does not do:
- It deploys the API to Cloud Run in **us-east4** (Northern Virginia, next to the demo database
  in Supabase us-east-1) and checks it directly at its own `run.app` address.
- The website stays on Render and the dev project. Switching it is a separate step with its own
  runbook. Nobody uses Cloud Run until then, and no question (no paid call) is asked here.
- The image is the one CI built and smoke-tested, pushed by a workflow you start by hand
  (step B5, its own pull request). Nothing is built on your PC.

How to read this runbook: one PowerShell command per block, then **Expected:**. The Google
Cloud project ID is `salesinplain` (B1 step 3 confirms it); replace `<project-number>` where it
appears (B1 step 3 shows how to find it). Stop and ask when the output differs.

**Always type `gcloud.cmd`, not `gcloud`.** This PC does not run PowerShell scripts, and plain
`gcloud` in PowerShell starts `gcloud.ps1`, which is a script. `gcloud.cmd` is the same tool
started as a batch file. Two rules follow from the batch file:
- Never use a `--format` with parentheses, such as `value(name)`. PowerShell removes the quotes
  around an argument without spaces, and a batch file can then cut the argument short or
  silently run nothing (exit code 0) at the `)` (tested 2027-01-01, build log). This runbook
  reads single fields as JSON instead: `(gcloud.cmd ... --format=json | Out-String |
  ConvertFrom-Json).field`.
- Arguments that contain spaces or `>` stay in double quotes, as written here.

## Region and settings check (2027-01-01)
- **us-east4 is confirmed.** Cloud Run pricing lists it under Tier 1 (the same prices as
  us-central1: $0.000024 per vCPU-second, $0.0000025 per GiB-second, $0.40 per million
  requests, request-based billing). The free tier (180,000 vCPU-seconds, 360,000 GiB-seconds and
  2 million requests a month per billing account) applies there. The Locations page lists no
  limit for us-east4 except for GPUs (which we do not use); domain mapping is available. Secret
  Manager and Artifact Registry are regional services available there.
- **Settings:** 1 vCPU, 2 GiB, **concurrency 8**, min instances 0, max instances 2, request
  timeout 120 s, request-based billing; MAX_CONCURRENT_QUESTIONS stays 2 (the default).
  - Why 8 and not 2: the busiest page makes about 5 /api requests (app/config.py), so 2
    instances x 2 would be full with one page load and one question.
  - Heavy work is limited by the app, not by concurrency: 2 questions at a time per instance (a
    third gets 503 with the "too many questions" message), 1 upload or preparation at a time
    (others wait PARSE_WAIT_S 10 s, then 503 with Retry-After 10; guests cannot upload), and 2
    CSV exports at a time (RERUN_SLOTS). Concurrency 8 only lets light requests through beside
    them.
  - Database: each instance has a pool of 4 connections. Every database call is a short
    transaction and none is held during a Claude call or a tool run, so 8 requests wait for a
    connection briefly at most (a wait over DB_POOL_TIMEOUT_S 5 s gives 503). 2 instances use at
    most 8 of the demo database's connections (dev: max_connections 60), through the pooler.
  - Memory: the parsed-version cache holds 3 versions of about 33 MB at most; one parse, two
    questions and two exports at a time are each bounded; light requests add little. 2 GiB is
    far above that (the limits were sized for Render's 512 MB). Check the memory graph after the
    first week (B7).
  - Streams: question streams (SSE) are async and send a heartbeat every 10 s; a question waits
    at most QUESTION_WAIT_S 110 s, inside the 120 s timeout.
  - When all 2 x 8 places are busy, Cloud Run holds new requests in its queue for a short while
    (about 10 s or more) and then answers **HTTP 429**. B7 shows how to look for them.
- **Known limit, TD-116:** with request-based billing, a question that outlives its request
  (the visitor closed the tab) gets almost no CPU while no other request is open. No question is
  lost, but its retry can count twice. Accepted for cost; checked at the website switch.

## B1. Tools and project
1. Install the Google Cloud CLI for Windows (https://cloud.google.com/sdk/docs/install), then
   open a **new** PowerShell window.
```powershell
gcloud.cmd --version
```
**Expected:** `Google Cloud SDK` and a version number.

2. Sign in (a browser window opens; use the Google account that owns the project):
```powershell
gcloud.cmd auth login
```
**Expected:** `You are now logged in as [...]`.

3. Check the project ID and find the project number:
```powershell
gcloud.cmd projects list
```
**Expected:** a row whose NAME and PROJECT_ID are both `salesinplain`. If the PROJECT_ID is
different, stop and ask: this runbook, the flags file and the workflow's variable use
`salesinplain`.
```powershell
(gcloud.cmd projects describe salesinplain --format=json | Out-String | ConvertFrom-Json).projectNumber
```
**Expected:** a number of about 12 digits (not secret). Write it down as `<project-number>`; it
is the PROJECT_NUMBER column of the list above.

4. Make it the default project and region:
```powershell
gcloud.cmd config set project salesinplain
```
```powershell
gcloud.cmd config set run/region us-east4
```
**Expected:** `Updated property [core/project].` and `Updated property [run/region].`

5. Turn on the services this step uses:
```powershell
gcloud.cmd services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com
```
**Expected:** `Operation ... finished successfully.` (it can take a minute).

## B2. Artifact Registry (where the images live)
1. The repository:
```powershell
gcloud.cmd artifacts repositories create salesinplain --repository-format=docker --location=us-east4 --description="SalesInPlain API images"
```
**Expected:** `Created repository [salesinplain].`

2. Cleanup. A keep rule alone deletes nothing, so
   [deploy/artifact-registry-cleanup.json](../deploy/artifact-registry-cleanup.json) has both: a
   **delete** rule (every image older than 1 day) and a **keep** rule (the 9 newest `api`
   versions). When both match a version, keep wins. One publish adds **three** versions with
   the same time (the digest Cloud Run deploys, the image itself and a small one of about
   1.7 KB; see the build log of 2027-01-02), so 9 versions are the 3 newest releases. Rollbacks
   can therefore go back 2 releases at most. **Rule: deploy every image you publish, or publish
   at most 2 between deployments**; otherwise the image Cloud Run runs could be deleted a day
   later, and so could the image a rollback needs. (Until 2027-01-02 the keep rule was 3
   versions, which protected only the newest publish.)
   First turn on the audit log that shows what a dry run would delete: Console → IAM & Admin →
   Audit Logs → **Artifact Registry API** → tick **Data Write** → Save.
   **Expected:** the row shows Data Write ticked.

3. Set the rules as a **dry run** (nothing is deleted). From the repository folder:
```powershell
gcloud.cmd artifacts repositories set-cleanup-policies salesinplain --location=us-east4 --policy=deploy\artifact-registry-cleanup.json --dry-run
```
**Expected:** the two policies are printed back.

4. After the first two or more images exist (B5) and at least a day has passed (the cleanup job
   runs about once a day), see what the dry run would have deleted:
```powershell
gcloud.cmd logging read "protoPayload.serviceName=artifactregistry.googleapis.com AND protoPayload.methodName=google.devtools.artifactregistry.v1.ArtifactRegistry.BatchDeleteVersions AND protoPayload.request.validateOnly=true" --freshness=3d --limit=20
```
**Expected:** nothing while there are 9 versions (3 publishes) or fewer; with more, only
entries for versions older than the 3 newest publishes. It must never list any of the three
versions of the image Cloud Run runs, nor of the two publishes before it.

   **Correcting the keep rule (2027-01-02).** The policy first set here kept 3 versions. To
   apply the corrected file (keepCount 9), still as a dry run, from the repository folder:
```powershell
gcloud.cmd artifacts repositories set-cleanup-policies salesinplain --location=us-east4 --policy=deploy\artifact-registry-cleanup.json --dry-run
```
**Expected:** the two policies printed back, the keep policy `keep-9-most-recent` with
`keepCount: 9`. Then wait at least a day and read the dry-run log again (the command in
step 4). Step 5 (`--no-dry-run`) must wait until that log has been checked and shows that the
three newest publishes are kept in full: none of their versions is listed.

5. Only after the dry-run log of step 4 shows that the three newest publishes are kept in full,
   switch the rules on:
```powershell
gcloud.cmd artifacts repositories set-cleanup-policies salesinplain --location=us-east4 --policy=deploy\artifact-registry-cleanup.json --no-dry-run
```
**Expected:** the two policies printed back.

6. The stored size, against the free 0.5 GB:
```powershell
gcloud.cmd artifacts repositories describe salesinplain --location=us-east4
```
**Expected:** a `sizeBytes` line (if it is not shown, Console → Artifact Registry lists the
repository's size). Images share their base layers, so 3 releases take much less than 3 times
one. Above 0.5 GB the extra storage costs about US$0.10 per GB a month.

## B3. The API's own service account (least privilege)
```powershell
gcloud.cmd iam service-accounts create salesinplain-api-run --display-name="SalesInPlain API on Cloud Run"
```
**Expected:** `Created service account [salesinplain-api-run].`

It gets **no project role**. It only gets permission to read its three secrets, one secret at a
time (B4 step 5). Cloud Run writes its logs and metrics without any role on this account.

## B4. Secrets (values only in the Cloud Console)
1. Keys to make first (dashboards, no values anywhere else):
   - **Supabase:** demo project → Project Settings → API Keys → Secret keys → create a key named
     `cloud-run`. It is separate from the `seed` key (deleted in A5), so it can be rotated on its
     own.
   - **Database:** nothing to copy yet. Step 3 builds the connection string from two things you
     type: the **pooler host** (demo project → Connect → **Transaction pooler**: the part of the
     string between `@` and `:6543`, for example `aws-1-us-east-1.pooler.supabase.com`; not
     secret) and the **demo database password**. **Check in that dialog that the user name is
     `postgres.<demo-ref>` with the demo ref from A0.** The dev and demo dashboards look alike.
     Since TD-117 the API refuses to start in production when DATABASE_URL and SUPABASE_URL name
     different projects, so a wrong string stops the deployment (B6) instead of reaching the dev
     database; this check finds it earlier.
   - **Anthropic:** spend limits apply to a **workspace**. In the Anthropic Console → Workspaces,
     create a workspace `salesinplain-demo`. Set **its own low monthly spend limit** (for example
     US$5, like dev's), and create an API key **inside that workspace**. The workspace still draws
     on the organisation's one credit balance, so the dev key's spending and this one's come
     out of the same credits. The limit only caps what the demo can use.

2. Create the three empty secrets, stored in us-east4 only:
```powershell
gcloud.cmd secrets create supabase-secret-key --replication-policy=user-managed --locations=us-east4
```
```powershell
gcloud.cmd secrets create database-url --replication-policy=user-managed --locations=us-east4
```
```powershell
gcloud.cmd secrets create anthropic-api-key --replication-policy=user-managed --locations=us-east4
```
**Expected:** `Created secret [...]` three times.

3. **supabase-secret-key and anthropic-api-key: add the value in the Console**, so it never
   reaches the command line or its history: Console → Security → Secret Manager → the secret →
   **+ New version** → paste the key into "Secret value" → **Add new version**.
   Then check the Supabase key once more: on its version 1 → Actions → **View secret value**;
   it starts with `sb_secret_`. Close the view (nothing is copied anywhere).
   **Expected:** both secrets show version **1**, state Enabled.

4. **database-url: build it in PowerShell**, because a password with special characters must be
   URL-encoded. In a connection string, `@ : / ? # %` and similar characters in the password
   would be read as parts of the address, so each is written as `%` and two hex digits (for
   example `@` becomes `%40`). The database library decodes them again (libpq; TD-117's project
   check reads the ref from the user name, which is not affected). The password is typed into a
   masked prompt and the string exists only in memory: it is not shown, copied, saved to a file
   or put on a command line, and the last command clears it.
   Use a **new** PowerShell window (it can start anywhere).
   1. The pooler host (not secret; shown as you type):
```powershell
$dbHost = Read-Host 'Demo pooler host'
```
   **Expected:** the prompt `Demo pooler host:`; type or paste the host from step 1, press Enter.

   2. The password, encoded, and the whole string (replace `<demo-ref>` before pasting):
```powershell
$dbUrl = 'postgresql://postgres.<demo-ref>:' + [Uri]::EscapeDataString([System.Net.NetworkCredential]::new('', (Read-Host 'Demo database password' -AsSecureString)).Password) + '@' + $dbHost + ':6543/postgres?sslmode=require'
```
   **Expected:** the prompt `Demo database password:`; paste, press Enter; stars only.

   3. Two helpers: one sends text to `gcloud.cmd` through its input (never the command line) and
      returns its output as exact bytes; the other compares bytes. Paste both lines:
```powershell
function Invoke-GcloudStdin($gcloudArgs, $inputText) { $psi = [System.Diagnostics.ProcessStartInfo]::new($env:ComSpec, "/d /c gcloud.cmd $gcloudArgs"); $psi.UseShellExecute = $false; $psi.RedirectStandardInput = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $p = [System.Diagnostics.Process]::Start($psi); $ms = [System.IO.MemoryStream]::new(); $copy = $p.StandardOutput.BaseStream.CopyToAsync($ms); $err = $p.StandardError.ReadToEndAsync(); if ($null -ne $inputText) { $p.StandardInput.Write($inputText) }; $p.StandardInput.Close(); $p.WaitForExit(); $copy.Wait(); [pscustomobject]@{ Code = $p.ExitCode; Bytes = $ms.ToArray(); Err = $err.Result } }
function Test-SameBytes($bytes, $text) { [Convert]::ToBase64String($bytes) -ceq [Convert]::ToBase64String([System.Text.Encoding]::ASCII.GetBytes($text)) }
```
   **Expected:** no output.

   4. Check what you typed (it refuses an empty password, a `<demo-ref>` left in, a host that
      is not a `...pooler.supabase.com` address, and a space or non-ASCII character outside the
      password, printing only the reason), save it as a new version, read that version back and
      compare it with what you typed, then clear everything. The input encoding is set to ASCII for this command and restored at the
      end: Windows PowerShell otherwise puts a UTF-8 byte order mark (3 invisible bytes) in
      front of the value (tested 2027-01-01, build log).
```powershell
$oldIn = [Console]::InputEncoding; try { $stop = if ($dbUrl -match '^postgresql://postgres\.[^:]*:@') { 'the password is empty' } elseif ($dbUrl.Contains('<')) { '<demo-ref> was not replaced' } elseif ($dbUrl -cmatch '[^\x21-\x7E]') { 'the host or the ref contains a space or a character that is not plain ASCII' } elseif ($dbHost -notmatch '^[a-z0-9-]+(\.[a-z0-9-]+)*\.pooler\.supabase\.com$') { 'the host is not a ...pooler.supabase.com address' } else { $null }; if ($stop) { "not saved: $stop" } else { [Console]::InputEncoding = [System.Text.Encoding]::ASCII; $r = Invoke-GcloudStdin 'secrets versions add database-url --data-file=-' $dbUrl; if ($r.Code -ne 0) { "save failed, exit code $($r.Code):"; $r.Err } else { $ver = [regex]::Match($r.Err, 'Created version \[(\d+)\]').Groups[1].Value; if (-not $ver) { 'saved, but the version number was not found: run  gcloud.cmd secrets versions list database-url  and use the newest (top) version as N' } else { "version: $ver"; $back = Invoke-GcloudStdin "secrets versions access $ver --secret=database-url" $null; if ($back.Code -ne 0) { "read-back failed, exit code $($back.Code):"; $back.Err } else { $same = Test-SameBytes $back.Bytes $dbUrl; "matches: $same"; $u = $null; if (-not $same) { } elseif ([Uri]::TryCreate([System.Text.Encoding]::ASCII.GetString($back.Bytes), 'Absolute', [ref]$u)) { '{0} | {1} | {2} | {3}' -f $u.UserInfo.Split(':')[0], $u.Host, $u.Port, $u.Query } else { 'could not read the stored string as an address' } } } } } } finally { [Console]::InputEncoding = $oldIn; Remove-Variable dbUrl, back, u, same, r, stop -ErrorAction SilentlyContinue }
```
   **Expected:** three lines, and never the password:
   - `version: 1`
   - `matches: True` (the stored bytes are exactly the string you built)
   - `postgres.<demo-ref> | aws-...pooler.supabase.com | 6543 | ?sslmode=require`

   If something differs:
   - **`not saved: ...`**: nothing was sent to Google. Repeat from 1 (the reason says what to
     type differently).
   - **`saved, but the version number was not found`**: gcloud printed its message differently.
     Run `gcloud.cmd secrets versions list database-url`; the newest (top) row is N. Then follow
     the `matches: False` case below with that N, and repeat from 1.
   - **`matches: True` but no third line, or `could not read the stored string as an address`**:
     treat it as `matches: False` below.
   - **`save failed, exit code ...`** and gcloud's message (the value went only to gcloud's
     input, so the message cannot contain it): nothing was saved. Fix the cause the message
     names (for example run B1 step 4 again for the project), then repeat 2 and 4.
   - **`version:` is not 1** (an earlier attempt saved a version): the deployment reads the
     version named in the flags file. In B6, change `database-url:1` to `database-url:<N>` in
     your copy of the flags file, with N the version shown here.
   - **`matches: False`**, a wrong host or ref in the third line, or **`read-back failed`**:
     do not use that version. Disable it, then destroy it (gcloud asks to confirm; this cannot
     be undone), with the number from `version:`:
```powershell
gcloud.cmd secrets versions disable <N> --secret=database-url
```
```powershell
gcloud.cmd secrets versions destroy <N> --secret=database-url
```
     **Expected:** `Disabled version [<N>] ...` and `Destroyed version [<N>] ...`. Then repeat
     from 1. The next version gets the next number, so change the flags file as above.

   5. Check that nothing is left (names only):
```powershell
Get-Variable dbUrl, back, u -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name
```
   **Expected:** no output.
   And that gcloud's own log files do not hold the string (file names only, never lines):
```powershell
Select-String -Path "$env:APPDATA\gcloud\logs\*\*.log" -Pattern 'postgresql://' -List | Select-Object -ExpandProperty Path
```
   **Expected:** no output. If a file is listed, delete that file (`Remove-Item` with the path
   shown) and tell Claude Code, without opening it. Close the window.

   Do not add another version later without a new deployment: the deployment reads the one
   version the flags file names (a later change of a key is a new version plus a new
   deployment).

5. Let the API's service account read each secret, and nothing else:
```powershell
gcloud.cmd secrets add-iam-policy-binding supabase-secret-key --member="serviceAccount:salesinplain-api-run@salesinplain.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
```powershell
gcloud.cmd secrets add-iam-policy-binding database-url --member="serviceAccount:salesinplain-api-run@salesinplain.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
```powershell
gcloud.cmd secrets add-iam-policy-binding anthropic-api-key --member="serviceAccount:salesinplain-api-run@salesinplain.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
**Expected:** each prints `Updated IAM policy for secret [...]` with a binding for that service
account only.

## B5. Publishing the CI-tested image without a key (Workload Identity, first part of step 8.4)
GitHub proves to Google who it is with a short-lived token, so no long-lived key exists anywhere.
Google accepts the token only from this repository (by its numeric ids), only from `main`, only
from the workflow file `.github/workflows/publish-image.yml`, and only for runs started by hand.
That workflow, [publish-image.yml](../.github/workflows/publish-image.yml), came with pull request
`feat/step-8-4-image-publish`. It:
- runs only when you start it (Actions → publish image → Run workflow), from `main` only, never
  by itself; two runs never overlap: a later start waits, and if several are waiting only the
  newest runs (GitHub cancels the older waiting one; that is not a failed publish);
- job `build`: checks the three repository variables are set, builds the image, runs
  `scripts/container_smoke.py` on it, saves the tested image as a file (kept 1 day) and records
  its image ID; it has no Google access;
- job `push`: the **only** job with `id-token: write`, and it runs no repository code; it loads
  that same file, checks the image ID is the tested one (no rebuild), gets a 10-minute Google
  token, pushes the image (tagged with the commit) and prints its **digest** (`sha256:...`);
- never deploys.

Google also requires a **GitHub-hosted runner** (`runner_environment == 'github-hosted'`): a
self-hosted runner keeps its disk, so a token or registry login could outlive the run there.

Rule: **no other provider is ever added to the pool `github`.** The permission below trusts
every provider in that pool for this repository, so a later provider with looser rules (for
example for pull requests) would get publishing rights too. Later needs get their own pool.

Confirm the repository's numeric ids once (public, not secret):
```powershell
gh api repos/ajinjue/salesinplain-api --jq '.id,.owner.id'
```
**Expected:** `1475763758` and `100845693`. If not, stop: the provider file needs the real ids.

Setup (needs the project number from B1):
1. The pool:
```powershell
gcloud.cmd iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
```
**Expected:** `Created workload identity pool [github].`

2. The provider, with the rules in
   [deploy/wif-github-provider.yaml](../deploy/wif-github-provider.yaml) (a flags file, so
   PowerShell does not touch the quotes and `&&` of the condition). From the repository folder:
```powershell
gcloud.cmd iam workload-identity-pools providers create-oidc salesinplain-api --location=global --workload-identity-pool=github --flags-file=deploy\wif-github-provider.yaml
```
**Expected:** `Created workload identity pool provider [salesinplain-api].`
   If it fails with `Invalid attribute condition ... token recognition error`, the flags file is
   an older copy whose condition is folded over several lines (`>-`): gcloud reads flags files in
   a way that leaves an invisible BEL character at each fold. Use the file from `main` after the
   fix/wif-flags-one-line pull request, where the condition is one line in double quotes
   (tests/test_deploy_flags.py keeps it so). Nothing was created by the failed command; run it
   again.

3. Check the rule as stored:
```powershell
(gcloud.cmd iam workload-identity-pools providers describe salesinplain-api --location=global --workload-identity-pool=github --format=json | Out-String | ConvertFrom-Json).attributeCondition
```
**Expected:** one line, the six parts of the flags file joined by `&&`:
`assertion.repository_id == '1475763758' && assertion.repository_owner_id == '100845693' &&
assertion.ref == 'refs/heads/main' && assertion.workflow_ref ==
'ajinjue/salesinplain-api/.github/workflows/publish-image.yml@refs/heads/main' &&
assertion.event_name == 'workflow_dispatch' && assertion.runner_environment == 'github-hosted'`
(shown here over several lines). If `runner_environment` is missing, the provider was created
from an older copy of the file: stop and ask.
   Then the provider's full name, for the repository variable in step 7:
```powershell
(gcloud.cmd iam workload-identity-pools providers describe salesinplain-api --location=global --workload-identity-pool=github --format=json | Out-String | ConvertFrom-Json).name
```
**Expected:**
`projects/<project-number>/locations/global/workloadIdentityPools/github/providers/salesinplain-api`,
with the project number from B1.

4. The publisher's service account:
```powershell
gcloud.cmd iam service-accounts create salesinplain-ci-publish --display-name="GitHub publish-image workflow"
```
**Expected:** `Created service account [salesinplain-ci-publish].`

5. It may write to the one image repository only:
```powershell
gcloud.cmd artifacts repositories add-iam-policy-binding salesinplain --location=us-east4 --member="serviceAccount:salesinplain-ci-publish@salesinplain.iam.gserviceaccount.com" --role="roles/artifactregistry.writer"
```
**Expected:** `Updated IAM policy for repository [salesinplain].`

6. Only tokens that passed the provider's rule, from this repository's id, may act as it:
```powershell
gcloud.cmd iam service-accounts add-iam-policy-binding salesinplain-ci-publish@salesinplain.iam.gserviceaccount.com --role="roles/iam.workloadIdentityUser" --member="principalSet://iam.googleapis.com/projects/<project-number>/locations/global/workloadIdentityPools/github/attribute.repository_id/1475763758"
```
**Expected:** `Updated IAM policy for serviceAccount [...]` with that one member.

7. The repository variables the workflow reads. They are names of things, not secrets, so they
   are **variables**, not secrets: GitHub → salesinplain-api → Settings → Secrets and variables
   → Actions → **Variables** tab → **New repository variable**, three times:

   | Name | Value |
   |---|---|
   | `GCP_PROJECT_ID` | `salesinplain` |
   | `GCP_WORKLOAD_IDENTITY_PROVIDER` | the full name from step 3, `projects/<project-number>/locations/global/workloadIdentityPools/github/providers/salesinplain-api` |
   | `GCP_PUBLISH_SERVICE_ACCOUNT` | `salesinplain-ci-publish@salesinplain.iam.gserviceaccount.com` (step 4) |

   **Expected:** the Variables tab lists exactly these three names, with no space before or
   after a value.

8. The first run (it costs nothing; B2's cleanup rule applies, so deploy what you publish):
   GitHub → Actions → **publish image** → **Run workflow** → branch `main` → **Run workflow**.
   **Expected** (about 5 to 10 minutes): both jobs green. The run's summary shows "Container
   smoke" and "Published image" with one line
   `us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:...`. Copy that whole line for
   B6.
   If it fails:
   - `repository variable ... is not set`: step 7.
   - The auth step fails (for example `unauthorized_client`, `Permission 'iam.serviceAccounts.
     getAccessToken' denied`): check steps 2, 3 and 6 and the two variables; the run was
     started from `main`, by hand.
   - The push fails with `denied` or `permission`: step 5.
   Nothing is deployed in any of these cases; fix it and run again.

## B6. Deploy
1. Go to the repository folder (this window may have started elsewhere):
```powershell
Set-Location "$env:USERPROFILE\Desktop\Remote Work\AI Data Assistant System\retailinsight-api"
```
   Then make your own copy of the flags file, outside the repository:
```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\salesinplain-deploy"
```
```powershell
Copy-Item deploy\cloud-run-flags.yaml "$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml"
```
```powershell
notepad "$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml"
```
In Notepad, replace `<demo-ref>` and `<demo-dataset-id>` (from A5), save and close. If B4 step
4 showed a `database-url` version other than 1, change `database-url:1` to that version. None of
them is secret; the secrets are only named there (`supabase-secret-key:1` and so on).
**Expected:** no `<` left in the file:
```powershell
Select-String -Path "$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml" -Pattern '<'
```
**Expected:** no output.

2. Deploy the image by digest (paste the image line from B5):
```powershell
gcloud.cmd run deploy salesinplain-api --image=us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:<digest> --flags-file="$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml"
```
**Expected:** `Deploying container to Cloud Run service [salesinplain-api] ... Done.` and
`Service URL: https://salesinplain-api-....run.app`. Write down the Service URL as `<run-url>`.
If it fails, nothing is serving yet; read the message and ask.
   If the two Supabase addresses name different projects (TD-117), the deployment fails with
   "The user-provided container failed to start" and the revision never becomes ready. The
   logs (B7 step 9) then show one line naming both project refs, for example `DATABASE_URL
   names Supabase project <ref-a> but SUPABASE_URL names <ref-b>` (or `names a different
   project` when the first ref does not look like one), and never a value. Fix the
   wrong one: a new version of the `database-url` secret (B4 step 4, in a new window; then
   change `database-url:<N>` in your flags file to the version it shows) or SUPABASE_URL in the
   flags file, and deploy again. An address the check
   cannot recognise (not the Supabase pooler or `db.<ref>.supabase.co`) is refused the same
   way, with a message that says which setting.

## B7. Checks (no paid calls, no question asked)
1. The API answers:
```powershell
curl.exe -s <run-url>/health
```
**Expected:** `{"status":"ok"}`
2. The database (a real query on the demo database):
```powershell
curl.exe -s <run-url>/health/db
```
**Expected:** `{"status":"ok","database":"ok"}`
3. The guest purge (after at least one :15 run since A3):
```powershell
curl.exe -s <run-url>/health/purge
```
**Expected:** `{"status":"ok","purge":"ok"}`
4. No token, no data:
```powershell
curl.exe -s -o NUL -w "%{http_code}" <run-url>/api/me
```
**Expected:** `401`
5. A foreign website is refused:
```powershell
curl.exe -s -o NUL -w "%{http_code}" -X OPTIONS -H "Origin: https://example.com" -H "Access-Control-Request-Method: GET" <run-url>/api/me
```
**Expected:** `400`
6. The real website is allowed:
```powershell
curl.exe -s -i -X OPTIONS -H "Origin: https://salesinplain.lovable.app" -H "Access-Control-Request-Method: GET" <run-url>/api/me
```
**Expected:** `HTTP/1.1 200` and `access-control-allow-origin: https://salesinplain.lovable.app`,
and **no** `access-control-allow-credentials` line (the API does not use cookies).
7. No API documentation in production:
```powershell
curl.exe -s -o NUL -w "%{http_code}" <run-url>/docs
```
**Expected:** `404`
8. The settings as deployed:
```powershell
gcloud.cmd run services describe salesinplain-api --region=us-east4
```
**Expected, among the lines:** the image `...@sha256:<digest>`, `containerConcurrency: 8`,
`timeoutSeconds: 120`, `autoscaling.knative.dev/maxScale: '2'`, no minScale (0), limits
`cpu: '1'` and `memory: 2Gi`, service account `salesinplain-api-run@...`, the three secrets as
`secretKeyRef` with `key: '1'` (for `database-url`, the version in your flags file), and no `run.googleapis.com/cpu-throttling: 'false'` line
(missing or `'true'` means request-based billing).
9. No errors in the logs:
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND (severity>=ERROR OR jsonPayload.level=ERROR OR jsonPayload.level=CRITICAL)" --freshness=1h --limit=20
```
**Expected:** no output. (After a failed start, this is where the TD-117 message appears.)
   Why both halves (corrected 2027-01-02): Cloud Logging reads a line's `severity`, and the
   API wrote only `level` until the log-severity fix (build log 2027-01-02). Revision
   `salesinplain-api-00001-mnl`, and any revision built before that fix, is found only by the
   `jsonPayload.level` half; from the next release `severity` works on its own, and the filter
   stays correct for both. Never put double quotes inside the filter: Windows PowerShell 5.1
   removes them on the way to `gcloud.cmd`, and `>=` could then reach cmd as a redirect.
   Cloud Run's own request log also has entries: every 4xx is WARNING and every 5xx ERROR, so
   this filter also shows requests the API answered with 500 or Google's own 5xx.
   For warnings (expected here: only request-log entries, see below):
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND (severity=WARNING OR jsonPayload.level=WARNING)" --freshness=1h --limit=20
```
   Ordinary requests appear here as WARNING: 401 (no token, step 4), 404 (step 7) and the
   refused preflight (400, step 5). They are Cloud Run's request log, not the API's messages.
   To see only the API's own messages above INFO (this form was run successfully on
   2027-01-02):
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND jsonPayload.level:* AND NOT jsonPayload.level=INFO" --freshness=1h --limit=20
```
   **Expected:** no output after these checks.
10. Later (after a week, and after the website switch): requests turned away because both
    instances were full:
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND httpRequest.status=429" --freshness=7d --limit=20
```
**Expected:** no output. Console → Cloud Run → salesinplain-api → Metrics also shows
"Request latency (pending)" and "Memory utilization"; memory should stay well under 2 GiB.

Keep the demo project active from here on with `curl.exe -s <run-url>/health/db` once a day or
every other day (A7).

## B8. Budgets and the spend cap
1. Console → Billing → **Budgets & caps**. **Expected:**
   - the CAD 5 budget (email alert) and the CAD 10 budget with an **enforced spend cap** on Cloud
     Run are both there, scoped to the salesinplain project;
   - the current spend is about CAD 0 (the first deployment and the checks fit in the free tier).
2. In the CAD 10 budget, read what its cost figure includes and write it down: whether it counts
   the **estimated gross cost** before credits and the free tier. If it does, the cap can trigger
   even when the bill is still 0.
3. What you would see if the cap triggers (source:
   https://docs.cloud.google.com/billing/docs/how-to/budgets-spend-caps):
   - Above 100% of the estimated gross cost, Cloud Run usage in the project is **paused**. The
     service answers with **5xx** errors, Google's own, not the API's JSON. Enforcement is not
     instant, so the spend can go a little past CAD 10 first.
   - Billing is **not** disabled and **no redeploy** is needed. The demo database (Supabase) and
     Render are not affected; the website stays on Render until the switch.
   - To start again: Billing → Budgets & caps → the budget → **Lift spend cap** (recovery can take
     up to an hour), or wait for the cap to reset at the start of the next month.
4. The trial ends around 2027-02-28: upgrade about a week before (about 2027-02-21), as planned,
   and check both budgets again afterwards.

## B9. If something fails: going back
- In this step the website **never leaves Render**, so visitors see no change whatever happens
  to Cloud Run.
- A bad new revision: list the revisions, then send all traffic back to the previous one:
```powershell
gcloud.cmd run revisions list --service=salesinplain-api --region=us-east4
```
```powershell
gcloud.cmd run services update-traffic salesinplain-api --region=us-east4 --to-revisions=<previous-revision>=100
```
**Expected:** `Traffic: 100% <previous-revision>`.
- To take Cloud Run away completely:
```powershell
gcloud.cmd run services delete salesinplain-api --region=us-east4
```
**Expected:** a confirmation prompt, then `Deleted service [salesinplain-api].` The image, the
secrets and the demo database stay; deploying again is B6.
- Releasing a later API version (and going back from it): [release-api-version.md](release-api-version.md).
- The way back from Cloud Run to Render **after** the website switch is in the switch runbook,
  [step 8.3, S9](step-8-3-website-switch.md#s9-going-back-to-render--dev).

## Not in this step
Cloud Scheduler keep-alive, the read-only migration_checker role for the deploy workflow's
demo check, moving the UptimeRobot monitor, the website switch, custom SMTP.
