# Step 7.4 security review: backend and website (2026-12-28)

**Findings: 0 high, 4 medium, 18 low.**

## Scope and method

- **Backend:** retailinsight-api main b70d081, the merge of PR #72.
- **Website:** retailinsight-web main, read only. The local copy was one commit behind e71426b, which changes only the date guidance text.
- **Reviews:** two security-reviewer runs, one at a time: the backend, then the website.
- **My own read-only checks:**
  - the development database through supabase-dev: RLS, grants, policies, functions, storage, cron and the advisors;
  - CI and Dependabot through `gh`.
- I checked every finding in the code or the database before reporting it.
- Not read: no .env file was read and no secret was printed.

Owner, in the table below:

- **Backend:** this repository.
- **Lovable:** the website.
- **Migration:** a database change through Lovable.
- **Dashboard:** a setting you change.

## Findings

| # | Severity | Where | What could go wrong | Fix | Owner | Status |
|---|---|---|---|---|---|---|
| B-M1 | Medium | db/migrations/001_initial.sql:181 (`usage_counters.user_id ... on delete cascade`, confirmed on dev); app/db/repositories/messages.py:75-76 | Guests created about 47 hours earlier each use 15 questions. The hourly purge then deletes them and their counter rows. The day's global total drops, so up to 150 more questions open up, every hour. | A per-day table with no user foreign key, holding the global total and the guests' total, updated in the claim statement and on refund | Migration + backend | **TD-105, separate PR, required before public launch** |
| B-M2 | Medium | app/config.py:133-135; app/questions/store.py | 10 anonymous sign-ins × 15 = 150 questions, so every user gets 429 until midnight UTC. | Guests together get at most 100 of the 150. Lower Supabase's anonymous sign-in rate limit. **The guests' share reads the same counters the purge deletes, so it has the B-M1 hole until TD-105** (which stores a separate daily guest total). | Backend + dashboard + migration | Share fixed in this PR; TD-105 |
| B-M3 | Medium (TD-019) | app/api/analyze.py and the other write routes | A loop on POST analyze (each run saves up to 1,000 result rows) or on conversations, feedback and insights fills the 500 MB free database and the 4-connection pool. | Per-user token buckets, a stricter bucket for routes that create rows, and daily caps on created runs and conversations (see "Rate limits" below) | Backend | Fixed in this PR |
| W-M1 | Medium | web src/hooks/use-sign-out.ts:16 | `signOut()` fails on a network error or 5xx and the result is ignored. The token stays in localStorage while the app goes to the sign-in page. On a shared computer the next person is still signed in. "Leave demo" has the same problem. | On error, `signOut({ scope: "local" })`, check that `getSession()` is null, then show "Signed out on this device; we couldn't end your other sessions." | Lovable | Done (retailinsight-web 9565cc5: verified sign-out, local fallback, session checked; checked at the Phase 7 check) |
| B-L1 | Low | app/ai/orchestrator.py:683; app/ai/literal_days.py:489 | Text in a file leads the model to copy the app's literal-day reply ("Your data ends on ..., so there is nothing for today"). Its option then works as the app's date button, so the user gets the wrong period. A French imitation passed grounding (test). | Refuse model clarifications that match the literal-day reply's patterns, as for the relative reply | Backend | Fixed |
| B-L2 | Low | app/config.py:105 | APP_ENV defaulted to development, so a deploy that loses it serves /docs and logs at DEBUG. | Default production | Backend (+ check the host setting) | Fixed |
| B-L3 | Low | app/factory.py | No nosniff, Referrer-Policy or no-store on API answers. | Pure ASGI middleware. A header a route sets is never replaced, and the stream arrives event by event. | Backend | Fixed |
| B-L4 | Low | public.is_guest() (001_initial.sql:292) | `coalesce(..., false)`: a token without the is_anonymous claim could write a business profile. Supabase always sends the claim. | `coalesce(..., true)` | Migration | TD-106 |
| B-L5 | Low | app/upload_limit.py:63-66 | "Bearer x" with a 10 MB body is spooled before the 401. | Verify the upload's token in the middleware, in a worker thread, before any body is read. The 401 and 503 answers, CORS headers and request id are the same as before, and the token is never logged. | Backend | Fixed |
| B-L6 | Low (TD-036) | app/auth/jwks.py | A key fetch that hangs blocks every refresh. About 70 minutes later every request gets 503. | Abandon the fetch after the cooldown, use a generation per fetch so a late result changes nothing, and allow at most 2 abandoned threads | Backend | Fixed |
| B-L7 | Low (TD-102) | ops.purge_health | Nothing alerts when the purge stops, so guest data outlives the promised 48 hours. | GET and HEAD /health/purge return 200 or 503 (see below), plus a free uptime monitor | Backend + dashboard | Fixed; UptimeRobot monitor added (build log 2026-12-29) |
| B-L8 | Low | app/config.py:55-57 | The only ceiling in dollars is the Anthropic Console spend limit (not checked). | Set a monthly limit | Dashboard | Done: Anthropic monthly limit US$5 (build log 2026-12-29) |
| W-L1 | Low | web src/start.ts:34; no _headers | No CSP, so a future XSS could read the session in localStorage; clickjacking. | Start with `Content-Security-Policy-Report-Only` plus nosniff and Referrer-Policy, with **no framing block** (the Lovable editor shows the site in a frame). Enforce after a clean week, with frame-ancestors allowing the editor's origins. | Lovable | To send; Lovable must confirm headers (below) |
| W-L2 | Low | web AnswerCard.tsx:15; app/schemas/conversations.py:66-70 | Model-written options are one-click send buttons, like the app's replies. Injected text could offer a misleading suggestion that uses a question. No other user's data is reachable. | `option_source` app or model; model options go into the composer instead | Backend schema + Lovable | TD-107 |
| W-L3 | Low | web src/routes/sign-in.tsx:11 | `/\evil.com` passes the redirect check. `pushState` probably refuses it today (not checked). | Reject backslashes, control characters and whitespace; require `new URL(r, location.origin).origin === location.origin` | Lovable | Done (retailinsight-web 9565cc5, src/lib/sign-in-redirect.ts) |
| W-L4 | Low | web: .env is tracked, .gitignore has no entry | A secret added later would be committed, or bundled if it is VITE_. | Lovable manages this file: **keep it tracked**. A CI step that checks variable names only (below) | Lovable | Open (STATUS Open issues: the variable-name check is left out for now) |
| W-L5 | Low | web .github/workflows/web-ci.yml:18, :61 | Actions pinned by tag; Bun version not fixed. | SHA pins (below), `bun-version`, `persist-credentials: false` | Lovable | Done (retailinsight-web 9565cc5: SHA pins, bun-version, persist-credentials false) |
| W-L6 | Low | web web-ci.yml:38 | The secret grep is case-sensitive and misses `sb_secret_` and client.server imports. | `-i`, an `sb_secret_[A-Za-z0-9_-]{10,}` pattern, and a step failing on `integrations/supabase/client\.server` imports | Lovable | Done (retailinsight-web 9565cc5: case-insensitive, new-style secret key pattern, server-client import check) |
| W-L7 | Low | web ResetPasswordForm.tsx:39 | Raw GoTrue error text is shown. | `friendlyAuthError(err, "reset-password")` | Lovable | Done (retailinsight-web 9565cc5: friendlyAuthError) |
| W-L8 | Low | web use-active-dataset.tsx:15, use-conversation-list-visibility.ts:3, guest-session.ts:66 | The next person on the browser sees the previous user's id and last dataset id (RLS still blocks the data). | Remove `retailinsight.*` and `retailinsight:*` keys on sign-out and Leave demo | Lovable | Done (retailinsight-web 9565cc5: the app's local-storage keys removed on sign-out) |
| C-L1 | Low | .github/workflows/e2e.yml, frontend-contract.yml | No permissions block (the repository default is read today); actions pinned by tag | `permissions: contents: read`; SHA pins (owner decision 2026-12-28) | Backend | Fixed |
| D-L1 | Low | Supabase Auth (advisor) | Leaked-password protection is off. | Turn it on (Authentication > Passwords) | Dashboard | To do |

