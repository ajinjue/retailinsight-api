# Build log
Append one entry per notable decision, problem or lesson. This file becomes the case study.

## 2026-11-16 - Starter kit added
Context: Claude Code workspace, memory files and SQL migrations prepared before coding.
Decision: rules live in one primary place (hook/test/CI, skill, subagent or CLAUDE.md); CI
repeats every hook check.
Consequence: CLAUDE.md stays short; Lovable and manual edits are still checked by CI.

## 2026-11-30 - Phase 0: accounts and setup
Context: accounts, hosting and the backend repository set up before any code.
Decision: Supabase dev and demo projects in us-west2 with email (confirmation on) and anonymous
sign-ins, pg_cron, asymmetric JWT signing keys (ECC P-256) and localhost:8080 plus the
project-scoped Lovable URLs as redirects. Lovable connects only to retailinsight-dev; Lovable
Cloud, Database and Auth are declined by a standing project rule. Anthropic key in its own
workspace with a US$5 monthly limit and a 90-day expiry. Google Cloud project retailinsight-demo
with Cloud Run, Cloud Build, Artifact Registry, Secret Manager and Cloud Scheduler; budgets of
CAD 1 and CAD 5 (the billing currency) that exclude trial credits, so they track real usage.
Cloud Run will use us-west1, next to the database. Render is a free account with no service yet.
Commits use the GitHub noreply address.
Consequence: Windows PowerShell 5.1 writes UTF-8 with a BOM, which can break .mcp.json, so the
step 0.4 commands need a BOM-free write; the kit's .gitignore lacked Python entries (.venv,
__pycache__), now added. Claude Code removed the /agents screen, so subagents are checked by
asking Claude to list them. A stale docs/STATUS.md misled a fresh session into offering to redo
step 0.4: update this file at the end of every step.
