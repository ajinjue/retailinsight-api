---
name: release
description: Pre-release checks, version tag and post-deployment verification for the RetailInsight AI backend.
argument-hint: <version, for example v1.0.0>
disable-model-invocation: true
---
Prepare release $ARGUMENTS. Code freeze: no refactoring during a release, only fixes.
1. Check the working tree is clean, the branch is main and CI is green for this commit
   (gh run list --limit 1). CI has already run the tests, lint, types, coverage,
   completeness and security tests: do not re-run them.
2. Run uv run python scripts/check_frontend_types.py. Stop if the Lovable frontend's API
   types do not match openapi.json: pasting the new types into Lovable is my job.
3. Ask the security-reviewer and the readiness-reviewer subagents to review all changes
   since the previous tag. Save their reports as docs/reviews/$ARGUMENTS-security.md and
   docs/reviews/$ARGUMENTS-readiness.md. Stop on high findings.
4. Run the smoke evaluation: uv run python eval/run_eval.py --live --filter smoke (three
   real questions, a few cents; Claude Code asks for permission first). It catches SDK
   calls that recorded responses can hide.
5. Remind me to apply any new db/migrations file to the demo project. The deploy workflow
   checks this and stops if a migration is missing.
6. Ask the docs-writer subagent to update README.md and docs/ for this release; show me the
   diff.
7. After my confirmation, commit, then create and push the tag: git tag $ARGUMENTS and
   git push origin $ARGUMENTS. The deploy workflow runs the container smoke test and the
   demo-migration check on the image it builds, then deploys that image.
8. When the deploy finishes, call /health and /health/db on the Cloud Run URL, report the
   results and update docs/STATUS.md.