### Checks that passed

- **Sign-in:** every /api route requires a verified token from the router itself (app/factory.py). Algorithms are pinned; aud, iss and exp are required; a token without the anonymous claim is treated as a guest. `tests/test_security_matrix.py` checks every route against every kind of caller.
- **Missing ids:** a missing id and another user's id run the same query and give the same 404.
- **Guests:** every write route refuses them on the server with 403. Guests may only rename and delete their own conversations, ask questions, rate answers and save insights.
- **Demo:** the API filters the demo out of every write, and the guard_demo_rows triggers refuse any change to demo rows.
- **Make current** (PATCH /api/datasets/{id}):
  - it takes a FOR UPDATE lock on the dataset, the same lock as prepare, delete and column edits;
  - the target must be a ready version of the same dataset;
  - the 409 is checked before the target lookup, so a foreign version id is never revealed;
  - the website's button is shown only to owners of datasets that are not the demo, and sends once.
- **Question caps:** one claim statement under a per-user lock and the global lock.
  - A repeated client_message_id returns the saved answer with no AI call.
  - A click on a date button is a new, counted question.
  - The website disables double sends, gives each click a new id, and reuses the id on retry.
- **Database (dev):**
  - RLS is on for all 10 public tables. anon and authenticated have SELECT only.
  - The only writes are column INSERT and UPDATE grants on business_profiles. The policy refuses guests, and the CHECK constraints bound every length.
  - No storage.objects policies, so the browser has no storage access. The bucket is private, 10 MB.
  - No SECURITY DEFINER function is executable by clients, and the ops schema has no grants.
  - The cron purge succeeded on each of its last runs.
  - The advisors' anonymous-access warnings are expected (every policy checks auth.uid()); the ops archive tables having no policy is intended.
