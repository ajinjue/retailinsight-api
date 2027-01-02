# Releasing a new API version on Cloud Run

Use this after a pull request is merged into `main` and the change should go live. It builds
the image from `main`, deploys it with every existing setting kept, checks it and, if needed,
goes back to the previous revision. It asks no AI question and costs nothing beyond Cloud Run's
free tier. (The `/release` skill is the fuller, tagged release with reviews and a smoke
evaluation; this page is only the deployment.)

How to read it: numbered steps, one command per block, then **Expected:**. **Stop** means: do
not go on; ask first. Use one Windows PowerShell window for the whole page, in any folder.
Always type `gcloud.cmd`, not `gcloud`, and `curl.exe`, not `curl` (the reasons are at the top
of [step 8.2 part B](step-8-2-cloud-run.md)). The project and region were set there
(`gcloud.cmd config set project salesinplain`, `run/region us-east4`).

## R0. Before you start
1. GitHub → salesinplain-api → the merged pull request. **Expected:** CI green on `main`.
   **Stop** if the pull request added a file under `db/migrations/`: the demo database needs it
   first (a separate, owner-checked step).
2. Read the service as it is now:
```powershell
$svc = gcloud.cmd run services describe salesinplain-api --region=us-east4 --format=json | Out-String | ConvertFrom-Json
```
**Expected:** no output and no error.
3. Which revision really serves visitors (`status.traffic`, not
   `status.latestReadyRevisionName`: after a going-back, R4, traffic is pinned to an older
   revision, and the newest ready revision then serves nobody):
```powershell
$svc.status.traffic | Format-Table revisionName, percent, latestRevision
```
**Expected:** one row with `100`, for example `salesinplain-api-00002-sc5`. Write its
`revisionName` down as `<previous>`. If `latestRevision` is `True`, new deployments receive
traffic by themselves. If it is empty or `False`, traffic is **pinned** to that revision: remember
this for R2 step 2. **Stop** if there is more than one row.
4. Read `<previous>` itself:
```powershell
$rev = gcloud.cmd run revisions describe <previous> --region=us-east4 --format=json | Out-String | ConvertFrom-Json
```
**Expected:** no output and no error.
5. The image `<previous>` runs, read from the revision (when traffic is pinned,
   `$svc.spec.template` shows the newest revision's image, not the serving one's):
```powershell
$rev.spec.containers[0].image
```
**Expected:** `us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:...`. Write it down
as `<previous-image>`.
6. Going back needs that image to still exist. Artifact Registry deletes every `api` version
   older than 1 day except the 9 newest
   ([deploy/artifact-registry-cleanup.json](../deploy/artifact-registry-cleanup.json)). Each
   publish adds **three** rows with the same time (CREATE_TIME): the digest that is deployed
   (no size shown), the image itself (about 230 MB) and a small one (about 1.7 KB). So 9
   versions are 3 publishes, and after this release the previous image stays only if at most
   **2** publishes are made after it. Rule: deploy every image you publish. List the images:
```powershell
gcloud.cmd artifacts docker images list us-east4-docker.pkg.dev/salesinplain/salesinplain/api
```
**Expected:** the `sha256:...` of `<previous-image>` is in the DIGEST column, and at most
**3** rows (one publish) are newer than its publish time. R1 adds three more, which makes at
most 6 newer rows, so `<previous-image>`'s publish is still within the 9 kept. Count rows with
a newer time, not only rows above it: the three rows of one publish share one time. **Stop** if
it is missing or more than 3 rows are newer: after R1 it could be deleted a day later, and
going back would then need a rebuild.

## R1. Publish the image (GitHub, no cost)
1. GitHub → salesinplain-api → Actions → **publish image** → **Run workflow** → branch `main`
   → **Run workflow**.
   **Expected** (about 2 to 5 minutes): both jobs green; the run's summary shows "Container
   smoke" and "Published image" with one line
   `us-east4-docker.pkg.dev/salesinplain/salesinplain/api@sha256:...`. Copy that whole line as
   `<new-image>`. If it fails, nothing is deployed: see step 8.2 part B, B5 step 8.

## R2. Deploy by digest, keeping every setting
1. Only the image changes; environment variables, secrets, limits, scaling and the service
   account stay as they are (no flags file here):
