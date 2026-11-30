---
name: regenerate-api-types
description: Export the FastAPI OpenAPI schema and generate the TypeScript types for the Lovable frontend after any API change.
allowed-tools: Bash(uv run python scripts/export_openapi.py:*), Bash(uv run python scripts/check_frontend_types.py:*), Bash(git diff:*)
---
1. Run uv run python scripts/export_openapi.py to write openapi.json in the repository root.
   (CI runs the same script with --check and fails if the committed openapi.json is out of
   date.)
2. Run uv run python scripts/check_frontend_types.py --write build/types.ts (build/ is
   git-ignored). It uses
   openapi-typescript pinned in e2e/package-lock.json; run npm ci --prefix e2e first if it
   asks.
3. Summarise which endpoints and models changed (git diff openapi.json).
4. Commit openapi.json.
5. Tell me to paste build/types.ts into Lovable with this prompt, and list the screens likely
   affected:
   "Replace src/lib/api/types.ts with this generated file exactly. Do not edit it.
   Update client.ts to use these types."
6. When I confirm Lovable has applied it (and synced to GitHub), run uv run python
   scripts/check_frontend_types.py and report whether the frontend types now match.