- **CORS:** explicit origins, credentials off, explicit methods and headers. Error bodies never include stack traces. Logs carry a hashed user id and no question text.
- **Website:**
  - No secret keys. The browser only reads the API-owned tables and never writes them.
  - Nothing imports src/integrations/supabase/client.server.ts. It is a lazy Proxy with no key literal and cannot be bundled.
  - AI and dataset text is plain JSX text; the only dangerouslySetInnerHTML is the static chart style.
  - Drafts are kept in memory only, and the query cache is cleared on sign-out and on any change of user.
- **Uploads and exports:** body caps before parsing, the zip and cell limits, CSV formula neutralisation and the safe export filename were unchanged since the Phase 6 review, and the tests still pass.

## Rate limits (B-M3, TD-019)

### How many API requests the website makes

Counted in retailinsight-web. Only requests to our /api count; lists, conversations and messages are read from Supabase directly. A query used by several components makes one request. Queries are refetched on mount and on window focus, with no automatic retry.

| Page | /api requests |
|---|---|
| Analyst | 2: /api/me, the profile behind the version badge |
| Dataset, owner | 3: profile, prepare/suggestions, preview; the Columns tab adds 1 = 4 |
| Dataset, guest | 3-4 |
| Settings | 1 |
| Dashboard, insights, data list | 0 |

- Sending a question adds 3 requests. A window re-focus refetches up to 3.
- Three full page loads in a row are about 20 requests within seconds. A test makes 18 and gets no 429.
- The website never calls POST /analyze.

### Limits (per user, per instance)

