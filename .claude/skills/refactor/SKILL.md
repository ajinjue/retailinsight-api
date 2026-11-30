---
name: refactor
description: Behaviour-preserving refactoring of the RetailInsight AI backend, checked against tests, coverage and the behaviour fingerprints. Use for restructuring code, reducing complexity or duplication, and fixing tech-debt items.
argument-hint: <target: file, module, TD id, or "candidates">
---
Refactor: $ARGUMENTS

If the argument is "candidates" (or empty), only list candidates and stop: open items in
docs/tech-debt.md,
complexity warnings (uv run ruff check app --select C901,PLR0911,PLR0912,PLR0913,PLR0915),
packages below their
coverage target, and the most frequently changed files (git log --since=30.days --name-only
--format=). Rank them
by risk and benefit.

Otherwise:
1. Classify the change. Stop and use the right flow instead if it is not a pure code refactor:
   - API request or response shape changes: an API change (/regenerate-api-types, then
     Lovable).
   - Database tables or columns change: /schema-change with expand-contract (see
     db/CLAUDE.md).
   - Prompt text or tool schemas change: a prompt change (bump PROMPT_VERSION, /run-eval on
     affected items).
   - Frontend code: a Lovable refactor prompt (Build Guide Step 6.4), not Claude Code.
2. Preconditions: working tree clean; uv run pytest -q passes; uv run python
   scripts/fingerprints.py reports no
   changes. For more than one commit, create a branch refactor/<topic>.
3. Safety net: check coverage of the target. If it is below target or a behaviour is untested,
   write
   characterisation tests through public interfaces first and commit them ("test: pin
   behaviour of ...").
4. Plan small steps (one idea per step). After each step run the target's tests; commit each
   green step with a
   "refactor: ..." message. Never mix behaviour changes into these commits.
5. Finish: run the full suite (including tests marked db if app/db changed), the coverage
   check, and
   scripts/fingerprints.py (with --base main on a branch). Every fingerprint must be
   unchanged; if one changed,
   undo the step that changed it or reclassify the work as a behaviour change.
6. If app/auth, app/db, app/storage, app/usage or app/api changed, ask the security-reviewer
   subagent to review.
7. Close or update the docs/tech-debt.md item, add a docs/build-log.md entry for a notable
   refactor, and propose a
   CLAUDE.md line if a convention changed.
8. Report before and after: complexity warnings, coverage of the target, files and lines
   changed, fingerprints.
