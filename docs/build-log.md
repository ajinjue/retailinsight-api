# Build log
Append one entry per notable decision, problem or lesson. This file becomes the case study.

## 2026-11-16 - Starter kit added
Context: Claude Code workspace, memory files and SQL migrations prepared before coding.
Decision: rules live in one primary place (hook/test/CI, skill, subagent or CLAUDE.md); CI
repeats every hook check.
Consequence: CLAUDE.md stays short; Lovable and manual edits are still checked by CI.
