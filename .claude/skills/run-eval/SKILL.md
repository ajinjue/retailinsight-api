---
name: run-eval
description: Run the RetailInsight AI evaluation for a model configuration, with a cost estimate before any paid call.
argument-hint: <model> <effort> [category filter]
disable-model-invocation: true
---
Run the evaluation for: $ARGUMENTS
1. Run uv run python eval/run_eval.py with the given model, effort and filter. Without --live
   it is a dry run: no API calls, it shows the number of items and the estimated cost.
   Show me the estimate.
2. Run it for real with --live as the first argument: uv run python eval/run_eval.py --live
   ... Claude Code asks for permission; that prompt is my confirmation, so do not ask again
   separately.
3. Run uv run python eval/compare.py to refresh docs/evaluation.md.
4. Ask the eval-analyst subagent to analyse the new results; save its report as
   eval/results/<results file name>_analysis.md.
5. Show me pass rates per category against the PRD targets (section 4.3), total cost and
   latency, and the recommendations. Commit the new results and analysis files.
