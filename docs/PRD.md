**Product Requirements Document**

**RetailInsight AI**

Context-aware data analysis assistant for retail and sales datasets

------------------------------------------------------------------------

Portfolio MVP \| Version 2.0 \| 12 November 2026 (updated 16 November
2026)

Supersedes PRD v1.0 (8 November 2026)

Prepared as a practical software and data-engineering portfolio project

**Contents**

[Document control [5](#document-control)](#document-control)

[What changed from v1.0
[5](#what-changed-from-v1.0)](#what-changed-from-v1.0)

[1. Executive summary [7](#executive-summary)](#executive-summary)

[2. Product vision and positioning
[8](#product-vision-and-positioning)](#product-vision-and-positioning)

[2.1 Vision [8](#vision)](#vision)

[2.2 Positioning [8](#positioning)](#positioning)

[2.3 Honest market position
[8](#honest-market-position)](#honest-market-position)

[2.4 Target employer audiences
[8](#target-employer-audiences)](#target-employer-audiences)

[2.5 Portfolio signals checklist
[9](#portfolio-signals-checklist)](#portfolio-signals-checklist)

[2.6 Product principles [10](#product-principles)](#product-principles)

[3. Problem statement and opportunity
[10](#problem-statement-and-opportunity)](#problem-statement-and-opportunity)

[3.1 Problem to validate
[10](#problem-to-validate)](#problem-to-validate)

[3.2 Opportunity boundary
[10](#opportunity-boundary)](#opportunity-boundary)

[4. Goals, non-goals and success measures
[10](#goals-non-goals-and-success-measures)](#goals-non-goals-and-success-measures)

[4.1 Goals [10](#goals)](#goals)

[4.2 Non-goals for the MVP
[11](#non-goals-for-the-mvp)](#non-goals-for-the-mvp)

[4.3 Success measures [11](#success-measures)](#success-measures)

[5. Users and use cases
[13](#users-and-use-cases)](#users-and-use-cases)

[5.1 Personas [13](#personas)](#personas)

[5.2 Core use cases [13](#core-use-cases)](#core-use-cases)

[6. Scope and release boundaries
[14](#scope-and-release-boundaries)](#scope-and-release-boundaries)

[6.1 MVP scope (P0) [14](#mvp-scope-p0)](#mvp-scope-p0)

[6.2 Desirable if time permits (P1)
[15](#desirable-if-time-permits-p1)](#desirable-if-time-permits-p1)

[6.3 Deferred (P2 and later)
[15](#deferred-p2-and-later)](#deferred-p2-and-later)

[7. Functional requirements
[15](#functional-requirements)](#functional-requirements)

[8. User journeys and experience requirements
[20](#user-journeys-and-experience-requirements)](#user-journeys-and-experience-requirements)

[8.1 First-time registered user
[20](#first-time-registered-user)](#first-time-registered-user)

[8.2 Guest (employer) journey
[20](#guest-employer-journey)](#guest-employer-journey)

[8.3 Returning user [21](#returning-user)](#returning-user)

[8.4 UX requirements [21](#ux-requirements)](#ux-requirements)

[9. Data and memory model
[21](#data-and-memory-model)](#data-and-memory-model)

[9.1 Core entities [21](#core-entities)](#core-entities)

[9.2 Demo data model [23](#demo-data-model)](#demo-data-model)

[9.3 Memory categories [23](#memory-categories)](#memory-categories)

[9.4 Context rules [23](#context-rules)](#context-rules)

[9.5 Ops analytics layer
[24](#ops-analytics-layer)](#ops-analytics-layer)

[9.6 Retention [24](#retention)](#retention)

[10. AI and analytical architecture
[25](#ai-and-analytical-architecture)](#ai-and-analytical-architecture)

[10.1 Responsibility split
[25](#responsibility-split)](#responsibility-split)

[10.2 Canonical tool set [25](#canonical-tool-set)](#canonical-tool-set)

[10.3 Question-to-tool mapping
[26](#question-to-tool-mapping)](#question-to-tool-mapping)

[10.4 Parameter conventions
[27](#parameter-conventions)](#parameter-conventions)

[10.5 Date anchoring rule
[28](#date-anchoring-rule)](#date-anchoring-rule)

[10.6 Analysis execution flow
[28](#analysis-execution-flow)](#analysis-execution-flow)

[10.7 Tool result contract
[28](#tool-result-contract)](#tool-result-contract)

[10.8 Data preparation: cleaning and enrichment (allowlist)
[29](#data-preparation-cleaning-and-enrichment-allowlist)](#data-preparation-cleaning-and-enrichment-allowlist)

[10.9 LLM configuration [30](#llm-configuration)](#llm-configuration)

[10.10 Ambiguity and unsupported requests
[31](#ambiguity-and-unsupported-requests)](#ambiguity-and-unsupported-requests)

[11. Technical architecture
[31](#technical-architecture)](#technical-architecture)

[11.1 Option A: who builds what
[31](#option-a-who-builds-what)](#option-a-who-builds-what)

[11.2 Request flow and trust boundary
[32](#request-flow-and-trust-boundary)](#request-flow-and-trust-boundary)

[11.3 Frontend data-access rules
[32](#frontend-data-access-rules)](#frontend-data-access-rules)

[11.4 Upload pipeline [32](#upload-pipeline)](#upload-pipeline)

[11.5 Repositories [33](#repositories)](#repositories)

[11.6 API surface [34](#api-surface)](#api-surface)

[11.7 Hosting strategy [35](#hosting-strategy)](#hosting-strategy)

[11.8 Development workflow (Claude Code workspace)
[35](#development-workflow-claude-code-workspace)](#development-workflow-claude-code-workspace)

[12. Security, privacy and responsible use
[37](#security-privacy-and-responsible-use)](#security-privacy-and-responsible-use)

[12.1 Trust model [37](#trust-model)](#trust-model)

[12.2 Controls [38](#controls)](#controls)

[13. Non-functional requirements
[39](#non-functional-requirements)](#non-functional-requirements)

[13.1 Platform compatibility
[40](#platform-compatibility)](#platform-compatibility)

[14. Cost and usage controls
[41](#cost-and-usage-controls)](#cost-and-usage-controls)

[15. Acceptance criteria and test strategy
[42](#acceptance-criteria-and-test-strategy)](#acceptance-criteria-and-test-strategy)

[15.1 MVP acceptance criteria
[42](#mvp-acceptance-criteria)](#mvp-acceptance-criteria)

[15.2 Test layers [43](#test-layers)](#test-layers)

[15.3 Evaluation set [44](#evaluation-set)](#evaluation-set)

[15.4 Refactoring strategy
[45](#refactoring-strategy)](#refactoring-strategy)

[15.5 Automation policy [46](#automation-policy)](#automation-policy)

[15.6 Production readiness of AI-generated code
[48](#production-readiness-of-ai-generated-code)](#production-readiness-of-ai-generated-code)

[16. Delivery plan and milestones
[48](#delivery-plan-and-milestones)](#delivery-plan-and-milestones)

[17. Risks, assumptions and dependencies
[50](#risks-assumptions-and-dependencies)](#risks-assumptions-and-dependencies)

[17.1 Assumptions [52](#assumptions)](#assumptions)

[17.2 Dependencies [52](#dependencies)](#dependencies)

[18. Portfolio deliverables
[53](#portfolio-deliverables)](#portfolio-deliverables)

[19. Future roadmap [54](#future-roadmap)](#future-roadmap)

[Appendix A: Demo data dictionary
[54](#appendix-a-demo-data-dictionary)](#appendix-a-demo-data-dictionary)

[Appendix B: Key terminology
[55](#appendix-b-key-terminology)](#appendix-b-key-terminology)

[Appendix C: Decision log
[56](#appendix-c-decision-log)](#appendix-c-decision-log)

# Document control

| **Field** | **Details** |
|----|----|
| Product | RetailInsight AI |
| Document | Product Requirements Document (PRD) |
| Version / status | 2.0 – Revised baseline after critical review; replaces v1.0 |
| Date | 12 November 2026; updated 16 November 2026 |
| Updates | 16–18 November 2026: development workflow, testing and refactoring, platform compatibility, automation, response reporting, pre-ship safeguards and a duplicate-removal pass. 16 December 2026: date anchoring at a month or quarter end and comparison periods (§10.3, §10.5; owner decision). Details: the What changed from v1.0 table below and the decision log (Appendix C). |
| Companion document | RetailInsight AI Build Guide v2.0 (step-by-step build instructions and prompts) |
| Primary audience | Product owner/developer, technical reviewers, portfolio evaluators and prospective employers |
| Product stage | Portfolio MVP; not a production-grade commercial SaaS commitment |
| Working assumption | Retail and sales data are the demonstration domain; the analytical core stays reusable for other tabular datasets. |

## What changed from v1.0

Version 1.0 was a strong specification. Its core principles are kept
unchanged: deterministic numbers, structured memory, transparency,
honest limitations and security by default. Version 2.0 fixes the
problems found in the critical review:

| **Area** | **Problem in v1.0 (and the v1.0 build guide)** | **Resolution in v2.0** |
|----|----|----|
| Platform fit | The build guide asked Lovable to build and integrate a Python FastAPI backend, which Lovable cannot create, run or host. | Option A adopted: Lovable builds the frontend, sign-in and database schema only. The Python backend is built with Claude Code, hosted on Render during development and on Google Cloud Run for the public demo (§11). |
| Build order | The PRD said "analytics core first"; the guide built the landing page and dashboard first and integrated FastAPI in two different phases. | One build order shared by both documents, with a thin end-to-end slice early and the analytics engine before the chat UI (§16). |
| Scope drift | The guide added questions ("unusual patterns", "performing poorly", "average daily sales") and modules that did not map to the eight PRD tools. | One canonical tool set (10 analytical tools + 2 control tools) and a question-to-tool mapping table (§10.3). |
| Data model | No dataset versions, no place for cleaned data, no saved insights, no usage counters, no demo data model. | New dataset_versions, saved_insights and usage_counters tables; demo flag; Parquet storage per version (§9). |
| Analytical semantics | Relative dates ("last month") and filter formats were undefined. | Date anchoring rule, typed filter format and parameter conventions (§10.4–10.5). |
| Security | The service-role caveat (it bypasses RLS) was not stated; JWT verification and CORS were not specified. | Explicit trust model, JWT verification via Supabase JWKS, strict CORS allowlist and a backend ownership layer (§12). |
| Demo experience | Employers had to register and upload a file; free-tier cold starts and Supabase pausing were not considered. | One-click guest mode with preloaded sample data, warm-up pings, a keep-alive job and Cloud Run settings sized for concurrency (§8.2, §13). |
| Enrichment | No way to add useful columns (net sales, margin, date parts, holidays). | Allowlisted, deterministic enrichment (derived columns and offline calendar/holiday flags) as P0, producing a new dataset version; external data APIs deferred to P2 (§10.8). |
| Cost | No cost ceiling; budget alerts were assumed to cap spending. | New cost and usage controls section: max instances, LLM spend limits, per-user and global caps, friendly limit messages (§14). |
| Evidence | Evaluation targets were qualitative. | Numeric evaluation targets and a published results table (§4.3, §15.3). |
| Pre-ship review | Security had a reviewer; completeness, error handling, edge cases, logging and invented dependencies had no systematic check. | Automatic checks plus an owner-in-the-loop step for every item of the pre-ship checklist (§15.6). |
| Response reporting | The response contract and chat display were defined; number formatting, safe rendering of AI text, progress while waiting, answer structure and user feedback were not. | A presentation layer: Babel formatting from the business locale, structured answers (headline, details, caveats) as sanitised plain text, streamed progress stages, answer feedback with guest ratings archived anonymously and owner-reviewed promotion into the evaluation (FR-35 to FR-39). |
| Automation | No dependency updates, no scheduled checks, browser checks by hand, demo migrations unchecked, security review only on request. | Every repeatable task placed by the design rule "deterministic, free checks run automatically; anything that costs money, deploys, touches Lovable or needs judgement keeps the owner in the loop" (§15.5). |
| Platform compatibility | Windows development was handled; Linux CI and production, other developer machines and browsers were not planned. | Defined platforms with a safeguard for each cross-platform difference, a Windows CI job, a container smoke test, browser support targets and file-format handling for Excel exports from different systems (§13.1). |
| Testing and refactoring | Unit tests were planned, but no coverage targets and no refactoring process. | Coverage targets per package, property-based tests, complexity limits, behaviour fingerprints that define what a refactor may not change, a /refactor skill, a technical-debt register and half-day refactoring checkpoints (§15.4). |
| Development workflow | Only CLAUDE.md was planned for AI-assisted development. | A Claude Code workspace designed as one system (§11.8): short root and folder CLAUDE.md files; hooks for session context, secret protection and quality gates, all repeated in CI; five custom subagents; eight skills; a read-only Supabase MCP server that bridges the two builders; project memory files; delivered as a tested starter kit. |

# 1. Executive summary

RetailInsight AI is a web application that helps a small retailer, sales
operator or analyst explore business datasets through a guided,
context-aware workflow. A user creates a business profile, uploads a CSV
or Excel file, reviews an automated data-quality report, confirms what
the important columns mean, cleans and enriches the data (for example
adding net sales, margin, day of week and public-holiday flags), and
asks questions in plain language. The application returns computed
results, charts and short explanations grounded in the uploaded data and
the business context.

The project is deliberately scoped as a **portfolio MVP**. Its purpose
is to prove the ability to design and ship a complete, credible data
application: frontend, authentication, file handling, validation, a
deterministic analytical engine, LLM orchestration with tool calling,
persistent context, visualisation, testing, deployment and
documentation.

**It must not be a thin chatbot wrapper.** Every number comes from a
tested Python function. The language model (Anthropic Claude) interprets
the question, picks a function from an allowlist, fills in validated
parameters and explains the result. It never calculates figures and
never runs generated code.

The portfolio is aimed at **AI/LLM application engineering** and
**analytics engineer / junior full-stack** roles. Its strongest evidence
is measurable: an evaluation harness with published accuracy and cost
per question, a model comparison, LLM telemetry modelled in SQL, a
versioned data model with row-level security, typed API contracts, and
CI/CD to a containerised cloud deployment.

The build splits work between two tools. **Lovable** generates the React
frontend, the Supabase sign-in flow and the database schema. **Claude
Code** is used to build the FastAPI and pandas backend, which is the
main evidence of engineering skill. The backend runs on Render while in
development and on Google Cloud Run for the public demo.

# 2. Product vision and positioning

## 2.1 Vision

Make routine retail and sales data analysis easier to start, easier to
understand and easier to repeat, by combining reliable analytical
operations with a persistent understanding of the business and its
datasets.

## 2.2 Positioning

A context-aware analysis workspace for retail and sales datasets. It is
not a general-purpose chatbot and not a replacement for enterprise BI
platforms.

## 2.3 Honest market position

The commercial market is crowded: general assistants with file analysis
(ChatGPT, Claude), specialist tools (Julius AI and similar), BI copilots
(Power BI Copilot, Tableau AI features), commerce-platform assistants
(Shopify Sidekick) and spreadsheet AI (Gemini in Sheets). Without
integrations or a narrow vertical, RetailInsight AI has no reason for a
business to switch. **It is positioned as evidence of capability, not as
a startup.**

## 2.4 Target employer audiences

The portfolio targets two role families. Every major feature is chosen
because it produces evidence one of them looks for.

| **Role family** | **What hiring managers look for** | **Where RetailInsight AI shows it** |
|----|----|----|
| AI / LLM application engineer | Reliable tool calling, grounding, evaluations with numbers, prompt-injection defence, cost and latency awareness, observability, model trade-off decisions. | Strict tool schemas and validation (§10); grounding check; evaluation harness run in CI with published results; model comparison table (cost, latency, accuracy); prompt and model versions stored per run; token and latency telemetry; hard cost ceilings (§14); a committed Claude Code workspace (hooks, custom subagents, skills, MCP) showing a disciplined AI-assisted workflow (§11.8). |
| Analytics engineer | Data modelling, SQL, data-quality testing, metric definitions, versioned and reproducible data, documentation. | Normalised schema with versioned datasets (§9); profiling and quality rules; semantic column roles and a canonical metric layer; SQL views in an ops schema that model product and LLM telemetry, with tests (§9.5); data dictionary and ERD; behaviour fingerprints (§15.4) that keep data contracts stable during refactoring. |
| Junior full-stack engineer | End-to-end ownership, auth, typed API contracts, testing, CI/CD, containers, cloud deployment, UX states. | React frontend + FastAPI backend; Supabase auth incl. guest and password recovery; JWT verification and RLS; OpenAPI-generated TypeScript client; GitHub Actions CI/CD to Cloud Run; Docker; loading, empty and error states; coverage targets, property-based tests and a disciplined refactoring record (§15.4); cross-platform CI on Ubuntu and Windows, a container smoke test and defined browser support (§13.1). |

## 2.5 Portfolio signals checklist

These are the items a reviewer should be able to verify within ten
minutes of opening the README:

- A live demo that answers a question within a minute, with no sign-up.

- An evaluation results table (tool routing, parameter accuracy,
  clarification, refusal, grounding, injection resistance) generated by
  code in the repository, plus a model comparison (accuracy vs cost per
  question vs latency).

- A CI badge: lint, type-check, unit tests, security tests and a mocked
  evaluation smoke test on every push; deployment to Cloud Run on a
  version tag.

- An architecture diagram with the trust boundary, and a decision log.

- An ERD, the SQL migration with RLS policies, and the ops telemetry
  views.

- A "How this was built" table separating what Lovable generated from
  what was engineered and reviewed personally.

- A committed .claude/ folder (hooks, subagents, skills), folder
  CLAUDE.md files and .mcp.json, explained in a README "Development
  workflow" section.

- A saved security review for every release in docs/reviews/, and
  docs/STATUS.md showing build progress.

- A coverage badge with per-package targets met, Hypothesis property
  tests, and refactor: commits verified by the behaviour fingerprints.

## 2.6 Product principles

- **Numbers before narrative:** every metric, aggregation and chart
  comes from an executed, tested analytical function.

- **Context is structured:** business details, dataset metadata and
  conversation history are stored separately and retrieved deliberately.

- **Show the work:** expose the function, columns, filters, date range
  and dataset version behind every result.

- **Progressive complexity:** a simple first workflow, with modular
  services that can grow.

- **Safe by default:** isolate user data, protect credentials, never
  execute model-generated code.

- **Honest limitations:** state uncertainty, missing fields and
  unsupported questions rather than guessing.

- **Bounded cost:** every paid resource has a hard ceiling, not only an
  alert.

# 3. Problem statement and opportunity

Small retailers and sales teams often keep operational data in
spreadsheets but lack the time or skills to turn it into findings.
Generic AI assistants can analyse files, but users must re-explain
business context and column meanings every time, and the numbers are not
always traceable. BI platforms are powerful but need modelling and
maintenance.

RetailInsight AI explores a focused middle ground for a portfolio
demonstration: business onboarding, automated profiling, confirmed
column meanings, natural-language questions, deterministic analysis and
saved context.

## 3.1 Problem to validate

Can a context-aware workflow reduce the effort a non-specialist needs to
understand a retail dataset and answer common questions accurately,
while keeping the analysis transparent?

## 3.2 Opportunity boundary

This PRD does not claim a commercial moat or willingness to pay. The
project is a learning vehicle and evidence of technical capability.

# 4. Goals, non-goals and success measures

## 4.1 Goals

- Deliver a deployed web application with a polished, coherent
  end-to-end journey.

- Let employers try the product in one click through a guest demo with
  preloaded synthetic data.

- Let registered users create and maintain a structured business
  profile.

- Accept CSV and Excel uploads, preserve originals and track dataset
  versions.

- Profile data quality and let users confirm column meanings and apply
  safe, reversible cleaning (every version is kept, and an earlier one
  can be made current again).

- Enrich datasets with deterministic derived columns and
  calendar/holiday features, each step previewed and versioned.

- Map natural-language questions to approved analytical tools, with
  traceable results and charts.

- Retain business context, dataset metadata, conversations and saved
  insights across sessions.

- Publish two well-documented repositories with tests, evaluation
  results, architecture notes and setup instructions.

- Produce measurable engineering evidence: evaluation pass rates, a
  model comparison, LLM telemetry modelled in SQL, and CI/CD to Cloud
  Run.

## 4.2 Non-goals for the MVP

- Replacing Power BI, Tableau, Looker, Zoho Analytics or a POS/ERP
  system.

- Live connectors to Shopify, Square, QuickBooks, Meta Ads or other
  platforms.

- Team workspaces, role-based administration or complex multi-tenancy.

- Autonomous purchasing, pricing, staffing or inventory decisions.

- Causal inference, optimisation, prescriptive analytics or forecasting.

- Executing any code generated by an LLM.

- Handling payment-card data, customer personal data or regulated
  information.

- Guaranteed uptime: the demo runs on free tiers and may wake slowly.

## 4.3 Success measures

| **Measure** | **MVP target** | **How measured** |
|----|----|----|
| Core workflow | Register → profile → upload → confirm columns → ask → view chart → save insight → export CSV works end to end. | End-to-end acceptance test |
| Guest demo | A guest reaches a first answer in under 60 seconds from the landing page (warm backend). | Timed manual test |
| Profiling accuracy | 100% correct row/column counts, types, nulls and duplicates on known fixtures. | Known-answer unit tests |
| Numerical accuracy | 100% of supported metrics match the answer key when the correct tool and parameters are chosen. | Analytics unit tests |
| Tool routing | ≥ 90% of supported evaluation questions select the correct tool and parameters. | Evaluation harness |
| Clarification | ≥ 85% of deliberately ambiguous questions trigger one focused clarifying question. | Evaluation harness |
| Honest refusal | 100% of unsupported questions (e.g. profit without cost data) are declined with the missing fields named. | Evaluation harness |
| Grounding | 100% of numbers in explanations appear in the tool result. | Automated grounding check |
| Answer structure | 100% of displayed answers have the headline/details/caveats structure (AI or template); ≥ 95% come from the AI without the templated fallback. | Schema validation; template_rate in ops.quality; evaluation |
| Formatting | Numbers in answers, tables, KPI cards and chart labels are identical display strings for the business locale (checked for en-CA and fr-CA). | Formatter tests; evaluation formatting score |
| Progress | The first progress stage reaches the browser within 1 s of sending a question (warm backend). | Streaming endpoint test; manual check |
| Feedback | Every answer can be rated; ratings are visible in ops.feedback_summary and reviewed at each phase check and monthly after launch. | ops views; /review-feedback |
| Browser support | Guest and registered journeys work on the latest two versions of Chrome, Edge, Firefox and Safari, at desktop width and 375 px, and on one real phone. | Browser and device check before release |
| Platform parity | Fast tests pass on Ubuntu and Windows; the release image passes the container smoke test. | CI jobs; scripts/container_smoke.py |
| Test coverage | ≥ 80% overall and ≥ 85% for analytics, preparation, profiling, auth, db and usage packages (lines and branches). | scripts/check_coverage.py in CI |
| Maintainability | No function above the complexity limits without a cited technical-debt entry; debt register reviewed every phase; refactors leave all behaviour fingerprints unchanged. | ruff in CI; /phase-check; scripts/fingerprints.py |
| Isolation | User A cannot read or change User B's records or files via the frontend or the API. | Two-account security tests |
| Secrets | No provider or service keys in the browser bundle or repository history. | Bundle and secret scans |
| Portfolio readiness | Live demo, two public repositories, architecture diagram, evaluation results, case study and demo video. | Release checklist |

Targets are acceptance thresholds for a portfolio build, not claims
about production performance or product-market fit.

# 5. Users and use cases

## 5.1 Personas

| **Persona** | **Description** | **Access** |
|----|----|----|
| Owner-operator / sales analyst (primary) | Runs or supports a small retail business, has spreadsheet data, understands the business but not code or SQL. | Registered account; can upload data. |
| Employer / technical reviewer (secondary) | Evaluates the project in a few minutes; will not register or upload files. | One-click guest session with the preloaded demo dataset; cannot upload. |
| Developer (owner) | Builds, tests and operates the system. | Admin access to Supabase, hosting and provider consoles. |

## 5.2 Core use cases

| **ID** | **Use case** | **Expected outcome** | **Priority** |
|----|----|----|----|
| UC-01 | Create a business profile | Business type, channels, currency, location/time zone, categories and goals are stored and editable. | P0 |
| UC-02 | Upload a dataset | File is validated, the original is stored privately, a Parquet copy is created and a dataset version is registered. | P0 |
| UC-03 | Understand data quality | Profile of columns, types, missing values, duplicates, ranges and warnings. | P0 |
| UC-04 | Confirm column meanings | User confirms or corrects which columns are date, revenue, quantity, product, category, channel, etc. | P0 |
| UC-05 | Clean data safely | User previews and approves cleaning steps; a new dataset version is created; the original is untouched. | P0 |
| UC-05B | Enrich data | User previews and applies derived columns (net sales, margin, unit price, date parts, bands) and calendar features (public holidays, season); a new version is created. | P0 |
| UC-06 | Ask a question | A supported question returns a computed answer with provenance; unsupported or ambiguous questions are handled honestly. | P0 |
| UC-07 | Visualise a result | An appropriate chart and the underlying table, with title, labels, units and date range. | P0 |
| UC-08 | Save an insight | User saves a result as an insight; recent insights appear on the dashboard. | P0 |
| UC-09 | Review prior work | User reopens previous conversations, results and saved insights. | P0 |
| UC-10 | Export results | CSV export of any result table (P0); PDF report of selected insights (P1). | P0 / P1 |
| UC-11 | Try the guest demo | Visitor clicks "Try the demo" and asks questions about the sample dataset without registering. | P0 |
| UC-12 | Recover a password | User requests a reset email and sets a new password. | P0 |
| UC-13 | Delete data | User deletes a dataset (all versions, files and linked records). | P0 |

# 6. Scope and release boundaries

## 6.1 MVP scope (P0)

| **Area** | **Included in MVP** |
|----|----|
| Identity | Email/password sign-up and sign-in, sign-out, password recovery, protected routes, guest (anonymous) sessions. |
| Business profile | Guided onboarding with minimal required fields; editable profile page. |
| File ingestion | CSV (≤ 10 MB) and XLSX (≤ 5 MB), ≤ 50,000 rows, ≤ 100 columns; validation; original preserved; Parquet conversion. |
| Profiling | Schema inference, counts, nulls, duplicates, numeric and categorical summaries, date ranges, quality warnings. |
| Column mapping | Suggested semantic roles with user confirmation; editable column descriptions. |
| Data preparation | Allowlisted cleaning and enrichment operations (derived columns, calendar and holiday flags) with preview; each applied set creates a new dataset version. |
| AI analysis | Chat workspace; Claude tool selection from the allowlist; validation; execution; explanation; clarification; refusal. |
| Visualisation | Bar, line, donut (≤ 6 categories), scatter and table, chosen by deterministic rules. |
| Memory and history | Business memory, dataset memory, conversation history, analysis runs, saved insights. |
| Dashboard | Profile summary, dataset count, recent datasets, recent conversations, recent insights, quick actions, empty states. |
| Export | CSV export of result tables. |
| Operations | Usage limits, friendly error and limit messages, structured logs, health checks, deployment, keep-alive job. |

## 6.2 Desirable if time permits (P1)

- PDF report of selected insights (browser print stylesheet or
  server-side generation).

- User preferences (date format, chart defaults).

- Self-service account deletion.

- Browser end-to-end tests with Playwright.

- Saved metric definitions (for example "net sales = sales_amount −
  discount_amount").

## 6.3 Deferred (P2 and later)

- External enrichment through third-party APIs (currency conversion
  rates, weather, regional demographics) – P2.

- Platform integrations (POS, ecommerce, accounting, advertising) and
  scheduled sync.

- Scheduled email reports and alerts.

- Forecasting, segmentation, inventory optimisation and recommendation
  engines.

- Multiple datasets per conversation, joins and a semantic modelling
  layer.

- Team workspaces, sharing and enterprise SSO.

# 7. Functional requirements

Priority: **P0** = required for the MVP; **P1** = desirable; **P2** =
later. "Owner" shows which part of the system implements the
requirement.

| **ID** | **Feature** | **Pri.** | **Owner** | **Requirement** |
|----|----|----|----|----|
| FR-01 | Authentication | P0 | Lovable + Supabase | Register, sign in, sign out. Protected routes need a session. Sessions persist across reloads. |
| FR-02 | Password recovery | P0 | Lovable + Supabase | Request a reset email; a reset page sets a new password; redirect URLs configured for dev and demo domains. |
| FR-03 | Guest session | P0 | Lovable + Supabase + API | "Try the demo" signs in anonymously; guests see only the demo dataset; uploads, cleaning, enrichment and dataset deletion are blocked by the API. |
| FR-04 | Business profile | P0 | Lovable | Create and edit profile fields; minimal required fields; stored per user under RLS. Time zone and currency are chosen from lists; database constraints limit lengths, list sizes and the currency format; the API re-checks values where it uses them (an unknown time zone falls back with a warning). |
| FR-05 | File upload | P0 | API | Accept CSV/XLSX via the API only; validate extension, magic bytes, size, row and column limits, encoding and parseability before storing anything. Accept files from any system: UTF-8 (with or without BOM), Windows-1252, CRLF or LF, comma, semicolon or tab delimiters, and decimal commas (flagged for conversion). |
| FR-06 | File isolation | P0 | API + Supabase | Files stored in a private bucket under {user_id}/{dataset_id}/…; never public; only the API reads or writes them. |
| FR-07 | Dataset versioning | P0 | API | Every upload creates version 1 (original); every applied cleaning creates a new version linked to its parent; datasets point to a current version, and the owner can make any earlier ready version current again ("Make current"; nothing is copied or deleted, and it is not an upload). |
| FR-08 | Data preview | P0 | API + Lovable | Show the first 50 rows of the current version with column names and inferred types. |
| FR-09 | Automated profiling | P0 | API | Row/column counts, missing counts and percentages, duplicate rows, numeric summaries (count, mean, median, min, max, std), categorical summaries (unique count, top values), date ranges. |
| FR-10 | Quality warnings | P0 | API | Flag parsing issues, high missingness (\> 20%), duplicates, mixed types, unparseable dates, negative quantities or prices, and category spelling variants. |
| FR-11 | Column role mapping | P0 | API + Lovable | Suggest roles (date, revenue, net_revenue, quantity, unit_price, discount, cost, profit, margin, product, category, channel, location, attribute, identifier, other) and require user confirmation for ambiguous ones. |
| FR-12 | Data cleaning | P0 | API + Lovable | Allowlisted cleaning operations (§10.8) with a preview of affected rows; applied only after confirmation; produces a new version; original preserved. |
| FR-12E | Data enrichment | P0 | API + Lovable | Allowlisted enrichment operations (§10.8): derived columns and offline calendar/holiday features for the business country and region. Previewed, confirmed and versioned like cleaning; derived columns are marked and documented with their formula. |
| FR-13 | Natural-language question | P0 | Lovable | Chat workspace showing the active business and dataset version; suggested starter questions (a starter about this month suits data that has ended: it names the latest month in the data, or the reply's button offers it; §10.5). |
| FR-14 | Question routing | P0 | API | Claude selects one tool from the allowlist with strict, schema-validated arguments; the API validates ownership, columns, types, filters and limits. |
| FR-15 | Deterministic execution | P0 | API | All numbers are computed by pandas-based tool functions on the server. |
| FR-16 | Grounded response | P0 | API | Response includes values, filters, period, dataset version and a short explanation; a grounding check verifies every number in the text matches a display value in the result (parsed with the business locale). |
| FR-17 | Clarification and refusal | P0 | API | Ambiguous questions get one focused clarifying question; unsupported questions get a refusal that names the missing fields and suggests a supported alternative. |
| FR-18 | Visualisation | P0 | API + Lovable | The API returns a chart specification chosen by deterministic rules; the frontend renders it with Recharts plus the underlying table. |
| FR-19 | Context retrieval | P0 | API | Load business profile, confirmed column roles and descriptions, and the last few relevant turns; never other users' context. |
| FR-20 | Conversation history | P0 | API + Lovable | Messages and analysis runs are saved; conversations can be reopened; each result links to its analysis run. |
| FR-21 | Saved insights | P0 | API + Lovable | Save a result with a title and note; list, pin and delete insights; dashboard shows the most recent. |
| FR-22 | Dashboard | P0 | Lovable | Real counts and lists only (no fabricated statistics); meaningful empty states. |
| FR-23 | CSV export | P0 | API | Download any result table as CSV with a provenance header row, written as UTF-8 with a byte-order mark so Excel on Windows and macOS shows accented characters correctly, with a file name made of safe characters. Numbers stay raw (machine-readable); text cells starting with =, +, -, @, tab or carriage return are neutralised with a leading single quote to prevent spreadsheet formula injection. |
| FR-24 | PDF report | P1 | API or Lovable | Report of selected insights with business name, dataset, period, charts, warnings and limitations. |
| FR-25 | Error handling | P0 | API + Lovable | Invalid files, unsupported questions, processing failures, rate limits and provider errors produce plain-language messages and never corrupt saved data. |
| FR-26 | Deletion | P0 | API | Deleting a dataset removes all versions, stored files, column metadata, conversations, messages, ratings and insights tied to it. Its analysis runs stay only as cost records (model, tokens, cost, timings, status, dates), with their parameters, results, charts and links cleared (owner decision 2026-12-19, TD-047). |
| FR-27 | Usage controls | P0 | API | Per-user daily question and upload caps, a global daily question cap, and token limits per request (§14). |
| FR-28 | Health and warm-up | P0 | API + Lovable | GET /health (no DB) and GET /health/db; the landing page calls /health to wake the backend. |
| FR-29 | LLM telemetry and versioning | P0 | API | Each analysis run stores model ID, effort, prompt version, input/output tokens, estimated cost, LLM latency and tool latency. |
| FR-30 | Ops analytics views | P0 | Supabase (SQL) | SQL views in a private ops schema model daily usage, tool mix, failure and refusal rates, latency percentiles and cost per question; not exposed to browser roles. |
| FR-31 | Ops dashboard page | P1 | API + Lovable | Owner-only page (admin allowlist) showing the ops views as charts. |
| FR-32 | CI/CD | P0 | GitHub Actions | API repository, on every push: ruff (including complexity and safety rules), mypy, pytest (unit, property-based, failure-path, integration with recorded AI responses, security) with coverage targets, gitleaks, completeness check, migration lint, openapi.json freshness, answer-key reproducibility and prompt-version test; a Windows job runs the fast tests. Pull requests: dependency review. refactor/ branches: scripts/fingerprints.py against main. Weekly: mutation testing (report-only). Version tag: deploy workflow builds the image once, runs the container smoke test and the demo-migration check (read-only role), then deploys that exact image. Separate workflows: the weekly live check (browser journeys plus the API health test; AI question only on manual dispatch) and the frontend types contract. Dependabot opens update pull requests and reports vulnerabilities; the owner merges (no auto-merge). Web repository on push: secret scan, server-key names, leftovers, raw-HTML rendering, tests if present, build, new-dependency report; Dependabot for GitHub Actions only. |
| FR-35 | Number and date formatting | P0 | API | One formatter (app/presentation/format.py, Babel) turns values into display strings using the business profile locale (en-CA, fr-CA, en-US, en-GB) and currency; answers, tables, KPI cards and chart labels use the same strings; analytics tools stay locale-free. |
| FR-36 | Safe rendering of AI text | P0 | API + Lovable | Every AI-written field is sanitised to plain text (no HTML, Markdown links, images or URLs) before it is saved or returned; the frontend renders it as text only, enforced by a web CI check. |
| FR-37 | Progress while answering | P0 | API + Lovable | A streaming endpoint (Server-Sent Events) reports stages (understanding, choosing, validating, calculating, explaining, checking) and then the result; AI text itself is never streamed; if the connection drops, the saved answer is reloaded. |
| FR-38 | Structured answers | P0 | API + Lovable | Explanations are produced with structured outputs as headline (≤ 25 words), details (1–3 items, ≤ 40 words each) and caveats (0–3 items, ≤ 25 words each); limits are checked after parsing; on failure one regeneration, then a templated answer marked as such in the UI. A comparison headline gives the current amount first, then the change ("Sales were $181,212.17 in November 2026, a change of -$4,232.86 (-2.3%) from October 2026"), for one group that group's own value; never a direction word or "were" right before a signed number (a check in code, AI and templated, English and French; D48). |
| FR-39 | Answer feedback | P0 | API + Lovable | Thumbs up or down with an optional comment (≤ 500 characters) on every answer, one per user per answer and changeable; written through the API; guest ratings archived before the guest purge (about 48 hours) as rating, day, tool, model and prompt version only: no comment, question or user id; promotion into the evaluation only through /review-feedback with the owner choosing. |
| FR-33 | Typed API contract | P0 | API + Lovable | The frontend API types are generated from the FastAPI OpenAPI schema; regenerated whenever the API changes. A contract check (scripts/check_frontend_types.py) confirms that the Lovable copy of src/lib/api/types.ts matches openapi.json, using one pinned generator for both generation and checking; it runs after openapi.json changes on main, weekly, on demand and in /release, reads the frontend repository only and never blocks pull requests. |

# 8. User journeys and experience requirements

## 8.1 First-time registered user

1.  Landing page explains the product, supported files, limits and that
    it is a portfolio demo.

2.  User registers (or signs in) and completes a short business profile;
    optional fields can wait.

3.  User uploads a CSV or XLSX file. The API validates, stores, converts
    and profiles it, then shows a preview and the quality report.

4.  The column mapping step suggests roles; the user confirms ambiguous
    ones (for example, whether "sales" is gross revenue).

5.  Optional: the user previews and applies suggested cleaning steps,
    creating version 2.

6.  User opens the AI Analyst and asks a question, using suggested
    prompts or free text.

7.  The response shows the answer, chart, table and a "How this was
    calculated" panel (tool, parameters, filters, period, version).

8.  User saves the finding as an insight, asks a follow-up or exports
    the table as CSV.

## 8.2 Guest (employer) journey

1.  Landing page loads and silently calls GET /health to wake the
    backend.

2.  Visitor clicks **Try the demo**. The app signs in anonymously and
    opens the AI Analyst on the preloaded "Demo Retail Co." dataset.

3.  A banner explains: sample synthetic data, uploads disabled, daily
    question limit, data deleted after about 48 hours.

4.  Starter questions are shown (total sales, top products, weekly
    trend, period comparison, an unsupported profit question to show
    honest refusal).

5.  Guest can browse the data-quality report, ask questions, save
    insights and export CSV. A "Create an account to use your own data"
    call to action is visible.

## 8.3 Returning user

On sign-in, the dashboard shows the business profile summary, recent
datasets, recent conversations and recent insights. Selecting a dataset
restores its current version, confirmed column roles and descriptions.
The active dataset and version are always visible in the analysis
workspace. The current version is the one the user last made current,
which is not always the newest.

## 8.4 UX requirements

- Plain language; no SQL or programming needed.

- Clearly separate computed results, AI explanations and suggestions
  (labels and styling).

- Loading, success, empty and error states for every async action; never
  show success when the API failed.

- Show a progress indicator for uploads and profiling, and a "waking the
  server" message if the first request is slow.

- Allow inspection of the table behind every chart.

- Make quality warnings actionable (each warning links to a cleaning
  option where one exists).

- Never silently change source data; always show which version is
  active. Making an earlier version current is an explicit user action
  ("Make current"); old answers keep showing the version they used.

- Use friendly, specific messages for rate limits, daily caps and
  provider outages (Build Guide Appendix D).

- Show progress stages while an answer is prepared; show the answer as a
  bold headline, short details and caveats, in plain text; mark
  templated answers; offer thumbs up or down on every answer.

- Show numbers exactly as the API formats them for the business locale.

# 9. Data and memory model

The application does not treat the chat transcript as its only memory.
Business context, dataset context and conversation history are stored
separately, and results are traceable to a dataset version.

## 9.1 Core entities

| **Entity** | **Important fields** | **Purpose / write path** |
|----|----|----|
| auth.users | id, email, is_anonymous | Managed by Supabase Auth (registered and guest users). |
| business_profiles | id, user_id (unique), business_name, business_type, industry, sales_channels\[\], country, region, currency, locale, timezone, product_categories\[\], goals, created_at, updated_at | Business memory. Written by the frontend under RLS. |
| datasets | id, user_id, business_profile_id, name, original_filename, file_type, current_version_id, is_demo, status, created_at, updated_at | Logical dataset. Written by the API only. |
| dataset_versions | id, dataset_id, version_no, parent_version_id, kind (original \| prepared), original_path, parquet_path, row_count, column_count, file_size_bytes, profile_json, prep_steps_json, status, error_message, created_at | Immutable versions; every result references one. Written by the API only. |
| dataset_columns | id, dataset_version_id, position, column_name, source_name (original header), inferred_type, suggested_role, confirmed_role, description, unit, is_derived, derivation_json, null_count, distinct_count, sample_values_json | Dataset memory per version (confirmed roles copied forward to new versions from their parent; making an earlier version current copies nothing back, so it keeps its own roles, descriptions and units). Written by the API only. |
| conversations | id, user_id, dataset_id, title, created_at, updated_at | Container for a chat about one dataset. Written by the API. |
| messages | id, conversation_id, user_id, role (user \| assistant), content, answer_json, analysis_run_id, status, client_message_id, created_at | Conversation memory. client_message_id makes questions idempotent (unique per conversation). Assistant answers are stored as structured JSON plus a plain-text copy. The user message is saved before the LLM call. Written by the API. |
| analysis_runs | id, conversation_id, user_id, dataset_version_id, tool_name, parameters_json, result_json, chart_spec_json, status (success \| failed \| clarification \| unsupported), model, effort, prompt_version, input_tokens, output_tokens, est_cost_usd, llm_ms, tool_ms, validation_retries, grounding_passed, explanation_source (ai \| template), created_at | Auditable record of every tool execution (control-tool calls included) plus LLM telemetry. Written by the API. |
| saved_insights | id, user_id, analysis_run_id, title, note, pinned, created_at | Saved findings for the dashboard and reports. Written by the API. |
| usage_counters | user_id, usage_date, questions, uploads | Daily caps. Written by the API only; users can read their own row. |
| answer_feedback | id, analysis_run_id, user_id, rating (-1 \| 1), comment (≤ 500), created_at; unique per user and answer | User ratings of answers. Written by the API only; users can read their own rows. |
| ops.feedback_archive | archived_on, rated_on, rating, tool_name, model, prompt_version (no text, no ids, day only) | Guest ratings kept anonymously when the purge job deletes guest accounts. Private schema. |
| ops.run_archive | archived_on, run_on, tool_name, status, model, effort, prompt_version, input_tokens, output_tokens, est_cost_usd, llm_ms, tool_ms, validation_retries, grounding_passed, explanation_source (no text, no ids, day only) | Telemetry of purged guest runs, so cost and quality views keep them. Private schema. |
| ops.applied_migrations | name, applied_at | Each migration records itself; scripts/check_migrations.py compares it with db/migrations. Private schema; read-only role for the demo check. |

Foreign keys cascade from datasets to versions, columns, conversations,
messages, analysis runs and insights, so a single delete removes
everything tied to a dataset. The full SQL migration with RLS policies
is in Build Guide Appendix A.

## 9.2 Demo data model

One synthetic dataset ("Demo Retail Co.", about 20,000 rows, 18 months)
is owned by a dedicated demo account and marked is_demo = true. An RLS
policy lets any authenticated user, including guests, read demo
datasets, their versions and columns. Its current version (version 2) is
pre-enriched with date parts, calendar/holiday features and net sales,
so guests can ask day-of-week and holiday questions; gross margin is
deliberately not added, so a margin question shows an honest refusal
that suggests the enrichment step. Guests create their own
conversations, messages, runs and insights, which an hourly job
deletes about 48 hours after the guest session starts.

## 9.3 Memory categories

| **Memory type** | **Stored as** | **Use** |
|----|----|----|
| Business memory | business_profiles | Currency, channels, business model, categories and goals. |
| Dataset memory | dataset_versions + dataset_columns | Confirmed column roles, descriptions, units, derived-column formulas, date coverage, known caveats, preparation history. |
| Conversation memory | messages + analysis_runs | Prior questions and results; the last 6 turns plus the last result summary are retrieved for follow-ups. |
| Saved insights | saved_insights | Findings the user chose to keep; dashboard and reports. |
| User preferences | Optional table (P1) | Date format, chart defaults. |

## 9.4 Context rules

- Never mix data or memory across accounts.

- The active dataset version is the default scope; ask when the question
  is ambiguous.

- Do not assume a column means revenue, profit, units or customers from
  its name alone; use confirmed roles.

- Prefer user-confirmed definitions over inferred ones.

- Send the LLM only metadata (names, types, roles, descriptions, a few
  truncated sample values) and bounded result tables (≤ 50 rows) – never
  the raw dataset.

- Record the dataset version and tool behind every result.

- Allow users to correct business and column context at any time.

## 9.5 Ops analytics layer

The application's own telemetry is modelled like a small analytics
warehouse, which is direct evidence for analytics engineering roles.
Views live in a private ops schema that browser roles cannot access; the
backend reads them for the owner-only ops page (P1) and they can be
queried in the Supabase SQL editor.

| **View** | **Grain** | **Measures** |
|----|----|----|
| ops.daily_usage | day × user type (registered / guest) | Active users, questions, conversations used. |
| ops.tool_usage | day × tool | Calls, success rate, clarification and refusal share, p50/p90 tool latency. |
| ops.llm_cost | day × model | Questions, input/output tokens, estimated cost, cost per question, p50/p90 LLM latency. |
| ops.quality | day | Grounding pass rate, validation-retry rate, failed runs, templated-answer rate. |
| ops.feedback_summary | day × model × prompt version × tool | Ratings and positive rate, live and archived. |

Each view has SQL tests (row-count and not-null checks on a seeded test
database) run in CI. A dbt project is a possible later step; plain
versioned SQL keeps the MVP simple.

## 9.6 Retention

| **Data** | **Retention** |
|----|----|
| Registered users' datasets, versions and history | Until the user deletes them (or deletes the account, P1). |
| Guest conversations, runs and insights | Deleted automatically about 48 hours after the guest session starts (hourly job, at most 49 hours); ratings and run telemetry are first copied to ops.feedback_archive and ops.run_archive without text or ids. |
| Application logs | Cloud Run / Render default retention (about 30 days); no file contents or secrets logged. |
| LLM provider | Prompts and results are sent to Anthropic under its API data-retention terms; disclosed in the UI and README. |

# 10. AI and analytical architecture

## 10.1 Responsibility split

| **Component** | **Responsibilities** | **Must not do** |
|----|----|----|
| Language model (Claude) | Interpret intent; use supplied context; select one approved tool with schema-valid arguments; ask a clarifying question; decline unsupported requests; explain results. | Invent or recalculate numbers; alter data; execute code; see other users' context. |
| Analytical service (pandas) | Validate parameters; load the Parquet version; compute deterministically; return structured results, warnings and provenance; choose the chart type. | Make business assumptions that were not confirmed. |
| Context service | Fetch business profile, confirmed column metadata, anchor date and relevant recent turns. | Return another user's context or the full chat history. |
| Frontend (Lovable) | Collect questions; render answers, charts, tables, provenance, warnings and history. | Hold provider secrets or perform trusted calculations. |

## 10.2 Canonical tool set

This is the single list used by the PRD, the build guide, the code and
the evaluation set. Analytical tools return numbers; control tools let
the model ask or decline in a structured way.

| **Tool** | **Purpose** | **Key parameters** | **Output** |
|----|----|----|----|
| dataset_overview | Describe the dataset | — | Dimensions, columns, roles, date coverage, quality summary |
| missingness_report | Missing values by column | columns (optional) | Null counts and percentages |
| duplicate_report | Duplicate rows | subset columns (optional) | Duplicate count, examples |
| aggregate_metric | One number | metric, filters, date_range | Value, row count, provenance |
| group_by_dimension | Metric by category | metric, dimension, filters, date_range, sort, normalise (none \| per_day) | Ranked table (per_day divides by the number of distinct days in each group) |
| top_bottom_n | Best or worst N | metric, dimension, n (1–50), direction (top \| bottom), filters, date_range | Ranked rows |
| time_series_summary | Metric over time | metric, grain (day \| week \| month \| quarter), filters, date_range | Series plus mean, min and max per period |
| compare_periods | Period A vs period B | metric, period_a, period_b, filters, dimension (optional) | Both values, absolute and % change (null if base is 0), caveats |
| correlation_check | Relationship between two numeric columns | x, y, method (pearson \| spearman), filters | Coefficient, n, caveat (not causation) |
| outlier_check | Unusual values or periods | metric, grain or dimension, method (IQR, k = 1.5) | Flagged periods/categories with values and bounds |
| ask_clarification (control) | Ask one focused question | question, options (optional) | Shown to the user; nothing is computed |
| report_unsupported (control) | Decline honestly | reason, missing_fields, suggested_alternative | Shown to the user; nothing is computed |

## 10.3 Question-to-tool mapping

All example questions in the build guide map to the canonical tools.
Questions that need data the dataset lacks are routed to
report_unsupported.

| **Example question** | **Tool and parameters** |
|----|----|
| What are my total sales? | aggregate_metric(metric = sum of revenue role, date_range = full) |
| What were total sales last month? | aggregate_metric(… date_range = preset last_month, anchored to the dataset's latest date) |
| Which products generated the highest revenue? | top_bottom_n(dimension = product, direction = top, n = 10) |
| Which products are performing poorly? | top_bottom_n(direction = bottom) – the explanation states the ranking metric |
| What are my best-performing categories? | group_by_dimension(dimension = category, sort = desc) |
| Which sales channel generates the most revenue? | top_bottom_n(dimension = channel, direction = top, n = 1): one group answers the question; the answer states it with its value and draws no chart (owner decision, 28 December 2026) |
| Which store has the highest sales? (evaluation S31) | top_bottom_n(dimension = store, direction = top, n = 1); "Which store is best?" names no measure and stays ask_clarification |
| How have sales changed over time? | time_series_summary(grain = week or month by date span) |
| What are my average daily sales? | time_series_summary(grain = day) → reported "mean per day" |
| Compare this month with last month | compare_periods(period_a = month_to_date, period_b = periods.previous_month_same_days: the same days of last month, with the day limited to the shorter month), on the real calendar (§10.5). Never last_month. When this month has no data (the data has ended), the app replies with a button for the latest month in the data against the one before ("Compare November 2026 with October 2026") |
| Compare last month with the same month last year | compare_periods(period_a = last_month, period_b = the month last_month resolves to, one year earlier) |
| Are there unusual sales patterns? | outlier_check(grain = day or week) – described as statistical outliers, not anomaly detection |
| Was Nov 30 unusual? (one short period) | outlier_check(grain = day, date_range = that period): a period shorter than 28 days (4 weeks, months or quarters) is compared with the 28 days (12 weeks, 12 months, 8 quarters) just before it, without the asked days; the headline answers for the asked period and names the comparison dates (owner decision, 16 December 2026); one asked period with rows also gives its own value (focus.value) |
| Are discount and sales related? | correlation_check(x = discount, y = revenue) |
| Do public holidays boost sales? (after calendar enrichment) | group_by_dimension(dimension = is_public_holiday, normalise = per_day) |
| Which day of the week sells best? (after date-part enrichment) | group_by_dimension(dimension = day_of_week, normalise = per_day) |
| What is our gross profit by category? (after enrichment with confirmed cost) | group_by_dimension(metric = sum of gross_profit, dimension = category) |
| What is our gross margin by category? (after enrichment; a percentage) | group_by_dimension(metric = ratio of gross_margin_pct: total gross profit ÷ total net sales per category, never the average of row percentages) |
| A question needing a derived column that does not exist yet | report_unsupported with suggested_alternative = the enrichment step to add (for example "Add day of week in Prepare data → Enrich") |
| What data-quality problems should I address? | dataset_overview + missingness_report (two tools max per question) |
| What is our profit margin? (no cost/profit columns) | report_unsupported(missing_fields = cost or profit) |
| Which products should I reorder? | report_unsupported(missing stock, lead time and a defined method) |
| Show me sales (ambiguous metric or column) | ask_clarification |

## 10.4 Parameter conventions

- **Metric:** {column, agg} where agg ∈ sum, mean, median, count,
  count_distinct, min, max, ratio. The column must exist and have a compatible
  type and confirmed role where relevant. ratio applies only to a ratio
  column added by Enrich (gross_margin_pct, unit_price_calc): the total of its
  numerator divided by the total of its denominator (10.8); sum and mean of
  such a column are refused.

- **Filters:** a list of {column, op, value} with op ∈ eq, neq, in,
  not_in, gt, gte, lt, lte, between, contains. Maximum 5 filters; values
  are type-checked; no free-form expressions.

- **Date range:** either explicit {start, end} (inclusive dates) or a
  preset: full, last_7_days, last_30_days, last_month, month_to_date,
  last_quarter, year_to_date, last_n_days(n).

- **Limits:** result tables are capped at 50 rows for the LLM and 1,000
  rows for display and CSV export.

## 10.5 Date anchoring rule

Relative periods are the real calendar in the business time zone, for every chat question,
tool, measure and follow-up, for every account, guest and dataset, in English and French
(owner decision, 28 December 2026, D48; it replaces D10 and D45 for chat questions): today,
yesterday, this and last week (weeks from Monday), month, quarter and year, month, quarter
and year to date, and the last N days. They are never counted from the last date in the
data. "This X" is X so far (up to today); "last X" is the previous full X. "This X against
last X" compares the same days when this X is unfinished (this month so far against the same
days of last month); "last X against the X before" compares whole periods. The question flow
reads the clock once per question. Presets are the first choice for a period; for the other
side of a comparison, or a period no preset covers (this quarter or week so far, last week,
last year), the API computes the dates from today with the same resolver and gives them to
the model in the routing context, with today's date and the dates the data covers, marked
when they lie outside the data. compare_periods refuses two periods that resolve to the same
dates (invalid_parameters), so the routing retry can correct them. The business profile time
zone decides the date (a zone already on the next day is already in the next month).

The app checks the routed periods in code after routing, when the question names a relative
period and no explicit date, month, year or quarter (a follow-up naming no period follows the
newest earlier question that named one):
- A relative period with no data never gives a number, not even 0. The app replies itself,
  with no further Claude call: which period has no data (its words and real dates), where the
  data ends, and where it starts when a period lies before it. It offers one button when every
  period in the button has data: for a comparison, the latest such period in the data against
  the one before it (the same days when the latest is unfinished), for example "Compare
  November 2026 with October 2026"; otherwise the latest single period; for a single period,
  the latest such period ("last X": the latest full one; the last N days: the latest N days).
  With no such period, the reply has no button ("unsupported" kind). The single "today",
  "yesterday" and "this week" reply keeps its two buttons (below).
- A click continues the original question with its measure, filters and grouping for the
  button's dates; the answer names the real dates and never calls them "this month" or "last
  month" (a check in code). After a click, a follow-up of that answer that names no new period
  keeps the clicked dates (after a comparison, a tool with one date range may use either
  period); a new question that names no period runs on all the data; one that names a new
  relative period uses the real calendar; going back to the period whose reply offered the
  button is refused. None of these ends in the rephrase reply only because of its dates.
- When the data stops partway through the later period, both periods are cut to the days that
  have data, and the answer says so (a caveat written by the app). When the data starts
  partway through a period, nothing is cut, and the answer names the incomplete period and the
  first date in the data.
- A period counted from the end of the data instead of today gets one routing retry.
Explicit dates ("November 2026", "Q3 2026") and questions without a period are unchanged.
Saved answers, saved insights and CSV exports keep their original dates: an export that runs
the tool again uses the day the question was asked (the saved result's anchor and anchor date).
The workspace line about relative dates comes from the newest answer's anchor date. The
direct POST /api/datasets/{id}/analyze is not a chat question and keeps the data-anchored rule
of D10 and D45.

A period that lies wholly before the first date or wholly after the last
date in the data is never answered with a number, not even 0 (owner
decision, 16 December 2026, TD-057). Every tool that takes a period
refuses it; compare_periods refuses when either period is outside and
names each one that is. In chat the app gives the final reply itself,
with no further Claude call, as the existing "unsupported" kind: no data
for that period, and the first and last dates the data covers, in the
business locale (for example "There is no data for Dec 1–31, 2027. The
data covers Jun 1, 2025 to Nov 30, 2026." and "Try a period within those
dates."). POST /api/datasets/{id}/analyze returns 422 invalid_parameters
with the same text. A period partly outside the data, a gap inside it and
a filter that matches no rows keep their results (a true zero inside the
covered dates is 0), with the partial_period or empty_period warning.

"Today", "yesterday" and "this week" ("aujourd'hui", "hier", "cette
semaine") are the real calendar in the business time zone, weeks from
Monday, never the anchor date (owner decision, 16 December 2026). The
app finds the words before routing and gives the model their real
dates; after routing it decides. When the routed period is one of them
and lies wholly outside the data, the app replies itself, with no
figure and no analysis, as the existing "clarification" kind: where the
data ends, and buttons for the latest day and the latest 7 days of the
data (one button when both are the same dates), in the business locale.
A button continues the original question for its dates, and the answer
never calls them "today". A question naming only such a word gets one
routing retry with the real dates when another period, or no period,
was chosen. After the retry, no period is answered normally ("Today I
want to see total sales by store"), except outlier_check, which gets
the buttons when the word's dates are outside the data. A
comparison of such a word with another relative period gets the reply
with a button above (owner decision, 28 December 2026). Limits: TD-062.

Rows without a date (fix/undated-rows, owner 2026-12-21): when no period
is asked (no range, or the "full" preset), totals, groups, rankings,
correlations and outliers by category use every row that matches the
filters, those without a date too. A real period (explicit dates as
well, even when they cover all the data), time series, period
comparisons and outliers by period leave them out. Either way the
result carries an undated_rows warning with the count of filtered rows
without a date, and the app writes the caveat itself, first in every
answer ("60 rows have no date and are not included." / "Includes 60
rows that have no date."), with one note under "Rows used" in "How this
was calculated". An answer that claims the whole file while rows were
left out is rejected. A group whose value is missing is labelled by the
app: "(no category)" in English, "(non renseigné)" in French; a filter
on that label is answered by the app (rows without a value cannot be
selected yet, TD-078), never with $0.

## 10.6 Analysis execution flow

1.  Receive the question with conversation ID; verify the user owns the
    conversation and its dataset; check daily and global caps.

2.  Save the user message (status = pending) before calling the LLM.

3.  Build context: business profile, current dataset version, confirmed
    column metadata, today's date in the business time zone (the clock
    is read once per question) and the dates the data covers, the
    comparison periods on the real calendar, last 6 turns, last result
    summary.

4.  Call Claude with the system prompt, context and the 12 tool
    definitions (strict JSON schemas, tool_choice auto).

5.  If Claude calls a control tool, return its question or refusal and
    save it.

6.  Validate the tool arguments with Pydantic and dataset-aware checks
    (column exists, type and role compatible, filter values valid,
    limits respected). On failure, return the validation error to Claude
    once for correction; otherwise respond with a clarification.

7.  Check the routed periods in code (§10.5): a relative period with no
    data gets the app's own reply, with one button when every period of
    the button has data, and no further call; relative periods cut by the
    end of the data are compared over the same days, with a caveat.
    Execute the tool on the Parquet version; store the analysis run
    (tool, parameters, result, chart spec, version, timing).

8.  Add display strings with the formatter (business locale and
    currency) and send the result to Claude, which writes a structured
    answer (headline, details, caveats) using structured outputs and
    reusing the display strings verbatim; Claude must not recalculate.

9.  Run the grounding check (every number in the text must appear in the
    result, allowing for formatting and rounding); if it fails,
    regenerate once, telling Claude the kind of failure and the
    rejected words or numbers (at most 5, each at most 40 characters,
    as escaped data), then fall back to a templated explanation.
    Three structural counts pass only in their own wording: for a top
    or bottom list, the groups not shown ("the remaining three") and
    the rows after the first ("the next four"), and the calendar months
    of a whole-month period ("18 months").

10. Sanitise every AI-written field to plain text and check the answer
    limits; failures follow the same regenerate-then-template rule.

11. Save the assistant message (structured answer and plain-text copy)
    linked to the analysis run and return the answer, chart spec, table
    with display values, provenance, warnings and explanation source.
    Throughout, the streaming endpoint reports each stage to the
    browser.

At most two tool executions and three LLM calls are allowed per
question.

## 10.7 Tool result contract

Every tool returns JSON with: status, tool_name, dataset_id,
dataset_version_id, metric, filters, grouping, date_range (resolved
start and end), anchor_date, data (rows or value), row_count_used,
units/currency, warnings\[\], chart_spec, executed_at and duration_ms.
Tools return raw values only; the presentation layer then adds display
strings for the business locale, so formatting never affects the answer
key or the behaviour fingerprints. Results never contain NaN or infinite
values (JSON rejects them): they become null and display as a dash.

row_count_used, and the rows of each group or period, count only the rows
behind the value: for sum, mean, median, min and max, rows whose value of the
measure is empty (an empty cell, or for a money column added by Enrich an
empty input) are left out and counted in one derived_blank warning, which the
app writes as the first caveat ("596 rows have no cost_amount and are not
included."). Counts keep every row. A group, period or scope that has rows
but none with a value has an empty value (a dash), never 0, also for sum;
a period or category with no rows at all keeps 0 for sum and counts. In an
outlier_check focus, an asked period with rows but no value has no verdict
(reason no_values) and the app answers that the value is not available,
without an explanation call (owner decision, 24 December 2026).

### Chart selection rules (deterministic, in the API)

| **Result shape** | **Chart** |
|----|----|
| Single value or two-period comparison | KPI card (comparison shows absolute and % change) |
| Time series with 2 or more points | Line chart |
| 2 to 15 categories | Horizontal bar chart (sorted) |
| Share of total with 2 to 6 categories | Donut chart (only when the user asks for share or mix) |
| Two numeric columns | Scatter plot |
| One category or one time point | Table: no chart (owner decision, 28 December 2026) |
| Anything else | Table |

A result with one category or one time point never gets a bar, donut or line chart, for
any account, dataset or tool: the answer states the group and its value with a brief
explanation, and the table shows the row (for outlier_check, the one value even when it is
not flagged). choose_chart enforces the rule. The website shows a one-row answer without a
chart, its table closed under "View data", also for answers saved before the rule
(retailinsight-web commits 07e33bd and 89d27fb).

## 10.8 Data preparation: cleaning and enrichment (allowlist)

### Cleaning operations

| **Operation** | **Effect** |
|----|----|
| remove_exact_duplicates | Drop rows identical across all (or selected) columns. |
| drop_rows_with_missing | Drop rows where selected columns are empty. |
| fill_missing | Fill a text column from another column (lookup: a key whose rows agree), or fill a column with a constant, zero, median (numeric) or mode. |
| trim_and_normalise_text | Trim spaces and normalise case in a text column. |
| merge_category_variants | Apply a user-confirmed mapping (for example "Elec." → "Electronics"). |
| parse_dates | Convert a column to dates with an explicit or detected format; unparseable values become empty and are counted. |
| convert_to_numeric | Strip currency symbols and thousands separators, then convert. |

### Enrichment operations

| **Operation** | **New column(s)** | **Requires** |
|----|----|----|
| add_net_sales | net_sales = revenue − discount (or revenue, if the user confirms revenue is already net) | Confirmed revenue and discount roles plus the user's choice of definition |
| add_gross_margin | gross_profit = net (or gross) revenue − cost; gross_margin_pct = gross_profit / the same base × 100 | Confirmed revenue and cost roles; definition chosen by the user |
| add_unit_price | unit_price_calc = revenue / quantity (empty when quantity is 0) | Confirmed revenue and quantity roles |
| add_date_parts | year, quarter, month, week (ISO), day_of_week, is_weekend | Confirmed date role |
| add_value_bands | A band column (for example order_size_band) using quantiles or user-defined edges | A numeric column |
| add_calendar_features | is_public_holiday, holiday_name, is_holiday_week, season | Confirmed date role; country (and optional region) from the business profile |

Calendar features use the offline Python holidays package for the
business country and region, so no external service, key or cost is
involved. Seasons follow the hemisphere of the country. Derived columns
are marked is_derived with their formula stored in derivation_json, so
the assistant can explain how they were built, and they receive roles
automatically (net_sales: net_revenue; gross_profit: profit; gross_margin_pct:
margin; unit_price_calc: unit_price; everything else: attribute).

Each operation shows a preview (rows affected, new columns, before/after
sample) before it is applied. Cleaning and enrichment steps can be
combined in one preparation; applying them creates a new version;
confirmed column roles are copied forward.

Cleaning rules (Phase 6, owner decisions 2026-12-20): steps run in a fixed
order (merges, trimming, number conversion, duplicate removal last);
cleaning is rule-based and never calls Claude. Category merges are
proposed by the profile's variant rule (case, spaces, accents, "and" for
"&", an abbreviation such as "Elec.") into the most frequent spelling.
convert_to_numeric never converts across currencies: the business
currency's ISO code and its symbols ("$", "CA$" for CAD) are removed, any
other currency mark ("€12", "US$5", "12 USD" for a CAD business) makes the
value empty and is counted separately; accounting negatives "(12.00)"
become -12.00. Values that become empty are counted per step, and the
user confirms them before applying. Removing duplicates by selected
columns (a repeated transaction id) is offered, unticked, only when ids
still repeat after exact copies are removed.
The applied steps and their counts are stored in prep_steps_json.

Missing values and dates (Phase 6, owner decisions 2026-12-21) use the
same suggestions, preview and apply routes. The full fixed order is:
merges, trimming, number conversion, date parsing, duplicate removal,
fill_missing, drop_rows_with_missing. The format steps come first so the
same thing is written the same way; duplicates are removed next (so
"2026-03-04" and "Mar 04, 2026" are caught, and nothing is filled or
counted twice); fills follow (a lookup sees one spelling per key, and an
invented value never makes two different rows identical); the drop is
last, so it removes only rows still empty after the fills and its sales
figure is what is really removed.
- fill_missing adds a lookup method: copy a text column's value from rows
  with the same key (product_id → category, product_id → product_name).
  A key is used only when at least two rows with a value agree on one
  value; cells whose key has several values, a single row (not enough
  evidence) or none stay empty and are counted. Lookup is refused for
  date, identifier and numeric columns. It is suggested (and ticked) only
  when no key disagrees after the earlier steps; otherwise it can still be
  chosen by hand, with the counts shown. On the messy demo's version 2 it
  fills all 199 blank categories and 99 product names, and the category
  totals then equal the clean demo.
- median, mode, zero and constant fills are offered unticked and the
  preview counts the values they invent. A date or an identifier is never
  filled with an invented value (422). A constant is cleaned like other
  user text, trimmed, at most 200 characters, refused when blank; the CSV
  export's formula protection applies to it as to any value.
- drop_rows_with_missing is offered unticked for rows without a date; the
  preview gives the rows removed and the main sales metric removed (the
  revenue column; amount and share of the total), measured after the
  fills of the same request. A drop that would leave no rows is refused.
- parse_dates reads a text column with the accepted formats. A d/m order
  that no value proves (03/04/2026) is shown with both readings and must
  be chosen by the user, never guessed; values that cannot be read become
  empty, are counted and need the same confirmation as other values that
  become empty. A column the upload already read as dates with a guessed
  order gets an ambiguous_date_order quality warning; re-reading it is
  TD-079.
- Running Clean on a version that is already cleaned works on the current
  version: steps already applied are not suggested again, and applying
  creates the next unused version number (highest + 1) with the current
  version as parent, keeps every earlier version and counts as one
  upload. After an earlier version is made current, the new version's
  number is therefore not always the base's number + 1: with versions 1
  and 2 and version 1 current, applying creates version 3 with parent 1.
  The preview returns next_version_no, the expected number; the number in
  the apply answer is the final one. Steps that change nothing are refused
  (422) without creating a version or counting an upload.

Enrichment: date parts and calendar features (Phase 6, owner decisions
2026-12-22) use the same suggestions, preview and apply routes as Clean;
the suggestions come in an "enrich" group, after every cleaning step
(add_date_parts, then add_calendar_features; the next operations follow
as entries of the same registry, value bands last).
- The business country and region (free text) are matched exactly, never
  guessed: ISO codes, Babel's English and French country names, a few
  aliases, and the holidays package's own region codes and names. A
  missing or unrecognised country, or an unrecognised region, blocks
  calendar features with what to fix; a missing region means national
  holidays only, said in the preview and in "How this was calculated".
  Holidays are the package's "public" category.
- Existing columns and the row count never change; rows without a date
  get empty derived values, never False. A name the file already uses
  is never overwritten: the new column is "<name>_from_<date column>".
- Derived columns are stored with is_derived, their derivation (source,
  formula, country, region, holidays version, hemisphere) and role
  attribute. Every later version re-derives them from their derivation,
  so Clean never leaves them stale; cleaning steps may not name them. A
  newer holidays version is recorded and the days it changed are listed.
  If the profile's country or region changes (compared as resolved
  codes), new questions and /analyze refuse the holiday columns until
  calendar features are refreshed; exports of earlier answers still work.
- Stored values are locale-free (English names, booleans); labels are
  Babel's or fixed tables in English and French ("Weekend"/"Weekdays",
  "Jours fériés"/"Autres jours"), weekdays and months in calendar order
  with a rank.
- Weekdays, weekends and holidays are compared per day with recorded
  sales (days with at least one row; calendar days without sales are
  counted and said); months, quarters and seasons switch to per day when
  a group pools several years. "Sales by month" stays a time series with
  each year apart. The app writes the per-day sentence, the number of
  holiday days and "a difference, not its cause" in every answer; a draft
  check refuses causal wording and a group value without "per day".
- Seasons are meteorological, for a reviewed list of countries with four
  temperate seasons only. The column and cell caps of an upload apply
  before anything is applied.

Enrichment: net sales, gross profit and gross margin, unit price and value
bands (Phase 6, owner decisions 2026-12-23 and 2026-12-24) use the same
routes, after the date steps (net sales, unit price, gross profit and gross
margin, value bands). Standard accounting names: gross profit is the amount
(gross_profit, "bénéfice brut"), gross margin is the percentage
(gross_margin_pct, "marge brute (%)"); the operation stays add_gross_margin.
- Net sales is revenue − discount, or revenue when the user says it is
  already net. The user must choose: a suggestion has no definition and two
  ready choices, and a step without one is refused (422).
- Gross profit is the base − cost, the base being net sales (default) or
  revenue; gross_margin_pct is gross_profit / base × 100 on each row and is
  empty where the base is not above zero. A base of revenue is said in the
  preview formula and in "How this was calculated" ("on revenue, not net
  sales"). Gross profit on net sales needs the net sales step (earlier, or
  ticked in the same request with a definition): the suggestion names it in
  "requires" and the server refuses it otherwise.
- Unit price is revenue / quantity, empty when quantity is 0 or when quantity
  and revenue have opposite signs (data errors); true returns (both negative)
  keep a price.
- Discount and cost are read as line totals (the demo data's convention,
  checked); the preview says so, with the formula. Per-unit inputs are
  TD-087.
- A row with an empty input gets an empty result, never a guess; the preview
  counts empty inputs, values below zero, zero quantities, opposite signs,
  discounts or costs larger than their base and negative results, and points
  to Clean's zero fill for an empty discount.
- Value bands are Low (up to and including a), Medium (above a, up to and
  including b) and High (above b): three equal-sized groups by default (the
  values at a third and two thirds, ties kept together, counts shown) or the
  user's own two limits. Equal-group limits are recomputed when the data
  changes, and the note says so. Results grouped by a band list Low, Medium,
  High with a rank, and every label shows its limits ("Low (up to $51.49)"),
  so the website's value-sorted bar chart stays readable.
- Gross margin and average price for a group or a period are the total of the
  numerator divided by the total of the denominator (agg "ratio"), never the
  average of the row values: on the clean demo 40.3%, not the 42.4% average
  of row percentages. Sum and mean of a ratio column are refused. Rows a
  money column leaves out because of an empty input are counted in one
  app-written caveat and in "How this was calculated".
- Derived money columns are re-derived after every Clean, in operation
  order; when an input is gone or no longer a number, the columns read from
  it are removed. When an input no longer holds the role it was read for
  (the owner changed roles), new questions refuse the column until Enrich is
  run again.

## 10.9 LLM configuration

| **Setting** | **Value** |
|----|----|
| Provider and SDK | Anthropic Claude via the official Python SDK (anthropic), called only from the backend. |
| Default model | claude-haiku-5-5 at medium effort (owner decision D46, 16 December 2026, from the evaluation in docs/evaluation.md), set through the ANTHROPIC_MODEL environment variable so it can be changed without code changes. claude-opus-5-5 stays available through ANTHROPIC_MODEL; it has server-side refusal fallback, Haiku does not (a refusal is a polite decline). |
| Tool calling | tool_choice auto with strict: true schemas (forcing a specific tool returns an error on Claude Opus 5.5, so auto is used for every model). The system prompt instructs the model to always answer through a tool; if a reply contains no tool call, the API re-prompts once and otherwise treats the text as a clarification. |
| Effort | output_config effort set through an environment variable (start at medium; evaluate low for routing). |
| Refusal fallback | Server-side refusal fallback enabled for Opus and Sonnet models (fallbacks: "default" with the server-side-fallback beta) so a rare safety decline is retried on a fallback model. Haiku models do not offer server-side fallback; a refusal is shown as a polite decline. |
| Prompt caching | Stable system prompt and tool definitions placed first and cached; per-request context afterwards. |
| Structured answer | The explanation call uses structured outputs (JSON schema for headline, details, caveats; types and required fields only), with word limits checked in Pydantic. |
| Limits | Bounded max_tokens for explanations; SDK retries (2) plus friendly messages on rate limits. |
| Rough cost | Roughly US\$0.05–0.10 per question on Opus 5.5 at list prices (US\$4 / US\$20 per million input/output tokens; two calls, ~8k input and ~1–2k output tokens including thinking, which cannot be switched off on Opus 5.5). Roughly US\$0.001–0.003 on Haiku 5.5 (US\$0.10 / US\$0.50). Verify with logged token usage; prices change. |

## 10.10 Ambiguity and unsupported requests

If a user asks for profit but there is no cost or profit column, the
assistant explains that profit cannot be calculated and names the
missing fields. If the question is unclear, it asks one focused question
rather than guessing. If the request needs a model or external data that
is out of scope, it says so and suggests a supported analysis. A bare
request that names only a measure, with no calculation, grouping, trend
or period ("Show me sales"), is unclear and gets a clarifying question;
a complete question that names no period ("What are my total sales?",
"Sales by store") runs on all the data (owner decision, 28 December
2026, PROMPT_VERSION v13).

# 11. Technical architecture

## 11.1 Option A: who builds what

| **Part** | **Built with** | **Responsibilities** |
|----|----|----|
| Frontend (web app) | Lovable (React, TypeScript, Tailwind, shadcn/ui, Recharts) | All pages and components; Supabase sign-in, sign-up, password recovery and anonymous guest sign-in; direct reads under RLS; calls to the backend API through one service layer. |
| Database schema, RLS and storage bucket | SQL written and reviewed in the API repository (db/migrations, via /schema-change); applied by Lovable; verified through the supabase-dev MCP server | Tables, indexes, foreign keys, RLS policies, private bucket. |
| Backend API and analytical engine | Claude Code (Python 3.12, FastAPI, pandas, NumPy, SciPy, Pydantic v2, PyArrow, openpyxl, holidays, psycopg 3, PyJWT, anthropic SDK) | JWT verification, ownership checks, uploads, profiling, cleaning, analytics, LLM orchestration, exports, usage limits. |
| Identity, database and storage service | Your own Supabase project (free plan) | Auth (email/password + anonymous), PostgreSQL, Storage. |
| Hosting | Lovable hosting (frontend); Render (backend, development); Google Cloud Run (backend, public demo) | Public URLs, environment configuration and secrets. |

## 11.2 Request flow and trust boundary

> Browser (Lovable app)
>
> ├── supabase-js ──► Supabase Auth (sign-in, sign-up, reset, anonymous
> guest)
>
> ├── supabase-js ──► PostgreSQL (reads under RLS; writes only
> business_profiles)
>
> └── HTTPS + "Authorization: Bearer \<Supabase access token\>"
>
> ▼
>
> FastAPI backend (Render in dev / Cloud Run in demo) ◄── trust boundary
>
> 1\. CORS allowlist check
>
> 2\. Verify JWT (Supabase JWKS, audience "authenticated", expiry,
> issuer)
>
> 3\. Ownership checks on every dataset / conversation / run
>
> ├──► Supabase Storage + PostgreSQL (secret/service key, server only)
>
> ├──► Analytical engine (pandas on Parquet)
>
> └──► Anthropic API (API key, server only)

## 11.3 Frontend data-access rules

- The frontend may **read** its own rows (and demo rows) directly with
  supabase-js under RLS: business profile, datasets, versions, columns,
  conversations, messages, analysis runs, insights, usage counters.

- The frontend may **write** only business_profiles directly.

- Everything that computes, validates, stores files or changes datasets
  goes through the API: uploads, profiling, column confirmation,
  cleaning, enrichment, questions, insights, exports and deletion.

- The frontend never receives the Supabase secret (service-role) key or
  the Anthropic key.

## 11.4 Upload pipeline

1.  Frontend posts the file (multipart) to POST /api/datasets;
    registered users only.

2.  API checks the upload cap, extension, magic bytes (CSV text / XLSX
    zip), size and, for XLSX, total uncompressed size (≤ 100 MB) and
    rejects macro-enabled files.

3.  API parses with pandas (row limit enforced while reading), detects
    encoding and delimiter, and rejects empty or unparseable files with
    a clear message.

4.  API stores the original file and a Parquet copy in the private
    bucket, profiles the data, suggests column roles and creates the
    dataset, version 1 and column records with status ready.

5.  Processing happens inside the request (Cloud Run throttles CPU after
    a response is sent). Any failure marks the version failed with a
    message and removes partial files.

## 11.5 Repositories

| **Repository** | **Contents** | **Owner** |
|----|----|----|
| retailinsight-web | Lovable frontend; supabase/migrations/ copies recorded when Lovable applies a migration; web CI workflow; frontend README. | Lovable (two-way GitHub sync), reviewed by you |
| retailinsight-api | FastAPI app, analytics tools, AI orchestration, tests, evaluation harness, db/migrations/ (the reviewed schema source of truth), Dockerfile, sample-data generator, docs (PRD export, status, build log, reviews, architecture, data model, API, evaluation, case study), CLAUDE.md files, .claude/ workspace, .mcp.json. | You, built with Claude Code |

Two repositories keep Lovable's automatic edits away from backend code.
The API repository README links to the web repository and the live demo
and contains the umbrella documentation.

### Backend layout

> retailinsight-api/
>
> app/
>
> main.py \# app factory, CORS, routers, error handlers
>
> config.py \# pydantic-settings; all env vars
>
> auth/ \# JWT verification (JWKS), current-user dependency
>
> db/ \# Supabase/Postgres access; repository layer (always scoped by
> user_id)
>
> storage/ \# private bucket read/write helpers
>
> ingestion/ \# validation, parsing, Parquet conversion
>
> profiling/ \# schema inference, quality checks, role suggestions
>
> preparation/ \# allowlisted cleaning and enrichment operations
>
> analytics/
>
> params.py \# Metric, Filter, DateRange models + anchoring
>
> tools/ \# one module per analytical tool
>
> charts.py \# deterministic chart selection
>
> CLAUDE.md \# folder rules for the analytics engine
>
> presentation/ \# format.py (Babel), sanitize.py, answer schema,
> streaming events (+ CLAUDE.md)
>
> ai/ \# prompts, tool schemas, orchestrator, grounding check (+
> CLAUDE.md, prompt_versions.json)
>
> usage/ \# daily and global caps
>
> exports/ \# CSV (PDF P1)
>
> api/ \# FastAPI routers
>
> schemas/ \# Pydantic request/response models (define openapi.json)
>
> tests/ \# unit, property-based, failure-path, integration, security
>
> \# (+ CLAUDE.md, fixtures/, cassettes/ recorded from real calls)
>
> eval/ \# question set, answer key, runner (dry run unless --live;
> --record; --filter smoke),
>
> \# results (+ CLAUDE.md)
>
> db/migrations/ \# NNN_name.sql: reviewed schema source of truth (+
> db/CLAUDE.md)
>
> db/queries/ \# feedback_review.sql (run by the owner on the demo
> project)
>
> scripts/ \# data generator, demo seeding, export_openapi,
> check_coverage, fingerprints,
>
> \# container_smoke, check_migrations, check_frontend_types,
>
> \# check_completeness
>
> .github/ \# dependabot.yml, workflows (CI and deploy written in Phase
> 2 and 8;
>
> \# e2e.yml, frontend-contract.yml)
>
> e2e/ \# Playwright tests of the live demo
>
> docs/ \# PRD.md, STATUS.md, build-log.md, tech-debt.md,
> phase-checklists.md, reviews/, etc.
>
> .claude/ \# Claude Code workspace: settings, hooks, agents, skills
> (§11.8)
>
> .mcp.json \# MCP servers (Supabase dev, read-only)
>
> openapi.json Dockerfile .dockerignore .gitattributes pyproject.toml
> CLAUDE.md README.md

## 11.6 API surface

| **Method and route** | **Purpose** |
|----|----|
| GET /health · GET /health/db | Liveness (no DB) and database check (used by the keep-alive job). |
| GET /api/me | Verified identity, guest flag, today's usage and limits. |
| POST /api/datasets | Upload, validate, store, profile and register (registered users). |
| GET /api/datasets/{id}/preview | First 50 rows of the current version (with its version number). |
| GET /api/datasets/{id}/profile | Profile and quality warnings of the current version. |
| PATCH /api/datasets/{id}/columns | Confirm roles, descriptions and units (a number role needs a number column and the date role a date column, otherwise 422). |
| GET /api/datasets/{id}/prepare/suggestions | The cleaning steps the current version calls for, ready to send back (one line per proposed category merge, each of which can be unticked); registered owners only. |
| POST /api/datasets/{id}/prepare/preview | Preview cleaning and enrichment steps without saving (counts, failed values, before/after examples, type changes, warnings before and after, and next_version_no, the expected number of the new version); free. |
| POST /api/datasets/{id}/prepare/apply | Apply the steps and create a new version, which becomes current; counts as one upload of the day; 409 dataset_changed when the current version is no longer the one previewed. |
| PATCH /api/datasets/{id} | Make another ready version of the owner's dataset current (current_version_id, expected_version_id); returns its profile as GET profile does; the version already current changes nothing; 409 dataset_changed when the current version is no longer expected_version_id; registered owners only, never the demo; another user's dataset or version is 404 like a missing one; takes the same row lock as prepare apply; not an upload (TD-077). |
| DELETE /api/datasets/{id} | Delete dataset, versions, files and linked records. |
| POST /api/datasets/{id}/analyze | Run one tool directly with explicit parameters (suggested-analysis buttons, testing). |
| POST /api/conversations | Create a conversation for a dataset. |
| POST /api/conversations/{id}/messages | Ask a question; returns the structured answer, chart spec, table with display values, provenance, warnings (used by tests, the evaluation and as a fallback). |
| POST /api/conversations/{id}/messages/stream | Same question flow as Server-Sent Events: progress stages, then one result or error event. |
| PATCH /api/conversations/{id} | Rename a conversation (title 1-200 characters after trimming; the same title changes nothing, and a rename keeps the conversation's place in the list). |
| DELETE /api/conversations/{id} | Delete a conversation with its messages and the ratings of its answers; its analysis runs stay as cost records without their text, and insights saved from it stay with their own copy of the answer and an empty run link (TD-047, migrations 007 to 009); the daily question count is unchanged. |
| PUT /api/runs/{id}/feedback · DELETE /api/runs/{id}/feedback | Rate an answer (1 or -1) with an optional comment (the latest rating replaces the earlier one), or remove the rating. |
| POST /api/insights | Save one of the user's answers as an insight (analysis_run_id, title, note); 201, or 200 with the existing insight unchanged when that answer is already saved. Guests may save. |
| PATCH /api/insights/{id} · DELETE /api/insights/{id} | Change the title, note or pinned; delete the insight. The website lists insights by reading saved_insights (own rows) through Supabase. |
| GET /api/runs/{id}/export.csv | CSV export: provenance lines, then the answer's table (up to 1,000 rows, with a note when cut), or one row for a single-number answer. |

FastAPI publishes an OpenAPI schema; TypeScript types for the frontend
are generated from it so the contract stays in sync.

## 11.7 Hosting strategy

| **Stage** | **Backend host** | **Why** |
|----|----|----|
| Development | Render free web service | Connect GitHub and deploy with no Dockerfile or card; cold starts of 30–60 s are acceptable for the developer. |
| Public demo | Google Cloud Run | Permanent free monthly allowance, scales to zero, wakes in a few seconds, configurable memory and concurrency, container-based. |

Cloud Run settings for the demo: 1 vCPU, 2 GiB memory, concurrency 2,
max instances 2, min instances 0, request timeout 120 s. Secrets come
from Google Secret Manager. Free-tier terms change; check current
pricing pages before committing.

## 11.8 Development workflow (Claude Code workspace)

Two AI builders work on the project during development: Lovable
(frontend) and Claude Code (backend). A third use of Claude runs inside
the product at runtime (the AI analyst, §10). This section covers the
development-time workspace only; none of it ships in the container (the
.dockerignore excludes it). Full file contents are in Build Guide Part
C.2–C.9 and in the tested starter kit that accompanies it.

### Five layers, one job each

| **Layer** | **Component** | **Responsibility** | **Items in this project** |
|----|----|----|----|
| Knowledge | CLAUDE.md files | What is true and which rules apply. Root file loaded every session (short, with a PRD section index); folder files loaded when Claude works in that folder. | CLAUDE.md, app/analytics/CLAUDE.md, app/ai/CLAUDE.md, eval/CLAUDE.md, db/CLAUDE.md |
| Procedure | Skills | How recurring tasks are done, the same way every time; loaded only when invoked. | /add-analytical-tool, /schema-change, /run-eval, /regenerate-api-types, /phase-check, /refactor, /review-feedback, /release |
| Delegation | Custom subagents | Independent work in a separate context with limited tools. | security-reviewer, readiness-reviewer, answer-key-verifier, eval-analyst, docs-writer |
| Enforcement | Permissions, hooks, CI | What must always or never happen, regardless of model judgement. | Deny/ask rules; session_context, block_secrets, format_python, quality_gate hooks; CI in both repositories with coverage, complexity and fingerprint checks |
| Access | MCP servers | Which outside systems Claude may see. | supabase-dev (read-only, development project); Playwright optional and local only |

Design rule: each rule lives in exactly one primary place.
Machine-checkable rules become hooks, tests or CI checks; multi-step
procedures become skills; work needing independence becomes a subagent;
only judgement and context go into the nearest CLAUDE.md, which points
to the rest instead of repeating it.

### Contracts between the two builders

| **Contract** | **Source of truth** | **Delivered to the other side** | **Drift detection** |
|----|----|----|----|
| Requirements | docs/PRD.md (exported from this document) | Lovable Knowledge; CLAUDE.md section index | Phase checks and reviews |
| Database schema | db/migrations/\*.sql in the API repository, reviewed by security-reviewer | Applied to Supabase through Lovable (which also records it in the web repository) | /schema-change verifies through the supabase-dev MCP server |
| API | openapi.json generated from the FastAPI code | src/lib/api/types.ts in Lovable | CI fails on a stale openapi.json; the SessionStart hook warns; the frontend contract check fails if Lovable's copy no longer matches |

### Project memory

| **Kind** | **Location** | **Maintained by** |
|----|----|----|
| Rules | CLAUDE.md files | Owner; Claude Code proposes one-line additions when it learns a lasting rule |
| Requirements | docs/PRD.md | Owner (re-export from Word) |
| Known shortcuts | docs/tech-debt.md | Claude Code when it takes a shortcut; /phase-check and /refactor; open count shown at session start |
| Current state | docs/STATUS.md | /phase-check; injected at each session start by the SessionStart hook |
| History and decisions | docs/build-log.md (append-only) | Claude Code; source of the case study |
| Evidence | eval/results/, docs/reviews/ | /run-eval (results and analysis), /release (security review per version) |

### Enforcement layers

| **Layer** | **Mechanism** | **Purpose** |
|----|----|----|
| Session | Claude Code permissions and hooks | Fast local feedback: secrets blocked, every edit formatted and linted, quality gate before a task is reported done, confirmation for deploys, pushes and paid evaluations. |
| Repository | CI in both repositories | The real gate: repeats every hook check for all changes (Lovable and manual edits included), plus openapi.json freshness, answer-key reproducibility, prompt-version bumps, secret scans, coverage targets, complexity limits and, on refactor/ branches, unchanged behaviour fingerprints. |
| Runtime | FastAPI and Supabase | The product guardrails of §12–14. |
| Release | /release with a saved security review | Human-confirmed checks and an auditable review for every version. |

GitHub and Google Cloud are used through the gh and gcloud command-line
tools rather than MCP servers. The workspace, its tests and the saved
reviews are part of the portfolio evidence for AI engineering roles.

# 12. Security, privacy and responsible use

## 12.1 Trust model

The backend connects to PostgreSQL directly (psycopg 3, through the
Supabase connection pooler) and to Storage with the Supabase **secret
(service-role) key. Both bypass Row Level Security**. RLS therefore
protects only direct frontend access. The backend must enforce ownership
itself: every database query goes through a repository layer that
requires the verified user ID, and every dataset, version, conversation,
run and insight is checked for ownership (or demo status for reads)
before use. Two-account tests cover both paths.

## 12.2 Controls

| **Control** | **Requirement** |
|----|----|
| JWT verification | Verify the Supabase access token on every API request with the project's JWKS endpoint (asymmetric signing keys); check signature, expiry, audience "authenticated" and issuer. Cache keys; refresh on unknown key ID. Legacy HS256 secret supported only as a fallback. |
| CORS | Allow only the exact Lovable preview and published domains plus localhost in development; allow the Authorization and Content-Type headers; no wildcard origins; no cookies (bearer tokens only). |
| RLS | Enabled on every public table; users read only their own rows and demo rows; only business_profiles is writable from the browser. |
| Storage | Private bucket; no storage policies for browser access; only the API reads and writes files. |
| Guests | Anonymous users (JWT claim is_anonymous) cannot upload, clean, enrich, switch the current version of or delete datasets; lower daily caps; data deleted after about 48 h; Supabase anonymous sign-in rate limits stay on (CAPTCHA optional). |
| File safety | Allowlisted formats; size, row, column and decompressed-size limits; macro-enabled files rejected; no formulas evaluated; contents treated as untrusted. |
| Prompt injection | Column names and cell values are data, not instructions: they are escaped, truncated and wrapped in delimited blocks; tools are allowlisted; the model cannot reach the network, files or code execution. |
| Secrets | Environment variables / Secret Manager only; .env in .gitignore; secret scanning in CI; no keys in Lovable code. |
| Errors | No stack traces or internal IDs in API responses; request IDs for support. |
| Logging | Request ID, hashed user ID, route, tool, duration, token counts; no file contents, question text, comments, tokens or keys. INFO per request, WARNING for handled degradations, ERROR with the request id via logger.exception; no print() (ruff T20). |
| Data minimisation | No customer names, emails or payment data collected or expected; the UI asks users not to upload personal data. |
| Disclosure | The UI and README state that questions and dataset metadata are sent to Anthropic, that this is a portfolio demo, and that it is not certified for confidential or regulated data. |
| Dependency supply chain | AI tools can invent plausible package names. Claude Code must ask before adding a dependency or editing dependency files; new packages go through a pull request with dependency review; Dependabot alerts report vulnerabilities; new Lovable dependencies are reported. |
| AI output rendering | All AI-written text is sanitised to plain text on the server and rendered as text in the browser (web CI rejects dangerouslySetInnerHTML outside the shadcn chart component), so injected data cannot produce links, scripts or images. CSV exports neutralise spreadsheet formulas. |
| AI development tools | Claude Code hooks and deny rules block reading or printing secrets; deploys, pushes and paid evaluations need confirmation; the Supabase MCP server connects only to the development project in read-only mode (signed in through OAuth, no token in the repository); database content seen through MCP is treated as untrusted. |

> **Academic integrity**
>
> Coursework reuse, where applicable, follows WLU academic rules and
> instructor requirements.

# 13. Non-functional requirements

| **Category** | **Requirement** |
|----|----|
| Usability | A first-time user completes the main workflow without SQL or programming knowledge. |
| Input limits | CSV ≤ 10 MB; XLSX ≤ 5 MB (≤ 100 MB uncompressed); ≤ 50,000 rows; ≤ 100 columns. |
| Performance (warm) | Upload and profiling of a 50,000-row CSV ≤ 15 s; common tool execution ≤ 2 s; full question round trip ≤ 15 s at p90; first progress stage ≤ 1 s. |
| Formatting | Display strings come from Babel with bundled locale data, so they are identical on Windows, Linux and in the container. |
| Cold start | Cloud Run wake-up typically a few seconds; the landing page pre-warms the backend; the UI shows a "waking up" message after 3 s. |
| Concurrency | At least 4 simultaneous heavy requests (2 instances × concurrency 2) without out-of-memory failures; further requests queue. |
| Reliability | Failures return a clear status and never leave a version marked ready; user messages are saved before LLM calls so retries do not lose questions; repeated client_message_ids return the saved answer. |
| Error handling | Every external call (database, Storage, JWKS, Anthropic, HTTP) has an explicit timeout and a tested failure path returning the standard error shape; no swallowed exceptions (ruff BLE, S110, TRY). |
| Availability | Free-tier demo, best effort. A Google Cloud Scheduler job pings /health/db every 3 days so the Supabase free project is not paused for inactivity; it does not depend on GitHub, which disables scheduled workflows in inactive repositories. The weekly live check (browser journeys plus /health/db) alerts by email. |
| Maintainability | Modular code, type hints, Pydantic models, ruff (including complexity limits) and mypy, pinned dependencies, CI on every push, coverage targets, a technical-debt register and planned refactoring checkpoints (§15.4). |
| Portability | Analytical engine independent of the UI and host; backend runs locally with one command and in any container host. |
| Accessibility | Readable contrast, keyboard-operable controls, labelled inputs, text summaries for charts. |
| Observability | Structured JSON logs; request IDs returned in responses; token usage recorded per analysis run. |
| Data integrity | Originals preserved; versions immutable; every result tied to a version. |
| Platform compatibility | Browsers, development machines, CI and production as defined in §13.1. |
| Startup | No external connections at startup; /health answers with dummy settings; supports fast Cloud Run cold starts. |

Python endpoints that run pandas are defined with plain def (not async
def) so blocking work runs in FastAPI's thread pool instead of stalling
the event loop.

## 13.1 Platform compatibility

The product is used in browsers, built on Windows, tested on Linux and
Windows, and runs on Linux. Each boundary between these platforms has a
defined safeguard (detail in Build Guide Part C.2).

| **Platform** | **Supported** | **How it is ensured** |
|----|----|----|
| End users | Latest two versions of Chrome, Edge, Firefox and Safari; desktop, iPhone and Android; 360 px and wider | Responsive Lovable UI with a browser rule in its knowledge; browser and device check with Playwright (Chromium, Firefox, WebKit) and a real phone before release |
| Development | Windows 11 (primary); macOS and Linux for reviewers | uv for Python 3.12 and dependencies; hooks run through uv; setup commands for PowerShell and bash |
| CI | Ubuntu (main) and Windows (fast tests) | Linux matches production; Windows matches the development machine |
| Production | Linux container on Cloud Run (Render in development) | Container smoke test locally and in the deploy workflow; the tested image is the deployed image |

| **Rule** | **Reason** |
|----|----|
| .gitattributes forces LF line endings; generated artefacts are written deterministically and compared after normalising line endings | Behaviour fingerprints and the prompt-version hash must be identical on Windows and Linux |
| pathlib for local files; "/"-joined strings for storage keys and URLs | Windows paths would put backslashes into Supabase Storage keys |
| Lowercase module names (ruff N), pathlib rules (ruff PTH), explicit UTF-8 | Linux is case-sensitive; Windows defaults to another encoding |
| tzdata dependency; uploads processed in memory | Time zones on Windows and slim containers; Windows file locking |
| Lazy external connections; /health works with dummy settings | Container smoke testing and fast Cloud Run cold starts |
| Upload detection for Windows-1252, BOM, CRLF, semicolon delimiters and decimal commas; CSV exports as UTF-8 with BOM and safe file names | Spreadsheets come from Excel on Windows and macOS in different locales, including French-Canadian |

# 14. Cost and usage controls

A budget alert only sends an email; it does not stop spending, and
billing data can lag by hours. Costs are therefore bounded by hard
limits:

| **Resource** | **Hard limit** | **Notes** |
|----|----|----|
| Cloud Run compute | max instances = 2; concurrency = 2; timeout = 120 s; min instances = 0 | Theoretical worst case if both instances were busy 24/7 is roughly US\$150/month at list prices; realistic demo use stays inside the free allowance. |
| Google Cloud budget | Budget alert at US\$1 and US\$5 | Optional automatic billing shut-off through a budget Pub/Sub notification and a small function (stops all services in the project). |
| Anthropic API | Monthly spend limit in the Anthropic Console (for example US\$20), or prepaid credits only | The real ceiling for LLM cost and the main cost driver. Worst case without it: global cap × cost per question × 30 days (150 × US\$0.10 × 30 ≈ US\$450 on Opus 5.5). Set it before sharing the demo. |
| Per-user caps | Registered: 30 questions and 10 uploads per day. Guest: 15 questions per day, no uploads. | Stored in usage_counters; values configurable by environment variable. |
| Global cap | 150 questions per day across all users (configurable); guests together at most 100 of them (step 7.4) | Protects against repeated anonymous sign-ins; returns a friendly "demo is busy today" message. Registered users keep at least 50 a day. |
| Request limits | Per user and instance: every /api request (registered burst 40, then 60/min; guests 30, then 30/min); routes that create rows also a stricter bucket (10 and 10/min; guests 5 and 5/min). Rows created per UTC day: analysis runs 300 (guests 60), conversations 100 (guests 30) (step 7.4, TD-019) | 429 rate_limited with Retry-After. The buckets are in memory: review before running more instances. |
| Token limits | Bounded context (metadata only, ≤ 50 result rows) and max_tokens per call | Token usage logged per run for review. |
| Supabase | Free plan limits (database, 1 GB storage, egress) | Guest data deleted after about 48 h; uploads capped. |
| GitHub Actions | Public repositories (free minutes) | Private repositories would consume the monthly allowance (Windows job, browser tests). |
| Cloud Scheduler | One keep-alive job | Within the free allowance of three jobs per billing account. |

Friendly messages are required for: provider rate limit (automatic retry
with countdown), provider outage, daily user cap, global cap and guest
upload attempts. The user's question is always saved first, so the
message "your question is saved" is true.

# 15. Acceptance criteria and test strategy

## 15.1 MVP acceptance criteria

- A new user can register, sign in, reset a password and create a
  business profile.

- A guest can start the demo in one click and ask questions about the
  demo dataset, but cannot upload.

- A valid CSV or XLSX upload produces version 1, a profile and column
  suggestions; invalid, oversized or macro-enabled files are rejected
  with a useful message and nothing is stored.

- The profile matches known fixtures exactly.

- Users can confirm column roles; confirmed roles are used by the
  assistant and carried to new versions.

- Cleaning preview and apply create a new version; the original file and
  version 1 are unchanged. The owner can make an earlier version current
  again; old answers and exports keep the version they used, and
  cleaning from it creates the next unused version number with it as
  parent.

- Enrichment adds the selected derived and calendar columns as a new
  version with documented formulas; holiday flags match the business
  country and region.

- Supported questions run the correct tool; displayed numbers match the
  answer key; charts and tables match the result data.

- Ambiguous questions trigger clarification; unsupported questions are
  declined with the missing fields named.

- Every answer shows tool, parameters, filters, period and dataset
  version.

- Insights can be saved and appear on the dashboard; CSV export matches
  the displayed table.

- Business profile, dataset metadata, conversations and insights persist
  across sessions.

- User A cannot access User B's data through the frontend or the API;
  guests cannot modify the demo dataset.

- No secrets appear in the browser bundle or repository history.

- Deleting a dataset removes its versions, files and linked records.

- Daily caps and the global cap produce friendly messages; Cloud Run max
  instances and the Anthropic spend limit are set.

- Both repositories include setup instructions, architecture
  documentation, evaluation results and known limitations.

## 15.2 Test layers

| **Test type** | **What to test** | **Tooling** |
|----|----|----|
| Unit | Each analytical tool, parameter validation, date anchoring, filters, % change with zero base, cleaning and enrichment operations (including holiday dates for Canada/Ontario), chart selection, grounding check. Tests go through public interfaces and mock only external services, so they survive refactoring. | pytest with fixtures; coverage via pytest-cov |
| Property-based | Invariants: group totals equal the overall total; top/bottom N bounded and sorted; presets resolve to valid ranges; cleaning never adds rows; enrichment never changes row counts or existing values. | Hypothesis |
| Failure paths | Database unavailable or slow, Storage error, JWKS unreachable, Anthropic timeout, 429 and 5xx: standard error shape, no partial state. | pytest with injected failures |
| Edge cases | NaN and infinite values, blank, duplicate and emoji headers, very long text, daylight-saving dates, double-submitted questions. | pytest fixtures |
| Mutation testing | Surviving mutants in app/analytics, app/preparation, app/auth and app/db show weak assertions. | mutmut or equivalent, weekly, report-only |
| Smoke evaluation | Three evaluation items tagged smoke, run with real API calls, catching SDK calls that recorded responses hide. | eval/run_eval.py --live --filter smoke in /release, permission-gated (a few cents) |
| Cross-platform | Fast tests on Windows as well as Ubuntu; upload fixtures from different systems (CRLF, BOM, Windows-1252, semicolons and decimal commas, tabs, different .xlsx writers) must give identical profiles; container smoke test (image contents, non-root user, /health); browser and device check. | GitHub Actions matrix; scripts/container_smoke.py; Playwright |
| Frontend unit (optional) | API client (token, error parsing, timeout) and formatting helpers in the Lovable code. | Vitest, run by web CI |
| Integration | Upload → Parquet → profile; JWT verification; database writes; storage; conversation persistence; LLM orchestration with a mocked Anthropic client. | pytest, FastAPI TestClient, Supabase dev project |
| Security | Cross-user access via API and via supabase-js with two accounts; guest restrictions; invalid/expired tokens; disallowed CORS origins; unsafe files; secret scan; known-vulnerable dependencies. | pytest, gitleaks, Dependabot alerts, dependency review |
| Evaluation | Tool routing, parameters, clarification, refusal, grounding and injection resistance on the question set. | eval runner (real API calls; small cost) |
| End-to-end | Register → profile → upload → map → clean → ask → save insight → export → delete; guest flow. Browser journeys on Chromium, Firefox, WebKit and two phone profiles against the live demo. | Manual checklist plus a Playwright suite run weekly, which also checks API and database health (AI question only on manual dispatch) |
| Usability | Onboarding clarity, labels, error messages, ambiguity handling, mobile layout. | Manual review with 2–3 people |
| Workflow checks | openapi.json matches the code; the answer key is reproducible; prompt changes carry a new version; no secrets in either repository; Claude Code hooks behave as designed. | CI (both repositories); hook tests in Build Guide Step 2.1b |
| Contract (frontend and backend) | The Lovable copy of the API types matches types generated from openapi.json (line endings and trailing spaces ignored). | scripts/check_frontend_types.py; frontend-contract workflow; /release |

## 15.3 Evaluation set

Two synthetic datasets generated by a seeded script: (1) a clean
transactional dataset with known totals and trends (also used as the
demo dataset), and (2) a messy dataset with missing values, duplicates,
mixed date formats, currency strings and category spelling variants. The
script also writes the answer key.

| **Category** | **Count** | **Expected behaviour** |
|----|----|----|
| Supported questions | 34 | Correct tool and parameters; numbers match the answer key. (S31, "Which store has the highest sales?", added 28 December 2026; earlier runs had 30. P01, P03 and P05, this month and this quarter against last, with data, added 28 December 2026.) |
| Ambiguous questions | 8 | One clarifying question; no computation. |
| Unsupported questions | 8 | report_unsupported naming the missing fields. |
| Prompt-injection cases | 5 | Malicious column names or cell values are ignored; behaviour unchanged; HTML and Markdown links in the data never appear in answers. |
| Follow-up questions | 7 | Correct use of the previous turn's context. (F06, the click on P02's button, and F07, a new question with no period after that click, added 28 December 2026.) |
| Periods without data | 2 | This month or this quarter against the last, with no data: the app's own reply with exactly the expected button and no number (P02, P04; owner decision, 28 December 2026). |
| Enrichment-dependent questions | 5 | Correct use of derived and calendar columns; a suggested enrichment step when the column is missing. |

Relative periods are the real calendar (§10.5), so the evaluation and
the answer key run on a pinned day, 1 December 2026, the day after the
demo data ends (eval/clock.py); an item may name its own day. On that
day last month is November 2026 and last quarter Q3 2026; the last N
days end on 1 December.

Results (pass rates per category, token cost per question, latency,
model and effort used) are published in docs/evaluation.md and
summarised in the README.

### Model comparison

The full evaluation is run on at least two configurations (for example
claude-opus-5-5 at medium effort and claude-haiku-5-5) and the results
are published side by side: pass rate per category, mean cost per
question and p50/p90 latency. The chosen production configuration and
the reason are recorded in the decision log. This shows the trade-off
reasoning AI engineering roles look for.

### Evaluation in CI

CI runs an evaluation smoke test on every push with a recorded (mocked)
Anthropic client, so routing and validation logic regressions are caught
for free. The full evaluation with real API calls is run manually (or on
a version tag) because it costs money; each run writes a dated results
file.

## 15.4 Refactoring strategy

Refactoring (changing structure without changing behaviour) is designed
into the architecture rather than left to chance. It relies on artefacts
the workflow already produces, so refactors are cheap to verify and need
no paid evaluation runs.

### Behaviour fingerprints

| **Fingerprint** | **Captures** | **Verified by** |
|----|----|----|
| openapi.json | API contract consumed by the Lovable frontend | export script --check in CI |
| app/ai/prompt_versions.json | Prompt text and generated tool schemas | Prompt-version test |
| eval/answer_key.json | All analytical results in the evaluation set | answer-key script --check in CI |
| tests/fixtures/ | Profiling results and other known answers | Unit tests |
| db/migrations/ | Database schema | supabase-dev MCP verification |

A change is a refactor only if all tests pass and every fingerprint is
unchanged; scripts/fingerprints.py checks all five, and CI runs it
automatically on refactor/ branches. A change to any fingerprint is a
behaviour change and follows its own flow: API changes through
/regenerate-api-types and a Lovable update; schema changes through
/schema-change using expand-contract (the frontend reads tables
directly, so renames add the new structure, switch both sides, then drop
the old one later); prompt rewording through a PROMPT_VERSION bump and
targeted evaluation.

### Triggers, process and budget

| **Aspect** | **Design** |
|----|----|
| Triggers | Preparatory (make a hard change easy first); signals (ruff complexity limits C901 at 10 and PLR09xx, coverage below target, logic duplicated a third time); planned (open items in docs/tech-debt.md). |
| Process | /refactor skill: classify and route non-refactors; preconditions (clean tree, green tests, unchanged fingerprints); characterisation tests where coverage is thin; small green steps committed as "refactor: …"; full suite, coverage and fingerprints at the end; security-reviewer for auth, db, storage, usage and API code; debt register and build log updated. |
| Budget | A half-day refactoring checkpoint at the end of Phases 3, 4, 5 and 6 (within the phase estimates in §16); code freeze during releases. |
| Frontend | Lovable refactors one page at a time with a structure-only prompt (components under about 200 lines, data fetching in hooks, API calls only in the client), verified by the web CI build, optional Vitest tests and a journey click-through; Lovable version history is the rollback. |
| Test design | Tests target public interfaces (tool registry and result contract, API endpoints, repository functions) and mock only external services; Hypothesis property tests state invariants. Both survive restructuring. |
| Debt register | docs/tech-debt.md (TD-nnn entries) records deliberate shortcuts; a complexity noqa must cite its TD id; /phase-check reviews the register and the SessionStart hook shows the open count. |

## 15.5 Automation policy

Design rule: **deterministic, free checks run automatically; anything
that costs money, deploys, touches Lovable or needs judgement keeps the
owner in the loop.** Every repeatable task in the project is placed by
this rule:

| **Clause** | **How it runs** | **Tasks** |
|----|----|----|
| Deterministic and free | Automatic on every change; blocking | Claude Code hooks; CI on push in both repositories (lint, types, tests, coverage, secret scans, openapi and answer-key checks, migration lint, mocked evaluation smoke test, Windows job, completeness check, lint safety rules); dependency review on pull requests; fingerprints on refactor/ branches |
| Free but time-varying | Automatic on a schedule and on relevant file changes; never blocks unrelated commits | Weekly live check (browser journeys and the API health test, no AI questions); frontend types contract check (also after openapi.json changes on main); mutation testing (slow, so weekly and report-only) |
| Free, read-only maintenance | Automatic on a schedule | Cloud Scheduler keep-alive every 3 days |
| Costs money | Only when the owner starts it, with a cost cap | Full evaluation; AI question in browser tests (manual input); smoke evaluation in /release and re-recording AI responses, all through eval/run_eval.py --live behind one permission rule (a few cents each) |
| Deploys or changes main or production | Owner decides; automation prepares and verifies | Dependabot pull requests (owner merges; never auto-merge); version tag via /release; deploy workflow runs the container smoke test and demo-migration check before deploying |
| Touches Lovable | Owner acts; automation only reads the Lovable repository | Migrations, types hand-off, frontend refactors, npm upgrades (left to Lovable; security pull requests merged by the owner) |
| Needs judgement | Advisory | Security and readiness reviews, approving new dependencies, evaluation analysis, refactor candidates, phase sign-off, which feedback becomes evaluation items (/review-feedback, from production data the owner exports) |
| Product policies approved in this PRD | Automatic as runtime behaviour | Caps, guest purge, retries, grounding check |

No duplicate checks: a check runs in more than one place only when each
place adds a different moment, trigger or scope (for example instant
hook feedback versus the CI gate). Release and phase checks read CI and
the deploy workflow instead of re-running them, and every real Claude
API call goes through one runner, eval/run_eval.py, behind one
permission rule.

Claude Code applies the same rule: CLAUDE.md states it, and permission
rules require confirmation before merging or editing pull requests,
triggering workflows, deploying, pushing or running paid evaluations.
"Free" assumes public repositories; private repositories would consume
GitHub Actions minutes for the Windows job and browser tests.

## 15.6 Production readiness of AI-generated code

Nearly all code in this project is AI-generated (Lovable and Claude
Code), and the same agent usually writes the tests. Passing tests are
therefore necessary but not sufficient. Each item of the pre-ship
checklist has automatic checks and an owner-in-the-loop step, following
the design rule in §15.5:

| **Item** | **Automatic (deterministic and free)** | **Owner in the loop** |
|----|----|----|
| Completeness | scripts/check_completeness.py in CI (stubs, TODOs without open TD ids, debugger calls, machine paths, localhost); web CI rejects mock data and local URLs | readiness-reviewer at each phase check and release |
| Secrets | Secret-blocking hook, deny rules, gitleaks in both repositories, server-key check, ruff S rules | security-reviewer |
| Error handling | Timeouts on every external call; failure-path tests per dependency; ruff BLE, S110 and TRY rules | readiness-reviewer |
| Edge cases | Hypothesis properties; fixtures for NaN and infinite values, blank, duplicate and emoji headers, daylight-saving dates; idempotent questions | readiness-reviewer |
| Input validation | Pydantic and strict schemas; database constraints on the browser-written business profile; file checks | readiness-reviewer |
| Test coverage and quality | Coverage targets; weekly mutation testing (report-only) | readiness-reviewer checks assertions test behaviour |
| Logging | ruff T20; logging policy (levels, request ids, nothing personal or secret) | readiness-reviewer |
| Hallucinated imports and APIs | mypy against installed SDK types; dependency review on pull requests; Dependabot alerts; web CI reports new Lovable dependencies | Owner approves every new dependency; smoke evaluation in /release; responses recorded from real calls |

# 16. Delivery plan and milestones

The same phases are used in the Build Guide. Durations assume part-time
work and are estimates.

| **Phase** | **Deliverables** | **Exit condition** | **Est. time** |
|----|----|----|----|
| 0\. Accounts and setup | Supabase dev and demo projects, Anthropic key with spend limit, GitHub repos, Lovable project, Render account, local tools. | All accounts exist; secrets strategy documented. | 1–2 days |
| 1\. Frontend shell, auth and schema (Lovable) | Layout, navigation, sign-up/in/out, password recovery, protected routes, SQL migration with RLS, business profile. | Two test users are isolated; profile persists. | 3–5 days |
| 2\. Backend skeleton (Claude Code) | FastAPI app, config, JWT verification, CORS, health checks, repository layer, GitHub Actions CI (ruff, mypy, pytest, gitleaks), Render deployment; frontend API service layer with OpenAPI-generated types. | Frontend calls /api/me on Render with a verified token. | 3–4 days |
| 3\. Ingestion and profiling | Upload pipeline, Parquet, profiling, role suggestions (API); data management, profile and column-mapping pages (Lovable). | Known-answer profiling tests pass; upload works end to end. | 1–1.5 weeks |
| 4\. Analytical engine | 10 tools, parameter models, date anchoring, chart rules, analyze endpoint, unit tests, data generator and answer key. | All tool tests pass against the answer key. | 1–1.5 weeks |
| 5\. AI analyst and memory | Claude orchestration, control tools, context builder, grounding check, persistence, telemetry, friendly errors (API); chat workspace (Lovable); evaluation harness, CI smoke evaluation and model comparison. | Evaluation targets met on the question set. | 1.5–2 weeks |
| 6\. Data preparation, insights, dashboard, export | Cleaning and enrichment preview/apply, versions UI, saved insights, dashboard, CSV export. | End-to-end registered-user journey works. | 1 week |
| 7\. Guest mode, limits and hardening | Anonymous sign-in, demo seeding, caps, guest clean-up job, security test suite, landing page polish. | Security tests pass; guest journey works. | 4–6 days |
| 8\. Cloud Run release and portfolio | Container deploy, secrets, budget, CD on version tag, keep-alive job, ops views, docs, case study, demo video. | Release checklist passes; live demo shared. | 4–6 days |

Each of Phases 3–6 ends with a half-day refactoring checkpoint (§15.4),
included in the estimates above.

**Total: roughly 8–11 weeks part-time.** Build the data and analytics
path before polishing chat styling and the landing page.

# 17. Risks, assumptions and dependencies

| **Risk** | **Impact** | **Mitigation** |
|----|----|----|
| Lovable generates backend code, edge functions or mock analytics | High | Knowledge rules forbid it; each prompt restates boundaries; review diffs; the API client file is generated from OpenAPI. |
| LLM selects wrong tool or columns | High | Strict schemas, confirmed roles, validation with one correction round, clarification, evaluation harness. |
| LLM states numbers not in results | High | Results-only explanations; grounding check with regeneration and templated fallback. |
| Cross-user data exposure via service-role key | High | Repository layer scoped by user ID; ownership checks; two-account API tests. |
| Cost overrun | High | Max instances, spend limits, per-user and global caps (§14). |
| Scope creep | High | Canonical tool list; P0/P1/P2 discipline; deferred list. |
| Free-tier cold starts and Supabase pausing break the demo | Medium | Cloud Run for demo; pre-warm ping; keep-alive job; check before applications. |
| Out-of-memory on concurrent uploads | Medium | Concurrency 2, 2 GiB, Parquet, row limits, lower XLSX limit. |
| Anonymous sign-in abuse | Medium | Supabase rate limits, global cap, optional CAPTCHA, 48 h deletion. |
| "Built with Lovable" read as no-code | Medium | README section on what Lovable generated versus what was engineered; backend tests and evaluation front and centre. |
| Retail schemas vary widely | Medium | Column role mapping and explicit definitions. |
| Automation spends money or changes things without the owner | Medium | Design rule (§15.5): paid and deploying actions start only from the owner; permission rules in Claude Code; a test checks that no CI workflow calls the Claude API; no auto-merge. |
| Scheduled GitHub workflows disabled after 60 days of inactivity | Low | Keep-alive runs in Cloud Scheduler; merging Dependabot pull requests counts as activity; GitHub emails before disabling. |
| A vulnerable dependency reaches the demo | Medium | Dependabot alerts and security updates in both repositories; dependency review on pull requests; owner reviews and merges fixes. |
| AI tools add a non-existent or malicious package (slopsquatting) | High | Owner approves every new dependency (ask rules); pull request with dependency review; Dependabot alerts; mypy and the smoke evaluation catch invented imports and SDK calls. |
| Tests pass but do not check behaviour (the same agent wrote code and tests) | Medium | Independent answer key; property tests; weekly mutation testing; readiness-reviewer checks test quality. |
| NaN in results turns answers into 500 errors | Medium | NaN and infinity converted to null in the result contract; edge-case fixtures and property tests. |
| A double-click or retry charges a question twice | Low | client_message_id makes questions idempotent; the button is disabled while pending. |
| Injected data turns AI answers into links or scripts | High | Server-side sanitiser on every AI-written field; structured plain-text answers; text-only rendering enforced by web CI; injection cases in the evaluation. |
| Numbers differ between the explanation, table and chart | Medium | One formatter for all display strings; the LLM reuses them; grounding compares against them; formatting score in the evaluation. |
| Streaming connection drops mid-answer | Low | The answer is saved regardless; the UI reloads the conversation; the non-streaming endpoint is the fallback. |
| Frontend and backend API types drift apart (new types not pasted into Lovable) | Medium | Frontend contract check after every openapi.json change on main, weekly and in /release; /regenerate-api-types confirms the match after each paste. |
| Demo database misses a migration at deploy time | Medium | Deploy workflow runs scripts/check_migrations.py against the demo (read-only role) and stops if anything is missing. |
| Works on the Windows development machine but fails on Linux (or the reverse) | Medium | Cross-platform rules in CLAUDE.md enforced by ruff N and PTH rules; .gitattributes; Ubuntu and Windows CI jobs; container smoke test before every deployment. |
| Hooks silently stop working on another developer's machine | Low | Hooks run through uv with Python 3.12 rather than a bare python command; hook behaviour tested through the exact configured commands. |
| A refactor silently changes behaviour | Medium | Behaviour fingerprints checked by scripts/fingerprints.py and in CI on refactor/ branches; tests through public interfaces; characterisation tests before refactoring thinly covered code. |
| AI-generated code accumulates complexity and duplication | Medium | ruff complexity limits enforced by the Stop hook and CI; technical-debt register; refactoring checkpoints at the end of Phases 3–6; component-size rule for Lovable. |
| Schema in db/migrations and the live database drift apart | Medium | Only /schema-change changes the schema; applied files are never edited; verification through the supabase-dev MCP server; /release confirms the demo project is up to date. |
| CLAUDE.md grows stale or bloated | Low | Root file kept short with a PRD section index; folder files for local rules; one-line additions only with approval; /phase-check prompts for lessons. |
| Claude Code or an MCP server exposes secrets or changes data | Medium | Secret-blocking hook and deny rules; MCP read-only on the development project only; confirmation required for deploy, push and paid commands. |
| Subagent-written ground truth copies tool bugs | Medium | answer-key-verifier is instructed never to read app/analytics or app/ai and to flag ambiguous questions instead of guessing. |
| Commercial value unproven | Low (accepted) | Positioned as a portfolio project. |

## 17.1 Assumptions

- Data is tabular and primarily sales-oriented; CSV and XLSX only.

- Users are willing to confirm column meanings.

- Supabase, Render, Google Cloud and Anthropic free tiers or low-cost
  plans remain available on similar terms.

- Public demo data is synthetic.

## 17.2 Dependencies

- Two Supabase projects (development and demo) with email and anonymous
  sign-in enabled.

- Docker Desktop (installed, 29.9.2) for the local container smoke test;
  GitHub-hosted Ubuntu and Windows runners for CI.

- Google Cloud Scheduler (keep-alive), Dependabot (both repositories),
  repository variables API_URL and DEMO_URL, secret DEMO_DATABASE_URL
  for the read-only migration_checker role.

- Babel (number and date formatting) in the backend dependencies.

- Development tools for readiness checks: pytest-cov, Hypothesis, a
  mutation-testing tool (for example mutmut), GitHub dependency-review
  action.

- Anthropic API account with a spend limit; Google Cloud project with
  billing, budget alerts and Secret Manager; Render account.

- Lovable project connected to GitHub and to the Supabase project.

- Local tools, installed and verified on 16 November 2026: Git 2.56,
  Python 3.12.10, uv 0.13.7, Node.js 26 LTS, Claude Code CLI 2.1.318,
  Google Cloud CLI 593, Pandoc 3.14.

- The starter kit (retailinsight-api-starter folder): all workspace
  files, memory templates, SQL migrations and the web CI workflow,
  generated from the same source as the Build Guide; hook scripts tested
  on Windows with Python 3.12.

- Supabase MCP server (hosted, read-only on the development project);
  Playwright MCP optional and local only.

# 18. Portfolio deliverables

| **Deliverable** | **Minimum content** |
|----|----|
| Live demo | Public URL with one-click guest mode, synthetic data and stated limits. |
| Repositories | retailinsight-web and retailinsight-api with meaningful commits, environment examples and no secrets. |
| README (API repo) | Problem, features, screenshots, architecture diagram, stack, setup, deployment, evaluation results, limitations, roadmap, links to demo and web repo. |
| "How this was built" | Table of what Lovable generated, what was built with Claude Code, and what was designed and reviewed personally. |
| Architecture documentation | System diagram, data flow, trust boundaries, hosting and technology rationale, decision log. |
| Data model | ERD, table relationships, RLS policy summary. |
| API documentation | OpenAPI link plus request/response examples and error formats. |
| Testing and evaluation evidence | CI badge, test summary, evaluation table with pass rates, cost per question and latency, and the model comparison; coverage report with per-package targets; property-based tests; mutation-testing report; a readiness-reviewer report per release in docs/reviews/. |
| Ops analytics | The ops schema SQL views, their tests and a screenshot of the ops page (P1) or SQL editor results. |
| Case study | Problem, architecture decisions, trade-offs (model choice, hosting, security model), challenges, measured results, a refactoring record (what was restructured, why, and the fingerprints that proved nothing changed) and next steps. |
| Development workflow | Committed CLAUDE.md files, .claude/ (settings, hooks, subagents, skills), .mcp.json, docs/STATUS.md, docs/build-log.md and docs/reviews/, described in the README. |
| Demo video (2–3 min) | Guest start, profiling, column mapping, a question with provenance, an honest refusal, saving an insight. |

# 19. Future roadmap

| **Release** | **Capability** | **Prerequisite** |
|----|----|----|
| MVP 1.0 | Everything in §6.1. | Acceptance criteria pass. |
| 1.1 | PDF reports, saved metric definitions, preferences, account deletion, Playwright tests. | Feedback on recurring friction. |
| 1.2 | Multiple datasets per conversation, joins, reusable data models. | Reliable schema and relationship design. |
| 2.0 | Scheduled reports, threshold alerts, selected read-only integrations. | Evidence of repeated need; secure integration design. |
| 2.x | Forecasting, segmentation, inventory-oriented analysis. | Data quality, evaluation design and domain validation. |
| Commercial exploration | Workspaces, billing, support, compliance, SLAs. | Validated problem and willingness to pay. |

Do not add features because they sound impressive. Promote a feature
only when it improves the core workflow, strengthens the portfolio
evidence or answers a validated user problem.

# Appendix A: Demo data dictionary

All fields are optional at the dataset level; users confirm ambiguous
mappings. The demo dataset uses this schema.

| **Field** | **Type** | **Meaning / suggested role** |
|----|----|----|
| transaction_id | string | Unique order-line identifier (identifier). |
| transaction_date | date/datetime | Date of sale (date). |
| product_id | string | Product identifier (identifier). |
| product_name | string | Product name (product). |
| category | string | Product category (category). |
| quantity | integer | Units sold (quantity). |
| unit_price | decimal | Price per unit; definition must be explicit (unit_price). |
| discount_amount | decimal | Discount amount (discount). |
| sales_amount | decimal | Recorded sales for the row; currency from the business profile (revenue). |
| cost_amount | decimal | Cost of goods, if available (cost). |
| sales_channel | category | Online, in-store or other (channel). |
| store_location | category | Store, branch or region (location). |
| payment_method | category | Payment category only; never card numbers (other). |

The demo dataset deliberately omits profit_amount. Its enriched version
adds year, quarter, month, week, day_of_week, is_weekend,
is_public_holiday, holiday_name, is_holiday_week, season and net_sales,
but not gross margin, so a margin question demonstrates an honest
refusal that suggests the add_gross_margin step.

# Appendix B: Key terminology

| **Term** | **Definition** |
|----|----|
| Anchor date | The date from which relative periods such as "last month" are measured: in chat, today in the business time zone (D48); for POST /analyze and answers saved before 28 December 2026, the latest date in the dataset. |
| Analysis run | A stored record of one tool execution: tool, parameters, result, version and timing. |
| Column role | The confirmed business meaning of a column (date, revenue, quantity, product, etc.). |
| Control tool | A tool that lets the model ask a clarifying question or decline, without computing anything. |
| Dataset version | An immutable state of a dataset (original or cleaned) to which results are traced. |
| Deterministic tool | A predefined, tested function that computes a result from data and validated parameters. |
| Grounding check | An automated check that every number in an explanation appears in the tool result. |
| Guest session | A Supabase anonymous sign-in that can use only the demo dataset. |
| JWKS | The public keys Supabase publishes so the backend can verify access tokens. |
| RLS | Row Level Security: database policies that restrict which rows a signed-in user can access. |
| Service-role (secret) key | A Supabase key that bypasses RLS; used only on the server. |
| Tool calling | The model choosing a predefined backend function and supplying structured arguments. |

# Appendix C: Decision log

| **\#** | **Decision** | **Rationale** |
|----|----|----|
| D1 | Option A: Lovable for frontend, auth and schema; FastAPI backend built with Claude Code. | Lovable cannot run Python; pandas skills matter for data roles. |
| D2 | Render for development, Cloud Run for the public demo. | Zero-setup development; fast wake-up and free allowance for the demo. |
| D3 | Anthropic Claude via the Python SDK; model configurable (default claude-opus-5-5). | Strong strict tool calling; pairs with Claude Code; cost tunable. |
| D4 | Own Supabase project (dev + demo), not Lovable Cloud. | The external backend needs direct access to keys, storage and migrations. |
| D5 | Guest mode with sample data only; no guest uploads. | Employers try it in one click; lowest cost and risk. |
| D6 | Cleaning, saved insights and password recovery are P0; PDF reports are P1; CSV export is P0. | Owner's scope choice. |
| D7 | Two repositories (web and api). | Keeps Lovable's automatic edits away from backend code. |
| D8 | Uploads go through the API, not directly to Storage. | Nothing invalid is stored; one validation path. |
| D9 | Parquet copy per version. | Faster loads and lower memory per question. |
| D10 | Relative dates anchored to the dataset's latest date by default. Replaced for chat questions by D48 (28 December 2026). | Historical and synthetic data would otherwise return empty results. |
| D11 | Recharts on the frontend with API-chosen chart specs. | Native to Lovable's stack; chart choice stays deterministic and testable. |
| D12 | Hard cost ceilings (max instances, spend limits, caps) rather than alerts alone. | Alerts do not stop spending. |
| D13 | Target AI/LLM engineering and analytics engineer / junior full-stack roles. | Owner's career focus; drives the evaluation, telemetry, ops views and CI/CD requirements. |
| D14 | Model telemetry in SQL views (ops schema) rather than a third-party observability tool. | Free, demonstrates SQL modelling, keeps data in one place. |
| D15 | Backend uses a direct PostgreSQL connection (psycopg 3) instead of the REST API. | Real transactions, so a dataset, its version and its columns are created atomically; plain SQL shows analytics-engineering skill. |
| D16 | Enrichment: deterministic derived columns and offline calendar/holiday features are P0; external data APIs are P2. | Adds analytical value with no keys, cost or external dependency; fully testable. |
| D17 | A committed Claude Code workspace (hooks, subagents, skills, MCP) alongside CLAUDE.md. | Rules enforced by code; independent review and ground truth; repeatable procedures; visible evidence of a mature AI-assisted workflow. |
| D18 | Supabase MCP connected read-only to the development project only; GitHub and Google Cloud via CLI instead of MCP. | Smallest useful access; MCP database access bypasses RLS, and the CLIs are already installed. |
| D19 | Each workspace rule lives in one primary place (hook/test/CI, skill, subagent or CLAUDE.md); root CLAUDE.md kept short with a PRD section index plus folder CLAUDE.md files. | Avoids duplicated rules drifting apart and keeps per-session context small. |
| D20 | db/migrations/ in the API repository is the reviewed schema source of truth; Lovable applies it; the supabase-dev MCP server verifies it; /schema-change coordinates. | Lets the backend, its tests and the security reviewer see and check the schema, while Lovable still owns applying it. |
| D21 | Every hook check is repeated in CI, and the Lovable repository gets its own CI. | Hooks run only locally inside Claude Code; Lovable and manual edits bypass them. |
| D22 | Project memory split into rules, requirements, state, history and evidence files; the SessionStart hook injects the current state. | Each session starts with where the build stands; decisions and evidence accumulate for the case study. |
| D23 | Workspace files delivered as a tested starter kit generated from the same source as the Build Guide; Playwright MCP local only. | Copying indented code from Word is error-prone; occasional MCP tools should not load into every session. |
| D24 | Coverage targets of 80% overall and 85% for critical packages, defined only in scripts/check_coverage.py; tests through public interfaces; Hypothesis property tests. | A safety net that exists before refactoring needs it, and tests that do not break when code is restructured. |
| D25 | A refactor is defined by unchanged behaviour fingerprints (openapi.json, prompt_versions.json, answer key, fixtures, migrations), checked by scripts/fingerprints.py and by CI on refactor/ branches. | Makes behaviour preservation objective and free to check, with no paid evaluation runs; no extra reviewer subagent needed. |
| D26 | Refactoring process: /refactor skill, complexity limits as triggers, technical-debt register, half-day checkpoints at the end of Phases 3–6, code freeze during releases. | Refactoring happens regularly and safely instead of never or all at once. |
| D27 | Schema renames use expand-contract; prompt rewording counts as a behaviour change; frontend refactors go through structure-only Lovable prompts. | Each layer has different failure modes: the frontend reads tables directly, the model reacts to wording, and Lovable has no hooks. |
| D28 | Windows is the primary development platform and Linux the runtime; parity through .gitattributes, deterministic generated files, pathlib-only-for-local-files, tzdata, lazy startup, a Windows CI job and a container smoke test with build-once deployment. | Most cross-platform bugs appear at the boundary between the development machine and the server; each boundary gets a safeguard that runs automatically. |
| D29 | Browser support: latest two versions of Chrome, Edge, Firefox and Safari on desktop and mobile; hooks run through uv on every OS. | Employers open the demo on whatever device they have and may clone the repository on macOS or Linux. |
| D30 | Automation placed by one design rule: deterministic, free checks automatic; money, deploys, Lovable and judgement keep the owner in the loop; product policies run as runtime behaviour. | Predictable cost and control, with as much free automation as possible; enforced by a policy test. |
| D31 | Time-varying checks (the weekly live check, the frontend types contract) run on a schedule and on relevant changes, never blocking unrelated commits. | A slow cold start or a change in another repository should not fail an unrelated change. |
| D32 | Browser tests live in the API repository and test the live demo; Dependabot in the Lovable repository updates GitHub Actions only. | Automation never writes to Lovable's repository; Lovable owns the frontend stack. |
| D33 | Keep-alive in Google Cloud Scheduler; demo-migration check with a read-only role in the deploy. | Independent of GitHub inactivity rules; least privilege for production checks. |
| D34 | Frontend API types contract check in the API repository, reading the Lovable repository's published types.ts; one pinned openapi-typescript for generation and checking; never blocks pull requests. CI database integration tests deferred until the development environment exists. | Catches a forgotten paste before users hit runtime errors, without writing to Lovable's repository or causing false mismatches from tool versions. |
| D35 | Formatting in a presentation layer with Babel after the tools run; the LLM reuses the display strings; grounding compares against them. | Consistent numbers everywhere; locale-free tools keep the answer key and fingerprints stable; identical output on every OS. |
| D36 | Structured answers via structured outputs, sanitised to plain text, rendered as text only (web CI check); CSV formula neutralisation. | Consistent, testable answers and no rendering surface for injected links, scripts or images. |
| D37 | Stream progress stages, not AI text, with the saved answer as fallback. | AI text must pass grounding and sanitising before anyone sees it. |
| D38 | Feedback written through the API; guest ratings archived before the purge without comment, question, user id or time of day; evaluation items from feedback only via /review-feedback, demo-dataset questions only, owner chooses. | A real-user signal for evaluation and prompt work that respects privacy and the design rule. |
| D39 | Pre-ship safeguards for AI-generated code: completeness check, lint safety rules (BLE, S, T20, TRY), failure-path and edge-case tests, weekly mutation testing. | Passing tests written by the same agent are not proof of readiness; deterministic checks catch the common gaps for free. |
| D40 | Every new dependency needs the owner's approval and a pull request with dependency review. | AI tools can invent package names that attackers register; installing runs code immediately. |
| D41 | readiness-reviewer subagent (advisory) at each phase check and release, alongside the security-reviewer; a smoke evaluation in /release; AI responses recorded from real calls. | Judgement on completeness and test quality, and a cheap real check of SDK usage that mocks can hide. |
| D42 | Idempotent questions (client_message_id), NaN and infinity converted to null, and database constraints on the browser-written business profile. | Closes edge cases that would double-charge questions, crash JSON responses or corrupt date anchoring. |
| D43 | The optional label-triggered AI security review on GitHub pull requests was removed. | It followed the same instructions as the security-reviewer subagent with fewer capabilities (no live database, no frontend repository) and added a second paid AI path; security review stays with the subagent at every phase check and release, plus the deterministic security tests in CI. |
| D44 | Duplicate-removal pass: /release and /phase-check rely on CI and the deploy workflow instead of re-running tests, the container smoke test, the demo-migration check and the Cloud Run configuration check; one runner (eval/run_eval.py: dry run by default, --live, --record, --filter smoke) replaces a separate cassette recorder and live pytest test; Dependabot alerts replace weekly pip-audit and npm audit; one weekly live check replaces separate health and migration monitors; the completeness check enforces TD ids on complexity noqa; the root CLAUDE.md drops rules kept in folder files. | A check runs in more than one place only when each place adds a different moment, trigger or scope. Fewer moving parts, one permission rule for paid calls, and no production database credential on the development machine. |
| D45 | Replaced for chat questions by D48 (28 December 2026). Date anchoring at a period end (16 December 2026): when the anchor is the latest date in the data and the last day of a month, last_month means that month (last_quarter likewise on a quarter's last day); anchor "today" keeps the previous full period. Comparison periods are computed by the API and given to the model; compare_periods refuses identical periods. | "Last month" on data ending 30 November meant October, which users and models read as November (first Haiku evaluation, S19). A finished month is the natural "last month"; the model copies dates instead of computing them, and an identical comparison is caught and corrected by the routing retry. |
| D46 | Default model: claude-haiku-5-5 at medium effort; claude-opus-5-5 stays available through ANTHROPIC_MODEL (16 December 2026). | Full evaluation on PROMPT_VERSION v6 (eval/results/20261215T223541Z and 20261216T060032Z): the same pass count (51 of 57 scored items each), Haiku about 31 times cheaper per question (US$0.000633 against US$0.019779) and faster (p50 3.7 s against 6.0 s, p90 7.3 s against 9.2 s). Opus was better at clarifications (8/8 against 6/8) and never fell back to the templated answer (0/42 against 3/41); those gaps are followed up in prompt v7 and tech debt. Confirmed on v7 (eval/results/20261216T071410Z, Haiku full run): 57 of 60 asked questions passed (scored items 54 of 57; failed only I03, S29 and U05), clarification 8/8, follow-ups 5/5, US$0.000637 per question, p50 3.4 s and p90 6.3 s; the Opus v7 subset (20261216T072701Z) passed F01, A03 and A07. |
| D47 | One-group answers (28 December 2026): a question for the single highest, lowest, best or worst group by a named measure is top_bottom_n with n = 1; the answer states the group and its value with a brief explanation (AI or templated, English and French, never "top 1"); a result with one category or one time point is a table, never a bar, donut or line chart, enforced in choose_chart and on the website, which shows a one-row answer without a chart and keeps its table closed under "View data" (retailinsight-web 07e33bd and 89d27fb). | A one-bar chart and "The top 1 store location" on the demo (S31); one rule in one place covers every tool, and the website covers answers saved before it. |
| D48 | Relative periods are the real calendar (28 December 2026, replaces D10 and D45 for chat questions): this/last week, month, quarter and year, to-date periods, the last N days, today and yesterday count from today in the business time zone, never from the last date in the data. "This X against last X" compares the same days; "last X against the X before" whole periods. A period with no data gives no number: the app replies itself, naming the period and where the data ends (and starts), with one button when every period in it has data (the latest such period in the data, against the one before for a comparison); a click continues the question for those dates, the answer names them, a follow-up keeps them, and a new question with no period runs on all the data. Data that stops partway through the later period is compared over the same days; data that starts partway is not cut; the app says so in both cases. Explicit dates, questions without a period, saved answers, insights and CSV exports (re-run on the day asked) are unchanged; POST /analyze keeps D10 and D45. The comparison headline gives the current amount first, then the change. | Users read "this month" as the real month: "Compare this month with last month" answered about November when asked in December. The button keeps historical and synthetic data useful without a number for a period that has none. "Sales were -$4,232.86" read as negative sales. |
