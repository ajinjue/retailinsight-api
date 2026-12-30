# e2e: browser and device check (step 7.5)

Playwright checks of the live website (https://retailinsight-web.lovable.app, API
https://retailinsight-api.onrender.com). The wording follows retailinsight-web; if Lovable changes a
label, update the text in the spec, never the website from here.

| Journey | Where | Browsers | Guest accounts | AI questions |
|---|---|---|---|---|
| Guest | GitHub Actions (`e2e` workflow) | Chromium, Firefox, WebKit, iPhone 13, Pixel 7 | 5 per run | 0, or 1 (Chromium) with "ask_ai_question" |
| Registered | The owner's PC only | Installed Microsoft Edge | 0 | 0, or 1 with `RUN_AI_QUESTION=1` |

Every page and tab is checked for console errors, horizontal scrolling at 360 px (by resizing, no
reload) and accessibility (axe, WCAG 2.0/2.1 A and AA). Problems are website findings for Lovable:
`test-results/findings-<browser>.json` lists page, browser, severity and rule, plus every failed
request (method, status and address with ids, query values and tokens removed) so a console
"status of 400" can be traced. `browser-<browser>.json` has the browser version, crash details if
the test browser crashed, and the runner's free memory at each page.

Expected, do not investigate: `POST no response (net::ERR_ABORTED)` on
`/api/conversations/:id/messages/stream` after an answer. The website closes the answer stream
itself once the full answer has arrived; it is a moderate request finding and does not fail the
test.

One allowlist entry, approved by the owner: Firefox's "Cookie “__cf_bm” has been rejected for
invalid domain." (Cloudflare's own cookie, not the website's code). It is matched exactly, does not
fail the test, and is still counted (severity minor, and an "allowlisted console messages"
annotation).

## Guest journey on GitHub

Actions > e2e > Run workflow > choose the branch > keep the default addresses > Run.
- Creates 5 guest accounts (Supabase allows 10 anonymous sign-ins per hour per IP address): start
  at most one run an hour. Guests are purged after about 48 hours.
- "ask_ai_question" asks one question as a guest on Chromium (counts toward the guests' share).
- The weekly schedule stays off until the repository variable `DEMO_URL` is set (Phase 8).
- The uploaded `e2e-results` artifact holds only scanned, redacted files (`results.json`,
  findings, masked failure screenshots).

## Registered journey in Edge (owner's PC)

Needs an account that already has a business profile. In a separate PowerShell window (not `!`
in Claude Code), from `e2e/`. On this PC PowerShell scripts are disabled, so call `npm.cmd` and
`npx.cmd` (the plain `npm` and `npx` names start `.ps1` scripts that PowerShell refuses):

```powershell
npm.cmd ci
$env:DEMO_URL = "https://retailinsight-web.lovable.app"
$env:API_URL = "https://retailinsight-api.onrender.com"
$env:E2E_EMAIL = Read-Host "E2E email"
$env:E2E_PASSWORD = [Net.NetworkCredential]::new('', (Read-Host "E2E password" -AsSecureString)).Password
npx.cmd playwright test --project=registered; npm.cmd run scan
Remove-Item Env:E2E_EMAIL, Env:E2E_PASSWORD
```

- Uploads the first 300 rows of `sample-data/demo_retail_messy.csv` as `e2e-<time>-<random>.csv`,
  checks Columns ("needs cleaning"), cleans into version 2, confirms the columns, makes version 1
  current, deletes the dataset and signs out.
- With `$env:RUN_AI_QUESTION = "1"` before the run, it also asks one question, exports the CSV,
  and saves and deletes an insight (1 of the account's 30 daily questions). Remove the variable
  afterwards: `Remove-Item Env:RUN_AI_QUESTION`.
- It deletes only the dataset and insight it created, by the ids it captured, also after a
  failure. If an upload's id could not be captured it deletes nothing and names the dataset to
  delete by hand.
- Credentials are never printed or written: no screenshots, traces or results file; the console
  reporter redacts; `npm.cmd run scan` checks `test-results/`.
- One upload counts toward the daily upload limit; deleting the dataset does not give it back.

## Optional: guest journey locally

Only if Playwright's own browsers run on this PC; if Windows Application Control blocks them, use
the GitHub run instead.

```powershell
npx.cmd playwright install --only-shell chromium   # about 110 MB; firefox and webkit are similar
$env:DEMO_URL = "https://retailinsight-web.lovable.app"
npx.cmd playwright test --project=chromium; npm.cmd run scan
```

One guest per command; the local ledger (`.guest-ledger.json`) refuses a 9th guest within an hour.

## Checks without the live site

(On the owner's PC: `npm.cmd run ...`.)

- `npm run typecheck`
- `npm run selfcheck`: offline proof (installed Edge locally; Chromium, Firefox and WebKit in CI)
  that the guards block a second guest sign-in and any unapproved conversation or question, that
  the pacer waits before the API rate limit, that redaction removes ids, tokens and emails, that
  failed-request addresses lose ids and query values, that only the exact Cloudflare cookie message
  is allowlisted, that Back waits for a late redirect, and that the pinned Firefox does not crash on
  an axe scan followed by role lookups (Playwright issues #43967 and #44135, fixed from 1.66).
- `npm run scan`: redacts and checks `test-results/` and `results.json`; deletes everything and
  exits 1 if anything sensitive is left.

## Safety rules built in

- One worker, no retries, one guest sign-in per test (a second is blocked in the browser).
- `POST /api/conversations` and questions are blocked unless `RUN_AI_QUESTION=1`.
- The journey paces its `/api` requests under the API's per-user limits (guests 30 burst / 30 a
  minute, registered 40 / 60, writes 5 and 10); a 429 is reported as "test went too fast", never
  as a website finding.
