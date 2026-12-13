# Evaluation rules
- eval/run_eval.py is a dry run (item count and cost estimate) unless --live is the first
  argument. --live calls the real API, costs money and needs the owner's permission; use it
  only through /run-eval, /release (smoke items) or when the owner asks.
- --record saves the real responses as test cassettes in tests/cassettes/ (re-record when
  prompts or tool schemas change). --filter smoke runs the three items tagged smoke.
- eval/answer_key.json is produced only by scripts/compute_answer_key.py (answer-key-verifier
  subagent). CI runs it with --check to prove the committed key is reproducible.
- Files in eval/results/ are evidence: never edit or delete them; add new runs instead.
- Items from user feedback are added only through /review-feedback, only for demo-dataset
  questions, and only after the owner chooses them; strip any personal information.
- The evaluation also scores answer structure (valid without the templated fallback) and
  formatting (numbers in the answer match the display strings).
- eval/ask_live.py --live is the owner's end-to-end check of the question routes (real calls,
  a temporary dev user, always cleaned up); only the owner runs it, never Claude Code. Its
  test fakes are built from the API's response models, so a wrong reply shape fails pytest.