```powershell
gcloud.cmd run deploy salesinplain-api --region=us-east4 --image=<new-image>
```
**Expected:** `Deploying container to Cloud Run service [salesinplain-api] ... Done.` and a line
naming the new revision, for example `Revision [salesinplain-api-00002-abc] has been deployed
and is serving 100 percent of traffic.` Write the revision down as `<new>`. If it says the
revision is serving **0** percent, traffic is pinned: step 2. If the deployment fails, visitors
still use `<previous>`; read the message and ask.
2. Only if R0 step 3 showed pinned traffic, or step 1 said 0 percent:
```powershell
gcloud.cmd run services update-traffic salesinplain-api --region=us-east4 --to-latest
```
**Expected:** a `Traffic:` line with `100%` on `LATEST` (currently `<new>`).
3. Read the service again and check who serves:
```powershell
$svc = gcloud.cmd run services describe salesinplain-api --region=us-east4 --format=json | Out-String | ConvertFrom-Json
```
```powershell
$svc.status.traffic | Format-Table revisionName, percent, latestRevision
```
**Expected:** one row, `<new>` with `100` and `latestRevision` `True`.

## R3. Check it (no paid calls)
1. The image is the new one:
```powershell
$svc.spec.template.spec.containers[0].image
```
**Expected:** exactly `<new-image>`.
2. The settings did not change:
```powershell
gcloud.cmd run services describe salesinplain-api --region=us-east4
```
**Expected:** the same list as step 8.2 part B, B7 step 8: `containerConcurrency: 8`,
`timeoutSeconds: 120`, `maxScale: '2'`, no minScale, `cpu: '1'`, `memory: 2Gi`, the
`salesinplain-api-run@...` service account, the three secrets as `secretKeyRef`, and no
`cpu-throttling: 'false'` line.
3. Health, database and guest purge:
```powershell
curl.exe -s https://salesinplain-api-380802479895.us-east4.run.app/health
```
**Expected:** `{"status":"ok"}`
```powershell
curl.exe -s https://salesinplain-api-380802479895.us-east4.run.app/health/db
```
**Expected:** `{"status":"ok","database":"ok"}`
```powershell
curl.exe -s https://salesinplain-api-380802479895.us-east4.run.app/health/purge
```
**Expected:** `{"status":"ok","purge":"ok"}`. A single 503 right after another check can be
TD-121 (a second request while the first check runs); wait 10 seconds and run it again.
4. No token, no data:
```powershell
curl.exe -s -o NUL -w "%{http_code}" https://salesinplain-api-380802479895.us-east4.run.app/api/me
```
**Expected:** `401`
5. The website is still allowed:
```powershell
curl.exe -s -i -X OPTIONS -H "Origin: https://salesinplain.lovable.app" -H "Access-Control-Request-Method: GET" https://salesinplain-api-380802479895.us-east4.run.app/api/me
```
**Expected:** `HTTP/1.1 200` and `access-control-allow-origin: https://salesinplain.lovable.app`.
6. The website: open https://salesinplain.lovable.app, sign in, open Data and a dataset.
   **Expected:** it loads as before (no question needed).
7. After about 10 minutes, the API's own messages above INFO (no double quotes inside a filter:
   Windows PowerShell 5.1 removes them):
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND jsonPayload.level:* AND NOT jsonPayload.level=INFO" --freshness=1h --limit=20
```
**Expected:** no output. Then errors of every kind:
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND (severity>=ERROR OR jsonPayload.level=ERROR OR jsonPayload.level=CRITICAL)" --freshness=1h --limit=20
```
**Expected:** no output. (Warnings by `severity` also list Cloud Run's own entries for
ordinary 401, 404 and refused preflight requests; see step 8.2 part B, B7 step 9.)
8. The new revision writes `severity` (Cloud Logging reads the level from it):
```powershell
gcloud.cmd logging read "resource.type=cloud_run_revision AND resource.labels.service_name=salesinplain-api AND severity=INFO AND jsonPayload.level=INFO" --freshness=1h --limit=1
```
**Expected:** one entry with `severity: INFO` and `revision_name: <new>`. No output means the
new revision's lines carry no severity yet, or no request reached it in the last hour: open the
website once (step 6) and run it again.

If any check fails and you cannot see why: R4.

## R4. Going back to the previous revision
1. Send all traffic to `<previous>` (written down in R0 step 3):
```powershell
gcloud.cmd run services update-traffic salesinplain-api --region=us-east4 --to-revisions=<previous>=100
```
**Expected:** `Traffic: 100% <previous>`. This works only while `<previous-image>` is still in
Artifact Registry (R0 step 6).
2. Check: R3 steps 3 to 5. **Expected:** as there.
3. Important: traffic is now **pinned** to `<previous>`. A later deployment receives **no
   traffic** until you run:
```powershell
gcloud.cmd run services update-traffic salesinplain-api --region=us-east4 --to-latest
```
   The next release does this in R2 step 2 (R0 step 3 shows the pin).
4. Record what happened in docs/build-log.md (through a pull request) and ask.
