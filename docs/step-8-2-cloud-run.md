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

How to read this runbook: one PowerShell command per block, then **Expected:**. Replace
`<project-id>` with your Google Cloud project ID (step B1 shows it). Stop and ask when the
output differs.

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
gcloud --version
```
**Expected:** `Google Cloud SDK` and a version number.

2. Sign in (a browser window opens; use the Google account that owns the project):
```powershell
gcloud auth login
```
**Expected:** `You are now logged in as [...]`.

3. Find the project ID:
```powershell
gcloud projects list
```
**Expected:** a row whose NAME is `salesinplain`. Use its PROJECT_ID as `<project-id>`
below, and its PROJECT_NUMBER where `<project-number>` appears.

4. Make it the default project and region:
```powershell
gcloud config set project <project-id>
```
```powershell
gcloud config set run/region us-east4
```
**Expected:** `Updated property [core/project].` and `Updated property [run/region].`

5. Turn on the services this step uses:
```powershell
gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com
```
**Expected:** `Operation ... finished successfully.` (it can take a minute).

## B2. Artifact Registry (where the images live)
1. The repository:
```powershell
gcloud artifacts repositories create salesinplain --repository-format=docker --location=us-east4 --description="SalesInPlain API images"
```
**Expected:** `Created repository [salesinplain].`

2. Cleanup. A keep rule alone deletes nothing, so
   [deploy/artifact-registry-cleanup.json](../deploy/artifact-registry-cleanup.json) has both: a
   **delete** rule (every image older than 1 day) and a **keep** rule (the 3 newest `api`
   images). When both match an image, keep wins, so the 3 newest always stay. Rollbacks can
   therefore go back 2 images at most. **Rule: deploy every image you publish, or publish at
   most 2 between deployments**; otherwise the image Cloud Run runs could be deleted a day
   later, and so could the image a rollback needs.
   First turn on the audit log that shows what a dry run would delete: Console → IAM & Admin →
   Audit Logs → **Artifact Registry API** → tick **Data Write** → Save.
   **Expected:** the row shows Data Write ticked.

3. Set the rules as a **dry run** (nothing is deleted). From the repository folder:
```powershell
gcloud artifacts repositories set-cleanup-policies salesinplain --location=us-east4 --policy=deploy\artifact-registry-cleanup.json --dry-run
```
**Expected:** the two policies are printed back.

4. After the first two or more images exist (B5) and at least a day has passed (the cleanup job
   runs about once a day), see what the dry run would have deleted:
```powershell
gcloud logging read "protoPayload.serviceName=artifactregistry.googleapis.com AND protoPayload.methodName=google.devtools.artifactregistry.v1.ArtifactRegistry.BatchDeleteVersions AND protoPayload.request.validateOnly=true" --freshness=3d --limit=20
```
**Expected:** nothing while there are 3 images or fewer; with more, only entries for the older
ones. It must never list the image Cloud Run runs.

5. Then switch the rules on:
```powershell
gcloud artifacts repositories set-cleanup-policies salesinplain --location=us-east4 --policy=deploy\artifact-registry-cleanup.json --no-dry-run
```
**Expected:** the two policies printed back.

6. The stored size, against the free 0.5 GB:
```powershell
gcloud artifacts repositories describe salesinplain --location=us-east4
```
**Expected:** a `sizeBytes` line (if it is not shown, Console → Artifact Registry lists the
repository's size). Images share their base layers, so 3 images take much less than 3 times
one. Above 0.5 GB the extra storage costs about US$0.10 per GB a month.

## B3. The API's own service account (least privilege)
```powershell
gcloud iam service-accounts create salesinplain-api-run --display-name="SalesInPlain API on Cloud Run"
```
**Expected:** `Created service account [salesinplain-api-run].`

It gets **no project role**. It only gets permission to read its three secrets, one secret at a
time (B4 step 4). Cloud Run writes its logs and metrics without any role on this account.

## B4. Secrets (values only in the Cloud Console)
1. Keys to make first (dashboards, no values anywhere else):
   - **Supabase:** demo project → Project Settings → API Keys → Secret keys → create a key named
     `cloud-run`. It is separate from the `seed` key (deleted in A5), so it can be rotated on its
     own.
   - **Database:** demo project → Connect → **Transaction pooler** connection string, with the
     demo database password filled in and `?sslmode=require` added at the end (user
     `postgres.<demo-ref>`, port 6543). **Before you save it, check that the ref in the user
     name is the demo ref from A0.** The dev and demo dashboards look alike. Since TD-117 the
     API refuses to start in production when DATABASE_URL and SUPABASE_URL name different
     projects, so a wrong string stops the deployment (B6) instead of reaching the dev
     database; this check finds it earlier.
   - **Anthropic:** spend limits apply to a **workspace**. In the Anthropic Console → Workspaces,
     create a workspace `salesinplain-demo`. Set **its own low monthly spend limit** (for example
     US$5, like dev's), and create an API key **inside that workspace**. The workspace still draws
     on the organisation's one credit balance, so the dev key's spending and this one's come
     out of the same credits. The limit only caps what the demo can use.

2. Create the three empty secrets, stored in us-east4 only:
```powershell
gcloud secrets create supabase-secret-key --replication-policy=user-managed --locations=us-east4
```
```powershell
gcloud secrets create database-url --replication-policy=user-managed --locations=us-east4
```
```powershell
gcloud secrets create anthropic-api-key --replication-policy=user-managed --locations=us-east4
```
**Expected:** `Created secret [...]` three times.

3. Add each value **in the Console**, so it never reaches the command line or its history:
   Console → Security → Secret Manager → the secret → **+ New version** → paste the value into
   "Secret value" → **Add new version**. Do this for all three.
   Then check the two Supabase values once more: on the secret's version 1 → Actions → **View
   secret value**; `database-url` must contain `postgres.<demo-ref>` and `sslmode=require`.
   Close the view (nothing is copied anywhere).
   **Expected:** each secret shows version **1**, state Enabled. Do not add a second version
   now: the deployment reads version 1 exactly (a later change of a key is a new version plus a
   new deployment).

4. Let the API's service account read each secret, and nothing else:
```powershell
gcloud secrets add-iam-policy-binding supabase-secret-key --member="serviceAccount:salesinplain-api-run@<project-id>.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
```powershell
gcloud secrets add-iam-policy-binding database-url --member="serviceAccount:salesinplain-api-run@<project-id>.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
```powershell
gcloud secrets add-iam-policy-binding anthropic-api-key --member="serviceAccount:salesinplain-api-run@<project-id>.iam.gserviceaccount.com" --role="roles/secretmanager.secretAccessor"
```
**Expected:** each prints `Updated IAM policy for secret [...]` with a binding for that service
account only.

## B5. Publishing the CI-tested image without a key (Workload Identity, first part of step 8.4)
GitHub proves to Google who it is with a short-lived token, so no long-lived key exists anywhere.
Google accepts the token only from this repository (by its numeric ids), only from `main`, only
from the workflow file `.github/workflows/publish-image.yml`, and only for runs started by hand. That workflow comes in its own
pull request (`feat/step-8-4-image-publish`, shown to you before it is written). It:
- runs only when you start it (Actions → publish image → Run workflow), never by itself;
- job `build`: builds the image, runs `scripts/container_smoke.py` on it, saves the tested image
  as a file and records its image ID; it has no Google access;
- job `push`: the **only** job with `id-token: write`; it loads that same file, checks the image
  ID is the tested one (no rebuild), pushes it and prints its **digest** (`sha256:...`);
- never deploys.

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
gcloud iam workload-identity-pools create github --location=global --display-name="GitHub Actions"
```
**Expected:** `Created workload identity pool [github].`

