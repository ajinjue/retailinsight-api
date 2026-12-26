---
name: phase-check
description: Check a build phase against its verification checklist and record the result in docs/STATUS.md and docs/build-log.md.
argument-hint: <phase number>
---
Phase check for phase $ARGUMENTS:
1. Read the checklist for this phase in docs/phase-checklists.md.
2. Verify every item that can be checked from here (CI status with gh run list, files,
   endpoints, the development database through supabase-dev) and mark it passed, failed or
   manual, with evidence. CI covers tests, coverage and completeness: read its result
   instead of re-running them.
3. List the manual checks I must do myself (for example clicking through the Lovable app)
   and wait for my results. For a delete check, record the affected items by id and the
   totals before the delete, then compare them afterwards, read-only.
4. Ask the readiness-reviewer subagent to review this phase's commits; include its findings
   (advisory) in the phase result.
5. Review docs/tech-debt.md: close fixed items and mark candidates for the refactoring
   checkpoint.
6. Update docs/STATUS.md (current phase, last completed step, next step, open issues, a
   phase log row) and append a short entry to docs/build-log.md.
7. If a lasting lesson came out of this phase, propose a one-line addition to the most
   specific CLAUDE.md, and remove any rule that has since moved into a hook, test or CI
   check.
