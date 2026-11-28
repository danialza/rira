#!/usr/bin/env bash
# Rebuild demo_company_repo's git history (commit 0bab676 introduces the frozen-spinner bug) from
# seed/demo_company_repo.fast-export. Idempotent: does nothing if the repo already has history.
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$ROOT_DIR/demo_company_repo"
if [ -d "$REPO/.git" ]; then
  exit 0
fi
mkdir -p "$REPO"
git -C "$REPO" init -q
git -C "$REPO" fast-import --quiet < "$ROOT_DIR/seed/demo_company_repo.fast-export"
BRANCH="$(git -C "$REPO" for-each-ref --format='%(refname:short)' refs/heads | head -1)"
git -C "$REPO" checkout -q -f "$BRANCH"
echo "✅ demo_company_repo history restored ($(git -C "$REPO" log --oneline -1))"