2. The provider, with the rules in
   [deploy/wif-github-provider.yaml](../deploy/wif-github-provider.yaml) (a flags file, so
   PowerShell does not touch the quotes and `&&` of the condition). From the repository folder:
```powershell
gcloud iam workload-identity-pools providers create-oidc salesinplain-api --location=global --workload-identity-pool=github --flags-file=deploy\wif-github-provider.yaml
```
**Expected:** `Created workload identity pool provider [salesinplain-api].`

3. Check the rule as stored:
```powershell
gcloud iam workload-identity-pools providers describe salesinplain-api --location=global --workload-identity-pool=github --format="value(attributeCondition)"
```
**Expected:** the condition with `1475763758`, `100845693`, `refs/heads/main`,
`.github/workflows/publish-image.yml@refs/heads/main` and `workflow_dispatch`.

4. The publisher's service account:
```powershell
gcloud iam service-accounts create salesinplain-ci-publish --display-name="GitHub publish-image workflow"
```
**Expected:** `Created service account [salesinplain-ci-publish].`

5. It may write to the one image repository only:
```powershell
gcloud artifacts repositories add-iam-policy-binding salesinplain --location=us-east4 --member="serviceAccount:salesinplain-ci-publish@<project-id>.iam.gserviceaccount.com" --role="roles/artifactregistry.writer"
```
**Expected:** `Updated IAM policy for repository [salesinplain].`

