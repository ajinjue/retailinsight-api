# RetailInsight AI - backend starter kit

Copy everything in this folder (including the hidden .claude folder and .mcp.json) into the
root of your
retailinsight-api repository at Build Guide Step 0.4. Then:

Windows (PowerShell) and macOS/Linux (bash) commands are in Build Guide Step 0.4. Copy
.gitattributes too: it
keeps line endings identical on every platform. If the repository already has commits, run
git add --renormalize . once after copying.

1. In .mcp.json replace <dev-project-ref> with the reference of your retailinsight-dev
   Supabase project.
2. Append gitignore-additions.txt to .gitignore (create .gitignore if it does not exist).
3. Convert the PRD: pandoc "RetailInsight_AI_PRD_v2.0.docx" -t gfm -o docs/PRD.md
4. Commit.

The hooks stay quiet until the Python project exists (Step 2.1). Step 2.1b activates and tests
the workspace.
pyproject-additions.toml is merged into pyproject.toml at Step 2.1b (ruff complexity rules,
pytest markers,
coverage settings). scripts/fingerprints.py and scripts/check_coverage.py support refactoring
and CI.
web-ci/ is for the Lovable repository (retailinsight-web), not this one: see Build Guide Step
2.2b.
.github/ (Dependabot and the browser-check workflow) and e2e/ (Playwright tests of the live
demo) belong to
this repository.
scripts/check_frontend_types.py and .github/workflows/frontend-contract.yml check that the
Lovable frontend's
API types match openapi.json (read-only).
Automation follows one rule: deterministic, free checks run automatically; anything that costs
money,
deploys, touches Lovable or needs judgement waits for you.
Nothing in .claude/, CLAUDE.md files, .mcp.json, docs/ or eval/ is part of the deployed
container;
scripts/container_smoke.py checks this.