| Limit | Registered | Guest |
|---|---|---|
| Every /api request | burst 40, then 60/min | burst 30, then 30/min |
| Routes that create rows (POST analyze, POST /api/conversations, PUT feedback, POST /api/insights) | burst 10, then 10/min | burst 5, then 5/min |
| Analysis runs created per UTC day, counted from the database | 300 | 60 |
| Conversations created per UTC day, counted from the database | 100 | 30 |

- Runs from questions count toward the run cap, and their own cap is lower.
- Feedback and saved insights are at most one per run (unique indexes), so the run cap bounds them.
- The count and the insert run under a per-user advisory lock, so parallel requests cannot pass the cap (db test).

What remains possible:

- **Deleting conversations** lowers today's count, but the rows are gone, so the database does not grow. Users cannot delete runs (a conversation delete detaches them), so the run cap holds.
- **New guests:** each new guest gets a fresh allowance, limited only by Supabase's anonymous sign-in rate limit (per IP, default 30/hour, to confirm). One IP could create about 30 × 60 = 1,800 runs an hour, all deleted 48 hours later. Lower that limit to about 10/hour. An attacker rotating IP addresses remains possible (TD-108).
- **Per instance:** the buckets are in memory, so each instance has its own. PRD 14 allows up to 2 Cloud Run instances, which doubles the effective per-minute numbers. Review them before running more than one instance. The daily caps are in the database and hold across instances.

### The new error code `rate_limited`

The answer is 429 in the Appendix C shape, with retry_after and Retry-After.

- **How the website shows an unknown code today:**
  - errorFromBody keeps the server's message and retry_after.
  - ApiErrorNotice shows the message and "Try again in N seconds."
  - The Analyst falls through to friendlyApiError's default: "Something went wrong", the server's message, and a Retry button.
- **So the backend can be deployed before Lovable changes.** Until Lovable updates, two things fall short:
  - the Analyst does not keep the typed question after this error;
  - the frontend-contract check reports the types as out of date (it never blocks a pull request).
- **Changes for Lovable:**
  1. Replace src/lib/api/types.ts with build/types.ts. The ErrorCode union gains `"rate_limited"`, and /health/purge is added.
  2. src/lib/api/errors.ts, `friendlyApiError`: add a case for `"rate_limited"` with the title "Slow down a little" and the server's message.
  3. `analystErrorCopy`: add a case for `"rate_limited"` with the countdown from retryAfter and showRetry true.
  4. src/hooks/use-analyst-controller.tsx:39: add `"rate_limited"` to `preservedErrors`, so the typed question is kept.

## /health/purge (B-L7, TD-102)

- **Methods:** GET, and HEAD outside the schema; free uptime monitors often send HEAD.
- **Answer:** `{"status":"ok","purge":"ok"}`, or 503 in the Appendix C shape. No counts or ids.
- **Probe:** the DatabaseProbe protections: its own short-lived connection, short timeouts, one check at a time, the result cached for 60 s. A flood reaches the database at most once a minute.
- **503 when any of these holds:**
  - the job is missing or inactive;
  - the last success is more than 2 h 15 min old;
  - overdue_guests > 0;
  - skipped_demo_owners > 0;
  - the database cannot be reached.
- **One failed run followed by a success is 200:** only the last success is read, not the last status.
- **For you:** add a free UptimeRobot monitor (HEAD or GET) for `https://<api>/health/purge`.

## CAPTCHA (do not turn it on yet)

Supabase CAPTCHA applies to every sign-up, password sign-in, anonymous (guest) sign-in and password reset. Turning it on before the website sends a token breaks all of them.

**Safe order:**

1. Create a free Cloudflare Turnstile site key.
2. Lovable sends `options.captchaToken` on signUp, signInWithPassword, signInAnonymously and resetPasswordForEmail. Deploy and test this while CAPTCHA is still off; Supabase ignores the token then.
3. Update the affected scripts and tests:
   - `eval/ask_live.py:273` signs in with the password grant, so it would fail. Switch it to an admin-made session (as at :255 and :286), and update `tests/test_ask_live.py`.
   - `e2e/guest-journey.spec.ts` (weekly, against the live site) would be blocked. It needs Turnstile's test key in a test build, or must be skipped.
   - `scripts/seed_demo.py` uses the admin API only and is unaffected.