6. Only tokens that passed the provider's rule, from this repository's id, may act as it:
```powershell
gcloud iam service-accounts add-iam-policy-binding salesinplain-ci-publish@<project-id>.iam.gserviceaccount.com --role="roles/iam.workloadIdentityUser" --member="principalSet://iam.googleapis.com/projects/<project-number>/locations/global/workloadIdentityPools/github/attribute.repository_id/1475763758"
```
**Expected:** `Updated IAM policy for serviceAccount [...]` with that one member.

The repository variables the workflow reads (names of things, not secrets) and the first run
are described in the step 8.4 pull request. After the run, its summary shows the image address
`us-east4-docker.pkg.dev/<project-id>/salesinplain/api@sha256:...`. Copy that whole line for B6.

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
In Notepad, replace `<project-id>`, `<demo-ref>` and `<demo-dataset-id>` (from A5), save and
close. None of them is secret; the secrets are only named there (`supabase-secret-key:1` and so
on).
**Expected:** no `<` left in the file:
```powershell
Select-String -Path "$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml" -Pattern '<'
```
**Expected:** no output.

2. Deploy the image by digest (paste the image line from B5):
```powershell
gcloud run deploy salesinplain-api --image=us-east4-docker.pkg.dev/<project-id>/salesinplain/api@sha256:<digest> --flags-file="$env:USERPROFILE\salesinplain-deploy\cloud-run-flags.yaml"
```
**Expected:** `Deploying container to Cloud Run service [salesinplain-api] ... Done.` and
`Service URL: https://salesinplain-api-....run.app`. Write down the Service URL as `<run-url>`.
If it fails, nothing is serving yet; read the message and ask.
   If the two Supabase addresses name different projects (TD-117), the deployment fails with
   "The user-provided container failed to start" and the revision never becomes ready. The
   logs (B7 step 9) then show one line naming both project refs, for example `DATABASE_URL
   names Supabase project <ref-a> but SUPABASE_URL names <ref-b>` (or `names a different
   project` when the first ref does not look like one), and never a value. Fix the
   wrong one: a new version of the `database-url` secret (then change `:1` to `:2` in your
   flags file) or SUPABASE_URL in the flags file, and deploy again. An address the check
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
gcloud run services describe salesinplain-api --region=us-east4
```
**Expected, among the lines:** the image `...@sha256:<digest>`, `containerConcurrency: 8`,
`timeoutSeconds: 120`, `autoscaling.knative.dev/maxScale: '2'`, no minScale (0), limits
`cpu: '1'` and `memory: 2Gi`, service account `salesinplain-api-run@...`, the three secrets as
`secretKeyRef` with `key: '1'`, and no `run.googleapis.com/cpu-throttling: 'false'` line
(missing or `'true'` means request-based billing).
9. No errors in the logs:
```powershell
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND severity>=ERROR" --freshness=1h --limit=20
```
**Expected:** no output. (After a failed start, this is where the TD-117 message appears.)
10. Later (after a week, and after the website switch): requests turned away because both
    instances were full:
```powershell
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND httpRequest.status=429" --freshness=7d --limit=20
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
gcloud run revisions list --service=salesinplain-api --region=us-east4
```
```powershell
gcloud run services update-traffic salesinplain-api --region=us-east4 --to-revisions=<previous-revision>=100
```
**Expected:** `Traffic: 100% <previous-revision>`.
- To take Cloud Run away completely:
```powershell
gcloud run services delete salesinplain-api --region=us-east4
```
**Expected:** a confirmation prompt, then `Deleted service [salesinplain-api].` The image, the
secrets and the demo database stay; deploying again is B6.
- The way back from Cloud Run to Render **after** the website switch belongs to the switch
  runbook.

## Not in this step
Cloud Scheduler keep-alive, the read-only migration_checker role for the deploy workflow's
demo check, moving the UptimeRobot monitor, the website switch, custom SMTP.