4. Turn CAPTCHA on in Supabase, then run the sign-in and guest live checks.

**Needed for launch? No,** if these three are in place:

- the guests' share;
- TD-105;
- the anonymous sign-in rate limit lowered to about 10/hour per IP.

Registered users always keep 50 questions a day. The gap that remains (rotating IP addresses) is TD-108.

## Website headers (W-L1)

- **What I found:** no official Lovable documentation on custom response headers. One third-party article says a Lovable app is served as a static build, so only a meta-tag CSP works there (https://ptkd.com/journal/how-to-add-security-headers-to-a-lovable-app).
- **What may still work:** this site runs TanStack Start with a server request middleware (src/start.ts:34), so a response-header middleware there may work on the published site. **Ask Lovable to confirm** that the published site sends headers set there.
- **Why a meta tag is not enough:** it cannot carry frame-ancestors or report-only.
- **Start report-only:** `default-src 'self'`; `connect-src` the Supabase URL and https://retailinsight-api.onrender.com; Google fonts; nothing on framing until the editor's origins are known.

## Website CI (for Lovable; exact lines)

- web-ci.yml:18
  `- uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1`
  Add `with: persist-credentials: false`.
- web-ci.yml:61
  `- uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6 # v2.2.0`
  Add a fixed `bun-version`.
- web-ci.yml:38: add `-i`, the `sb_secret_` pattern and the client.server import check (W-L6).
- **.env names only (W-L4)**, a new step. It prints names, never values:

  ```sh
  names=$(grep -vE '^\s*(#|$)' .env | cut -d= -f1 | tr -d ' ')
  bad=$(printf '%s\n' "$names" | grep -vxE 'VITE_SUPABASE_(URL|PUBLISHABLE_KEY|PROJECT_ID)' || true)
  [ -z "$bad" ] || { echo "unexpected variable names in .env: $bad"; exit 1; }
  ```

  **You confirm** the three allowed names: I did not read the file.

Each SHA was taken from the action's official repository with `gh api` and checked against the version tag in use (v7 = v7.0.1; v2 = v2.2.0).

## Largest possible daily AI cost

Haiku 5.5 (the default), with the global cap of 150 questions a day.

**Worst case per question.** At most 4 calls (orchestrator MAX_CALLS):

- Input: about 170,000 tokens at the 1-hour cache-write price of $0.20 per million = $0.034.
- Output: 48,000 tokens (2 × 16,000 + 2 × 8,000) at $0.50 per million = $0.024.
- Total: about $0.058 per question.

**Daily totals:**

| Case | Per day |
|---|---|
| 150 questions at the worst case | about $8.70 |
| With 3 attempts per call | at most about $26 |
| Actual on dev (75 runs: average $0.0014, maximum $0.0031 per question) | about $0.21-0.47 |
| If ANTHROPIC_MODEL is set to Opus 5.5 | about $350 |

Until TD-105 is fixed, the purge can reopen the cap: up to 24 × the figures above.

## Open security tech debt

| Item | Before public launch? | Simplest free option |
|---|---|---|
| TD-019 rate limit | Yes | Fixed here |
| TD-036 hung key fetch | Yes | Fixed here |
| TD-102 purge alert | Yes (privacy promise) | Fixed here, plus the UptimeRobot monitor |
| TD-105 global and guest totals | **Yes** | Migration PR, next |
| TD-021 orphan files after a failed delete | Yes (deleted data may stay in Storage) | Run the approved scripts/sweep_orphan_files.py by hand before launch |
| TD-106 is_guest fail-open | No (Supabase always sends the claim) | With the TD-105 migration |
| TD-107 option_source | No | Schema field + website |
| TD-108 CAPTCHA | No | Turnstile, in the order above |
| TD-045, TD-050, TD-023, grounding items | No | — |

## Dependabot

- **#73**: anthropic 2.23→2.25, fastapi 0.168.3→0.168.5, hypothesis, xlsxwriter.
  - **Not a security fix.**
  - CI is red: tests/test_security_matrix.py:220 does not recognise FastAPI 0.168.5's new `_APIRouteCandidate` route wrapper. The check fails closed, as designed.
  - **Merge later:** teach the matrix walk that type on the Dependabot branch, then merge.
- **#74**: pyarrow 26.0.1→27.0.0, a major version.
  - **Not a security fix:** no advisory, and no open Dependabot alerts.
  - CI is green.
  - pyarrow reads and writes parquet in app/api/datasets.py, app/frames/loader.py and app/ingestion/pipeline.py. Risk: changed parquet defaults or behaviour, and wheels on the host.
  - **Merge later:** after this PR, on its own, then run the db suite and one live upload and preview.

## Missing tests

Added in this PR:

- **B-L1:** the literal-reply imitation, English and French, with near misses.
- **B-M2:** the guests' share, fast and db.
- **B-M3:** the rate limits (page loads, flood, writes, daily caps), plus a db race test.
- **B-L2:** APP_ENV unset gives production.
- **B-L3:** headers present; route headers kept; streaming chunk by chunk.
- **B-L5:** the upload token, refused with no body read, for 401 and 503.
- **B-L6:** JWKS late results and the thread cap.
- **B-L7:** /health/purge.

Still missing:

- **Backend:**
  - make current racing a dataset delete (db, two connections);
  - the purge during the day not reopening the caps (with TD-105);
  - is_guest without the claim (with TD-106).
- **Website (Lovable):**
  - signOut returning an error;
  - redirect vectors (`//evil.com`, `/\evil.com`, `/%09/evil.com`, `javascript:`, `https://evil.com`);
  - localStorage after sign-out and Leave demo;
  - switch-version 404;
  - HTML payloads in clarification options, cells and column names;
  - a CI check that nothing imports client.server and no `sb_secret_` value appears.

## Could not check

- .env contents in both repositories (not read, as instructed).
- **Supabase dashboard:**
  - the anonymous sign-in rate limit;
  - CAPTCHA;
  - the redirect URL allowlist;
  - JWT expiry;
  - the minimum password length.
- **Host:** APP_ENV, CORS_ORIGINS and the instance count.
- The Anthropic Console spend limit.
- The website's production bundle and source maps.
- Online CVE lookups for bun.lock.
- Whether Lovable hosting sends custom headers.
- Whether the router blocks `/\evil.com` in pushState.
- The db-marked tests: they need TEST_DATABASE_URL, so you run them.

## Review of the fixes (security-reviewer, 2026-12-29)

**0 high, 0 medium, 3 low.** All three are fixed on this branch, with tests:

- **L1, pruning:** the bucket map was pruned with the sizes of whichever bucket triggered it, so
  a write or guest bucket that was not yet full could come back full (about 15 writes a minute
  instead of 10). Now each bucket is pruned by its own refill time, at most once every 10 s, and
  only buckets that have refilled to full are dropped.
- **L2, JWKS:** a request waiting on a fetch that was abandoned meanwhile counted it as
  finished. With fresh keys it then answered 401 to a valid token with a newly rotated kid. An
  abandoned fetch now counts as failing for its waiters (503).
- **L3, uploads:** the upload middleware accepted any valid token, so a guest's 11 MB body was
  read before the route's 403. Before the body is read it now also refuses:
  - guests (403);
  - users over the request limit (429; the route then takes no second token);
  - requests with more than one Authorization header (401).

Information only, not changed:

- The question stream keeps `Cache-Control: no-cache`, which a browser may store.
- The backend's checkouts keep the read-only token (`persist-credentials` not set).
